"""Bounded image reference validation, normalization and edit proof checking.

This module is deliberately independent of the HTTP handler so it can be
tested without a Codex process or network. Image decoding uses an optional
Pillow installation in a short-lived bounded worker; when Pillow is absent,
editing is unavailable while the rest of the sidecar keeps working.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import io
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import threading
import time
import zlib
from typing import Any

IMAGE_EDIT_CONTRACT_VERSION = 1
# Pinned with hashes in sidecar/scripts/image-edit-requirements.lock.
REVIEWED_DECODER_VERSION = "13.0.0"
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_IMAGE_BASE64_BYTES = ((MAX_IMAGE_BYTES + 2) // 3) * 4
MAX_IMAGE_SIDE = 4096
MAX_IMAGE_PIXELS = 12_000_000
MAX_REQUEST_BYTES = 12 * 1024 * 1024
MAX_RESPONSE_BYTES = 12 * 1024 * 1024
WORKER_TIMEOUT_SECONDS = 10.0
WORKER_CPU_SECONDS = 5
WORKER_MEMORY_BYTES = 768 * 1024 * 1024
MAX_CONCURRENT_WORKERS = 2
MAX_WORKER_OUTPUT_BYTES = MAX_IMAGE_BASE64_BYTES + 4096
DECODER_PROBE_TTL_SECONDS = 300.0

_BASE64_RE = re.compile(r"^(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_SUPPORTED_MIME_TYPES = frozenset({"image/png", "image/jpeg", "image/webp"})
_NON_EVIDENCE_ITEM_TYPES = frozenset({"userMessage", "reasoning", "agentMessage"})
_WORKER_SLOTS = threading.BoundedSemaphore(MAX_CONCURRENT_WORKERS)
_DECODER_LOCK = threading.Lock()
_DECODER_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}


class ImageEditError(ValueError):
    """Safe, machine-readable image edit failure."""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code


def _invalid(message: str = "The reference image is invalid.") -> ImageEditError:
    return ImageEditError("invalid_reference", message)


def _too_large(message: str = "The image exceeds the allowed limits.") -> ImageEditError:
    return ImageEditError("request_too_large", message)


def worker_interpreter() -> str:
    """Interpreter for the bounded decoder worker.

    ``CODEX_WP_IMAGE_PYTHON`` selects an isolated environment that holds the
    reviewed decoder from ``sidecar/scripts/image-edit-requirements.lock``.
    Without it the sidecar's own interpreter is probed.
    """
    return os.environ.get("CODEX_WP_IMAGE_PYTHON") or sys.executable


def _pillow_version() -> str | None:
    """In-process decoder check. Only the worker calls this."""
    try:
        import PIL
        from PIL import Image, ImageOps  # noqa: F401
    except Exception:
        return None
    version = getattr(PIL, "__version__", None)
    if version != REVIEWED_DECODER_VERSION:
        return None
    return version


def _probe_decoder(interpreter: str) -> dict[str, Any]:
    unavailable: dict[str, Any] = {"available": False, "version": None}
    try:
        completed = subprocess.run(
            [interpreter, "-I", "-B", str(Path(__file__).resolve()), "--probe"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=WORKER_TIMEOUT_SECONDS,
            check=False,
            env=_worker_environment(),
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        return unavailable
    if completed.returncode != 0 or len(completed.stdout) > 4096:
        return unavailable
    try:
        result = json.loads(completed.stdout.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return unavailable
    if not isinstance(result, dict) or result.get("ok") is not True:
        return unavailable
    version = result.get("version")
    if version != REVIEWED_DECODER_VERSION:
        return unavailable
    return {"available": True, "version": version}


def decoder_status() -> dict[str, Any]:
    """Probes the worker interpreter, never importing the decoder into the sidecar.

    Results are cached per interpreter for ``DECODER_PROBE_TTL_SECONDS`` so an
    installed or removed decoder is noticed without a restart.
    """
    interpreter = worker_interpreter()
    now = time.monotonic()
    with _DECODER_LOCK:
        cached = _DECODER_CACHE.get(interpreter)
        if cached is not None and now - cached[0] < DECODER_PROBE_TTL_SECONDS:
            return dict(cached[1])
    status = _probe_decoder(interpreter)
    with _DECODER_LOCK:
        _DECODER_CACHE[interpreter] = (now, status)
    return dict(status)


def decoder_available() -> bool:
    """Whether the bounded worker can decode images. A missing decoder disables edits only."""
    return bool(decoder_status().get("available"))


def strict_base64_decode(value: Any, *, max_bytes: int = MAX_IMAGE_BYTES) -> bytes:
    if not isinstance(value, str) or not value:
        raise _invalid()
    if len(value) > MAX_IMAGE_BASE64_BYTES:
        raise _too_large()
    if _BASE64_RE.fullmatch(value) is None:
        raise _invalid()
    try:
        raw = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        raise _invalid() from None
    if base64.b64encode(raw).decode("ascii") != value:
        raise _invalid()
    if not raw:
        raise _invalid()
    if len(raw) > max_bytes:
        raise _too_large()
    return raw


def sniff_mime(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _check_dimensions(width: int, height: int) -> None:
    if width <= 0 or height <= 0:
        raise _invalid()
    if width > MAX_IMAGE_SIDE or height > MAX_IMAGE_SIDE:
        raise _too_large()
    if width * height > MAX_IMAGE_PIXELS:
        raise _too_large()


def _png_info(data: bytes) -> tuple[int, int]:
    if len(data) < 33:
        raise _invalid()
    offset = 8
    width = height = 0
    saw_ihdr = False
    saw_idat = False
    saw_iend = False
    while offset + 12 <= len(data):
        length = struct.unpack(">I", data[offset:offset + 4])[0]
        chunk_type = data[offset + 4:offset + 8]
        data_start = offset + 8
        data_end = data_start + length
        crc_end = data_end + 4
        if length > MAX_IMAGE_BYTES or crc_end > len(data):
            raise _invalid()
        body = data[data_start:data_end]
        stored_crc = struct.unpack(">I", data[data_end:crc_end])[0]
        if zlib.crc32(chunk_type + body) & 0xFFFFFFFF != stored_crc:
            raise _invalid()
        if not saw_ihdr:
            if chunk_type != b"IHDR" or length != 13:
                raise _invalid()
            width, height = struct.unpack(">II", body[:8])
            saw_ihdr = True
        elif chunk_type == b"acTL":
            raise _invalid()
        elif chunk_type == b"IDAT":
            saw_idat = True
        elif chunk_type == b"IEND":
            if length != 0:
                raise _invalid()
            saw_iend = True
            offset = crc_end
            break
        offset = crc_end
    if not saw_ihdr or not saw_idat or not saw_iend or offset != len(data):
        raise _invalid()
    return width, height


def _jpeg_info(data: bytes) -> tuple[int, int]:
    if len(data) < 4 or data[:2] != b"\xff\xd8":
        raise _invalid()
    offset = 2
    dimensions: tuple[int, int] | None = None
    sof_markers = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}
    while offset < len(data):
        while offset < len(data) and data[offset] == 0xFF:
            offset += 1
        if offset >= len(data):
            break
        marker = data[offset]
        offset += 1
        if marker == 0xD9:
            break
        if marker in (0x01, *range(0xD0, 0xD8)):
            continue
        if offset + 2 > len(data):
            raise _invalid()
        length = struct.unpack(">H", data[offset:offset + 2])[0]
        if length < 2 or offset + length > len(data):
            raise _invalid()
        if marker in sof_markers:
            if dimensions is not None or length < 7:
                raise _invalid()
            height, width = struct.unpack(">HH", data[offset + 3:offset + 7])
            dimensions = (width, height)
        if marker == 0xDA:
            break
        offset += length
    if dimensions is None:
        raise _invalid()
    return dimensions


def _webp_info(data: bytes) -> tuple[int, int]:
    if len(data) < 20 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        raise _invalid()
    riff_size = struct.unpack("<I", data[4:8])[0]
    if riff_size + 8 != len(data):
        raise _invalid()
    offset = 12
    dimensions: tuple[int, int] | None = None
    saw_image = False
    while offset + 8 <= len(data):
        fourcc = data[offset:offset + 4]
        size = struct.unpack("<I", data[offset + 4:offset + 8])[0]
        body_start = offset + 8
        body_end = body_start + size
        if body_end > len(data):
            raise _invalid()
        body = data[body_start:body_end]
        if fourcc == b"ANIM":
            raise _invalid()
        if fourcc == b"VP8X":
            if size < 10 or (body[0] & 0x02):
                raise _invalid()
            width = 1 + int.from_bytes(body[4:7], "little")
            height = 1 + int.from_bytes(body[7:10], "little")
            dimensions = (width, height)
        elif fourcc == b"VP8 ":
            if size < 10 or body[3:6] != b"\x9d\x01\x2a":
                raise _invalid()
            width = struct.unpack("<H", body[6:8])[0] & 0x3FFF
            height = struct.unpack("<H", body[8:10])[0] & 0x3FFF
            dimensions = (width, height)
            saw_image = True
        elif fourcc == b"VP8L":
            if size < 5 or body[0] != 0x2F:
                raise _invalid()
            bits = int.from_bytes(body[1:5], "little")
            width = (bits & 0x3FFF) + 1
            height = ((bits >> 14) & 0x3FFF) + 1
            dimensions = (width, height)
            saw_image = True
        offset = body_end + (size & 1)
    if offset != len(data) or dimensions is None or not saw_image:
        raise _invalid()
    return dimensions


def validate_image_structure(data: bytes, expected_mime: str | None = None) -> dict[str, Any]:
    """Checks magic bytes, dimensions, bounds, checksums and single-frame headers."""
    if not isinstance(data, (bytes, bytearray)) or not data:
        raise _invalid()
    data = bytes(data)
    if len(data) > MAX_IMAGE_BYTES:
        raise _too_large()
    detected = sniff_mime(data)
    if detected is None or detected not in _SUPPORTED_MIME_TYPES:
        raise _invalid()
    if expected_mime is not None and expected_mime != detected:
        raise _invalid()
    if detected == "image/png":
        width, height = _png_info(data)
    elif detected == "image/jpeg":
        width, height = _jpeg_info(data)
    else:
        width, height = _webp_info(data)
    _check_dimensions(width, height)
    return {"mimeType": detected, "width": width, "height": height, "bytes": len(data)}


def validate_reference_payload(reference: Any) -> dict[str, Any]:
    """Validates the PHP-to-sidecar reference envelope without decoding pixels."""
    if not isinstance(reference, dict):
        raise _invalid()
    if set(reference) != {"mimeType", "dataBase64", "sha256"}:
        raise _invalid()
    mime_type = reference.get("mimeType")
    data_base64 = reference.get("dataBase64")
    sha256 = reference.get("sha256")
    if not isinstance(mime_type, str) or mime_type not in _SUPPORTED_MIME_TYPES:
        raise _invalid()
    if not isinstance(sha256, str) or _SHA256_RE.fullmatch(sha256) is None:
        raise _invalid()
    raw = strict_base64_decode(data_base64)
    if hashlib.sha256(raw).hexdigest() != sha256:
        raise _invalid()
    info = validate_image_structure(raw, mime_type)
    return {
        "mimeType": mime_type,
        "dataBase64": data_base64,
        "sha256": sha256,
        "bytes": raw,
        "width": info["width"],
        "height": info["height"],
    }


def _worker_limits() -> None:
    """Bounds the worker itself. Applied in-process: preexec_fn is unsafe in a threaded server."""
    try:
        import resource
    except Exception:
        return
    limits = (
        (resource.RLIMIT_CPU, WORKER_CPU_SECONDS),
        (resource.RLIMIT_AS, WORKER_MEMORY_BYTES),
        (resource.RLIMIT_NOFILE, 32),
        (resource.RLIMIT_FSIZE, 0),
        (getattr(resource, "RLIMIT_NPROC", None), 0),
    )
    for kind, value in limits:
        if kind is None:
            continue
        try:
            soft, hard = resource.getrlimit(kind)
            if hard != resource.RLIM_INFINITY:
                value = min(value, hard)
            resource.setrlimit(kind, (value, value))
        except (ValueError, OSError):
            pass


def _to_rgb_family(image: Any, has_alpha: bool) -> Any:
    """Converts any decoded mode to RGB(A) without clipping 16-bit samples."""
    if image.mode in ("I", "F") or image.mode.startswith("I;16"):
        # A plain convert() clips 16-bit samples to white; scale to 8 bits first.
        image = image.convert("I").point(lambda value: value * (1 / 256)).convert("L")
    return image.convert("RGBA" if has_alpha else "RGB")


def _to_srgb_rgb(image: Any, source_icc: Any, has_alpha: bool) -> Any:
    """Returns RGB(A) pixels in sRGB so that dropping the source profile keeps the colours.

    Without a usable profile or colour engine the pixels are converted
    directly; the profile itself never survives normalization.
    """
    if (
        isinstance(source_icc, (bytes, bytearray))
        and source_icc
        and image.mode in ("RGB", "RGBA", "CMYK", "L")
        and "transparency" not in image.info
    ):
        try:
            from PIL import ImageCms
            source = ImageCms.ImageCmsProfile(io.BytesIO(bytes(source_icc)))
            target = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB"))
            output_mode = "RGBA" if image.mode == "RGBA" else "RGB"
            converted = ImageCms.profileToProfile(image, source, target, outputMode=output_mode)
            if converted is not None:
                return converted
        except Exception:
            pass
    return _to_rgb_family(image, has_alpha)


def _normalize_with_pillow(raw: bytes, mime_type: str) -> dict[str, Any]:
    if _pillow_version() is None:
        raise ImageEditError("image_edit_unavailable", "The image decoder is unavailable.")
    try:
        import warnings
        from PIL import Image, ImageOps
        Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
        warnings.simplefilter("error", Image.DecompressionBombWarning)
    except Exception:
        raise ImageEditError("image_edit_unavailable", "The image decoder is unavailable.") from None

    info = validate_image_structure(raw, mime_type)
    expected_formats = {"image/png": ("PNG",), "image/jpeg": ("JPEG", "MPO"), "image/webp": ("WEBP",)}[mime_type]
    try:
        with Image.open(io.BytesIO(raw), formats=list(expected_formats)) as opened:
            if opened.format not in expected_formats:
                raise _invalid()
            # A JPEG Multi-Picture file stores auxiliary images (gain or depth
            # maps) after the primary photograph; only the primary is decoded.
            # Every other format must be a single still frame.
            if opened.format != "MPO" and (
                getattr(opened, "is_animated", False) or getattr(opened, "n_frames", 1) != 1
            ):
                raise _invalid()
            if opened.size != (info["width"], info["height"]):
                raise _invalid()
            opened.seek(0)
            opened.load()
            source_icc = opened.info.get("icc_profile")
            oriented = ImageOps.exif_transpose(opened)
            oriented.load()
            has_alpha = (
                oriented.mode in ("RGBA", "LA", "PA", "RGBa", "La")
                or "transparency" in oriented.info
                or "A" in oriented.getbands()
            )
            converted = _to_srgb_rgb(oriented, source_icc, has_alpha)
            if converted.mode != ("RGBA" if has_alpha else "RGB"):
                converted = converted.convert("RGBA" if has_alpha else "RGB")
            # Rebuild from pixels so EXIF, ICC, XMP, comments and other source
            # metadata cannot survive into the normalized PNG.
            clean = Image.frombytes(converted.mode, converted.size, converted.tobytes())
            out = io.BytesIO()
            clean.save(out, format="PNG", optimize=False, compress_level=6)
            normalized = out.getvalue()
    except ImageEditError:
        raise
    except Exception:
        raise _invalid() from None

    validate_image_structure(normalized, "image/png")
    if len(normalized) > MAX_IMAGE_BYTES:
        raise _too_large()
    normalized_base64 = base64.b64encode(normalized).decode("ascii")
    if len(normalized_base64) > MAX_IMAGE_BASE64_BYTES:
        raise _too_large()
    return {
        "dataBase64": normalized_base64,
        "mimeType": "image/png",
        "normalizedSha256": hashlib.sha256(normalized).hexdigest(),
        "width": clean.width,
        "height": clean.height,
        "bytes": len(normalized),
    }


def _worker_entry() -> int:
    _worker_limits()
    try:
        payload = json.loads(sys.stdin.buffer.read(MAX_REQUEST_BYTES + 1).decode("utf-8"))
        if not isinstance(payload, dict):
            raise _invalid()
        mime_type = payload.get("mimeType")
        if mime_type not in _SUPPORTED_MIME_TYPES:
            raise _invalid()
        raw = strict_base64_decode(payload.get("dataBase64"))
        expected_sha = payload.get("sha256")
        if expected_sha is not None and hashlib.sha256(raw).hexdigest() != expected_sha:
            raise _invalid()
        result = _normalize_with_pillow(raw, mime_type)
        sys.stdout.write(json.dumps({"ok": True, **result}))
        return 0
    except ImageEditError as exc:
        sys.stdout.write(json.dumps({"ok": False, "code": exc.code}))
        return 1
    except BaseException:
        sys.stdout.write(json.dumps({"ok": False, "code": "image_edit_failed"}))
        return 1


def _probe_entry() -> int:
    _worker_limits()
    version = _pillow_version()
    if version is None:
        sys.stdout.write(json.dumps({"ok": False}))
        return 1
    sys.stdout.write(json.dumps({"ok": True, "version": version}))
    return 0


def _worker_environment() -> dict[str, str]:
    # -I ignores PYTHON* variables and the user site; only locale and the
    # executable search path (plus SYSTEMROOT on Windows) reach the worker.
    allowed = ("PATH", "LANG", "LC_ALL", "SYSTEMROOT")
    return {key: os.environ[key] for key in allowed if key in os.environ}


def _run_worker(payload: dict[str, Any]) -> dict[str, Any]:
    command = [worker_interpreter(), "-I", "-B", str(Path(__file__).resolve()), "--worker"]
    if not _WORKER_SLOTS.acquire(timeout=WORKER_TIMEOUT_SECONDS):
        raise ImageEditError("image_edit_failed", "The image worker is busy.")
    try:
        completed = subprocess.run(
            command,
            input=json.dumps(payload, separators=(",", ":")).encode("utf-8"),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=WORKER_TIMEOUT_SECONDS,
            check=False,
            env=_worker_environment(),
        )
    except subprocess.TimeoutExpired:
        raise ImageEditError("image_edit_failed", "The image worker timed out.") from None
    except (OSError, subprocess.SubprocessError, ValueError):
        raise ImageEditError("image_edit_failed", "The image worker could not start.") from None
    finally:
        _WORKER_SLOTS.release()
    if len(completed.stdout) > MAX_WORKER_OUTPUT_BYTES:
        raise ImageEditError("image_edit_failed", "The image worker returned an invalid result.")
    try:
        result = json.loads(completed.stdout.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise ImageEditError("image_edit_failed", "The image worker returned an invalid result.") from None
    if not isinstance(result, dict):
        raise ImageEditError("image_edit_failed", "The image worker returned an invalid result.")
    if result.get("ok") is not True:
        code = result.get("code")
        if code in ("invalid_reference", "request_too_large", "image_edit_unavailable"):
            raise ImageEditError(code)
        raise ImageEditError("image_edit_failed")
    return result


def normalize_reference(data_base64: str, mime_type: str, sha256: str) -> dict[str, Any]:
    """Validates and normalizes one reference image in the bounded worker."""
    reference = validate_reference_payload(
        {"mimeType": mime_type, "dataBase64": data_base64, "sha256": sha256}
    )
    if not decoder_available():
        raise ImageEditError("image_edit_unavailable", "The image decoder is unavailable.")
    result = _run_worker(
        {"mimeType": reference["mimeType"], "dataBase64": reference["dataBase64"], "sha256": sha256}
    )
    normalized = validate_reference_payload(
        {
            "mimeType": result.get("mimeType"),
            "dataBase64": result.get("dataBase64"),
            "sha256": result.get("normalizedSha256"),
        }
    )
    if result.get("normalizedSha256") != normalized["sha256"]:
        raise ImageEditError("image_edit_failed")
    return {
        "dataBase64": normalized["dataBase64"],
        "mimeType": "image/png",
        "normalizedSha256": normalized["sha256"],
        "sourceSha256": sha256,
        "width": normalized["width"],
        "height": normalized["height"],
        "bytes": len(normalized["bytes"]),
    }


def normalize_output(data_base64: Any) -> dict[str, Any]:
    """Decodes, validates and normalizes the returned model image to one PNG."""
    if not isinstance(data_base64, str):
        raise ImageEditError("image_edit_failed")
    raw = strict_base64_decode(data_base64)
    mime_type = sniff_mime(raw)
    if mime_type is None:
        raise ImageEditError("image_edit_failed")
    validate_image_structure(raw, mime_type)
    if not decoder_available():
        raise ImageEditError("image_edit_unavailable")
    result = _run_worker({"mimeType": mime_type, "dataBase64": data_base64, "sha256": None})
    normalized = validate_reference_payload(
        {
            "mimeType": result.get("mimeType"),
            "dataBase64": result.get("dataBase64"),
            "sha256": result.get("normalizedSha256"),
        }
    )
    if normalized["mimeType"] != "image/png":
        raise ImageEditError("image_edit_failed")
    return {
        "dataBase64": normalized["dataBase64"],
        "mimeType": "image/png",
        "normalizedSha256": normalized["sha256"],
        "width": normalized["width"],
        "height": normalized["height"],
        "bytes": len(normalized["bytes"]),
    }


def _valid_expected(expected: Any) -> dict[str, str]:
    if not isinstance(expected, dict):
        raise ImageEditError("image_edit_failed")
    fields = {}
    for key in ("operation", "threadId", "turnId", "operationId"):
        value = expected.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ImageEditError("image_edit_failed")
        fields[key] = value
    digest = expected.get("normalizedSha256")
    if not isinstance(digest, str) or _SHA256_RE.fullmatch(digest) is None:
        raise ImageEditError("image_edit_failed")
    fields["normalizedSha256"] = digest
    if fields["operation"] != "edit":
        raise ImageEditError("image_edit_failed")
    return fields


def verify_edit_result(events: Any, expected: Any) -> dict[str, Any]:
    """Checks the fixture edit-only receipt contract for one completed result.

    A valid fixture stream contains exactly, in order:
      1. ``imageEdit/receipt`` binding operation, thread, turn, operation ID
         and the SHA-256 of the submitted normalized bytes;
      2. one completed image item bound to the same operation ID;
      3. one successful terminal ``turn/completed`` notification.

    Missing, extra, mismatched, failed, delayed or uncorrelated events fail.
    An event that merely echoes a client hash, a model assertion, or internal
    raw response events is not a receipt.
    """
    fields = _valid_expected(expected)
    if not isinstance(events, list):
        raise ImageEditError("image_edit_failed")

    receipt: dict[str, Any] | None = None
    image_items: dict[str, dict[str, Any]] = {}
    terminal: dict[str, Any] | None = None
    seen_terminal = False
    order: list[str] = []

    for event in events:
        if not isinstance(event, dict):
            raise ImageEditError("image_edit_failed")
        if seen_terminal:
            raise ImageEditError("image_edit_failed")
        method = event.get("method")
        params = event.get("params")
        if not isinstance(method, str) or not isinstance(params, dict):
            raise ImageEditError("image_edit_failed")

        if method == "imageEdit/receipt":
            if receipt is not None or params.get("operation") != "edit":
                raise ImageEditError("image_edit_failed")
            if set(params) != {"operation", "threadId", "turnId", "operationId", "normalizedSha256"}:
                raise ImageEditError("image_edit_failed")
            for key in ("threadId", "turnId", "operationId", "normalizedSha256"):
                if params.get(key) != fields[key]:
                    raise ImageEditError("image_edit_failed")
            receipt = params
            order.append("receipt")
            continue

        if method == "item/completed":
            if params.get("threadId") not in (None, fields["threadId"]):
                raise ImageEditError("image_edit_failed")
            if params.get("turnId") not in (None, fields["turnId"]):
                raise ImageEditError("image_edit_failed")
            item = params.get("item")
            if not isinstance(item, dict):
                raise ImageEditError("image_edit_failed")
            if item.get("type") in _NON_EVIDENCE_ITEM_TYPES:
                # The echoed input, reasoning and commentary prove nothing
                # either way; any other item (a tool call) fails below.
                continue
            if item.get("type") not in {"imageGeneration", "image_generation_call"}:
                raise ImageEditError("image_edit_failed")
            if item.get("status") == "failed" or item.get("failure") is not None:
                raise ImageEditError("image_edit_failed")
            if item.get("status") not in (None, "completed"):
                raise ImageEditError("image_edit_failed")
            item_id = item.get("id")
            if not isinstance(item_id, str) or not item_id.strip():
                raise ImageEditError("image_edit_failed")
            if item.get("operationId") != fields["operationId"]:
                raise ImageEditError("image_edit_failed")
            result_base64 = item.get("result")
            raw = strict_base64_decode(result_base64)
            validate_image_structure(raw, "image/png")
            existing = image_items.get(item_id)
            if existing is not None:
                if existing.get("result") != result_base64:
                    raise ImageEditError("image_edit_failed")
                continue
            image_items[item_id] = item
            order.append("image")
            continue

        if method == "turn/completed":
            turn = params.get("turn")
            if not isinstance(turn, dict):
                raise ImageEditError("image_edit_failed")
            if params.get("threadId") not in (None, fields["threadId"]):
                raise ImageEditError("image_edit_failed")
            if turn.get("id") != fields["turnId"]:
                raise ImageEditError("image_edit_failed")
            if turn.get("status") != "completed" or turn.get("error"):
                raise ImageEditError("image_edit_failed")
            items = turn.get("items")
            if items is not None and not isinstance(items, list):
                raise ImageEditError("image_edit_failed")
            for item in items or []:
                if not isinstance(item, dict):
                    raise ImageEditError("image_edit_failed")
                if item.get("type") in _NON_EVIDENCE_ITEM_TYPES:
                    continue
                if item.get("type") not in {"imageGeneration", "image_generation_call"}:
                    raise ImageEditError("image_edit_failed")
                if item.get("status") == "failed" or item.get("failure") is not None:
                    raise ImageEditError("image_edit_failed")
                item_id = item.get("id")
                if not isinstance(item_id, str) or not item_id.strip():
                    raise ImageEditError("image_edit_failed")
                if item.get("operationId") != fields["operationId"]:
                    raise ImageEditError("image_edit_failed")
                result_base64 = item.get("result")
                raw = strict_base64_decode(result_base64)
                validate_image_structure(raw, "image/png")
                existing = image_items.get(item_id)
                if existing is not None and existing.get("result") != result_base64:
                    raise ImageEditError("image_edit_failed")
                image_items[item_id] = item
            terminal = turn
            seen_terminal = True
            order.append("terminal")
            continue

        raise ImageEditError("image_edit_failed")

    if receipt is None or terminal is None or len(image_items) != 1:
        raise ImageEditError("image_edit_failed")
    if order != ["receipt", "image", "terminal"]:
        raise ImageEditError("image_edit_failed")
    item = next(iter(image_items.values()))
    return {
        "operationId": fields["operationId"],
        "normalizedSha256": fields["normalizedSha256"],
        "imageBase64": item["result"],
        "mimeType": "image/png",
    }


if __name__ == "__main__":
    if sys.argv[1:] == ["--worker"]:
        raise SystemExit(_worker_entry())
    if sys.argv[1:] == ["--probe"]:
        raise SystemExit(_probe_entry())
    raise SystemExit(2)
