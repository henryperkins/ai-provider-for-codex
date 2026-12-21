#!/usr/bin/env python3
"""Regression tests for bounded image validation and the fixture edit contract.

Run: python3 sidecar/scripts/test-image-edit.py
No Codex process, credentials, network or image service is used.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import shutil
import struct
import sys
import tempfile
import threading
import unittest
import zlib
from contextlib import contextmanager, redirect_stderr
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

import image_edit  # noqa: E402
import main  # noqa: E402

PNG_A = "iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAYAAABytg0kAAAAF0lEQVR4nAXBAQEAAACCIKb33EBMQlUOQdcIeSY7ddsAAAAASUVORK5CYII="
PNG_B = "iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAYAAABytg0kAAAAGklEQVR4nGPgEpE7wdDw/z8jQ8P//wwMDAwAOBcGAvblkqEAAAAASUVORK5CYII="
PNG_C = "iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAFklEQVR4nGPkUbJgYGBgYmBg2OP0CwAIeAJieHFEfQAAAABJRU5ErkJggg=="
JPEG = "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAYEBQYFBAYGBQYHBwYIChAKCgkJChQODwwQFxQYGBcUFhYaHSUfGhsjHBYWICwgIyYnKSopGR8tMC0oMCUoKSj/2wBDAQcHBwoIChMKChMoGhYaKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCj/wAARCAACAAQDASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwDQRVRFVFCqowABgAUUUV9HT+FHh4j+LL1f5n//2Q=="
WEBP = "UklGRjYAAABXRUJQVlA4ICoAAACQAQCdASoCAAIAAUAmJaQAAudFrAAA/vTHIXTZLxuaawCV96GBbfEhgAA="
WEBP_ANIM = "UklGRsoAAABXRUJQVlA4WAoAAAACAAAAAQAAAQAAQU5JTQYAAAAAAAAAAABBTk1GSgAAAAAAAAAAAAEAAAEAAGQAAAJWUDggMgAAADABAJ0BKgIAAgABQCYloAADcAD+8ut///mwP/bz/wR6Af//0uD//pcH//S4P/SkAAAAQU5NRkwAAAAAAAAAAAABAAABAABkAAAAVlA4IDQAAAA0AQCdASoCAAIAAAAmJaAAA3AA/ukiH//3nz//ufP/+58/6M///yn7//I4//8jj/5QIAAA"
APNG = "iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAACGFjVEwAAAACAAAAAPONk3AAAAAaZmNUTAAAAAAAAAACAAAAAgAAAAAAAAAAAAEACgAA6FTcAAAAABZJREFUeJxj/M/AwMDAwMTAwMDAwAAADR0BA2rCm+kAAAAaZmNUTAAAAAEAAAACAAAAAgAAAAAAAAAAAAEACgAAcyc21AAAABpmZEFUAAAAAnicY2T4z8DAwMDEwMDAwMAAAAweAQOlpvviAAAAAElFTkSuQmCC"


def b64bytes(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def png_chunk(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)


def png_with_idat(width: int, height: int, idat: bytes, *, color_type: int = 2, bit_depth: int = 8) -> bytes:
    """A checksum-valid PNG whose IDAT body is supplied verbatim."""
    return (
        b"\x89PNG\r\n\x1a\n"
        + png_chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, bit_depth, color_type, 0, 0, 0))
        + png_chunk(b"IDAT", idat)
        + png_chunk(b"IEND", b"")
    )


def png_bytes(width: int, height: int) -> bytes:
    """Header-only fixture: valid structure, pixel data deliberately short."""
    return png_with_idat(width, height, zlib.compress(b"\x00" * 3))


def padding_chunks(total: int) -> bytes:
    """Ancillary private chunks of at most 64 KiB totalling exactly ``total`` bytes (as in the PHP corpus)."""
    chunks = b""
    while total > 0:
        payload = min(65536, total - 12)
        remainder = total - 12 - payload
        if 0 < remainder < 12:
            payload -= 12
        chunks += png_chunk(b"prVt", b"P" * payload)
        total -= 12 + payload
    return chunks


def exact_limit_png(extra: int = 0) -> bytes:
    """A real 2x2 PNG padded to exactly MAX_IMAGE_BYTES (+extra) bytes."""
    idat = zlib.compress((b"\x00" + b"\x10\x20\x30\x40\x50\x60") * 2, 6)
    base = png_with_idat(2, 2, idat)
    padding = padding_chunks(image_edit.MAX_IMAGE_BYTES - len(base) + extra)
    return base[:33] + padding + base[33:]


def decodable_png(width: int, height: int, *, channels: int = 4) -> bytes:
    """A fully decodable 8-bit PNG (RGB or RGBA) of the requested size."""
    color_type = {3: 2, 4: 6}[channels]
    row = b"\x00" + bytes((index * 37) & 0xFF for index in range(width * channels))
    return png_with_idat(width, height, zlib.compress(row * height, 6), color_type=color_type)


def bad_idat_crc(png_base64: str) -> str:
    data = bytearray(base64.b64decode(png_base64))
    pos = data.find(b"IDAT")
    length = struct.unpack(">I", bytes(data[pos - 4:pos]))[0]
    crc_pos = pos + 4 + length
    data[crc_pos] ^= 0xFF
    return base64.b64encode(bytes(data)).decode("ascii")


def valid_reference(data_base64: str = PNG_A, mime: str = "image/png") -> dict:
    return {
        "mimeType": mime,
        "dataBase64": data_base64,
        "sha256": hashlib.sha256(base64.b64decode(data_base64)).hexdigest(),
    }


def completed_image_item(item_id: str, operation_id: str, result: str = PNG_C) -> dict:
    return {
        "method": "item/completed",
        "params": {
            "threadId": "thread-edit",
            "turnId": "turn-edit",
            "item": {
                "type": "imageGeneration",
                "id": item_id,
                "status": "completed",
                "operationId": operation_id,
                "result": result,
            },
        },
    }


def receipt(operation_id: str = "op-1", digest: str | None = None, **overrides) -> dict:
    digest = digest or hashlib.sha256(base64.b64decode(PNG_A)).hexdigest()
    params = {
        "operation": "edit",
        "threadId": "thread-edit",
        "turnId": "turn-edit",
        "operationId": operation_id,
        "normalizedSha256": digest,
    }
    params.update(overrides)
    return {"method": "imageEdit/receipt", "params": params}


def terminal(turn_id: str = "turn-edit", items: list | None = None, status: str = "completed", error=None) -> dict:
    return {
        "method": "turn/completed",
        "params": {
            "threadId": "thread-edit",
            "turn": {"id": turn_id, "status": status, "error": error, "items": items or []},
        },
    }


class StructureCorpusTest(unittest.TestCase):
    def test_valid_corpus_accepts_png_jpeg_webp_and_exact_large_bound(self):
        for name, data, mime in (
            ("png_a", PNG_A, "image/png"),
            ("png_b", PNG_B, "image/png"),
            ("png_c", PNG_C, "image/png"),
            ("jpeg", JPEG, "image/jpeg"),
            ("webp", WEBP, "image/webp"),
        ):
            with self.subTest(name=name):
                raw = base64.b64decode(data)
                info = image_edit.validate_image_structure(raw, mime)
                self.assertEqual(info["mimeType"], mime)
                self.assertGreater(info["width"], 0)
        big = decodable_png(4000, 3000)
        info = image_edit.validate_image_structure(big, "image/png")
        self.assertEqual((info["width"], info["height"]), (4000, 3000))

    def test_rejects_bad_checksum_animation_mime_and_unsupported_inputs(self):
        with self.assertRaises(image_edit.ImageEditError) as caught:
            image_edit.validate_image_structure(base64.b64decode(bad_idat_crc(PNG_A)), "image/png")
        self.assertEqual(caught.exception.code, "invalid_reference")
        for data, mime in ((APNG, "image/png"), (WEBP_ANIM, "image/webp")):
            with self.subTest(mime=mime), self.assertRaises(image_edit.ImageEditError):
                image_edit.validate_image_structure(base64.b64decode(data), mime)
        with self.assertRaises(image_edit.ImageEditError):
            image_edit.validate_image_structure(base64.b64decode(PNG_A), "image/jpeg")
        with self.assertRaises(image_edit.ImageEditError):
            image_edit.validate_image_structure(b"<svg xmlns='http://www.w3.org/2000/svg'/>", "image/svg+xml")
        with self.assertRaises(image_edit.ImageEditError):
            image_edit.validate_image_structure(b"\x89PNG\r\n\x1a\n", "image/png")
        # Trailing bytes after IEND and a JPEG/WebP whose declared length disagrees.
        with self.assertRaises(image_edit.ImageEditError):
            image_edit.validate_image_structure(base64.b64decode(PNG_A) + b"\x00", "image/png")
        with self.assertRaises(image_edit.ImageEditError):
            image_edit.validate_image_structure(base64.b64decode(WEBP) + b"\x00\x00", "image/webp")

    def test_decompression_bomb_is_refused_from_the_header_before_decoding(self):
        # A few KiB that declare 268 million pixels (about 800 MB decoded).
        bomb = png_with_idat(16384, 16384, zlib.compress(b"\x00" * (1024 * 1024), 9))
        self.assertLess(len(bomb), 8 * 1024)
        with self.assertRaises(image_edit.ImageEditError) as caught:
            image_edit.validate_image_structure(bomb, "image/png")
        self.assertEqual(caught.exception.code, "request_too_large")
        with mock.patch.object(image_edit, "_run_worker") as worker:
            with self.assertRaises(image_edit.ImageEditError):
                image_edit.normalize_reference(b64bytes(bomb), "image/png", hashlib.sha256(bomb).hexdigest())
        worker.assert_not_called()

    def test_rejects_a_second_file_or_any_reference_collection(self):
        single = valid_reference()
        for value in ([single, valid_reference(PNG_B)], [single], {"0": single}, None, "", "0", 0):
            with self.subTest(value=str(value)[:40]), self.assertRaises(image_edit.ImageEditError):
                image_edit.validate_reference_payload(value)
        with self.assertRaises(image_edit.ImageEditError):
            image_edit.validate_reference_payload({**single, "second": valid_reference(PNG_B)})

    def test_rejects_path_url_svg_empty_invalid_base64_trailing_data_and_bad_hash(self):
        cases = [
            "https://example.test/image.png",
            "/tmp/image.png",
            "data:image/png;base64," + PNG_A,
            "data:image/svg+xml;base64," + b64bytes(b"<svg/>"),
            "",
            PNG_A + "\n",
            PNG_A.replace("+", "-"),
            PNG_A[:-1],
            PNG_A + "AAAA",
            PNG_A + "=",
        ]
        for value in cases:
            with self.subTest(value=value[:32]):
                with self.assertRaises(image_edit.ImageEditError):
                    image_edit.validate_reference_payload({"mimeType": "image/png", "dataBase64": value,
                                                           "sha256": "0" * 64})
        bad_hash = valid_reference()
        bad_hash["sha256"] = "1" * 64
        with self.assertRaises(image_edit.ImageEditError):
            image_edit.validate_reference_payload(bad_hash)
        bad_mime = valid_reference()
        bad_mime["mimeType"] = "image/jpeg"
        with self.assertRaises(image_edit.ImageEditError):
            image_edit.validate_reference_payload(bad_mime)
        with self.assertRaises(image_edit.ImageEditError):
            image_edit.validate_reference_payload({"mimeType": "image/png", "dataBase64": PNG_A,
                                                   "sha256": hashlib.sha256(base64.b64decode(PNG_A)).hexdigest(),
                                                   "url": "https://example.test/image.png"})

    def test_exact_and_one_over_byte_dimension_and_pixel_bounds(self):
        exact_b64 = b64bytes(b"\x00" * image_edit.MAX_IMAGE_BYTES)
        self.assertEqual(len(image_edit.strict_base64_decode(exact_b64)), image_edit.MAX_IMAGE_BYTES)
        with self.assertRaises(image_edit.ImageEditError) as caught:
            image_edit.strict_base64_decode(b64bytes(b"\x00" * (image_edit.MAX_IMAGE_BYTES + 1)))
        self.assertEqual(caught.exception.code, "request_too_large")
        # Exact 12M pixels and 4096 side are accepted by the header bound.
        self.assertEqual(image_edit.validate_image_structure(png_bytes(4000, 3000), "image/png")["width"], 4000)
        for width, height in ((4097, 1), (4096, 2930)):
            with self.subTest(width=width, height=height):
                with self.assertRaises(image_edit.ImageEditError) as caught:
                    image_edit.validate_image_structure(png_bytes(width, height), "image/png")
                self.assertEqual(caught.exception.code, "request_too_large")
        # 4096 x 2929 is below 12M pixels and is accepted.
        self.assertEqual(image_edit.validate_image_structure(png_bytes(4096, 2929), "image/png")["width"], 4096)
        # A real image padded to exactly 8 MiB (11,184,812 base64 bytes) is accepted; one more byte is not.
        exact = exact_limit_png()
        self.assertEqual(len(exact), image_edit.MAX_IMAGE_BYTES)
        self.assertEqual(len(b64bytes(exact)), image_edit.MAX_IMAGE_BASE64_BYTES)
        self.assertEqual(image_edit.validate_reference_payload({
            "mimeType": "image/png", "dataBase64": b64bytes(exact), "sha256": hashlib.sha256(exact).hexdigest(),
        })["width"], 2)
        over = exact_limit_png(1)
        with self.assertRaises(image_edit.ImageEditError) as caught:
            image_edit.validate_reference_payload({
                "mimeType": "image/png", "dataBase64": b64bytes(over), "sha256": hashlib.sha256(over).hexdigest()})
        self.assertEqual(caught.exception.code, "request_too_large")


def _test_process_has_pillow() -> bool:
    try:
        import PIL  # noqa: F401
    except Exception:
        return False
    return True


# The worker may use CODEX_WP_IMAGE_PYTHON; fixture construction needs Pillow here too.
PILLOW_AVAILABLE = image_edit.decoder_available() and _test_process_has_pillow()


@unittest.skipUnless(PILLOW_AVAILABLE, "optional Pillow decoder is not installed")
class PillowNormalizationTest(unittest.TestCase):
    def test_normalizes_distinct_fixtures_and_strips_metadata_preserving_alpha(self):
        from PIL import Image
        import io
        a = image_edit.normalize_reference(PNG_A, "image/png", hashlib.sha256(base64.b64decode(PNG_A)).hexdigest())
        b = image_edit.normalize_reference(PNG_B, "image/png", hashlib.sha256(base64.b64decode(PNG_B)).hexdigest())
        self.assertEqual(a["mimeType"], "image/png")
        self.assertNotEqual(a["normalizedSha256"], b["normalizedSha256"])
        self.assertEqual(a["normalizedSha256"], hashlib.sha256(base64.b64decode(a["dataBase64"])).hexdigest())
        normalized = Image.open(io.BytesIO(base64.b64decode(a["dataBase64"])))
        self.assertEqual(normalized.mode, "RGBA")
        self.assertEqual(normalized.size, (2, 2))
        self.assertEqual(normalized.getpixel((0, 0))[3], 128)
        self.assertEqual(normalized.info, {})

    def test_applies_orientation_and_removes_source_metadata(self):
        from PIL import Image
        import io
        img = Image.new("RGB", (4, 2), (10, 20, 30))
        exif = Image.Exif()
        exif[274] = 6  # rotate 90 CW on display
        out = io.BytesIO()
        img.save(out, "JPEG", exif=exif.tobytes(), quality=80)
        data = b64bytes(out.getvalue())
        normalized = image_edit.normalize_reference(data, "image/jpeg", hashlib.sha256(out.getvalue()).hexdigest())
        self.assertEqual((normalized["width"], normalized["height"]), (2, 4))
        decoded = Image.open(io.BytesIO(base64.b64decode(normalized["dataBase64"])))
        self.assertEqual(decoded.size, (2, 4))
        self.assertNotIn("exif", decoded.info)

    def test_corrupt_pixels_with_valid_checksums_are_rejected_by_the_full_decode(self):
        # Structure and CRCs are valid; only a full decode can find these.
        for name, raw in (
            ("not zlib", png_with_idat(2, 2, b"\x00\x01\x02\x03 not a zlib stream")),
            ("truncated rows", png_with_idat(64, 64, zlib.compress(b"\x00" * 10))),
            ("bad filter", png_with_idat(2, 2, zlib.compress((b"\x09" + b"\x00" * 6) * 2))),
        ):
            with self.subTest(name=name):
                self.assertEqual(image_edit.validate_image_structure(raw, "image/png")["mimeType"], "image/png")
                with self.assertRaises(image_edit.ImageEditError) as caught:
                    image_edit.normalize_reference(b64bytes(raw), "image/png", hashlib.sha256(raw).hexdigest())
                self.assertEqual(caught.exception.code, "invalid_reference")
        # Excess inflated data on a tiny image stays within the worker bounds.
        flood = png_with_idat(2, 2, zlib.compress(b"\x00" * (32 * 1024 * 1024), 9))
        try:
            image_edit.normalize_reference(b64bytes(flood), "image/png", hashlib.sha256(flood).hexdigest())
        except image_edit.ImageEditError as error:
            self.assertIn(error.code, ("invalid_reference", "image_edit_failed"))

    def test_exact_byte_limit_reference_normalizes_and_drops_padding(self):
        exact = exact_limit_png()
        normalized = image_edit.normalize_reference(b64bytes(exact), "image/png", hashlib.sha256(exact).hexdigest())
        self.assertEqual((normalized["width"], normalized["height"]), (2, 2))
        self.assertNotIn(b"prVt", base64.b64decode(normalized["dataBase64"]))

    def test_largest_allowed_rgba_image_normalizes_inside_worker_limits(self):
        raw = decodable_png(4000, 3000, channels=4)
        self.assertLessEqual(len(raw), image_edit.MAX_IMAGE_BYTES)
        normalized = image_edit.normalize_reference(b64bytes(raw), "image/png", hashlib.sha256(raw).hexdigest())
        self.assertEqual((normalized["width"], normalized["height"]), (4000, 3000))
        self.assertLessEqual(normalized["bytes"], image_edit.MAX_IMAGE_BYTES)

    def test_icc_profile_is_converted_and_removed_and_sixteen_bit_gray_is_scaled(self):
        from PIL import Image, ImageCms
        import io
        srgb = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
        tagged = io.BytesIO()
        Image.new("RGB", (3, 3), (200, 40, 90)).save(tagged, "PNG", icc_profile=srgb)
        normalized = image_edit.normalize_reference(
            b64bytes(tagged.getvalue()), "image/png", hashlib.sha256(tagged.getvalue()).hexdigest())
        decoded = Image.open(io.BytesIO(base64.b64decode(normalized["dataBase64"])))
        self.assertNotIn("icc_profile", decoded.info)
        for channel, expected in zip(decoded.getpixel((1, 1)), (200, 40, 90)):
            self.assertLessEqual(abs(channel - expected), 2)
        # A malformed profile is dropped without failing the image.
        broken = io.BytesIO()
        Image.new("RGB", (2, 2), (1, 2, 3)).save(broken, "PNG", icc_profile=b"not an icc profile")
        normalized = image_edit.normalize_reference(
            b64bytes(broken.getvalue()), "image/png", hashlib.sha256(broken.getvalue()).hexdigest())
        self.assertNotIn("icc_profile", Image.open(io.BytesIO(base64.b64decode(normalized["dataBase64"]))).info)
        # 16-bit grayscale: mid-gray must stay mid-gray rather than clip to white.
        sixteen = png_with_idat(2, 1, zlib.compress(b"\x00" + struct.pack(">HH", 0x8000, 0x8000)),
                                color_type=0, bit_depth=16)
        normalized = image_edit.normalize_reference(b64bytes(sixteen), "image/png", hashlib.sha256(sixteen).hexdigest())
        pixel = Image.open(io.BytesIO(base64.b64decode(normalized["dataBase64"]))).getpixel((0, 0))
        self.assertTrue(all(120 <= value <= 135 for value in pixel[:3]), pixel)

    def test_jpeg_multi_picture_uses_only_the_primary_photograph(self):
        from PIL import Image
        import io
        primary = Image.new("RGB", (6, 4), (220, 30, 30))
        auxiliary = Image.new("RGB", (6, 4), (30, 30, 220))
        out = io.BytesIO()
        primary.save(out, "MPO", save_all=True, append_images=[auxiliary], quality=95)
        raw = out.getvalue()
        normalized = image_edit.normalize_reference(b64bytes(raw), "image/jpeg", hashlib.sha256(raw).hexdigest())
        pixel = Image.open(io.BytesIO(base64.b64decode(normalized["dataBase64"]))).getpixel((2, 2))
        self.assertGreater(pixel[0], 150)
        self.assertLess(pixel[2], 100)

    def test_missing_decoder_and_worker_failure_fail_safely(self):
        with mock.patch.object(image_edit, "decoder_available", return_value=False):
            with self.assertRaises(image_edit.ImageEditError) as caught:
                image_edit.normalize_reference(PNG_A, "image/png", hashlib.sha256(base64.b64decode(PNG_A)).hexdigest())
        self.assertEqual(caught.exception.code, "image_edit_unavailable")
        # Worker failure is contained and returns no image.
        with mock.patch.object(image_edit, "_run_worker", side_effect=image_edit.ImageEditError("image_edit_failed")):
            with self.assertRaises(image_edit.ImageEditError) as caught:
                image_edit.normalize_output(PNG_C)
        self.assertEqual(caught.exception.code, "image_edit_failed")
        # A worker that cannot start, or prints garbage, yields no image.
        with mock.patch.dict(image_edit.os.environ, {"CODEX_WP_IMAGE_PYTHON": "/nonexistent/python"}):
            with self.assertRaises(image_edit.ImageEditError) as caught:
                image_edit._run_worker({"mimeType": "image/png", "dataBase64": PNG_A, "sha256": None})
        self.assertEqual(caught.exception.code, "image_edit_failed")


class DecoderProbeTest(unittest.TestCase):
    def setUp(self):
        image_edit._DECODER_CACHE.clear()
        self.addCleanup(image_edit._DECODER_CACHE.clear)

    def test_probe_runs_in_the_worker_interpreter_and_is_cached(self):
        with mock.patch.dict(image_edit.os.environ, {"CODEX_WP_IMAGE_PYTHON": "/nonexistent/python"}):
            self.assertEqual(image_edit.decoder_status(), {"available": False, "version": None})
            with mock.patch.object(image_edit, "_probe_decoder") as probe:
                self.assertFalse(image_edit.decoder_available())
                probe.assert_not_called()

    def test_probe_rejects_malformed_output(self):
        for stdout in (b"", b"not json", b'{"ok": true}', b'{"ok": true, "version": "x; rm"}', b"[]"):
            completed = mock.Mock(returncode=0, stdout=stdout)
            with self.subTest(stdout=stdout), mock.patch.object(image_edit.subprocess, "run", return_value=completed):
                self.assertFalse(image_edit._probe_decoder("python3")["available"])

    def test_probe_requires_the_reviewed_decoder_version(self):
        for version, expected in ((image_edit.REVIEWED_DECODER_VERSION, True), ("12.0.0", False)):
            completed = mock.Mock(returncode=0, stdout=json.dumps({"ok": True, "version": version}).encode())
            with self.subTest(version=version), mock.patch.object(image_edit.subprocess, "run", return_value=completed):
                self.assertEqual(image_edit._probe_decoder("python3")["available"], expected)

    def test_lock_file_pins_the_reviewed_decoder_with_hashes(self):
        lock = (Path(__file__).resolve().parent / "image-edit-requirements.lock").read_text(encoding="utf-8")
        pins = [line for line in lock.splitlines() if line and not line.startswith((" ", "#"))]
        self.assertEqual(pins, [f"pillow=={image_edit.REVIEWED_DECODER_VERSION} \\"])
        self.assertGreaterEqual(lock.count("--hash=sha256:"), 2)
        for line in lock.splitlines():
            if "--hash=" in line:
                self.assertRegex(line.strip(), r"^--hash=sha256:[0-9a-f]{64}( \\)?$")

    def test_worker_entry_point_refuses_unknown_arguments(self):
        import subprocess
        script = str(Path(image_edit.__file__).resolve())
        completed = subprocess.run([sys.executable, "-I", "-B", script, "--other"], capture_output=True, timeout=30)
        self.assertEqual(completed.returncode, 2)
        self.assertEqual(completed.stdout, b"")


class MissingDecoderTest(unittest.TestCase):
    def test_missing_decoder_disables_edits_only(self):
        # Even a release qualified for editing reports no editing without the decoder.
        with mock.patch.object(image_edit, "decoder_available", return_value=False), \
             mock.patch.object(main, "QUALIFIED_IMAGE_EDIT_VERSIONS", frozenset({"0.179.0"})):
            with self.assertRaises(image_edit.ImageEditError) as caught:
                image_edit.normalize_reference(PNG_A, "image/png", hashlib.sha256(base64.b64decode(PNG_A)).hexdigest())
            self.assertEqual(caught.exception.code, "image_edit_unavailable")
            # Structural validation still rejects invalid references before capability.
            with self.assertRaises(image_edit.ImageEditError):
                image_edit.validate_image_structure(b"not an image", "image/png")
            workflows = main.build_workflow_capabilities(
                cli_version="0.179.0", session_revision="opaque", models_payload={"data": []}, image_generation=True
            )
            self.assertFalse(workflows["imageEditing"])
            self.assertIsNone(workflows["imageModel"])


class VerifyEditResultTest(unittest.TestCase):
    def setUp(self):
        self.digest = hashlib.sha256(base64.b64decode(PNG_A)).hexdigest()
        self.expected = {
            "operation": "edit",
            "threadId": "thread-edit",
            "turnId": "turn-edit",
            "operationId": "op-1",
            "normalizedSha256": self.digest,
        }
        self.events = [receipt(), completed_image_item("item-1", "op-1"), terminal()]

    def test_valid_fixture_binds_receipt_result_and_terminal(self):
        result = image_edit.verify_edit_result(self.events, self.expected)
        self.assertEqual(result["imageBase64"], PNG_C)
        self.assertEqual(result["operationId"], "op-1")
        self.assertEqual(result["normalizedSha256"], self.digest)

    def test_commentary_reasoning_and_input_echo_are_not_evidence(self):
        def item(kind, item_id):
            return {"method": "item/completed", "params": {"threadId": "thread-edit", "turnId": "turn-edit",
                                                            "item": {"type": kind, "id": item_id}}}
        events = [item("userMessage", "u1"), self.events[0], item("reasoning", "r1"), self.events[1],
                  item("agentMessage", "m1"), terminal(items=[{"type": "agentMessage", "id": "m1"}])]
        self.assertEqual(image_edit.verify_edit_result(events, self.expected)["imageBase64"], PNG_C)
        # The same commentary without the receipt and binding is still refused.
        with self.assertRaises(image_edit.ImageEditError):
            image_edit.verify_edit_result([item("agentMessage", "m1"), self.events[1], self.events[2]], self.expected)

    def test_rejects_missing_extra_mismatched_failed_delayed_and_uncorrelated_events(self):
        cases = {
            "missing receipt": self.events[1:],
            "missing image": [self.events[0], self.events[2]],
            "missing terminal": self.events[:2],
            "empty": [],
            "extra event": [self.events[0], {"method": "item/started", "params": {}}, *self.events[1:]],
            "delayed event": [*self.events, {"method": "item/completed", "params": {}}],
            "swapped receipt hash": [receipt(digest="0" * 64), *self.events[1:]],
            "wrong operation": [receipt(operation="generate"), *self.events[1:]],
            "wrong thread": [receipt(threadId="thread-other"), *self.events[1:]],
            "wrong turn": [receipt(turnId="turn-other"), *self.events[1:]],
            "wrong operation id": [receipt(operationId="op-2"), *self.events[1:]],
            "failed item": [self.events[0], {**self.events[1], "params": {**self.events[1]["params"], "item": {
                **self.events[1]["params"]["item"], "status": "failed"}}}, self.events[2]],
            "failed turn": [self.events[0], self.events[1], terminal(status="failed", error="boom")],
            "wrong terminal turn": [self.events[0], self.events[1], terminal(turn_id="turn-other")],
            "two outputs": [self.events[0], self.events[1],
                            completed_image_item("item-2", "op-1", PNG_B), self.events[2]],
            "completion without image": [self.events[0], terminal()],
            "echoed client hash only": [{"method": "imageEdit/clientHash", "params": {
                "normalizedSha256": self.digest}}, self.events[1], self.events[2]],
            "internal raw event only": [{"method": "rawResponseItem/completed", "params": {
                "item": self.events[1]["params"]["item"]}}, self.events[1], self.events[2]],
            "noncanonical output": [self.events[0], completed_image_item("item-1", "op-1", PNG_C + "\n"),
                                    self.events[2]],
            # What a stock 0.179.0 turn produces: a successful image item with
            # no receipt and no operation binding, even for a fresh generation.
            "stock generation item": [
                {"method": "item/completed", "params": {"threadId": "thread-edit", "turnId": "turn-edit", "item": {
                    "type": "imageGeneration", "id": "ig_1", "status": "completed", "result": PNG_C}}},
                terminal()],
            "receipt after image": [self.events[1], self.events[0], self.events[2]],
            "duplicate receipt": [self.events[0], self.events[0], *self.events[1:]],
            "receipt extra field": [{"method": "imageEdit/receipt", "params": {
                **self.events[0]["params"], "note": "x"}}, *self.events[1:]],
            "image in terminal only with other id": [self.events[0], self.events[1], terminal(items=[{
                "type": "imageGeneration", "id": "item-9", "status": "completed",
                "operationId": "op-1", "result": PNG_B}])],
            "non-image output": [self.events[0], completed_image_item("item-1", "op-1", b64bytes(b"GIF89a")),
                                 self.events[2]],
            "tool call item": [self.events[0], {"method": "item/completed", "params": {
                "threadId": "thread-edit", "turnId": "turn-edit",
                "item": {"type": "commandExecution", "id": "cmd-1", "status": "completed"}}}, *self.events[1:]],
            "tool call in terminal items": [self.events[0], self.events[1], terminal(items=[
                {"type": "webSearch", "id": "ws-1", "status": "completed"}])],
            "error notification": [self.events[0], {"method": "error", "params": {
                "threadId": "thread-edit", "turnId": "turn-edit", "error": {"message": "x"}}}, *self.events[1:]],
        }
        for name, events in cases.items():
            with self.subTest(name=name):
                with self.assertRaises(image_edit.ImageEditError):
                    image_edit.verify_edit_result(events, self.expected)


class FakeEditSession:
    """Scripted app-server for the fixture edit contract.

    ``account_before`` / ``account_after`` replace the account on the first
    (pre-submission) or later (pre-acceptance) identity read.
    """

    def __init__(self, *, events=None, fail_wait=False, account_before=None, account_after=None,
                 image_generation=True):
        self.events = events
        self.fail_wait = fail_wait
        self.account_before = account_before
        self.account_after = account_after
        self.image_generation = image_generation
        self.requests = []
        self.turn_params = None
        self.turn_id = "turn-edit"
        self.thread_id = "thread-edit"
        self.account_reads = 0
        self.codex_home = None

    def _replacement(self):
        if self.account_reads == 1:
            return self.account_before
        return self.account_after

    def request(self, method, params=None, *, timeout=None):
        params = params or {}
        self.requests.append((method, params))
        if method == "modelProvider/capabilities/read":
            return {"imageGeneration": self.image_generation}
        if method == "account/read":
            self.account_reads += 1
            replacement = self._replacement()
            return replacement if replacement is not None else main_account()
        if method == "account/rateLimits/read":
            if self._replacement() is not None:
                return {"accountId": "acct-other", "rateLimits": {}}
            return {"accountId": "acct-a", "rateLimits": {}}
        if method == "experimentalFeature/list":
            config = next(p["config"] for name, p in self.requests if name == "thread/start")
            return {"data": [{"name": name, "enabled": False} for name in main.GENERATION_DISABLED_FEATURES]
                    + [{"name": "image_generation", "enabled": config["features.image_generation"]}]}
        if method == "thread/start":
            return qualified_thread(self.thread_id)
        if method == "turn/start":
            self.turn_params = params
            if self.codex_home is not None:
                # Stock Codex saves every image turn here and reports it as savedPath.
                saved = Path(self.codex_home) / "generated_images" / self.thread_id
                saved.mkdir(parents=True, exist_ok=True)
                (saved / "ig_1.png").write_bytes(base64.b64decode(PNG_C))
            return {"turn": {"id": self.turn_id}}
        if method == "turn/interrupt":
            return {}
        raise AssertionError(f"Unexpected app-server request: {method}")

    def wait_for_notification(self, predicate, *, timeout=None):
        if self.fail_wait:
            raise TimeoutError("fixture timeout")
        if self.events is None or callable(self.events):
            edit = (self.turn_params or {}).get("imageEdit") or {}
            factory = self.events if callable(self.events) else valid_edit_events
            self.events = factory(edit.get("operationId", ""), edit.get("normalizedSha256"))
        for index, event in enumerate(self.events):
            if predicate(event):
                return self.events.pop(index)
        raise TimeoutError("No matching fake notification")


def progress(method, **params):
    return {"method": method, "params": {"threadId": "thread-edit", "turnId": "turn-edit", **params}}


def valid_edit_events(operation_id, digest):
    # Progress events a real runtime emits around the evidence; none is proof.
    return [
        progress("turn/started", turn={"id": "turn-edit", "status": "inProgress"}),
        progress("item/started", item={"type": "imageGeneration", "id": "item-1"}),
        receipt(operation_id, digest),
        progress("item/agentMessage/delta", itemId="m1", delta="Editing"),
        {"method": "thread/tokenUsage/updated", "params": {"threadId": "thread-edit", "turnId": "turn-edit",
                                                           "tokenUsage": {"total": {"inputTokens": 12,
                                                                                    "outputTokens": 3}}}},
        completed_image_item("item-1", operation_id),
        terminal("turn-edit"),
    ]


def main_account():
    return {"account": {"type": "chatgpt", "email": "edit@example.test", "planType": "plus"},
            "userId": "user-edit"}


def qualified_thread(thread_id):
    return {
        "thread": {"id": thread_id, "environments": []},
        "approvalPolicy": "never",
        "sandbox": {"type": "readOnly", "networkAccess": False},
    }


class RuntimeEditEndpointTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.storage = Path(temp.name)
        self.user_home = self.storage / "users" / "123"
        self.user_home.mkdir(parents=True)
        (self.user_home / "auth.json").write_text("{}", encoding="utf-8")
        self.patchers = [
            mock.patch.object(main, "STORAGE_ROOT", self.storage),
            mock.patch.object(main, "codex_cli_version", return_value="0.179.0"),
            mock.patch.object(main, "QUALIFIED_IMAGE_EDIT_VERSIONS", frozenset({"0.179.0"})),
            mock.patch.object(image_edit, "decoder_available", return_value=True),
        ]
        for patcher in self.patchers:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.state = main.RuntimeState()
        self.revision = self.state.ensure_session_revision(123, main_account(), {"accountId": "acct-a", "rateLimits": {}})
        self.assertTrue(self.revision)
        self.normalized_ref = {
            "dataBase64": PNG_A,
            "mimeType": "image/png",
            "normalizedSha256": hashlib.sha256(base64.b64decode(PNG_A)).hexdigest(),
            "sourceSha256": hashlib.sha256(base64.b64decode(PNG_A)).hexdigest(),
            "width": 2,
            "height": 2,
            "bytes": len(base64.b64decode(PNG_A)),
        }
        self.normalized_out = {
            "dataBase64": PNG_C,
            "mimeType": "image/png",
            "normalizedSha256": hashlib.sha256(base64.b64decode(PNG_C)).hexdigest(),
            "width": 2,
            "height": 2,
            "bytes": len(base64.b64decode(PNG_C)),
        }

    def payload(self, **overrides):
        data = {
            "wpUserId": 123,
            "contractVersion": 1,
            "requestId": "11111111-1111-4111-8111-111111111111",
            "sessionRevision": self.revision,
            "prompt": "Add a tree.",
            "reference": valid_reference(),
        }
        data.update(overrides)
        return data

    def run_edit(self, session, payload=None, normalize_side_effect=None, output_side_effect=None):
        @contextmanager
        def fake_session(codex_home, *, generation=False, private=False, binary=None):
            self.assertTrue(generation)
            self.assertTrue(private)
            self.assertIsNotNone(binary)
            session.codex_home = codex_home
            yield session
        ref_patch = mock.patch.object(image_edit, "normalize_reference",
                                      side_effect=normalize_side_effect, return_value=self.normalized_ref)
        out_patch = mock.patch.object(image_edit, "normalize_output",
                                      side_effect=output_side_effect, return_value=self.normalized_out)
        with mock.patch.object(main, "app_server_session", fake_session), ref_patch as ref, out_patch as out:
            try:
                result = self.state.edit_image(123, payload or self.payload())
            except Exception as error:  # noqa: BLE001
                result = error
        return result, session, ref, out

    def test_stock_release_refuses_before_any_model_or_worker_request(self):
        with mock.patch.object(main, "QUALIFIED_IMAGE_EDIT_VERSIONS", frozenset()), \
             mock.patch.object(main, "app_server_session") as open_session, \
             mock.patch.object(image_edit, "normalize_reference") as normalize:
            with self.assertRaises(main.HttpError) as caught:
                self.state.edit_image(123, self.payload())
        self.assertEqual(caught.exception.code, "image_edit_unavailable")
        self.assertEqual(caught.exception.status, main.HTTPStatus.CONFLICT)
        open_session.assert_not_called()
        normalize.assert_not_called()

    def test_success_returns_only_verified_normalized_output_and_matches_request_identity(self):
        session = FakeEditSession()
        result, session, _ref, out = self.run_edit(session)
        self.assertIsInstance(result, dict)
        self.assertEqual(result["contractVersion"], 1)
        self.assertEqual(result["operation"], "edit")
        self.assertEqual(result["requestId"], "11111111-1111-4111-8111-111111111111")
        self.assertEqual(result["sourceSha256"], hashlib.sha256(base64.b64decode(PNG_A)).hexdigest())
        self.assertEqual(result["imageBase64"], PNG_C)
        self.assertEqual(result["mimeType"], "image/png")
        self.assertNotIn("artifacts", result)
        self.assertNotIn("savedPath", result)
        self.assertNotIn("revisedPrompt", result)
        turn = session.turn_params
        self.assertEqual(turn["imageEdit"]["operation"], "edit")
        self.assertEqual(turn["imageEdit"]["normalizedSha256"], self.normalized_ref["normalizedSha256"])
        self.assertEqual(turn["input"][1]["url"], "data:image/png;base64," + PNG_A)
        thread = next(params for method, params in session.requests if method == "thread/start")
        self.assertIs(thread["ephemeral"], True)
        self.assertEqual(thread["environments"], [])
        self.assertEqual(thread["approvalPolicy"], "never")
        out.assert_called_once_with(PNG_C)

    def test_invalid_reference_and_oversize_fail_before_session_or_worker(self):
        cases = [
            ({"reference": {"mimeType": "image/png", "dataBase64": "not base64", "sha256": "0" * 64}}, "invalid_reference", 400),
            ({"reference": {**valid_reference(), "dataBase64": PNG_A + "AAAA"}}, "invalid_reference", 400),
            ({"reference": {"mimeType": "image/png", "dataBase64": b64bytes(b"\0" * (image_edit.MAX_IMAGE_BYTES + 1)),
                            "sha256": "0" * 64}}, "request_too_large", 413),
            ({"contractVersion": 2}, "invalid_request", 400),
            ({"operation": "generate"}, "invalid_request", 400),
            ({"prompt": "   "}, "invalid_request", 400),
        ]
        for overrides, code, status in cases:
            with self.subTest(overrides=str(overrides)[:60]), \
                 mock.patch.object(main, "app_server_session") as open_session, \
                 mock.patch.object(image_edit, "normalize_reference") as normalize:
                with self.assertRaises(main.HttpError) as caught:
                    self.state.edit_image(123, self.payload(**overrides))
                self.assertEqual(caught.exception.code, code)
                self.assertEqual(caught.exception.status, status)
                open_session.assert_not_called()
                normalize.assert_not_called()

    def test_worker_failure_and_bad_proof_return_no_usable_output(self):
        for name, side_effect in (("worker", image_edit.ImageEditError("image_edit_failed")),
                                  ("invalid", image_edit.ImageEditError("invalid_reference"))):
            with self.subTest(name=name):
                session = FakeEditSession()
                result, session, _ref, out = self.run_edit(session, normalize_side_effect=side_effect)
                self.assertIsInstance(result, main.HttpError)
                self.assertEqual(result.code, "image_edit_failed" if name == "worker" else "invalid_reference")
                self.assertEqual([m for m, _ in session.requests], [])
                out.assert_not_called()

        stock_item = {"method": "item/completed", "params": {"threadId": "thread-edit", "turnId": "turn-edit", "item": {
            "type": "imageGeneration", "id": "ig_1", "status": "completed", "result": PNG_C}}}
        bad_proofs = {
            "swapped receipt hash": lambda op, digest: [receipt(op, "0" * 64), completed_image_item("item-1", op),
                                                        terminal()],
            "two outputs": lambda op, digest: [receipt(op, digest), completed_image_item("item-1", op),
                                               completed_image_item("item-2", op, PNG_B), terminal()],
            "failed turn": lambda op, digest: [receipt(op, digest), completed_image_item("item-1", op),
                                               terminal(status="failed", error="boom")],
            "ordinary generation": lambda op, digest: [stock_item, terminal()],
            "completion without image": lambda op, digest: [receipt(op, digest), terminal()],
            "wrong operation id": lambda op, digest: [receipt(op, digest), completed_image_item("item-1", "op-x"),
                                                      terminal()],
            "error event": lambda op, digest: [receipt(op, digest), progress("error", error={"message": "x"}),
                                               completed_image_item("item-1", op), terminal()],
        }
        for name, factory in bad_proofs.items():
            with self.subTest(name=name):
                session = FakeEditSession(events=factory)
                result, session, _ref, out = self.run_edit(session)
                self.assertIsInstance(result, main.HttpError)
                self.assertEqual(result.code, "image_edit_failed")
                self.assertEqual(result.status, main.HTTPStatus.BAD_GATEWAY)
                self.assertNotIn(PNG_C, json.dumps(result.data or {}))
                out.assert_not_called()

        # A wrong terminal turn never completes this turn: it times out and is interrupted.
        session = FakeEditSession(events=lambda op, digest: [receipt(op, digest), completed_image_item("item-1", op),
                                                             terminal(turn_id="turn-other")])
        result, session, _ref, out = self.run_edit(session)
        self.assertIsInstance(result, TimeoutError)
        self.assertIn("turn/interrupt", [method for method, _ in session.requests])
        out.assert_not_called()

    def test_session_revision_mismatch_before_and_after_submission(self):
        other = {"account": {"type": "chatgpt", "email": "other@example.test", "planType": "plus"}, "userId": "other"}
        # Account B is active before submission: nothing is started.
        session = FakeEditSession(account_before=other)
        result, session, _ref, out = self.run_edit(session)
        self.assertIsInstance(result, main.HttpError)
        self.assertEqual(result.code, "session_revision_mismatch")
        methods = [method for method, _ in session.requests]
        self.assertNotIn("thread/start", methods)
        self.assertNotIn("turn/start", methods)
        out.assert_not_called()

        # The binding changes after submission: the result is discarded.
        self.revision = self.state.ensure_session_revision(123, main_account(), {"accountId": "acct-a", "rateLimits": {}})
        session = FakeEditSession(account_after=other)
        result, session, _ref, out = self.run_edit(session)
        self.assertIsInstance(result, main.HttpError)
        self.assertEqual(result.code, "session_revision_mismatch")
        self.assertIn("turn/start", [method for method, _ in session.requests])
        out.assert_not_called()

        # A stale revision from an earlier login never reaches the model.
        session = FakeEditSession()
        result, session, _ref, out = self.run_edit(session, payload=self.payload(sessionRevision="sr_stale"))
        self.assertIsInstance(result, main.HttpError)
        self.assertEqual(result.code, "session_revision_mismatch")
        self.assertNotIn("thread/start", [method for method, _ in session.requests])

    def test_pending_login_blocks_verified_image_edits_before_submission(self):
        self.state._login_sessions["auth_pending"] = {"wpUserId": 123, "status": "pending"}
        session = FakeEditSession()
        result, _, _ref, out = self.run_edit(session)
        self.assertIsInstance(result, main.HttpError)
        self.assertEqual(result.code, "session_revision_mismatch")
        self.assertNotIn("turn/start", [method for method, _ in session.requests])
        out.assert_not_called()

    def test_account_without_image_generation_is_refused_before_any_thread(self):
        session = FakeEditSession(image_generation=False)
        result, session, _ref, out = self.run_edit(session)
        self.assertIsInstance(result, main.HttpError)
        self.assertEqual(result.code, "image_edit_unavailable")
        self.assertEqual([method for method, _ in session.requests], ["modelProvider/capabilities/read"])
        out.assert_not_called()

    def test_timeout_interrupts_turn_and_cleans_up(self):
        session = FakeEditSession(fail_wait=True)
        result, session, _ref, out = self.run_edit(session)
        self.assertIsInstance(result, TimeoutError)
        self.assertIn("turn/interrupt", [method for method, _ in session.requests])
        out.assert_not_called()

    def test_repeated_and_concurrent_edits_stay_isolated(self):
        other_home = self.storage / "users" / "456"
        other_home.mkdir(parents=True)
        (other_home / "auth.json").write_text("{}", encoding="utf-8")
        other_revision = self.state.ensure_session_revision(456, main_account(), {"accountId": "acct-a", "rateLimits": {}})
        self.assertTrue(other_revision)
        self.assertNotEqual(other_revision, self.revision)
        barrier = threading.Barrier(2)

        class ConcurrentSession(FakeEditSession):
            def request(self, method, params=None, *, timeout=None):
                if method == "turn/start" and self.concurrent:
                    barrier.wait(timeout=10)  # both users' turns are in flight together
                return super().request(method, params, timeout=timeout)

        sessions = {}

        @contextmanager
        def fake_session(codex_home, *, generation=False, private=False, binary=None):
            self.assertTrue(private)
            session = sessions.pop(Path(codex_home).name)
            session.codex_home = codex_home
            yield session

        def new_session(user, concurrent):
            session = ConcurrentSession()
            session.concurrent = concurrent
            sessions[user] = session
            return session

        jobs = {
            "123": (123, self.payload(requestId="11111111-1111-4111-8111-111111111111")),
            "456": (456, self.payload(requestId="22222222-2222-4222-8222-222222222222", sessionRevision=other_revision)),
        }
        used = {user: new_session(user, True) for user in jobs}
        results = {}

        def run(user):
            wp_user_id, payload = jobs[user]
            try:
                results[user] = self.state.edit_image(wp_user_id, payload)
            except Exception as error:  # noqa: BLE001
                results[user] = error

        with mock.patch.object(main, "app_server_session", fake_session), \
             mock.patch.object(image_edit, "normalize_reference", return_value=self.normalized_ref), \
             mock.patch.object(image_edit, "normalize_output", return_value=self.normalized_out):
            workers = [threading.Thread(target=run, args=(user,)) for user in jobs]
            for worker in workers:
                worker.start()
            for worker in workers:
                worker.join(timeout=30)
            for user, (_wp_user_id, payload) in jobs.items():
                with self.subTest(user=user):
                    self.assertIsInstance(results[user], dict)
                    self.assertEqual(results[user]["requestId"], payload["requestId"])
                    home = self.storage / "users" / user
                    self.assertFalse((home / "generated_images" / "thread-edit").exists())
                    self.assertTrue((home / "auth.json").is_file())
            self.assertNotEqual(used["123"].turn_params["imageEdit"]["operationId"],
                                used["456"].turn_params["imageEdit"]["operationId"])

            # Repeated edits by one user: each turn has a fresh operation and leaves nothing behind.
            operations = []
            for attempt in range(3):
                session = new_session("123", False)
                result = self.state.edit_image(123, self.payload())
                self.assertEqual(result["imageBase64"], PNG_C)
                operations.append(session.turn_params["imageEdit"]["operationId"])
                self.assertFalse((self.user_home / "generated_images" / "thread-edit").exists())
            self.assertEqual(len(set(operations)), 3)

    def test_saved_images_are_discarded_after_success_and_errors(self):
        victim = self.storage / "victim.png"
        victim.write_bytes(b"model-reported path")
        saved_dir = self.user_home / "generated_images" / "thread-edit"
        other = {"account": {"type": "chatgpt", "email": "other@example.test", "planType": "plus"}, "userId": "other"}

        def reported_elsewhere(operation_id, digest):
            events = valid_edit_events(operation_id, digest)
            for event in events:
                item = (event.get("params") or {}).get("item")
                if event.get("method") == "item/completed" and isinstance(item, dict):
                    item["savedPath"] = str(victim)
            return events

        cases = {
            "success": FakeEditSession(events=reported_elsewhere),
            "failed turn": FakeEditSession(events=lambda op, digest: [receipt(op, digest),
                                                                      terminal(status="failed", error="boom")]),
            "timeout": FakeEditSession(fail_wait=True),
            "binding changed after submission": FakeEditSession(account_after=other),
        }
        for name, session in cases.items():
            with self.subTest(name=name):
                stderr = io.StringIO()
                with redirect_stderr(stderr):
                    result, session, _ref, _out = self.run_edit(session)
                self.assertIn("turn/start", [method for method, _ in session.requests])
                self.assertEqual(isinstance(result, dict), name == "success")
                self.assertFalse(saved_dir.exists(), "the per-request image directory must be removed")
                self.assertTrue((self.user_home / "auth.json").is_file())
                self.assertTrue(victim.is_file(), "a model-reported savedPath must never be deleted")
                self.assertNotIn("victim", json.dumps(result if isinstance(result, dict) else {}))
                self.assertNotIn(PNG_A, stderr.getvalue())
                self.assertNotIn(PNG_C, stderr.getvalue())

    def test_image_generation_endpoint_rejects_edit_fields(self):
        with self.assertRaises(main.HttpError) as caught:
            self.state.generate_image(123, {"prompt": "Generate", "reference": valid_reference()})
        self.assertEqual(caught.exception.code, "invalid_request")

    def test_capability_requires_generation_a_qualified_release_and_the_decoder(self):
        def workflows(*, qualified, decoder, generation):
            with mock.patch.object(main, "QUALIFIED_IMAGE_EDIT_VERSIONS", qualified), \
                 mock.patch.object(image_edit, "decoder_available", return_value=decoder):
                return main.build_workflow_capabilities(
                    cli_version="0.179.0", session_revision="opaque",
                    models_payload={"data": [{"id": "gpt-5.5", "model": "gpt-5.5"}]},
                    image_generation=generation,
                )
        stock = workflows(qualified=frozenset(), decoder=True, generation=True)
        self.assertFalse(stock["imageEditing"])
        self.assertIsNone(stock["imageModel"])
        for decoder, generation in ((False, True), (True, False), (False, False)):
            with self.subTest(decoder=decoder, generation=generation):
                result = workflows(qualified=frozenset({"0.179.0"}), decoder=decoder, generation=generation)
                self.assertFalse(result["imageEditing"])
                self.assertIsNone(result["imageModel"])
        fixture = workflows(qualified=frozenset({"0.179.0"}), decoder=True, generation=True)
        self.assertTrue(fixture["imageEditing"])
        self.assertEqual(fixture["imageModel"], "codex-image")


class StockReleaseTest(unittest.TestCase):
    def test_no_released_cli_is_qualified_for_editing(self):
        # Stock 0.179.0 has no edit-only operation or receipt; see I1.
        self.assertEqual(main.QUALIFIED_IMAGE_EDIT_VERSIONS, frozenset())
        with mock.patch.object(image_edit, "decoder_available", return_value=True):
            workflows = main.build_workflow_capabilities(
                cli_version=main.QUALIFIED_CODEX_VERSION, session_revision="opaque",
                models_payload={"data": []}, image_generation=True,
            )
        self.assertFalse(workflows["imageEditing"])
        self.assertIsNone(workflows["imageModel"])

    def test_edit_turn_fields_exist_only_on_the_fixture_path(self):
        # The stock image path never sends the proposed edit constraint.
        source = Path(main.__file__).read_text(encoding="utf-8")
        self.assertEqual(source.count('"imageEdit": {'), 1)


def make_handler(headers, body=b"", *, client="127.0.0.1", path="/v1/responses/image/edit"):
    import http.client
    import io
    handler = object.__new__(main.RuntimeHandler)
    raw = "".join(f"{name}: {value}\r\n" for name, value in headers) + "\r\n"
    handler.headers = http.client.parse_headers(io.BytesIO(raw.encode("latin-1")))
    handler.rfile = io.BytesIO(body)
    handler.wfile = io.BytesIO()
    handler.client_address = (client, 50000)
    handler.command = "POST"
    handler.path = path
    handler.request_version = "HTTP/1.1"
    handler.requestline = f"POST {path} HTTP/1.1"
    handler.close_connection = True
    return handler


def response_of(handler):
    raw = handler.wfile.getvalue().decode("utf-8")
    head, _, body = raw.partition("\r\n\r\n")
    return int(head.split(" ")[1]), json.loads(body) if body else None


class PrivateBodyTest(unittest.TestCase):
    def read(self, headers, body, max_bytes=1024):
        handler = make_handler(headers, body)
        try:
            return handler._read_private_json_body(max_bytes), handler
        except main.HttpError as error:
            return error, handler

    def test_rejects_ambiguous_missing_and_oversized_lengths_before_reading(self):
        body = b'{"a": 1}'
        cases = {
            "chunked": ([("Transfer-Encoding", "chunked"), ("Content-Length", "8")], "invalid_request", 400),
            "missing": ([], "invalid_request", 400),
            "two lengths": ([("Content-Length", "8"), ("Content-Length", "8")], "invalid_request", 400),
            "signed": ([("Content-Length", "+8")], "invalid_request", 400),
            "negative": ([("Content-Length", "-1")], "invalid_request", 400),
            "text": ([("Content-Length", "eight")], "invalid_request", 400),
            "zero": ([("Content-Length", "0")], "invalid_request", 400),
            "over": ([("Content-Length", "1025")], "request_too_large", 413),
        }
        for name, (headers, code, status) in cases.items():
            with self.subTest(name=name):
                result, handler = self.read(headers, body)
                self.assertIsInstance(result, main.HttpError)
                self.assertEqual((result.code, int(result.status)), (code, status))
                self.assertEqual(handler.rfile.tell(), 0, "body must not be read")

    def test_rejects_incomplete_invalid_duplicate_and_non_object_json(self):
        for name, body in {
            "incomplete": b'{"a": 1}',
            "invalid": b'{"a": ',
            "duplicate": b'{"a": 1, "a": 2}',
            "array": b'[1, 2]',
            "nan": b'{"a": NaN}',
            "deep": b'{"a": ' + b"[" * 40 + b"]" * 40 + b"}",
            "utf8": b'{"a": "\xff"}',
        }.items():
            with self.subTest(name=name):
                length = len(body) + (5 if name == "incomplete" else 0)
                result, _handler = self.read([("Content-Length", str(length))], body)
                self.assertIsInstance(result, main.HttpError)
                self.assertEqual(result.code, "invalid_request")

    def test_accepts_one_exact_json_object(self):
        body = b'{"a": "\\/x", "b": [1]}'
        result, _handler = self.read([("Content-Length", str(len(body)))], body)
        self.assertEqual(result, {"a": "/x", "b": [1]})

    def test_response_limit_fails_before_writing_any_image_bytes(self):
        handler = make_handler([])
        with self.assertRaises(main.HttpError) as caught:
            handler._json_response({"imageBase64": "A" * 200}, max_bytes=100)
        self.assertEqual(caught.exception.code, "image_edit_failed")
        self.assertEqual(handler.wfile.getvalue(), b"")


class EditRouteTest(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(main, "AUTH_TOKEN", "test-token")
        patcher.start()
        self.addCleanup(patcher.stop)

    def dispatch(self, headers, body, **kwargs):
        handler = make_handler(headers, body, **kwargs)
        with mock.patch.object(main.STATE, "edit_image", side_effect=AssertionError("must not run")) as edit:
            handler._dispatch()
        return response_of(handler), handler, edit

    def test_loopback_and_bearer_are_checked_before_the_body_is_read(self):
        body = json.dumps({"wpUserId": 1}).encode()
        for name, headers, client, status in (
            ("remote", [("Authorization", "Bearer test-token"), ("Content-Length", str(len(body)))], "10.0.0.5", 403),
            ("no bearer", [("Content-Length", str(len(body)))], "127.0.0.1", 401),
            ("wrong bearer", [("Authorization", "Bearer nope"), ("Content-Length", str(len(body)))], "127.0.0.1", 401),
        ):
            with self.subTest(name=name):
                (code, payload), handler, edit = self.dispatch(headers, body, client=client)
                self.assertEqual(code, status)
                self.assertEqual(handler.rfile.tell(), 0)
                edit.assert_not_called()

    def test_private_errors_use_fixed_messages_without_details(self):
        payload = {"wpUserId": 1, "prompt": "PRIVATE-MARKER", "reference": {"dataBase64": "PRIVATE-MARKER"}}
        body = json.dumps(payload).encode()
        handler = make_handler([("Authorization", "Bearer test-token"), ("Content-Length", str(len(body)))], body)
        error = main.HttpError("invalid_reference", "detail PRIVATE-MARKER", main.HTTPStatus.BAD_REQUEST,
                               data={"echo": "PRIVATE-MARKER"})
        with mock.patch.object(main.STATE, "edit_image", side_effect=error):
            handler._dispatch()
        status, response = response_of(handler)
        self.assertEqual(status, 400)
        self.assertNotIn("PRIVATE-MARKER", json.dumps(response))
        self.assertEqual(response["error"]["code"], "invalid_reference")
        handler = make_handler([("Authorization", "Bearer test-token"), ("Content-Length", str(len(body)))], body)
        with mock.patch.object(main.STATE, "edit_image", side_effect=main.HttpError("PRIVATE-MARKER", "PRIVATE-MARKER", 502)):
            handler._dispatch()
        status, response = response_of(handler)
        self.assertEqual(status, 502)
        self.assertEqual(response["error"]["code"], "runtime_error")
        self.assertNotIn("PRIVATE-MARKER", json.dumps(response))
        for exc, expected in ((TimeoutError("PRIVATE-MARKER"), 504), (RuntimeError("PRIVATE-MARKER /tmp/x"), 502)):
            handler = make_handler([("Authorization", "Bearer test-token"), ("Content-Length", str(len(body)))], body)
            stderr = io.StringIO()
            with mock.patch.object(main.STATE, "edit_image", side_effect=exc), redirect_stderr(stderr):
                handler._dispatch()
            status, response = response_of(handler)
            self.assertEqual(status, expected)
            self.assertNotIn("PRIVATE-MARKER", json.dumps(response))
            self.assertNotIn("PRIVATE-MARKER", stderr.getvalue(), "the service journal must not get request data")


class ArtifactCleanupCases:
    """The CLI's per-request image directory goes; nothing a model reports is followed or deleted."""

    use_dir_fd = True

    def setUp(self):
        if self.use_dir_fd and not main.ARTIFACT_CLEANUP_USES_DIR_FD:
            self.skipTest("descriptor-relative cleanup is unavailable on this platform")
        patcher = mock.patch.object(main, "ARTIFACT_CLEANUP_USES_DIR_FD", self.use_dir_fd)
        patcher.start()
        self.addCleanup(patcher.stop)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.home = self.root / "users" / "123"
        self.images = self.home / "generated_images"
        (self.images / "thread-edit").mkdir(parents=True)
        (self.images / "thread-edit" / "ig_1.png").write_bytes(b"one")
        (self.images / "thread-edit" / "ig_2.png").write_bytes(b"two")
        (self.images / "thread-other").mkdir()
        (self.images / "thread-other" / "keep.png").write_bytes(b"keep")
        (self.home / "auth.json").write_text("{}", encoding="utf-8")
        self.outside = self.root / "outside"
        self.outside.mkdir()
        self.victim = self.outside / "victim.png"
        self.victim.write_bytes(b"victim")

    def inventory(self):
        return sorted(path.relative_to(self.root).as_posix() for path in self.root.rglob("*"))

    def symlink(self, link, target, *, directory=False):
        try:
            link.symlink_to(target, target_is_directory=directory)
        except (OSError, NotImplementedError) as error:
            self.skipTest(f"symlinks are unavailable: {error}")

    def discard(self, thread_id="thread-edit"):
        return main.discard_thread_image_artifacts(self.home, thread_id)

    def test_removes_only_this_threads_directory(self):
        self.assertEqual(self.discard(), 2)
        self.assertFalse((self.images / "thread-edit").exists())
        self.assertTrue((self.images / "thread-other" / "keep.png").is_file())
        self.assertTrue(self.images.is_dir())
        self.assertTrue((self.home / "auth.json").is_file())
        self.assertTrue(self.victim.is_file())
        self.assertEqual(self.discard(), 0, "a second cleanup is a no-op")

    def test_missing_directories_are_a_no_op(self):
        self.assertEqual(self.discard("thread-missing"), 0)
        self.assertEqual(main.discard_thread_image_artifacts(self.root / "absent", "thread-edit"), 0)
        shutil.rmtree(self.images)
        self.assertEqual(self.discard(), 0)
        self.assertTrue((self.home / "auth.json").is_file())

    def test_unsafe_thread_ids_touch_nothing(self):
        before = self.inventory()
        for thread_id in ("", ".", "..", "../123", "thread-edit/../thread-other", "thread-other/keep.png",
                          "thread-edit/", "a\\b", "-thread", "x" * 129, "thread edit", "thread\x00", "thread-edit\n",
                          None, 7, ["thread-edit"]):
            with self.subTest(thread_id=repr(thread_id)[:40]):
                self.assertEqual(main.discard_thread_image_artifacts(self.home, thread_id), 0)
        self.assertEqual(self.inventory(), before)

    def test_links_inside_are_unlinked_never_followed(self):
        thread = self.images / "thread-edit"
        self.symlink(thread / "link.png", self.victim)
        self.symlink(thread / "dir-link", self.outside, directory=True)
        self.assertEqual(self.discard(), 4)
        self.assertFalse(thread.exists())
        self.assertTrue(self.victim.is_file())
        self.assertEqual(sorted(path.name for path in self.outside.iterdir()), ["victim.png"])

    def test_a_linked_thread_or_images_directory_is_never_entered(self):
        thread = self.images / "thread-edit"
        shutil.rmtree(thread)
        decoy = self.outside / "thread-dir"
        decoy.mkdir()
        (decoy / "victim.png").write_bytes(b"victim")
        self.symlink(thread, decoy, directory=True)
        self.assertEqual(self.discard(), 0)
        self.assertTrue((decoy / "victim.png").is_file())

        thread.unlink()
        shutil.rmtree(self.images)
        elsewhere = self.outside / "images"
        (elsewhere / "thread-edit").mkdir(parents=True)
        (elsewhere / "thread-edit" / "victim.png").write_bytes(b"victim")
        self.symlink(self.images, elsewhere, directory=True)
        self.assertEqual(self.discard(), 0)
        self.assertTrue((elsewhere / "thread-edit" / "victim.png").is_file())

    def test_subdirectories_and_entries_past_the_bound_are_left(self):
        thread = self.images / "thread-edit"
        (thread / "nested").mkdir()
        (thread / "nested" / "inner.png").write_bytes(b"inner")
        self.assertEqual(self.discard(), 2)
        self.assertTrue((thread / "nested" / "inner.png").is_file())

        crowded = self.images / "thread-crowded"
        crowded.mkdir()
        for index in range(main.IMAGE_ARTIFACT_CLEANUP_LIMIT + 8):
            (crowded / f"ig_{index}.png").write_bytes(b"x")
        self.assertEqual(self.discard("thread-crowded"), main.IMAGE_ARTIFACT_CLEANUP_LIMIT)
        self.assertEqual(len(list(crowded.iterdir())), 8)


class ArtifactCleanupDescriptorTest(ArtifactCleanupCases, unittest.TestCase):
    use_dir_fd = True


class ArtifactCleanupPathFallbackTest(ArtifactCleanupCases, unittest.TestCase):
    use_dir_fd = False


if __name__ == "__main__":
    unittest.main()
