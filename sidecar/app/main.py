from __future__ import annotations

import collections
import hashlib
import hmac
import io
import json
import os
import platform
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from contextlib import ExitStack, contextmanager
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Literal
from urllib.parse import parse_qs, urlparse

import image_edit

CODEX_BIN = os.environ.get("CODEX_BIN", "/usr/local/bin/codex")
STORAGE_ROOT = Path(os.environ.get("CODEX_WP_STORAGE_ROOT", "/var/lib/codex-wp"))
HOST = os.environ.get("CODEX_WP_HOST", "127.0.0.1")
PORT = int(os.environ.get("CODEX_WP_PORT", "4317"))
AUTH_TOKEN = os.environ.get("CODEX_WP_BEARER_TOKEN", "")
REQUEST_TIMEOUT = float(os.environ.get("CODEX_RUNTIME_REQUEST_TIMEOUT", "60"))
TURN_TIMEOUT = float(os.environ.get("CODEX_RUNTIME_TURN_TIMEOUT", "300"))
LOGIN_TIMEOUT = float(os.environ.get("CODEX_RUNTIME_LOGIN_TIMEOUT", "1800"))
DIAGNOSTIC_HANDSHAKE_TIMEOUT = 10.0
# Total budget for the diagnostics policy probe (thread/start plus the feature
# list). The WordPress diagnostics request allows 30 seconds for the version
# check, handshake and policy probe, including up to four seconds of child
# cleanup and response/transport headroom. Other control requests use 20 seconds.
DIAGNOSTIC_POLICY_TIMEOUT = 4.0
# How much of a Codex child's stderr the session keeps for error messages. Codex
# explains launch failures there, such as an unknown `--disable` feature name,
# and the sidecar would otherwise only see the exit code.
CHILD_STDERR_TAIL_LINES = 5
CHILD_STDERR_LINE_LIMIT = 240
# The Codex CLI release this sidecar release was qualified against with the
# compatibility smoke test and the offline tool-surface probe. Diagnostics warn
# when another release is installed. Change it only after re-qualifying.
QUALIFIED_CODEX_VERSION = "0.179.0"
WORKFLOW_CAPABILITIES_VERSION = 2
WORKFLOW_VALID_FOR_SECONDS = 7200
# Models that completed both Workspace scope contracts with an explicitly empty
# native tool list in the offline bridge. The broader observational probe also
# covers Code Mode models, which must not acquire Workspace capabilities.
QUALIFIED_WORKSPACE_MODELS: dict[str, frozenset[str]] = {
    "0.179.0": frozenset({"gpt-5.5"}),
}
# Models for which the installed app-server can carry an enforced output
# maximum through the submitted turn. Stock 0.179.0 has no such contract.
QUALIFIED_HARD_MAX_OUTPUT_MODELS: dict[str, frozenset[str]] = {}
# CLI releases with a verified edit-only operation receipt contract. Stock
# 0.179.0 has no such contract, so image editing stays withheld.
QUALIFIED_IMAGE_EDIT_VERSIONS: frozenset[str] = frozenset()
IMAGE_EDIT_CONTRACT_VERSION = image_edit.IMAGE_EDIT_CONTRACT_VERSION
# Notifications that are evidence for, or against, a verified edit. An
# ``error`` notification is kept so that verification fails closed.
IMAGE_EDIT_EVIDENCE_METHODS = frozenset({"imageEdit/receipt", "item/completed", "turn/completed", "error"})
WORKSPACE_CONTRACT_VERSION = 1
WORKSPACE_SCOPES = frozenset({"site", "general"})
WORKSPACE_OUTPUT_POLICIES = frozenset({"required", "model_default"})
WORKSPACE_MAX_OUTPUT_TOKENS = 1_000_000
WORKSPACE_MAX_TIMEOUT_MS = 300000
WORKSPACE_MAX_INPUT_BYTES = 1048576
WORKSPACE_MAX_OUTPUT_BYTES = 262144
# The HTTP body bound: 1 MiB of projected UTF-8 can grow up to six-fold when
# PHP escapes non-ASCII text as \uXXXX, plus the schema and envelope.
WORKSPACE_MAX_REQUEST_BYTES = 8 * 1024 * 1024
WORKSPACE_ALLOWED_ITEM_TYPES = frozenset({
    "agentMessage",
    "contextCompaction",
    "plan",
    "reasoning",
    "userMessage",
})
SESSION_RECORD_FILE = ".wp-session.json"
# Codex saves every image turn under CODEX_HOME/generated_images/<thread id>/
# and reports that file as savedPath; no 0.179.0 setting turns this off. An
# edit is returned inline only, so its per-request directory is removed once
# the app-server has exited. The bound keeps cleanup cheap and predictable.
GENERATED_IMAGES_DIR = "generated_images"
IMAGE_ARTIFACT_CLEANUP_LIMIT = 32
THREAD_ARTIFACT_COMPONENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
# Descriptor-relative, no-follow cleanup where the platform supports it; the
# lstat-checked path fallback covers the rest.
ARTIFACT_CLEANUP_USES_DIR_FD = (
    hasattr(os, "O_DIRECTORY")
    and hasattr(os, "O_NOFOLLOW")
    and {os.open, os.stat, os.unlink, os.rmdir} <= os.supports_dir_fd
    and os.scandir in os.supports_fd
)
INITIALIZE_CAPABILITY_OPTOUTS = [
    "codex/event/agent_message_content_delta",
    "codex/event/reasoning_content_delta",
    "codex/event/item_started",
    "codex/event/item_completed",
    "codex/event/task_started",
    "codex/event/task_complete",
]
# Process-wide Codex features that must never exist in a sidecar-owned
# app-server. Apps and Plugins are account-backed: Apps exposes the connected
# ChatGPT account's connectors to every turn, and Plugins syncs that account's
# installed plugins onto this shared host and starts their MCP servers as host
# processes, outside the per-thread policy. Use `--disable`, not
# `-c features.<name>=false`: `--disable` refuses to start on an unknown
# feature name, while `-c` silently ignores one.
CODEX_DISABLED_FEATURES = ("apps", "plugins")
# Files Codex reads from a CODEX_HOME that the sidecar never writes.
# MCP servers and hooks defined in config.toml or hooks.json run as host
# processes outside the thread policy, and config.toml can also change where
# requests go; .env adds variables to the Codex process; the AGENTS files add
# instructions to every generation for that user.
USER_CONFIG_OVERRIDE_FILES = ("config.toml", "hooks.json", ".env", "AGENTS.md", "AGENTS.override.md")
# Features every generation thread must report as disabled. The model catalog
# separately controls apply_patch and tool_search on modern Codex.
GENERATION_DISABLED_FEATURES = (
    "shell_tool",
    "stable_environment_tools",
    "goals",
    "send_message_to_user_async",
    "view_image",
    "multi_agent",
    "multi_agent_v2",
    *CODEX_DISABLED_FEATURES,
)


def codex_command(*args: str) -> list[str]:
    command = [CODEX_BIN, *args]
    for feature in CODEX_DISABLED_FEATURES:
        command.extend(["--disable", feature])
    return command


def codex_app_server_command() -> list[str]:
    return codex_command("app-server")


class JsonRpcError(RuntimeError):
    def __init__(self, message: str, *, code: int | None = None, data: Any = None) -> None:
        super().__init__(message)
        self.code = code
        self.data = data


class HttpError(RuntimeError):
    def __init__(self, code: str, message: str, status: int, *, data: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.status = status
        self.data = data


def write_generation_catalog(
    home: Path, path: Path, *, binary: str, bundled: bool, timeout: float, workspace_model: str | None = None
) -> frozenset[str]:
    """Retain the user's model metadata without model-selected tool opt-ins."""
    # The CLI, using this user's scoped environment, owns account routing and
    # refresh. Diagnostics must never ask for an account's live catalog.
    command = [*codex_command(), "debug", "models"]
    command[0] = binary
    if bundled:
        command.append("--bundled")
    try:
        result = subprocess.run(
            command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            cwd="/", env=codex_process_environment(home), timeout=timeout, check=True,
        )
        catalog = json.loads(result.stdout)
        models = catalog.get("models") if isinstance(catalog, dict) else None
        if not isinstance(models, list) or not models:
            raise ValueError("missing models")
        slugs: set[str] = set()
        for model in models:
            slug = optional_string(model.get("slug")) if isinstance(model, dict) else None
            if not slug or slug != model["slug"] or slug in slugs:
                raise ValueError("invalid model")
            slugs.add(slug)
            if slug == workspace_model:
                # Stock 0.179.0 serializes the optional ToolMode as an absent
                # field when unset. Force the qualified model into the explicit
                # Direct variant, and refuse a catalog which requests Code Mode.
                if model.get("tool_mode") not in (None, "direct"):
                    raise HttpError(
                        "workspace_unavailable", "The selected model has no verified direct Workspace tool surface.",
                        HTTPStatus.CONFLICT,
                    )
                model["tool_mode"] = "direct"
            # Codex 0.179.0 selects these from ModelInfo. The legacy
            # stable_environment_tools and tool_search switches are no-ops.
            model["apply_patch_tool_type"] = None
            model["supports_search_tool"] = False
            # A model can opt into messaging and new tools even with the
            # corresponding global feature off. This service has no UI for them.
            model["experimental_supported_tools"] = []
        if workspace_model is not None and workspace_model not in slugs:
            raise HttpError(
                "workspace_unavailable", "The selected Workspace model is absent from the restricted catalog.",
                HTTPStatus.CONFLICT,
            )
        with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w", encoding="utf-8") as stream:
            json.dump(catalog, stream, allow_nan=False)
        return frozenset(slugs)
    except (OSError, subprocess.SubprocessError, ValueError):
        # Never include raw model instructions, command output or account data.
        raise HttpError(
            "runtime_policy_rejected",
            "Cannot prepare a restricted Codex model catalog. Check the installed Codex CLI and storage.",
            HTTPStatus.BAD_GATEWAY,
        ) from None


class JsonRpcSession:
    def __init__(
        self, codex_home: Path, *, catalog: Literal["generation", "diagnostic"] | None = None,
        private: bool = False, binary: str | None = None, workspace_model: str | None = None,
    ) -> None:
        self._codex_home = codex_home
        self._catalog = catalog
        self._private = private
        self._binary = binary
        self._workspace_model = workspace_model
        self._catalog_models: frozenset[str] = frozenset()
        self._catalog_dir: tempfile.TemporaryDirectory[str] | None = None
        self._proc: subprocess.Popen[str] | None = None
        self._reader: threading.Thread | None = None
        self._stderr_reader: threading.Thread | None = None
        self._stderr_tail: collections.deque[str] = collections.deque(maxlen=CHILD_STDERR_TAIL_LINES)
        self._write_lock = threading.Lock()
        self._state_lock = threading.RLock()
        self._notification_condition = threading.Condition(self._state_lock)
        self._next_request_id = 1
        self._pending: dict[int, dict[str, Any]] = {}
        self._notifications: list[dict[str, Any]] = []
        self._transport_error: str | None = None
        self._closed = False

    def start(self, initialize_timeout: float | None = None) -> JsonRpcSession:
        if self._proc is not None:
            return self

        ensure_codex_home(self._codex_home)

        command = codex_app_server_command()
        if self._binary is not None:
            command[0] = self._binary
        catalog_path = None
        timeout = initialize_timeout or REQUEST_TIMEOUT
        deadline = time.monotonic() + timeout
        if self._catalog is not None:
            # A managed "current" directory can switch between launches.
            # Keep the CLI that supplied this catalog for the whole session.
            if os.path.isabs(command[0]) and Path(command[0]).parent.is_symlink():
                command[0] = str(Path(command[0]).parent.resolve() / Path(command[0]).name)
            # One private directory per process. Parallel turns for the same
            # user must neither overwrite nor remove each other's catalog.
            self._catalog_dir = tempfile.TemporaryDirectory(prefix=".wp-models-", dir=self._codex_home)
            catalog_path = Path(self._catalog_dir.name).resolve() / "models.json"
            self._catalog_models = write_generation_catalog(
                self._codex_home, catalog_path, binary=command[0],
                bundled=self._catalog == "diagnostic", timeout=timeout,
                workspace_model=self._workspace_model,
            )
            command.extend(["--config", "model_catalog_json=" + json.dumps(str(catalog_path), ensure_ascii=False)])

        self._proc = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            env=codex_process_environment(self._codex_home),
            # Pin to a directory that can't be unlinked under us. Codex calls
            # getcwd() while loading config and aborts if the parent's CWD has
            # been replaced (e.g. a deploy that swapped inodes).
            cwd="/",
        )
        # Pass the process directly. close() may detach it from the session
        # before a reader has started. Each reader owns its own pipe.
        self._reader = threading.Thread(target=self._reader_loop, args=(self._proc,), daemon=True)
        self._reader.start()
        self._stderr_reader = threading.Thread(target=self._stderr_loop, args=(self._proc,), daemon=True)
        self._stderr_reader.start()
        self.request(
            "initialize",
            {
                "clientInfo": {
                    "name": "codex-wp-sidecar",
                    "version": "2.1.5",
                },
                "capabilities": {
                    # The empty thread environment list is an experimental
                    # protocol field in Codex.
                    "experimentalApi": True,
                    "optOutNotificationMethods": INITIALIZE_CAPABILITY_OPTOUTS,
                },
            },
            timeout=max(0.0, deadline - time.monotonic()) if catalog_path else timeout,
        )
        self._send({"jsonrpc": "2.0", "method": "initialized"})
        if catalog_path:
            try:
                reply = self.request("config/read", {"includeLayers": False}, timeout=max(0.0, deadline - time.monotonic()))
            except JsonRpcError:
                reply = None
            config = reply.get("config") if isinstance(reply, dict) else None
            if not isinstance(config, dict) or config.get("model_catalog_json") != str(catalog_path):
                raise HttpError(
                    "runtime_policy_rejected",
                    "Codex did not confirm the restricted model catalog.",
                    HTTPStatus.BAD_GATEWAY,
                )
        return self

    def close(self) -> None:
        try:
            self._close_process()
        finally:
            if self._catalog_dir is not None:
                self._catalog_dir.cleanup()
                self._catalog_dir = None

    def _close_process(self) -> None:
        with self._state_lock:
            if self._closed:
                return
            self._closed = True
            proc = self._proc
            self._proc = None
            self._transport_error = self._transport_error or "Session closed."
            for waiter in self._pending.values():
                waiter["event"].set()
            self._notification_condition.notify_all()

        if proc is None:
            return

        if proc.stdin is not None and not proc.stdin.closed:
            proc.stdin.close()

        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2)

    def request(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float = REQUEST_TIMEOUT,
    ) -> Any:
        self.start()

        with self._state_lock:
            self._raise_if_broken()
            request_id = self._next_request_id
            self._next_request_id += 1
            waiter = {
                "event": threading.Event(),
                "response": None,
            }
            self._pending[request_id] = waiter

        self._send(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "method": method,
                "params": params,
            }
        )

        if not waiter["event"].wait(timeout):
            with self._state_lock:
                self._pending.pop(request_id, None)
            raise TimeoutError(f"{method} timed out after {timeout:.1f}s")

        response = waiter["response"]
        if not isinstance(response, dict):
            # If the reader thread set a transport error during the wait,
            # surface it instead of the generic "invalid response" message.
            self._raise_if_broken()
            raise RuntimeError(f"{method} returned an invalid JSON-RPC response.")

        error = response.get("error")
        if isinstance(error, dict):
            raise JsonRpcError(
                "The private Codex app-server request failed." if self._private else str(error.get("message") or f"{method} failed."),
                code=error.get("code") if isinstance(error.get("code"), int) else None,
                data=None if self._private else error.get("data"),
            )

        result = response.get("result")
        if method == "thread/start" and self._catalog is not None:
            # An unknown model can receive Codex's fallback tool metadata.
            model = result.get("model") if isinstance(result, dict) else None
            requested = params.get("model") if params else None
            if (not isinstance(model, str) or model not in self._catalog_models
                    or (requested is not None and requested != model)):
                raise HttpError(
                    "runtime_policy_rejected",
                    "Codex did not confirm the selected catalog model. Refresh your connection and model list.",
                    HTTPStatus.BAD_GATEWAY,
                )
        return result

    def wait_for_notification(
        self,
        predicate: Callable[[dict[str, Any]], bool],
        *,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        deadline = None if timeout is None else time.monotonic() + timeout

        with self._notification_condition:
            while True:
                self._raise_if_broken()

                for index, notification in enumerate(self._notifications):
                    if predicate(notification):
                        return self._notifications.pop(index)

                if deadline is None:
                    self._notification_condition.wait()
                    continue

                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("Timed out waiting for notification.")
                self._notification_condition.wait(timeout=remaining)

    def _send(self, payload: dict[str, Any]) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None or proc.stdin.closed:
            raise RuntimeError("JSON-RPC session is not connected.")

        line = json.dumps(payload, separators=(",", ":")) + "\n"

        with self._write_lock:
            try:
                proc.stdin.write(line)
                proc.stdin.flush()
            except Exception as exc:
                # A refused launch (for example an unknown `--disable` feature)
                # can exit before the first request is written. Report the exit
                # and what Codex printed rather than the broken pipe.
                return_code = self._wait_for_exit(proc, timeout=2)
                message = (
                    self._exit_message(return_code)
                    if return_code is not None
                    else f"Failed writing to Codex app-server: {exc}"
                )
                self._set_transport_error(message)
                if self._private:
                    raise RuntimeError("The private Codex app-server transport failed.") from None
                raise RuntimeError(message) from exc

    def _reader_loop(self, proc: subprocess.Popen[str]) -> None:
        if proc.stdout is None:
            self._set_transport_error("Codex app-server process is unavailable.")
            return

        try:
            while True:
                line = proc.stdout.readline()
                if not line:
                    break

                message = json.loads(line)
                with self._notification_condition:
                    if isinstance(message, dict) and "id" in message:
                        request_id = message.get("id")
                        if isinstance(request_id, int):
                            waiter = self._pending.pop(request_id, None)
                            if waiter is not None:
                                waiter["response"] = message
                                waiter["event"].set()
                        continue

                    if isinstance(message, dict):
                        self._notifications.append(message)
                        self._notification_condition.notify_all()
        except Exception as exc:
            self._set_transport_error(f"Codex app-server transport failed: {exc}")
            return
        finally:
            proc.stdout.close()

        self._set_transport_error(self._exit_message(self._wait_for_exit(proc, timeout=5)))

    def _set_transport_error(self, message: str) -> None:
        if self._private:
            message = "The private Codex app-server transport failed."
        with self._notification_condition:
            journal = self._transport_error is None and not self._closed
            if self._transport_error is None:
                self._transport_error = message
            for waiter in self._pending.values():
                waiter["event"].set()
            self._notification_condition.notify_all()
        if journal:
            # The HTTP handler suppresses request logging; a child that dies
            # under a live session is worth one line in the service journal.
            # Never let a broken stderr disturb the session state above.
            try:
                print(f"codex-wp-sidecar: {message}", file=sys.stderr, flush=True)
            except Exception:
                pass

    @staticmethod
    def _wait_for_exit(proc: subprocess.Popen[str], timeout: float) -> int | None:
        try:
            return proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            return proc.poll()

    def _exit_message(self, return_code: int | None) -> str:
        # Let the stderr drain finish so the tail is complete before reporting.
        stderr_reader = self._stderr_reader
        if stderr_reader is not None and stderr_reader is not threading.current_thread():
            try:
                stderr_reader.join(timeout=2)
            except Exception:
                pass
        with self._state_lock:
            tail = " | ".join(self._stderr_tail)
        message = f"Codex app-server exited unexpectedly with code {return_code}."
        if tail and not self._private:
            message += f" Codex reported: {tail}"
        return message

    def _stderr_loop(self, proc: subprocess.Popen[str]) -> None:
        # Drain the child's stderr so it can never block on a full pipe, keeping
        # only a short, printable tail for error messages.
        stream = proc.stderr
        if not isinstance(stream, io.TextIOBase):
            return
        try:
            for raw_line in stream.buffer:
                text = "".join(
                    character
                    for character in raw_line.decode("utf-8", "replace").strip()
                    if character.isprintable()
                )
                if text and not self._private:
                    with self._state_lock:
                        self._stderr_tail.append(text[:CHILD_STDERR_LINE_LIMIT])
        except Exception:
            return
        finally:
            try:
                stream.close()
            except Exception:
                pass

    def _raise_if_broken(self) -> None:
        if self._transport_error:
            raise RuntimeError(self._transport_error)


def resolved_codex_binary() -> str:
    """Pin a managed current-directory switch to the executable we inspected."""
    found = shutil.which(CODEX_BIN)
    return str(Path(found or CODEX_BIN).resolve()) if found or os.path.isabs(CODEX_BIN) else CODEX_BIN


def codex_cli_version(binary: str | None = None) -> str | None:
    """Read the exact stable release on every capability or submission check."""
    try:
        result = subprocess.run(
            [binary or resolved_codex_binary(), "--version"],
            capture_output=True,
            text=True,
            timeout=5,
            env=codex_process_environment(STORAGE_ROOT / "_diagnostics"),
            cwd="/",
        )
        if result.returncode == 0:
            raw = (result.stdout or result.stderr).strip()
            match = re.fullmatch(r"codex-cli\s+(\d+\.\d+\.\d+)", raw)
            if match:
                return match.group(1)
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def workspace_model_qualified(cli_version: str | None, model: str | None) -> bool:
    if not cli_version or not model:
        return False
    return model in QUALIFIED_WORKSPACE_MODELS.get(cli_version, frozenset())


def model_supports_hard_max_output_tokens(cli_version: str | None, model: str | None) -> bool:
    if not cli_version or not model:
        return False
    return model in QUALIFIED_HARD_MAX_OUTPUT_MODELS.get(cli_version, frozenset())


def workspace_model_in_catalog(models_payload: Any, model: str) -> bool:
    for entry in normalize_models_payload(models_payload):
        if not isinstance(entry, dict):
            continue
        candidate = optional_string(entry.get("id")) or optional_string(entry.get("model"))
        if candidate == model:
            return True
    return False


def image_edit_qualified(cli_version: str | None) -> bool:
    return bool(cli_version and cli_version in QUALIFIED_IMAGE_EDIT_VERSIONS)


def build_workflow_capabilities(
    *,
    cli_version: str | None,
    session_revision: str | None,
    models_payload: Any,
    image_generation: bool,
) -> dict[str, Any] | None:
    """Builds the versioned workflow qualification object for one account.

    Only an exact CLI release with an explicit model qualification grants a
    text workflow. Image editing stays withheld until an edit-only runtime
    contract is qualified.
    """
    if not cli_version or not session_revision:
        return None
    qualified = QUALIFIED_WORKSPACE_MODELS.get(cli_version, frozenset())
    text: dict[str, dict[str, bool]] = {}
    for model in normalize_models_payload(models_payload):
        if not isinstance(model, dict):
            continue
        model_id = optional_string(model.get("id")) or optional_string(model.get("model"))
        if not model_id or model_id not in qualified:
            continue
        text[model_id] = {
            "workspace": True,
            "decisions": True,
            "hardMaxOutputTokens": model_supports_hard_max_output_tokens(cli_version, model_id),
        }
    image_editing = bool(
        image_generation
        and image_edit_qualified(cli_version)
        and image_edit.decoder_available()
    )
    return {
        "version": WORKFLOW_CAPABILITIES_VERSION,
        "runtime": "codex",
        "sessionRevision": session_revision,
        "validForSeconds": WORKFLOW_VALID_FOR_SECONDS,
        "cli": cli_version,
        "text": text,
        "imageEditing": image_editing,
        "imageModel": "codex-image" if image_editing else None,
    }


def account_binding_fingerprint(account_response: Any, rate_limits: Any = None) -> str | None:
    """Hashes stable account/workspace identity without exposing or reusing it as the revision."""
    if not isinstance(account_response, dict):
        return None
    account = account_response.get("account")
    if not isinstance(account, dict):
        return None
    account_type = optional_string(account.get("type"))
    if account_type != "chatgpt":
        return None
    # The usage response identifies the selected ChatGPT account on the
    # top-level accountId. A rate-limit bucket or a workspace display name
    # cannot establish that identity.
    account_id = optional_string(rate_limits.get("accountId")) if isinstance(rate_limits, dict) else None
    user_id = optional_string(account_response.get("userId"))
    if not account_id or not user_id:
        return None
    routing = account_response.get("workspaceRouting")
    if routing is not None and (not isinstance(routing, dict) or optional_string(routing.get("chatgptAccountId")) != account_id):
        return None
    identity: dict[str, Any] = {
        "type": account_type,
        "userId": user_id,
        "accountId": account_id,
    }
    encoded = json.dumps(identity, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(b"codex-wp-account-binding-v2\0" + encoded).hexdigest()


def _check_python_version() -> dict[str, Any]:
    version = platform.python_version()
    ok = sys.version_info >= (3, 11)
    detail = f"Python {version}" if ok else f"Python {version} (3.11+ required)"
    return {"id": "python_version", "label": "Python runtime", "status": "pass" if ok else "fail", "detail": detail}


def _check_codex_cli() -> dict[str, Any]:
    label = "Codex CLI"
    try:
        result = subprocess.run(
            [CODEX_BIN, "--version"],
            capture_output=True,
            text=True,
            timeout=5,
            env=codex_process_environment(STORAGE_ROOT / "_diagnostics"),
        )
    except FileNotFoundError:
        return {"id": "codex_cli", "label": label, "status": "fail", "detail": f"codex not found at {CODEX_BIN}"}
    except subprocess.TimeoutExpired:
        return {"id": "codex_cli", "label": label, "status": "fail", "detail": f"codex --version timed out at {CODEX_BIN}"}

    if result.returncode != 0:
        return {"id": "codex_cli", "label": label, "status": "fail", "detail": f"codex --version exited with code {result.returncode}"}

    raw = (result.stdout or result.stderr).strip()
    version = raw.splitlines()[0] if raw else "unknown version"
    return {"id": "codex_cli", "label": label, "status": "pass", "detail": f"{version} at {CODEX_BIN}"}


def _check_codex_version(cli_check: dict[str, Any]) -> dict[str, Any]:
    label = "Codex version qualified"
    match = re.match(r"codex-cli (\S+)", str(cli_check.get("detail") or ""))
    found = match.group(1) if match else None
    if found == QUALIFIED_CODEX_VERSION:
        return {
            "id": "codex_version",
            "label": label,
            "status": "pass",
            "detail": f"{found} is the release this sidecar was qualified against",
        }
    return {
        "id": "codex_version",
        "label": label,
        "status": "warn",
        "detail": f"{found or 'An unrecognized version'} installed; "
        f"this sidecar release is qualified against {QUALIFIED_CODEX_VERSION}",
    }


def _check_storage_root() -> dict[str, Any]:
    label = "Storage root writable"
    try:
        STORAGE_ROOT.mkdir(parents=True, exist_ok=True)
        probe = STORAGE_ROOT / ".diagnostics-write-probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        return {"id": "storage_root", "label": label, "status": "fail", "detail": f"{STORAGE_ROOT}: {exc}"}
    return {"id": "storage_root", "label": label, "status": "pass", "detail": f"{STORAGE_ROOT} is writable"}


def _check_user_config_overrides() -> dict[str, Any]:
    # Per-user directories should hold only auth and runtime state. A
    # configuration file there was written by something other than the sidecar,
    # for example an earlier unrestricted Codex run with the same home.
    row = {"id": "user_config_overrides", "label": "No per-user Codex configuration"}
    users = STORAGE_ROOT / "users"
    found: list[Path] = []
    try:
        if users.is_dir():
            for home in sorted(users.iterdir()):
                if not home.is_dir():
                    continue
                for name in USER_CONFIG_OVERRIDE_FILES:
                    path = home / name
                    if path.is_symlink() or path.exists():
                        found.append(path)
    except OSError as exc:
        return {**row, "status": "warn", "detail": f"could not scan {users}: {exc}"}
    if not found:
        return {**row, "status": "pass", "detail": f"no Codex configuration files under {users}"}
    detail = ", ".join(str(path) for path in found[:5])
    if len(found) > 5:
        detail += f" and {len(found) - 5} more"
    return {**row, "status": "warn", "detail": detail}


def _check_app_server() -> list[dict[str, Any]]:
    # Returns the handshake row and, once the handshake succeeds, the
    # generation policy row from the same throwaway app-server.
    label = "app-server handshake"
    started = time.time()
    home = STORAGE_ROOT / "_diagnostics"
    session = JsonRpcSession(home, catalog="diagnostic")
    try:
        try:
            session.start(initialize_timeout=DIAGNOSTIC_HANDSHAKE_TIMEOUT)
        except FileNotFoundError:
            return [{"id": "app_server", "label": label, "status": "fail", "detail": f"codex not found at {CODEX_BIN}"}]
        except Exception as exc:  # noqa: BLE001 - any startup failure is a diagnostic failure
            return [{"id": "app_server", "label": label, "status": "fail", "detail": f"initialize failed: {exc}"}]
        elapsed = time.time() - started
        handshake = {
            "id": "app_server",
            "label": label,
            "status": "pass",
            "detail": f"initialize completed in {elapsed:.1f}s",
        }
        return [handshake, _check_generation_policy(session)]
    finally:
        session.close()
        # Probe only: don't leave a throwaway CODEX_HOME behind on disk.
        shutil.rmtree(home, ignore_errors=True)


def _check_generation_policy(session: JsonRpcSession) -> dict[str, Any]:
    # Starts one ephemeral thread with the exact generation parameters and
    # reads back what Codex applied. No account or model request is involved.
    row = {"id": "generation_policy", "label": "Generation policy enforced"}
    deadline = time.monotonic() + DIAGNOSTIC_POLICY_TIMEOUT
    try:
        thread_started = session.request(
            "thread/start", generation_thread_params(), timeout=DIAGNOSTIC_POLICY_TIMEOUT
        )
        mismatch = generation_policy_mismatch(thread_started)
        if mismatch is not None:
            return {**row, "status": "fail", "detail": f"Codex did not confirm the requested {mismatch}"}
        features = thread_feature_states(
            session,
            require_nested_string(thread_started, "thread", "id"),
            timeout=max(0.0, deadline - time.monotonic()),
        )
    except Exception as exc:  # noqa: BLE001 - any probe failure is a diagnostic failure
        return {**row, "status": "fail", "detail": f"policy probe failed: {exc}"}
    for name in GENERATION_DISABLED_FEATURES:
        if features.get(name) is not False:
            return {**row, "status": "fail", "detail": f"The {name} feature is not disabled on generation threads"}
    return {
        **row,
        "status": "pass",
        "detail": "restricted model catalog, approval never, read-only sandbox, no environments, "
        + ", ".join(GENERATION_DISABLED_FEATURES)
        + " disabled",
    }


def run_diagnostics() -> dict[str, Any]:
    python_check = _check_python_version()
    cli_check = _check_codex_cli()
    storage_check = _check_storage_root()
    checks = [python_check, cli_check, storage_check, _check_user_config_overrides()]
    # The version row reads the CLI check, and the app-server rows spawn codex;
    # skip them when the CLI check already failed, to avoid repeated failure
    # rows for the same root cause and a wasted spawn that would otherwise
    # block on the handshake timeout.
    if cli_check["status"] == "pass":
        checks.append(_check_codex_version(cli_check))
        checks.extend(_check_app_server())
    ok = all(check["status"] == "pass" for check in checks)
    return {"ok": ok, **_server_identity(), "checks": checks}


def _server_identity() -> dict[str, Any]:
    return {"service": "codex-wp-sidecar", "version": "2.1.5"}


def ensure_storage_root() -> None:
    STORAGE_ROOT.mkdir(parents=True, exist_ok=True)


def user_codex_home(wp_user_id: int) -> Path:
    if wp_user_id <= 0:
        raise RuntimeError("wpUserId must be a positive integer.")
    return STORAGE_ROOT / "users" / str(wp_user_id)


def ensure_codex_home(codex_home: Path) -> None:
    codex_home.mkdir(parents=True, exist_ok=True)


def codex_process_environment(codex_home: Path) -> dict[str, str]:
    # Allow operating-system paths, public CA trust anchors and proxy settings
    # explicitly: a name-based secret filter cannot catch arbitrary credentials
    # or future sidecar configuration keys. Proxy variables are operator-owned
    # network configuration like the CA paths: Codex honors them by default, so
    # a host that reaches chatgpt.com only through a proxy cannot log in or
    # generate without them. The enforced thread policy keeps the model from
    # reading the child's environment, and a `.env` in CODEX_HOME could add
    # them anyway (diagnostics warn about that file).
    allowed_variables = {
        "PATH",
        "PATHEXT",
        "SYSTEMROOT",
        "WINDIR",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "CODEX_CA_CERTIFICATE",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
    }
    # Names match case-insensitively and are copied as spelled, so lowercase
    # proxy variables (the curl convention) reach Codex unchanged.
    environment = {key: value for key, value in os.environ.items() if key.upper() in allowed_variables}
    home = str(codex_home)
    environment.update({"CODEX_HOME": home, "HOME": home, "USERPROFILE": home})
    return environment


def generation_thread_params(*, image_generation: bool = False) -> dict[str, Any]:
    # Read-only sandboxing alone does not isolate other users' readable files.
    # Empty environments block native image references before file access.
    # Native image generation does not need a host filesystem environment.
    return {
        "ephemeral": True,
        "approvalPolicy": "never",
        "sandbox": "read-only",
        "environments": [],
        "config": {
            "features.shell_tool": False,
            "features.goals": False,
            "features.send_message_to_user_async": False,
            "tools.experimental_request_user_input.enabled": False,
            # Retain for older CLIs. The catalog enforces the current policy.
            "features.stable_environment_tools": False,
            "features.view_image": False,
            "features.multi_agent": False,
            "features.multi_agent_v2": False,
            # Model-selected agent backends can bypass the legacy feature flag.
            "agents.enabled": False,
            "features.image_generation": image_generation,
            "web_search": "disabled",
        },
    }


def thread_policy_echo(thread_started: Any) -> tuple[Any, Any, Any]:
    # Codex echoes the effective policy in the thread/start result: approval
    # policy, sandbox type and the thread's environment selection.
    result = thread_started if isinstance(thread_started, dict) else {}
    sandbox = result.get("sandbox")
    thread = result.get("thread")
    return (
        result.get("approvalPolicy"),
        sandbox.get("type") if isinstance(sandbox, dict) else None,
        thread.get("environments") if isinstance(thread, dict) else None,
    )


def generation_policy_mismatch(thread_started: Any) -> str | None:
    # A different echo means an unqualified Codex build or a rejected override.
    # A thread whose environment selection is not empty gets the local host
    # environment (rooted at "/" for sidecar sessions), so that is checked too.
    approval, sandbox_type, environments = thread_policy_echo(thread_started)
    if approval != "never":
        return "approvalPolicy"
    if sandbox_type != "readOnly":
        return "sandbox"
    if environments != []:
        return "environments"
    return None


def require_generation_policy(thread_started: Any) -> None:
    # Starting a turn on a thread whose policy Codex did not confirm would
    # silently drop the isolation guarantee, so the request fails instead.
    if generation_policy_mismatch(thread_started) is None:
        return
    approval, sandbox_type, environments = thread_policy_echo(thread_started)
    raise HttpError(
        "runtime_policy_rejected",
        "Codex did not apply the sidecar generation policy. Check the installed CLI and run the sidecar diagnostics.",
        HTTPStatus.BAD_GATEWAY,
        data={
            "approvalPolicy": policy_echo(approval),
            "sandboxType": policy_echo(sandbox_type),
            "environmentCount": len(environments) if isinstance(environments, list) else None,
        },
    )


def thread_feature_states(session: JsonRpcSession, thread_id: str, *, timeout: float) -> dict[str, Any]:
    # Lists every experimental feature as one thread sees it, which covers both
    # the app-server launch flags and the thread's own config overrides.
    # `timeout` is the budget for all pages together.
    deadline = time.monotonic() + timeout
    features: dict[str, Any] = {}
    cursor: str | None = None
    for _ in range(20):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"experimentalFeature/list timed out after {timeout:.1f}s")
        page = session.request(
            "experimentalFeature/list",
            {"threadId": thread_id, "limit": 100, "cursor": cursor},
            timeout=remaining,
        )
        data = page.get("data") if isinstance(page, dict) else None
        if not isinstance(data, list):
            raise RuntimeError("experimentalFeature/list returned no feature list.")
        for feature in data:
            if isinstance(feature, dict) and isinstance(feature.get("name"), str):
                if feature["name"] in features:
                    raise RuntimeError("experimentalFeature/list reported a duplicate feature.")
                features[feature["name"]] = feature.get("enabled")
        cursor = page.get("nextCursor")
        if not cursor:
            return features
    raise RuntimeError("experimentalFeature/list did not finish within 20 pages.")


def require_generation_thread(session: JsonRpcSession, started: Any, *, image: bool) -> str:
    """Check the actual thread, even when the installed CLI is newer than the reference."""
    require_generation_policy(started)
    thread_id = require_nested_string(started, "thread", "id")
    try:
        features = thread_feature_states(session, thread_id, timeout=DIAGNOSTIC_POLICY_TIMEOUT)
    except (RuntimeError, TimeoutError):
        features = {}
    if (any(features.get(key) is not False for key in GENERATION_DISABLED_FEATURES)
            or features.get("image_generation") is not image):
        raise HttpError(
            "runtime_policy_rejected",
            "Codex did not confirm the requested generation features. Run the sidecar diagnostics.",
            HTTPStatus.BAD_GATEWAY,
        )
    return thread_id


def policy_echo(value: Any) -> str | None:
    # Bound what reaches the HTTP envelope: only short strings, never payloads.
    return value[:64] if isinstance(value, str) else None


def auth_file_path(codex_home: Path) -> Path:
    return codex_home / "auth.json"


def discard_thread_image_artifacts(codex_home: Path, thread_id: Any) -> int:
    """Remove the image directory Codex created for one ephemeral thread.

    The directory comes from the sidecar's own per-user home and the thread id
    that ``thread/start`` returned. A reported ``savedPath`` is never read or
    deleted, links are unlinked and never followed, subdirectories are left
    alone and at most IMAGE_ARTIFACT_CLEANUP_LIMIT entries are removed. Best
    effort: returns the number of removed entries and never raises.
    """
    if not isinstance(thread_id, str) or THREAD_ARTIFACT_COMPONENT.fullmatch(thread_id) is None:
        return 0
    try:
        if ARTIFACT_CLEANUP_USES_DIR_FD:
            return _discard_thread_artifacts_by_descriptor(codex_home, thread_id)
        return _discard_thread_artifacts_by_path(codex_home, thread_id)
    except OSError:
        return 0


def _discard_thread_artifacts_by_descriptor(codex_home: Path, thread_id: str) -> int:
    directory_flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_CLOEXEC", 0)
    removed = 0
    with ExitStack() as descriptors:
        # The home is sidecar-owned; the two directories below it are created
        # by Codex, so they are opened without following links.
        home_fd = os.open(codex_home, directory_flags)
        descriptors.callback(os.close, home_fd)
        images_fd = os.open(GENERATED_IMAGES_DIR, directory_flags | os.O_NOFOLLOW, dir_fd=home_fd)
        descriptors.callback(os.close, images_fd)
        thread_fd = os.open(thread_id, directory_flags | os.O_NOFOLLOW, dir_fd=images_fd)
        descriptors.callback(os.close, thread_fd)
        with os.scandir(thread_fd) as entries:
            names = [entry.name for _, entry in zip(range(IMAGE_ARTIFACT_CLEANUP_LIMIT), entries)]
        for name in names:
            try:
                mode = os.stat(name, dir_fd=thread_fd, follow_symlinks=False).st_mode
                if stat.S_ISREG(mode) or stat.S_ISLNK(mode):
                    os.unlink(name, dir_fd=thread_fd)
                    removed += 1
            except OSError:
                continue
        try:
            os.rmdir(thread_id, dir_fd=images_fd)
        except OSError:
            pass
    return removed


def _is_plain_directory(path: Path) -> bool:
    info = os.lstat(path)
    reparse = getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    return stat.S_ISDIR(info.st_mode) and not reparse


def _discard_thread_artifacts_by_path(codex_home: Path, thread_id: str) -> int:
    images = codex_home / GENERATED_IMAGES_DIR
    thread_dir = images / thread_id
    if not _is_plain_directory(images) or not _is_plain_directory(thread_dir):
        return 0
    removed = 0
    with os.scandir(thread_dir) as entries:
        candidates = [entry for _, entry in zip(range(IMAGE_ARTIFACT_CLEANUP_LIMIT), entries)]
    for entry in candidates:
        try:
            if entry.is_symlink() or entry.is_file(follow_symlinks=False):
                os.unlink(entry.path)
                removed += 1
        except OSError:
            continue
    try:
        os.rmdir(thread_dir)
    except OSError:
        pass
    return removed


@contextmanager
def discarding_thread_image_artifacts(codex_home: Path) -> Any:
    """Yield a list for thread ids whose image directories go on exit.

    Enter it before the app-server session so that it exits after the session
    has closed: no Codex process can still write into the directory.
    """
    thread_ids: list[str] = []
    try:
        yield thread_ids
    finally:
        for thread_id in thread_ids:
            discard_thread_image_artifacts(codex_home, thread_id)


def now_timestamp() -> int:
    return int(time.time())


@contextmanager
def app_server_session(
    codex_home: Path, *, generation: bool = False, private: bool = False,
    binary: str | None = None, workspace_model: str | None = None,
) -> Any:
    session = JsonRpcSession(
        codex_home, catalog="generation" if generation else None,
        private=private, binary=binary, workspace_model=workspace_model,
    )
    try:
        session.start()
        yield session
    finally:
        session.close()


class RuntimeState:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._user_locks: dict[int, threading.RLock] = {}
        self._login_sessions: dict[str, dict[str, Any]] = {}

    def _user_lock(self, wp_user_id: int) -> threading.RLock:
        with self._lock:
            lock = self._user_locks.get(wp_user_id)
            if lock is None:
                lock = threading.RLock()
                self._user_locks[wp_user_id] = lock
            return lock

    @staticmethod
    def _session_record_path(codex_home: Path) -> Path:
        return codex_home / SESSION_RECORD_FILE

    def _read_session_record(self, codex_home: Path) -> dict[str, str] | None:
        path = self._session_record_path(codex_home)
        try:
            if path.is_symlink() or not path.is_file():
                return None
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(record, dict):
            return None
        revision = record.get("revision")
        binding = record.get("binding")
        if not isinstance(revision, str) or not revision or not isinstance(binding, str) or len(binding) != 64:
            return None
        return {"revision": revision, "binding": binding}

    def _write_session_record(self, codex_home: Path, revision: str, binding: str) -> None:
        ensure_codex_home(codex_home)
        path = self._session_record_path(codex_home)
        payload = json.dumps({"revision": revision, "binding": binding}, sort_keys=True).encode("utf-8")
        temp_path = codex_home / f".wp-session-{uuid.uuid4().hex}.tmp"
        try:
            fd = os.open(temp_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "wb") as stream:
                stream.write(payload)
            os.replace(temp_path, path)
        finally:
            try:
                temp_path.unlink()
            except OSError:
                pass

    def _remove_session_record(self, codex_home: Path) -> None:
        path = self._session_record_path(codex_home)
        try:
            if path.exists() or path.is_symlink():
                path.unlink()
        except OSError:
            pass

    def ensure_session_revision(self, wp_user_id: int, account_response: Any, rate_limits: Any = None) -> str | None:
        codex_home = user_codex_home(wp_user_id)
        binding = account_binding_fingerprint(account_response, rate_limits)
        with self._user_lock(wp_user_id), self._lock:
            if (binding is None or not auth_file_path(codex_home).is_file()
                    or self._find_active_login_session(wp_user_id) is not None):
                self._remove_session_record(codex_home)
                return None
            record = self._read_session_record(codex_home)
            if record is not None and hmac.compare_digest(record["binding"], binding):
                return record["revision"]
            revision = "sr_" + secrets.token_urlsafe(24)
            self._write_session_record(codex_home, revision, binding)
            return revision

    def active_session_revision(
        self, wp_user_id: int, account_response: Any, rate_limits: Any = None, *, expected: str | None = None
    ) -> str | None:
        codex_home = user_codex_home(wp_user_id)
        binding = account_binding_fingerprint(account_response, rate_limits)
        with self._user_lock(wp_user_id), self._lock:
            record = self._read_session_record(codex_home)
            if record is None or (expected is not None and not hmac.compare_digest(record["revision"], expected)):
                # A stale result must never invalidate a newer connection.
                return None
            if (binding is None or not hmac.compare_digest(record["binding"], binding)
                    or not auth_file_path(codex_home).is_file() or self._find_active_login_session(wp_user_id) is not None):
                self._remove_session_record(codex_home)
                return None
            return record["revision"]

    def matches_session_revision(
        self, wp_user_id: int, revision: Any, account_response: Any, rate_limits: Any = None
    ) -> bool:
        supplied = optional_string(revision)
        if not supplied:
            return False
        active = self.active_session_revision(wp_user_id, account_response, rate_limits, expected=supplied)
        return active is not None and hmac.compare_digest(active, supplied)

    def start_login(self, wp_user_id: int) -> dict[str, Any]:
        with self._user_lock(wp_user_id), self._lock:
            existing = self._find_active_login_session(wp_user_id)
            if existing is not None:
                return self._public_login_payload(existing)

            auth_session_id = f"auth_{uuid.uuid4().hex[:20]}"
            codex_home = user_codex_home(wp_user_id)
            self._remove_session_record(codex_home)
            session = JsonRpcSession(codex_home)
            try:
                session.start()
                response = session.request(
                    "account/login/start",
                    {"type": "chatgptDeviceCode"},
                    timeout=REQUEST_TIMEOUT,
                )
                if not isinstance(response, dict) or "chatgptDeviceCode" != response.get("type"):
                    raise RuntimeError("Device-code login did not return a device-code response.")
                login_id = optional_string(response.get("loginId"))
                verification_url = optional_string(response.get("verificationUrl"))
                user_code = optional_string(response.get("userCode"))
                if not login_id or not verification_url or not user_code:
                    raise RuntimeError("Device-code login response was incomplete.")
            except BaseException:
                # Until the watcher thread owns this session, any failure (an
                # app-server that never answers initialize, a refused launch, a
                # failed device-code request) must stop the child; otherwise it
                # keeps running with this user's CODEX_HOME until the sidecar
                # restarts.
                session.close()
                raise

            login_session = {
                "authSessionId": auth_session_id,
                "wpUserId": wp_user_id,
                "codexHome": codex_home,
                "loginId": login_id,
                "verificationUrl": verification_url,
                "userCode": user_code,
                "status": "pending",
                "error": None,
                "updatedAt": now_timestamp(),
                "_rpc": session,
            }
            self._login_sessions[auth_session_id] = login_session

            watcher = threading.Thread(
                target=self._watch_login_completion,
                args=(auth_session_id,),
                daemon=True,
            )
            watcher.start()

            return self._public_login_payload(login_session)

    def login_status(self, wp_user_id: int, auth_session_id: str) -> tuple[dict[str, Any], int]:
        with self._lock:
            session = self._login_sessions.get(auth_session_id)

            if not session or session.get("wpUserId") != wp_user_id:
                return (
                    {
                        "authSessionId": auth_session_id,
                        "status": "missing",
                        "authStored": auth_file_path(user_codex_home(wp_user_id)).is_file(),
                        "verificationUrl": None,
                        "userCode": None,
                        "error": "Login session was not found in the local runtime.",
                    },
                    HTTPStatus.OK,
                )

            payload = self._public_login_payload(session)
            payload["authStored"] = auth_file_path(session["codexHome"]).is_file()
            return payload, HTTPStatus.OK

    def account_snapshot(self, wp_user_id: int) -> dict[str, Any]:
        codex_home = user_codex_home(wp_user_id)
        # Serialize managed account reads and their revision write against
        # disconnect, login completion and starting a private generation.
        with self._user_lock(wp_user_id):
            if not auth_file_path(codex_home).is_file():
                raise HttpError(
                    "auth_required",
                    "No stored ChatGPT or Codex auth is available for this WordPress user.",
                    HTTPStatus.CONFLICT,
                )

            binary = resolved_codex_binary()
            cli_version = codex_cli_version(binary)
            with app_server_session(codex_home, binary=binary) as session:
                account = session.request("account/read", {"refreshToken": True}, timeout=REQUEST_TIMEOUT)
                rate_limits = session.request("account/rateLimits/read", timeout=REQUEST_TIMEOUT)
                models = session.request("model/list", {"includeHidden": False}, timeout=REQUEST_TIMEOUT)
                capabilities = session.request(
                    "modelProvider/capabilities/read",
                    {},
                    timeout=REQUEST_TIMEOUT,
                )

            account_payload = normalize_account_payload(account)
            if not account_payload["authMode"]:
                raise HttpError(
                    "auth_required",
                    "No active Codex account is available for this WordPress user.",
                    HTTPStatus.CONFLICT,
                )

            normalized_capabilities = normalize_capabilities_payload(capabilities)
            revision = self.ensure_session_revision(wp_user_id, account, rate_limits)
            workflows = build_workflow_capabilities(
                cli_version=cli_version if cli_version == codex_cli_version(binary) else None,
                session_revision=revision,
                models_payload=models,
                image_generation=normalized_capabilities["imageGeneration"],
            )
            if workflows is not None:
                normalized_capabilities["workflows"] = workflows

            return {
                "account": account_payload,
                "authStored": auth_file_path(codex_home).is_file(),
                "capabilities": normalized_capabilities,
                "defaultModel": select_default_model(models),
                "models": normalize_models_payload(models),
                "rateLimits": normalize_rate_limits_payload(rate_limits),
            }

    @staticmethod
    def _require_workspace_model_echo(payload: Any, model: str) -> None:
        if not isinstance(payload, dict):
            return
        echoed = optional_string(payload.get("model"))
        if echoed is None and isinstance(payload.get("thread"), dict):
            echoed = optional_string(payload["thread"].get("model"))
        if echoed is None and isinstance(payload.get("turn"), dict):
            echoed = optional_string(payload["turn"].get("model"))
        if echoed is not None and echoed != model:
            raise HttpError(
                "workspace_unavailable",
                "Codex started a different model than the requested Workspace model.",
                HTTPStatus.CONFLICT,
            )

    def generate_workspace(self, wp_user_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        codex_home = user_codex_home(wp_user_id)
        if not auth_file_path(codex_home).is_file():
            raise HttpError(
                "auth_required",
                "No stored ChatGPT or Codex auth is available for this WordPress user.",
                HTTPStatus.CONFLICT,
            )

        request = normalize_workspace_request(payload)
        if request["inputText"] and len(request["inputText"].encode("utf-8")) > WORKSPACE_MAX_INPUT_BYTES:
            raise HttpError(
                "request_too_large",
                "The Codex Workspace input exceeded the 1 MiB byte limit.",
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
            )
        binary = resolved_codex_binary()
        cli_version = codex_cli_version(binary)
        if not workspace_model_qualified(cli_version, request["model"]):
            raise HttpError(
                "workspace_unavailable",
                "This Codex model is not qualified for Workspace on the installed CLI.",
                HTTPStatus.CONFLICT,
            )
        if request["outputPolicy"] == "required" and not model_supports_hard_max_output_tokens(
            cli_version, request["model"]
        ):
            raise HttpError(
                "workspace_unavailable",
                "The installed Codex runtime cannot enforce the required Workspace output maximum.",
                HTTPStatus.CONFLICT,
            )

        timeout_seconds = min(TURN_TIMEOUT, request["timeoutMs"] / 1000.0)
        deadline = time.monotonic() + timeout_seconds
        stack = ExitStack()
        lock = self._user_lock(wp_user_id)
        lock.acquire()
        try:
            preflight = stack.enter_context(app_server_session(codex_home, private=True, binary=binary))
            account = preflight.request("account/read", {"refreshToken": False}, timeout=REQUEST_TIMEOUT)
            rate_limits = preflight.request("account/rateLimits/read", timeout=REQUEST_TIMEOUT)
            models = preflight.request("model/list", {"includeHidden": False}, timeout=REQUEST_TIMEOUT)
            if not self.matches_session_revision(wp_user_id, request["sessionRevision"], account, rate_limits):
                raise HttpError(
                    "session_revision_mismatch",
                    "The Codex account binding changed. Refresh the connection and try again.",
                    HTTPStatus.CONFLICT,
                )
            if not workspace_model_in_catalog(models, request["model"]):
                raise HttpError(
                    "workspace_unavailable",
                    "The linked Codex account does not report this Workspace model.",
                    HTTPStatus.CONFLICT,
                )

            session = stack.enter_context(app_server_session(
                codex_home, generation=True, private=True, binary=binary, workspace_model=request["model"],
            ))
            # The process that will submit the request must see the same
            # account as the preflight process, including its workspace ID.
            account = session.request("account/read", {"refreshToken": False}, timeout=REQUEST_TIMEOUT)
            rate_limits = session.request("account/rateLimits/read", timeout=REQUEST_TIMEOUT)
            if not self.matches_session_revision(wp_user_id, request["sessionRevision"], account, rate_limits):
                raise HttpError(
                    "session_revision_mismatch", "The Codex account binding changed. Refresh the connection and try again.",
                    HTTPStatus.CONFLICT,
                )
            thread_params = generation_thread_params()
            thread_params["model"] = request["model"]
            response_format = request["responseFormat"]
            system_instruction = request["systemInstruction"]
            json_object = isinstance(response_format, dict) and response_format.get("type") == "json_object"
            if json_object:
                json_instruction = "Return only valid JSON. Do not include Markdown code fences or surrounding commentary."
                system_instruction = f"{system_instruction}\n\n{json_instruction}" if system_instruction else json_instruction
            if system_instruction:
                thread_params["developerInstructions"] = system_instruction

            thread_started = session.request("thread/start", thread_params, timeout=REQUEST_TIMEOUT)
            thread_id = require_generation_thread(session, thread_started, image=False)
            self._require_workspace_model_echo(thread_started, request["model"])

            turn_input: list[dict[str, Any]] = []
            if request["inputText"]:
                turn_input.append({"type": "text", "text": request["inputText"]})
            turn_input.extend(request["inputImages"])
            turn_payload: dict[str, Any] = {"threadId": thread_id, "input": turn_input}
            if request["reasoningEffort"]:
                turn_payload["effort"] = request["reasoningEffort"]
            if isinstance(response_format, dict) and response_format.get("type") == "json_schema":
                turn_payload["outputSchema"] = response_format["schema"]
            if request["outputPolicy"] == "required":
                turn_payload["maxOutputTokens"] = request["maxOutputTokens"]

            if codex_cli_version(binary) != cli_version:
                raise HttpError("workspace_unavailable", "The installed Codex CLI changed during the request.", HTTPStatus.CONFLICT)
            started = session.request(
                "turn/start",
                turn_payload,
                timeout=max(0.0, min(REQUEST_TIMEOUT, timeout_seconds)),
            )
            self._require_workspace_model_echo(started, request["model"])
            turn_id = require_nested_string(started, "turn", "id")
        except BaseException:
            stack.close()
            raise
        finally:
            lock.release()

        usage_out: dict[str, Any] = {}
        try:
            try:
                output_text = collect_workspace_reply(session, thread_id, turn_id, deadline, usage_out)
            except TimeoutError:
                try:
                    session.request(
                        "turn/interrupt",
                        {"threadId": thread_id, "turnId": turn_id},
                        timeout=5,
                    )
                except Exception:
                    pass
                raise
            rate_limits = session.request("account/rateLimits/read", timeout=REQUEST_TIMEOUT)
            account = session.request("account/read", {"refreshToken": False}, timeout=REQUEST_TIMEOUT)
        finally:
            stack.close()

        if not self.matches_session_revision(wp_user_id, request["sessionRevision"], account, rate_limits):
            raise HttpError(
                "session_revision_mismatch",
                "The Codex account binding changed. Refresh the connection and try again.",
                HTTPStatus.CONFLICT,
            )

        structured_output = None
        if response_format:
            try:
                structured_output = parse_strict_workspace_json(
                    output_text, max_bytes=WORKSPACE_MAX_OUTPUT_BYTES
                )
                if (
                    isinstance(response_format, dict)
                    and response_format.get("type") == "json_schema"
                    and is_decision_schema(response_format.get("schema"))
                ):
                    if not isinstance(structured_output, dict):
                        raise ValueError("Decision must be an object.")
                    arguments_text = structured_output.get("arguments")
                    if isinstance(arguments_text, str) and arguments_text.strip():
                        arguments = parse_strict_workspace_json(arguments_text, max_bytes=65536)
                        if not isinstance(arguments, dict):
                            raise ValueError("Decision arguments must be an object.")
            except ValueError:
                raise HttpError(
                    "invalid_json_output",
                    "Codex completed the Workspace turn without returning a valid structured decision.",
                    HTTPStatus.BAD_GATEWAY,
                ) from None
            try:
                json.dumps(structured_output, allow_nan=False)
            except ValueError:
                structured_output = None

        response: dict[str, Any] = {
            "account": normalize_account_payload(account),
            "authStored": auth_file_path(codex_home).is_file(),
            "contractVersion": WORKSPACE_CONTRACT_VERSION,
            "finishReason": "stop",
            "model": request["model"],
            "outputPolicy": request["outputPolicy"],
            "outputText": output_text,
            "rateLimits": normalize_rate_limits_payload(rate_limits),
            "requestId": request["requestId"],
            "scope": request["scope"],
            "structuredOutput": structured_output,
            "usage": extract_turn_token_usage(usage_out.get("tokenUsage")),
        }
        if request["maxOutputTokens"] is not None:
            response["maxOutputTokens"] = request["maxOutputTokens"]
        return response

    def generate_text(self, wp_user_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        codex_home = user_codex_home(wp_user_id)
        if not auth_file_path(codex_home).is_file():
            raise HttpError(
                "auth_required",
                "No stored ChatGPT or Codex auth is available for this WordPress user.",
                HTTPStatus.CONFLICT,
            )

        input_text = optional_string(payload.get("input"))
        input_images = normalize_text_input_images(payload.get("inputImages"))
        if not input_text and not input_images:
            raise RuntimeError("input is required.")
        request_id = optional_string(payload.get("requestId")) or str(uuid.uuid4())
        model = optional_string(payload.get("model"))
        reasoning_effort = optional_string(payload.get("reasoningEffort"))
        system_instruction = optional_string(payload.get("systemInstruction"))
        response_format = payload.get("responseFormat")
        json_object = isinstance(response_format, dict) and response_format.get("type") == "json_object"
        if json_object:
            json_instruction = "Return only valid JSON. Do not include Markdown code fences or surrounding commentary."
            system_instruction = f"{system_instruction}\n\n{json_instruction}" if system_instruction else json_instruction

        with app_server_session(codex_home, generation=True) as session:
            thread_params = generation_thread_params()
            if model:
                thread_params["model"] = model
            if system_instruction:
                thread_params["developerInstructions"] = system_instruction

            thread_started = session.request("thread/start", thread_params, timeout=REQUEST_TIMEOUT)
            thread_id = require_generation_thread(session, thread_started, image=False)
            turn_input: list[dict[str, Any]] = []
            if input_text:
                turn_input.append({"type": "text", "text": input_text})
            turn_input.extend(input_images)

            # Inherit the model already checked on thread/start. A turn-level
            # override would introduce an unchecked second selection.
            turn_payload: dict[str, Any] = {
                "threadId": thread_id,
                "input": turn_input,
            }
            if reasoning_effort:
                turn_payload["effort"] = reasoning_effort
            if (
                isinstance(response_format, dict)
                and "json_schema" == response_format.get("type")
                and isinstance(response_format.get("schema"), dict)
            ):
                turn_payload["outputSchema"] = response_format["schema"]

            deadline = time.monotonic() + TURN_TIMEOUT
            started = session.request("turn/start", turn_payload, timeout=max(0.0, min(REQUEST_TIMEOUT, TURN_TIMEOUT)))
            turn_id = require_nested_string(started, "turn", "id")
            output_parts: list[str] = []
            output_text: str | None = None
            finish_reason = "stop"
            token_usage: dict[str, Any] | None = None

            try:
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError(f"Turn timed out after {TURN_TIMEOUT:.1f}s.")
                    notification = session.wait_for_notification(
                        lambda message: notification_matches_turn(message, turn_id),
                        timeout=remaining,
                    )
                    # A queued event may be returned after a late wakeup without
                    # wait_for_notification checking its timeout again.
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"Turn timed out after {TURN_TIMEOUT:.1f}s.")
                    method = notification.get("method")
                    params = notification.get("params")

                    if "item/agentMessage/delta" == method and isinstance(params, dict):
                        delta = params.get("delta")
                        if isinstance(delta, str):
                            output_parts.append(delta)
                        continue

                    if "item/completed" == method and isinstance(params, dict):
                        item = params.get("item")
                        if isinstance(item, dict) and "agentMessage" == item.get("type"):
                            item_text = item.get("text")
                            if isinstance(item_text, str):
                                output_text = item_text
                        continue

                    if "thread/tokenUsage/updated" == method and isinstance(params, dict):
                        usage_update = params.get("tokenUsage")
                        if isinstance(usage_update, dict):
                            token_usage = usage_update
                        continue

                    if "turn/completed" != method or not isinstance(params, dict):
                        continue

                    turn = require_completed_turn(params.get("turn"))
                    items = turn.get("items")
                    if isinstance(items, list):
                        for item in reversed(items):
                            if isinstance(item, dict) and item.get("type") == "agentMessage":
                                final_text = optional_string(item.get("text"))
                                if final_text:
                                    output_text = final_text
                                    break
                    break
            except TimeoutError:
                try:
                    session.request(
                        "turn/interrupt",
                        {"threadId": thread_id, "turnId": turn_id},
                        timeout=5,
                    )
                except Exception:
                    pass
                raise

            if not output_text:
                output_text = "".join(output_parts).strip()

            if not output_text or not output_text.strip():
                raise HttpError(
                    "text_generation_failed",
                    "Codex completed the text turn without returning text output.",
                    HTTPStatus.BAD_GATEWAY,
                )

            structured_output = None
            if response_format:
                try:
                    def reject_constant(value: str) -> None:
                        raise ValueError("Non-finite values are not valid JSON.")

                    structured_output = json.loads(output_text, parse_constant=reject_constant)
                except ValueError:
                    if json_object:
                        raise HttpError(
                            "invalid_json_output",
                            "Codex completed the turn without returning valid JSON for the requested JSON response.",
                            HTTPStatus.BAD_GATEWAY,
                        ) from None
                # Valid JSON exponents can exceed Python floats. Keep their
                # original text without putting Infinity in the HTTP envelope.
                try:
                    json.dumps(structured_output, allow_nan=False)
                except ValueError:
                    structured_output = None

            rate_limits = session.request("account/rateLimits/read", timeout=REQUEST_TIMEOUT)
            account = session.request("account/read", {"refreshToken": False}, timeout=REQUEST_TIMEOUT)

        return {
            "account": normalize_account_payload(account),
            "authStored": auth_file_path(codex_home).is_file(),
            "finishReason": finish_reason,
            "model": model or None,
            "outputText": output_text,
            "rateLimits": normalize_rate_limits_payload(rate_limits),
            "requestId": request_id,
            "structuredOutput": structured_output,
            "usage": extract_turn_token_usage(token_usage),
        }

    def generate_image(self, wp_user_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        codex_home = user_codex_home(wp_user_id)
        if not auth_file_path(codex_home).is_file():
            raise HttpError(
                "auth_required",
                "No stored ChatGPT or Codex auth is available for this WordPress user.",
                HTTPStatus.CONFLICT,
            )
        edit_fields = {
            "contractVersion",
            "sessionRevision",
            "reference",
            "sourceSha256",
            "operation",
            "expectedSha256",
        }
        if any(field in payload for field in edit_fields):
            raise HttpError(
                "invalid_request",
                "The image generation endpoint does not accept image edit fields.",
                HTTPStatus.BAD_REQUEST,
            )

        prompt = require_string(payload.get("prompt"), "prompt")
        request_id = optional_string(payload.get("requestId")) or str(uuid.uuid4())
        system_instruction = optional_string(payload.get("systemInstruction"))

        with app_server_session(codex_home, generation=True) as session:
            capabilities_payload = session.request(
                "modelProvider/capabilities/read",
                {},
                timeout=REQUEST_TIMEOUT,
            )

            capabilities = normalize_capabilities_payload(capabilities_payload)
            if not capabilities["imageGeneration"]:
                raise HttpError(
                    "image_generation_unavailable",
                    "The active Codex runtime account does not report image generation support.",
                    HTTPStatus.CONFLICT,
                )

            thread_params = generation_thread_params(image_generation=True)
            if system_instruction:
                thread_params["developerInstructions"] = system_instruction

            thread_started = session.request("thread/start", thread_params, timeout=REQUEST_TIMEOUT)
            thread_id = require_generation_thread(session, thread_started, image=True)
            image_prompt = build_image_generation_prompt(prompt)
            deadline = time.monotonic() + TURN_TIMEOUT
            started = session.request(
                "turn/start",
                {
                    "threadId": thread_id,
                    "input": [{"type": "text", "text": image_prompt}],
                },
                timeout=max(0.0, min(REQUEST_TIMEOUT, TURN_TIMEOUT)),
            )
            turn_id = require_nested_string(started, "turn", "id")
            token_usage: dict[str, Any] | None = None
            image_item: dict[str, Any] | None = None
            image_count = 0
            image_failure: HttpError | None = None
            seen_image_ids: set[str] = set()

            def collect_image(item: Any) -> None:
                nonlocal image_item, image_count, image_failure
                if not isinstance(item, dict):
                    return
                item_id = optional_string(item.get("id"))
                if item_id and item_id in seen_image_ids:
                    return
                extracted = normalize_image_item(item)
                if extracted is not None:
                    image_count += 1
                    if item_id:
                        seen_image_ids.add(item_id)
                    if image_item is None:
                        image_item = extracted
                else:
                    failure = normalize_image_failure(item)
                    if failure is not None:
                        image_failure = failure

            try:
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError(f"Turn timed out after {TURN_TIMEOUT:.1f}s.")
                    notification = session.wait_for_notification(
                        lambda message: notification_matches_turn(message, turn_id)
                        or notification_is_image_item(message, turn_id),
                        timeout=remaining,
                    )
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"Turn timed out after {TURN_TIMEOUT:.1f}s.")
                    method = notification.get("method")
                    params = notification.get("params")

                    if "thread/tokenUsage/updated" == method and isinstance(params, dict):
                        usage_update = params.get("tokenUsage")
                        if isinstance(usage_update, dict):
                            token_usage = usage_update
                        continue

                    if "item/completed" == method:
                        if isinstance(params, dict):
                            collect_image(params.get("item"))
                        continue

                    if "turn/completed" != method or not isinstance(params, dict):
                        continue

                    turn = require_completed_turn(params.get("turn"))
                    items = turn.get("items")
                    if isinstance(items, list):
                        for item in items:
                            collect_image(item)
                    break
            except TimeoutError:
                try:
                    session.request(
                        "turn/interrupt",
                        {"threadId": thread_id, "turnId": turn_id},
                        timeout=5,
                    )
                except Exception:
                    pass
                raise

            if image_item is None:
                if image_failure is not None:
                    raise image_failure
                raise HttpError(
                    "image_generation_failed",
                    "Codex completed the image turn without returning image data.",
                    HTTPStatus.BAD_GATEWAY,
                )

            rate_limits = session.request("account/rateLimits/read", timeout=REQUEST_TIMEOUT)
            account = session.request("account/read", {"refreshToken": False}, timeout=REQUEST_TIMEOUT)

        response = {
            "account": normalize_account_payload(account),
            "artifacts": image_item.get("artifacts", {}),
            "authStored": auth_file_path(codex_home).is_file(),
            "finishReason": "stop",
            "imageBase64": image_item["imageBase64"],
            "imageCount": image_count or 1,
            "mimeType": image_item["mimeType"],
            "model": "codex-image",
            "rateLimits": normalize_rate_limits_payload(rate_limits),
            "requestId": request_id,
            "runtimeModel": image_item.get("runtimeModel"),
            "usage": extract_turn_token_usage(token_usage),
        }

        if image_item.get("revisedPrompt"):
            response["revisedPrompt"] = image_item["revisedPrompt"]

        return response

    def edit_image(self, wp_user_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        codex_home = user_codex_home(wp_user_id)
        if not auth_file_path(codex_home).is_file():
            raise HttpError(
                "auth_required",
                "No stored ChatGPT or Codex auth is available for this WordPress user.",
                HTTPStatus.CONFLICT,
            )

        request = normalize_image_edit_request(payload)
        binary = resolved_codex_binary()
        cli_version = codex_cli_version(binary)
        if not image_edit_qualified(cli_version) or not image_edit.decoder_available():
            raise HttpError(
                "image_edit_unavailable",
                "Codex image editing is not available for this account.",
                HTTPStatus.CONFLICT,
            )

        reference = request["reference"]
        try:
            normalized_reference = image_edit.normalize_reference(
                reference["dataBase64"],
                reference["mimeType"],
                reference["sha256"],
            )
        except image_edit.ImageEditError as exc:
            raise _image_edit_reference_error(exc) from None

        operation_id = "op_" + uuid.uuid4().hex
        # The artifact scope is entered first so that it exits last, after
        # the session has closed, on success and on every error.
        with (
            discarding_thread_image_artifacts(codex_home) as edit_threads,
            ExitStack() as stack,
        ):
            # Match Workspace's submission lock. The account can change while
            # the decoder runs, but cannot change through the sidecar between
            # this binding check and submitting the turn.
            with self._user_lock(wp_user_id):
                session = stack.enter_context(app_server_session(codex_home, generation=True, private=True, binary=binary))
                capabilities_payload = session.request(
                    "modelProvider/capabilities/read",
                    {},
                    timeout=REQUEST_TIMEOUT,
                )
                if not normalize_capabilities_payload(capabilities_payload)["imageGeneration"]:
                    raise HttpError(
                        "image_edit_unavailable",
                        "Codex image editing is not available for this account.",
                        HTTPStatus.CONFLICT,
                    )
                account = session.request("account/read", {"refreshToken": False}, timeout=REQUEST_TIMEOUT)
                rate_limits = session.request("account/rateLimits/read", timeout=REQUEST_TIMEOUT)
                if not self.matches_session_revision(wp_user_id, request["sessionRevision"], account, rate_limits):
                    raise HttpError(
                        "session_revision_mismatch",
                        "The Codex account binding changed. Refresh the connection and try again.",
                        HTTPStatus.CONFLICT,
                    )

                thread_params = generation_thread_params(image_generation=True)
                if request["systemInstruction"]:
                    thread_params["developerInstructions"] = request["systemInstruction"]
                thread_started = session.request("thread/start", thread_params, timeout=REQUEST_TIMEOUT)
                thread_id = require_generation_thread(session, thread_started, image=True)
                edit_threads.append(thread_id)
                turn_payload = {
                    "threadId": thread_id,
                    "input": [
                        {"type": "text", "text": build_image_edit_prompt(request["prompt"])},
                        {
                            "type": "image",
                            "url": "data:image/png;base64," + normalized_reference["dataBase64"],
                        },
                    ],
                    "imageEdit": {
                        "contractVersion": IMAGE_EDIT_CONTRACT_VERSION,
                        "operation": "edit",
                        "operationId": operation_id,
                        "normalizedSha256": normalized_reference["normalizedSha256"],
                    },
                }
                if codex_cli_version(binary) != cli_version:
                    raise HttpError("image_edit_unavailable", "The installed Codex CLI changed during the request.", HTTPStatus.CONFLICT)
                deadline = time.monotonic() + TURN_TIMEOUT
                started = session.request(
                    "turn/start",
                    turn_payload,
                    timeout=max(0.0, min(REQUEST_TIMEOUT, TURN_TIMEOUT)),
                )
                turn_id = require_nested_string(started, "turn", "id")
            events: list[dict[str, Any]] = []
            token_usage: dict[str, Any] | None = None
            try:
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError(f"Turn timed out after {TURN_TIMEOUT:.1f}s.")
                    # Consume every notification for this turn so progress
                    # events cannot accumulate. Only the contract evidence
                    # (receipt, completed items, errors and the terminal
                    # event) reaches verification; deltas and item/started
                    # carry no proof and are dropped.
                    notification = session.wait_for_notification(
                        lambda message: isinstance(message, dict) and (
                            message.get("method") in {"imageEdit/receipt", "thread/tokenUsage/updated"}
                            or notification_matches_turn(message, turn_id)
                        ),
                        timeout=remaining,
                    )
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"Turn timed out after {TURN_TIMEOUT:.1f}s.")
                    method = notification.get("method") if isinstance(notification, dict) else None
                    params = notification.get("params") if isinstance(notification, dict) else None
                    if method == "thread/tokenUsage/updated":
                        if isinstance(params, dict) and isinstance(params.get("tokenUsage"), dict):
                            token_usage = params["tokenUsage"]
                        continue
                    if method not in IMAGE_EDIT_EVIDENCE_METHODS:
                        continue
                    events.append(notification)
                    if method == "turn/completed":
                        break
            except TimeoutError:
                try:
                    session.request(
                        "turn/interrupt",
                        {"threadId": thread_id, "turnId": turn_id},
                        timeout=5,
                    )
                except Exception:
                    pass
                raise

            account_after = session.request("account/read", {"refreshToken": False}, timeout=REQUEST_TIMEOUT)
            rate_limits_after = session.request("account/rateLimits/read", timeout=REQUEST_TIMEOUT)
            if not self.matches_session_revision(
                wp_user_id, request["sessionRevision"], account_after, rate_limits_after
            ):
                raise HttpError(
                    "session_revision_mismatch",
                    "The Codex account binding changed. Refresh the connection and try again.",
                    HTTPStatus.CONFLICT,
                )

        try:
            verified = image_edit.verify_edit_result(
                events,
                {
                    "operation": "edit",
                    "threadId": thread_id,
                    "turnId": turn_id,
                    "operationId": operation_id,
                    "normalizedSha256": normalized_reference["normalizedSha256"],
                },
            )
            output = image_edit.normalize_output(verified["imageBase64"])
        except image_edit.ImageEditError as exc:
            if exc.code == "image_edit_unavailable":
                raise HttpError(
                    "image_edit_unavailable",
                    "Codex image editing is not available for this account.",
                    HTTPStatus.CONFLICT,
                ) from None
            raise HttpError(
                "image_edit_failed",
                "The Codex image edit did not complete.",
                HTTPStatus.BAD_GATEWAY,
            ) from None

        if not self.matches_session_revision(wp_user_id, request["sessionRevision"], account_after, rate_limits_after):
            raise HttpError(
                "session_revision_mismatch", "The Codex account binding changed. Refresh the connection and try again.",
                HTTPStatus.CONFLICT,
            )

        return {
            "account": normalize_account_payload(account_after),
            "authStored": auth_file_path(codex_home).is_file(),
            "contractVersion": IMAGE_EDIT_CONTRACT_VERSION,
            "finishReason": "stop",
            "imageBase64": output["dataBase64"],
            "imageCount": 1,
            "mimeType": "image/png",
            "model": "codex-image",
            "operation": "edit",
            "rateLimits": normalize_rate_limits_payload(rate_limits_after),
            "requestId": request["requestId"],
            "sourceSha256": reference["sha256"],
            "usage": extract_turn_token_usage(token_usage),
        }

    def clear_session(self, wp_user_id: int) -> None:
        codex_home = user_codex_home(wp_user_id)
        with self._user_lock(wp_user_id), self._lock:
            # A device-code helper can write auth.json as it finishes. Close
            # the pending helper before clearing auth, and prevent its watcher
            # from turning the cancelled login into a completed one.
            pending = self._find_active_login_session(wp_user_id)
            if pending is not None:
                pending["status"] = "error"
                pending["error"] = "The Codex login was cancelled."
                pending["updatedAt"] = now_timestamp()
                rpc = pending.pop("_rpc", None)
                if rpc is not None:
                    rpc.close()
            clear_auth_json(codex_home)
            self._remove_session_record(codex_home)

    def _watch_login_completion(self, auth_session_id: str) -> None:
        session_record: dict[str, Any] | None = None
        rpc_session: JsonRpcSession | None = None
        login_id = ""
        wp_user_id = 0

        try:
            with self._lock:
                session_record = self._login_sessions.get(auth_session_id)
                if not session_record:
                    return
                rpc_session = session_record.get("_rpc")
                login_id = str(session_record.get("loginId") or "")
            wp_user_id = int(session_record.get("wpUserId") or 0)

            if not rpc_session or not login_id:
                raise RuntimeError("Runtime login watcher could not access the app-server session.")

            notification = rpc_session.wait_for_notification(
                lambda message: is_login_completed_notification(message, login_id),
                timeout=LOGIN_TIMEOUT,
            )
            params = notification.get("params")
            if not isinstance(params, dict):
                raise RuntimeError("Login completion notification was malformed.")

            with self._user_lock(wp_user_id), self._lock:
                current = self._login_sessions.get(auth_session_id)
                if not current or current.get("status") != "pending":
                    return
                current["updatedAt"] = now_timestamp()
                if params.get("success") is True:
                    current["status"] = "completed"
                    current["error"] = None
                    self._remove_session_record(Path(current["codexHome"]))
                else:
                    current["status"] = "error"
                    current["error"] = optional_string(params.get("error")) or "Device-code login failed."
        except Exception as exc:
            with self._user_lock(wp_user_id), self._lock:
                current = self._login_sessions.get(auth_session_id)
                if current and current.get("status") == "pending":
                    current["status"] = "error"
                    current["error"] = str(exc)
                    current["updatedAt"] = now_timestamp()
        finally:
            if rpc_session is not None:
                rpc_session.close()
            with self._user_lock(wp_user_id), self._lock:
                current = self._login_sessions.get(auth_session_id)
                if current:
                    current.pop("_rpc", None)

    def _find_active_login_session(self, wp_user_id: int) -> dict[str, Any] | None:
        for session in self._login_sessions.values():
            if session.get("wpUserId") == wp_user_id and session.get("status") == "pending":
                return session
        return None

    def _public_login_payload(self, session: dict[str, Any]) -> dict[str, Any]:
        return {
            "authSessionId": session["authSessionId"],
            "verificationUrl": session["verificationUrl"],
            "userCode": session["userCode"],
            "status": session["status"],
            "error": session["error"],
        }


def is_login_completed_notification(message: dict[str, Any], login_id: str) -> bool:
    if "account/login/completed" != message.get("method"):
        return False
    params = message.get("params")
    return isinstance(params, dict) and params.get("loginId") == login_id


def notification_matches_turn(message: dict[str, Any], turn_id: str) -> bool:
    method = message.get("method")
    params = message.get("params")
    if not isinstance(params, dict):
        return False

    direct_turn_id = params.get("turnId")
    if isinstance(direct_turn_id, str):
        return direct_turn_id == turn_id

    turn = params.get("turn")
    if isinstance(turn, dict) and isinstance(turn.get("id"), str):
        return turn["id"] == turn_id

    return "turn/completed" == method


def require_completed_turn(turn: Any) -> dict[str, Any]:
    status = turn.get("status") if isinstance(turn, dict) else None
    error = turn.get("error") if isinstance(turn, dict) else None
    if status == "completed" and not error:
        return turn

    message = optional_string(error.get("message")) if isinstance(error, dict) else optional_string(error)
    interrupted = status == "interrupted"
    raise HttpError(
        "generation_interrupted" if interrupted else "generation_failed",
        message or ("Codex generation was interrupted." if interrupted else "Codex generation did not complete successfully."),
        HTTPStatus.CONFLICT if interrupted else HTTPStatus.BAD_GATEWAY,
        data={"turnStatus": status if isinstance(status, str) and status in {"completed", "failed", "interrupted", "inProgress"} else "unknown"},
    )


def notification_is_image_item(message: dict[str, Any], turn_id: str | None = None) -> bool:
    if "item/completed" != message.get("method"):
        return False

    params = message.get("params")
    if not isinstance(params, dict):
        return False
    if turn_id is not None and isinstance(params.get("turnId"), str) and params["turnId"] != turn_id:
        return False

    item = params.get("item")
    return isinstance(item, dict) and item.get("type") in {"imageGeneration", "image_generation_call"}


def extract_image_item(message: dict[str, Any]) -> dict[str, Any] | None:
    if "item/completed" != message.get("method"):
        return None

    params = message.get("params")
    if not isinstance(params, dict):
        return None

    return normalize_image_item(params.get("item"))


def normalize_image_item(item: Any) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None

    if item.get("type") not in {"imageGeneration", "image_generation_call"}:
        return None
    if item.get("status") == "failed":
        return None

    image_base64 = optional_string(item.get("result"))
    if not image_base64:
        return None

    normalized = {
        "imageBase64": image_base64,
        "mimeType": "image/png",
    }

    revised_prompt = optional_string(item.get("revisedPrompt"))
    if revised_prompt:
        normalized["revisedPrompt"] = revised_prompt

    saved_path = optional_string(item.get("savedPath"))
    if saved_path:
        normalized["artifacts"] = {"savedPath": saved_path}

    runtime_model = optional_string(item.get("runtimeModel")) or optional_string(item.get("model"))
    if runtime_model:
        normalized["runtimeModel"] = runtime_model

    return normalized


def normalize_image_failure(item: Any) -> HttpError | None:
    if not isinstance(item, dict) or item.get("type") not in {"imageGeneration", "image_generation_call"}:
        return None
    failure = item.get("failure")
    if isinstance(failure, dict) and failure.get("type") == "usageLimitExceeded":
        limit_id = (optional_string(failure.get("limitId")) or "")[:128]
        resets_at = failure.get("resetsAt")
        if isinstance(resets_at, bool) or not isinstance(resets_at, int) or not -(2**63) <= resets_at < 2**63:
            resets_at = None
        message = "Codex image generation quota exceeded."
        if resets_at is not None:
            message += f" The quota resets at Unix timestamp {resets_at}."
        return HttpError(
            "image_generation_usage_limit_exceeded",
            message,
            HTTPStatus.TOO_MANY_REQUESTS,
            data={"type": "usageLimitExceeded", "limitId": limit_id, "resetsAt": resets_at},
        )
    if item.get("status") == "failed":
        return HttpError(
            "image_generation_failed",
            "Codex image generation failed without returning image data.",
            HTTPStatus.BAD_GATEWAY,
        )
    return None


def build_image_generation_prompt(prompt: str) -> str:
    return (
        "Generate an image using the image_gen.imagegen tool. "
        "Do not reply with text-only commentary. "
        "Use this exact image prompt:\n\n"
        f"{prompt}"
    )


def build_image_edit_prompt(prompt: str) -> str:
    return (
        "Edit the single attached reference image using the image_gen.imagegen tool. "
        "Use the edit operation for this reference image and set num_last_images_to_include to 1. "
        "Do not generate a new image or reply with text-only commentary. "
        "Use this exact image edit prompt:\n\n"
        f"{prompt}"
    )


def extract_turn_token_usage(token_usage: Any) -> dict[str, int]:
    """Maps a Codex ``thread/tokenUsage/updated`` payload to the sidecar usage
    contract.

    Prefers ``total`` for the fresh single-turn thread, including every model
    response and tool continuation. Falls back to ``last`` on older payloads. Surfaces the
    raw Codex counts the PHP model needs — input, output, and reasoning output
    tokens — defaulting to zero when usage is absent so the response shape stays
    stable.
    """
    bucket: dict[str, Any] = {}
    if isinstance(token_usage, dict):
        candidate = token_usage.get("total")
        if not isinstance(candidate, dict):
            candidate = token_usage.get("last")
        if isinstance(candidate, dict):
            bucket = candidate

    def _non_negative_int(value: Any) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            return 0
        return value if value >= 0 else 0

    return {
        "inputTokens": _non_negative_int(bucket.get("inputTokens")),
        "outputTokens": _non_negative_int(bucket.get("outputTokens")),
        "reasoningOutputTokens": _non_negative_int(bucket.get("reasoningOutputTokens")),
    }


def optional_string(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def require_string(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise RuntimeError(f"{field_name} is required.")
    return value.strip()


def normalize_text_input_images(value: Any) -> list[dict[str, Any]]:
    if value is None:
        return []

    if not isinstance(value, list):
        raise RuntimeError("inputImages must be a list.")

    images: list[dict[str, Any]] = []
    for index, image in enumerate(value):
        if not isinstance(image, dict):
            raise RuntimeError(f"inputImages[{index}] must be an object.")

        url = optional_string(image.get("url"))
        if not url:
            raise RuntimeError(f"inputImages[{index}].url is required.")

        item: dict[str, Any] = {"type": "image", "url": url}
        detail = optional_string(image.get("detail"))
        if detail:
            item["detail"] = detail
        images.append(item)

    return images


def _invalid_workspace_request(message: str) -> HttpError:
    return HttpError("invalid_request", message, HTTPStatus.BAD_REQUEST)


def _require_workspace_int(value: Any, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise _invalid_workspace_request(f"{field_name} must be an integer.")
    return value


def normalize_workspace_request(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise _invalid_workspace_request("The Workspace request must be a JSON object.")

    version = payload.get("contractVersion")
    if isinstance(version, bool) or version != WORKSPACE_CONTRACT_VERSION:
        raise _invalid_workspace_request("Unsupported Workspace contract version.")

    session_revision = optional_string(payload.get("sessionRevision"))
    if not session_revision:
        raise _invalid_workspace_request("sessionRevision is required.")

    scope = optional_string(payload.get("scope"))
    if scope not in WORKSPACE_SCOPES:
        raise _invalid_workspace_request("scope is invalid.")

    output_policy = optional_string(payload.get("outputPolicy"))
    if output_policy not in WORKSPACE_OUTPUT_POLICIES:
        raise _invalid_workspace_request("outputPolicy is invalid.")

    max_output_tokens: int | None = None
    if output_policy == "required":
        if "maxOutputTokens" not in payload:
            raise _invalid_workspace_request("maxOutputTokens is required for the required policy.")
        max_output_tokens = _require_workspace_int(payload.get("maxOutputTokens"), "maxOutputTokens")
        if max_output_tokens <= 0 or max_output_tokens > WORKSPACE_MAX_OUTPUT_TOKENS:
            raise _invalid_workspace_request("maxOutputTokens is out of range.")
    elif "maxOutputTokens" in payload:
        raise _invalid_workspace_request("maxOutputTokens is not allowed for the model_default policy.")

    timeout_ms = _require_workspace_int(payload.get("timeoutMs"), "timeoutMs")
    if timeout_ms <= 0 or timeout_ms > WORKSPACE_MAX_TIMEOUT_MS:
        raise _invalid_workspace_request("timeoutMs is out of range.")

    model = optional_string(payload.get("model"))
    if not model:
        raise _invalid_workspace_request("model is required.")

    raw_input = payload.get("input")
    input_text = raw_input if isinstance(raw_input, str) and raw_input.strip() else None
    try:
        input_images = normalize_text_input_images(payload.get("inputImages"))
    except RuntimeError as exc:
        raise _invalid_workspace_request(str(exc)) from None
    if not input_text and not input_images:
        raise _invalid_workspace_request("input is required.")

    response_format = payload.get("responseFormat")
    if response_format is not None:
        if not isinstance(response_format, dict) or response_format.get("type") not in {"json_object", "json_schema"}:
            raise _invalid_workspace_request("responseFormat is invalid.")
        if response_format.get("type") == "json_schema" and not isinstance(response_format.get("schema"), dict):
            raise _invalid_workspace_request("responseFormat.schema is required.")
        # General chat has no tools, so it never carries a decision schema.
        if scope == "general":
            raise _invalid_workspace_request("General Workspace turns cannot request structured output.")

    request_id = optional_string(payload.get("requestId")) or str(uuid.uuid4())
    if len(request_id) > 128:
        raise _invalid_workspace_request("requestId is too long.")

    return {
        "contractVersion": WORKSPACE_CONTRACT_VERSION,
        "sessionRevision": session_revision,
        "scope": scope,
        "outputPolicy": output_policy,
        "maxOutputTokens": max_output_tokens,
        "timeoutMs": timeout_ms,
        "model": model,
        "inputText": input_text,
        "inputImages": input_images,
        "systemInstruction": optional_string(payload.get("systemInstruction")),
        "reasoningEffort": optional_string(payload.get("reasoningEffort")),
        "responseFormat": response_format,
        "requestId": request_id,
    }


def _invalid_image_edit_request(message: str = "The image edit request is invalid.") -> HttpError:
    return HttpError("invalid_request", message, HTTPStatus.BAD_REQUEST)


def _image_edit_reference_error(exc: image_edit.ImageEditError) -> HttpError:
    if exc.code == "request_too_large":
        return HttpError("request_too_large", "The reference image exceeds the allowed limits.", HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
    if exc.code == "image_edit_unavailable":
        return HttpError("image_edit_unavailable", "Codex image editing is not available for this account.", HTTPStatus.CONFLICT)
    if exc.code == "invalid_reference":
        return HttpError("invalid_reference", "The reference image is invalid.", HTTPStatus.BAD_REQUEST)
    return HttpError("image_edit_failed", "The Codex image edit did not complete.", HTTPStatus.BAD_GATEWAY)


def normalize_image_edit_request(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise _invalid_image_edit_request()
    allowed = {
        "contractVersion",
        "requestId",
        "wpUserId",
        "sessionRevision",
        "prompt",
        "systemInstruction",
        "reference",
    }
    if set(payload) - allowed:
        raise _invalid_image_edit_request("Unexpected image edit request field.")
    version = payload.get("contractVersion")
    if isinstance(version, bool) or version != IMAGE_EDIT_CONTRACT_VERSION:
        raise _invalid_image_edit_request("Unsupported image edit contract version.")
    request_id = payload.get("requestId")
    if not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 128:
        raise _invalid_image_edit_request("requestId is required.")
    session_revision = payload.get("sessionRevision")
    if (
        not isinstance(session_revision, str)
        or not session_revision.strip()
        or len(session_revision) > 256
    ):
        raise _invalid_image_edit_request("sessionRevision is required.")
    prompt = payload.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt.encode("utf-8")) > 65536:
        raise _invalid_image_edit_request("prompt is required.")
    system_instruction = payload.get("systemInstruction")
    if system_instruction is not None:
        if not isinstance(system_instruction, str) or len(system_instruction.encode("utf-8")) > 65536:
            raise _invalid_image_edit_request("systemInstruction is invalid.")
        if not system_instruction.strip():
            system_instruction = None
    if "reference" not in payload:
        raise _invalid_image_edit_request("reference is required.")
    try:
        reference = image_edit.validate_reference_payload(payload.get("reference"))
    except image_edit.ImageEditError as exc:
        raise _image_edit_reference_error(exc) from None
    return {
        "contractVersion": IMAGE_EDIT_CONTRACT_VERSION,
        "requestId": request_id.strip(),
        "sessionRevision": session_revision.strip(),
        "prompt": prompt.strip(),
        "systemInstruction": system_instruction.strip() if isinstance(system_instruction, str) else None,
        "reference": {
            "mimeType": reference["mimeType"],
            "dataBase64": reference["dataBase64"],
            "sha256": reference["sha256"],
        },
    }


def _reject_duplicate_object_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key.")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> None:
    raise ValueError("Non-finite values are not valid JSON.")


def _validate_json_depth(value: Any, depth: int = 0) -> None:
    if depth > 32:
        raise ValueError("JSON nesting is too deep.")
    if isinstance(value, dict):
        for child in value.values():
            _validate_json_depth(child, depth + 1)
    elif isinstance(value, list):
        for child in value:
            _validate_json_depth(child, depth + 1)


def parse_strict_workspace_json(raw: str, *, max_bytes: int) -> Any:
    if len(raw.encode("utf-8")) > max_bytes:
        raise ValueError("JSON value is too large.")
    parsed = json.loads(
        raw,
        parse_constant=_reject_json_constant,
        object_pairs_hook=_reject_duplicate_object_pairs,
    )
    _validate_json_depth(parsed)
    return parsed


def is_decision_schema(schema: Any) -> bool:
    if not isinstance(schema, dict):
        return False
    properties = schema.get("properties")
    return isinstance(properties, dict) and all(key in properties for key in ("name", "arguments", "text"))


def workspace_notification_matches(message: Any, thread_id: str, turn_id: str) -> bool:
    if not isinstance(message, dict):
        return False
    params = message.get("params")
    if not isinstance(params, dict):
        return False
    message_thread = params.get("threadId")
    if isinstance(message_thread, str) and message_thread != thread_id:
        return False
    direct_turn = params.get("turnId")
    if isinstance(direct_turn, str):
        return direct_turn == turn_id
    turn = params.get("turn")
    if isinstance(turn, dict) and isinstance(turn.get("id"), str):
        return turn["id"] == turn_id
    return False


def workspace_final_agent_message(item: Any) -> tuple[str, str] | None:
    if not isinstance(item, dict) or item.get("type") != "agentMessage":
        return None
    for flag in ("hidden", "suppressed", "isHidden", "isSuppressed"):
        if item.get(flag) is True:
            return None
    phase = item.get("phase")
    if isinstance(phase, str) and phase.strip():
        normalized_phase = re.sub(r"[^a-z0-9]", "", phase.lower())
        if normalized_phase not in {"final", "finalanswer"}:
            return None
    text = item.get("text")
    if not isinstance(text, str) or not text.strip():
        return None
    if len(text.encode("utf-8")) > WORKSPACE_MAX_OUTPUT_BYTES:
        raise HttpError(
            "request_too_large",
            "The Codex Workspace reply exceeded the 256 KiB byte limit.",
            HTTPStatus.BAD_GATEWAY,
        )
    item_id = optional_string(item.get("id"))
    if not item_id:
        raise HttpError(
            "workspace_generation_failed",
            "Codex returned a final Workspace message without an identifier.",
            HTTPStatus.BAD_GATEWAY,
        )
    return item_id, text


def collect_workspace_reply(
    session: Any,
    thread_id: str,
    turn_id: str,
    deadline: float,
    usage_out: dict[str, Any] | None = None,
) -> str:
    final_items: dict[str, str] = {}

    def collect_item(item: Any) -> None:
        if not isinstance(item, dict):
            return
        item_type = item.get("type")
        if item_type == "agentMessage":
            parsed = workspace_final_agent_message(item)
            if parsed is None:
                return
            item_id, text = parsed
            if item_id in final_items:
                if final_items[item_id] != text:
                    raise HttpError(
                        "workspace_generation_failed",
                        "Codex returned conflicting copies of a Workspace message.",
                        HTTPStatus.BAD_GATEWAY,
                    )
                return
            if final_items:
                raise HttpError(
                    "workspace_generation_failed",
                    "Codex returned more than one final Workspace message.",
                    HTTPStatus.BAD_GATEWAY,
                )
            final_items[item_id] = text
            return
        if item_type in WORKSPACE_ALLOWED_ITEM_TYPES:
            return
        raise HttpError(
            "workspace_generation_failed",
            "Codex returned an unexpected event during a Workspace turn.",
            HTTPStatus.BAD_GATEWAY,
        )

    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Workspace turn timed out.")
        notification = session.wait_for_notification(
            lambda message: workspace_notification_matches(message, thread_id, turn_id),
            timeout=remaining,
        )
        if time.monotonic() >= deadline:
            raise TimeoutError("Workspace turn timed out.")
        method = notification.get("method")
        params = notification.get("params")
        if not isinstance(params, dict):
            continue
        if method == "item/agentMessage/delta":
            continue
        if method == "thread/tokenUsage/updated":
            if usage_out is not None and isinstance(params.get("tokenUsage"), dict):
                usage_out["tokenUsage"] = params["tokenUsage"]
            continue
        if method in {"item/started", "item/updated", "item/completed"}:
            item = params.get("item")
            if isinstance(item, dict) and item.get("type") not in WORKSPACE_ALLOWED_ITEM_TYPES:
                raise HttpError(
                    "workspace_generation_failed",
                    "Codex returned an unexpected event during a Workspace turn.",
                    HTTPStatus.BAD_GATEWAY,
                )
            if method == "item/completed":
                collect_item(item)
            continue
        if method != "turn/completed":
            continue
        turn = require_completed_turn(params.get("turn"))
        if turn.get("id") != turn_id:
            raise HttpError(
                "workspace_generation_failed",
                "Codex completed a different turn than the submitted Workspace turn.",
                HTTPStatus.BAD_GATEWAY,
            )
        items = turn.get("items")
        if isinstance(items, list):
            for item in items:
                collect_item(item)
        break

    if len(final_items) != 1:
        raise HttpError(
            "workspace_generation_failed",
            "Codex completed the Workspace turn without one final assistant message.",
            HTTPStatus.BAD_GATEWAY,
        )
    return next(iter(final_items.values()))


def require_user_id(value: Any, field_name: str) -> int:
    if isinstance(value, str) and value.isdigit():
        return int(value)
    if isinstance(value, int) and value > 0:
        return value
    raise RuntimeError(f"{field_name} must be a positive integer.")


def require_nested_string(payload: Any, *path: str) -> str:
    current = payload
    for segment in path:
        if not isinstance(current, dict):
            raise RuntimeError(f"Missing {'.'.join(path)} in response payload.")
        current = current.get(segment)
    if not isinstance(current, str) or not current:
        raise RuntimeError(f"Missing {'.'.join(path)} in response payload.")
    return current


def clear_auth_json(codex_home: Path) -> None:
    path = auth_file_path(codex_home)
    if path.exists():
        path.unlink()


def normalize_account_payload(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {
            "authMode": None,
            "email": None,
            "planType": None,
            "type": None,
        }

    account = payload.get("account")
    if not isinstance(account, dict):
        return {
            "authMode": None,
            "email": None,
            "planType": None,
            "type": None,
        }

    account_type = optional_string(account.get("type"))
    email = optional_string(account.get("email"))
    plan_type = optional_string(account.get("planType"))

    return {
        "authMode": account_type,
        "email": email,
        "planType": plan_type,
        "type": account_type,
    }


def normalize_rate_limits_payload(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {}
    rate_limits = payload.get("rateLimits")
    return rate_limits if isinstance(rate_limits, dict) else payload


def normalize_models_payload(payload: Any) -> list[dict[str, Any]]:
    if not isinstance(payload, dict):
        return []
    data = payload.get("data")
    return data if isinstance(data, list) else []


def normalize_capabilities_payload(payload: Any) -> dict[str, bool]:
    return {
        "imageGeneration": bool(payload.get("imageGeneration")) if isinstance(payload, dict) else False,
        "namespaceTools": bool(payload.get("namespaceTools")) if isinstance(payload, dict) else False,
        "webSearch": bool(payload.get("webSearch")) if isinstance(payload, dict) else False,
    }


def select_default_model(payload: Any) -> str | None:
    models = normalize_models_payload(payload)
    for model in models:
        if isinstance(model, dict) and model.get("isDefault") and isinstance(model.get("model"), str):
            return model["model"]
    if models and isinstance(models[0], dict) and isinstance(models[0].get("model"), str):
        return models[0]["model"]
    return None


STATE = RuntimeState()


class RuntimeHandler(BaseHTTPRequestHandler):
    server_version = "CodexWPSidecar/2.1.5"

    def do_GET(self) -> None:  # noqa: N802
        self._dispatch()

    def do_POST(self) -> None:  # noqa: N802
        self._dispatch()

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A003
        return

    PRIVATE_RESPONSE_PATHS = frozenset({"/v1/responses/workspace", "/v1/responses/image/edit"})
    PRIVATE_ERROR_MESSAGES = {
        "forbidden": "The Codex sidecar only accepts local connections.",
        "unauthorized": "The Codex sidecar rejected the shared bearer token.",
        "auth_required": "No stored Codex authentication is available for this WordPress user.",
        "session_revision_mismatch": "The Codex account binding changed. Refresh the connection and try again.",
        "workspace_unavailable": "Codex Workspace is not available for this account or model.",
        "image_edit_unavailable": "Codex image editing is not available for this account.",
        "invalid_request": "The Codex Workspace request is invalid.",
        "invalid_json_output": "The Codex Workspace response was not valid JSON.",
        "invalid_reference": "The reference image is invalid.",
        "request_too_large": "The Codex request exceeded the allowed size.",
        "request_timeout": "The Codex request timed out.",
        "image_edit_failed": "The Codex image edit did not complete.",
        "workspace_generation_failed": "The Codex Workspace request did not complete.",
        "runtime_error": "The Codex runtime request failed.",
        "runtime_policy_rejected": "The Codex runtime policy was not confirmed.",
    }

    @classmethod
    def _private_error_message(cls, code: str, default: str) -> str:
        return cls.PRIVATE_ERROR_MESSAGES.get(code, default)

    def _dispatch(self) -> None:
        parsed = urlparse(self.path)
        private_path = parsed.path in self.PRIVATE_RESPONSE_PATHS
        try:
            if "GET" == self.command and parsed.path in {"/ping", "/healthz"}:
                self._json_response({"ok": True, **_server_identity(), "codexBin": CODEX_BIN})
                return

            self._ensure_local_client()
            self._ensure_authorized()

            if "GET" == self.command and "/v1/diagnostics" == parsed.path:
                self._json_response(run_diagnostics())
                return

            if "POST" == self.command and "/v1/login/start" == parsed.path:
                payload = self._read_json_body()
                wp_user_id = require_user_id(payload.get("wpUserId"), "wpUserId")
                self._json_response(STATE.start_login(wp_user_id))
                return

            if "GET" == self.command and "/v1/login/status" == parsed.path:
                query = parse_qs(parsed.query)
                wp_user_id = require_user_id(query.get("wpUserId", [None])[0], "wpUserId")
                auth_session_id = require_string(query.get("authSessionId", [None])[0], "authSessionId")
                payload, status = STATE.login_status(wp_user_id, auth_session_id)
                self._json_response(payload, status=status)
                return

            if "GET" == self.command and "/v1/account/snapshot" == parsed.path:
                query = parse_qs(parsed.query)
                wp_user_id = require_user_id(query.get("wpUserId", [None])[0], "wpUserId")
                self._json_response(STATE.account_snapshot(wp_user_id))
                return

            if "POST" == self.command and "/v1/responses/text" == parsed.path:
                payload = self._read_json_body()
                wp_user_id = require_user_id(payload.get("wpUserId"), "wpUserId")
                self._json_response(STATE.generate_text(wp_user_id, payload))
                return

            if "POST" == self.command and "/v1/responses/workspace" == parsed.path:
                payload = self._read_private_json_body(WORKSPACE_MAX_REQUEST_BYTES)
                wp_user_id = require_user_id(payload.get("wpUserId"), "wpUserId")
                self._json_response(STATE.generate_workspace(wp_user_id, payload))
                return

            if "POST" == self.command and "/v1/responses/image/edit" == parsed.path:
                payload = self._read_private_json_body(image_edit.MAX_REQUEST_BYTES)
                wp_user_id = require_user_id(payload.get("wpUserId"), "wpUserId")
                result = STATE.edit_image(wp_user_id, payload)
                self._json_response(result, max_bytes=image_edit.MAX_RESPONSE_BYTES)
                return

            if "POST" == self.command and "/v1/responses/image" == parsed.path:
                payload = self._read_json_body()
                wp_user_id = require_user_id(payload.get("wpUserId"), "wpUserId")
                self._json_response(STATE.generate_image(wp_user_id, payload))
                return

            if "POST" == self.command and "/v1/session/clear" == parsed.path:
                payload = self._read_json_body()
                wp_user_id = require_user_id(payload.get("wpUserId"), "wpUserId")
                STATE.clear_session(wp_user_id)
                self._json_response({"ok": True})
                return

            self._json_error("not_found", "Runtime route not found.", HTTPStatus.NOT_FOUND)
        except HttpError as exc:
            code = exc.code if not private_path or exc.code in self.PRIVATE_ERROR_MESSAGES else "runtime_error"
            message = str(exc) if not private_path else self._private_error_message(code, "The Codex request failed.")
            data = None if private_path else exc.data
            self._json_error(code, message, exc.status, data=data)
        except TimeoutError as exc:
            message = str(exc) if not private_path else self._private_error_message("request_timeout", "The Codex request timed out.")
            self._json_error("request_timeout", message, HTTPStatus.GATEWAY_TIMEOUT)
        except JsonRpcError as exc:
            message = str(exc) if not private_path else self._private_error_message("runtime_error", "The Codex runtime request failed.")
            self._json_error(
                "runtime_error", message, HTTPStatus.BAD_GATEWAY,
                data=None if private_path else ({"rpcCode": exc.code} if exc.code is not None else None),
            )
        except Exception as exc:
            message = str(exc) if not private_path else self._private_error_message("runtime_error", "The Codex runtime request failed.")
            self._json_error("runtime_error", message, HTTPStatus.BAD_GATEWAY)

    def _ensure_local_client(self) -> None:
        client_host = (self.client_address[0] or "").strip()
        if client_host not in {"127.0.0.1", "::1"}:
            raise HttpError(
                "forbidden",
                "The Codex sidecar only accepts local connections.",
                HTTPStatus.FORBIDDEN,
            )

    def _ensure_authorized(self) -> None:
        if not AUTH_TOKEN:
            raise HttpError(
                "unauthorized",
                "The Codex sidecar bearer token is not configured.",
                HTTPStatus.UNAUTHORIZED,
            )

        header = self.headers.get("authorization", "")
        if not header.startswith("Bearer "):
            raise HttpError("unauthorized", "Missing bearer token.", HTTPStatus.UNAUTHORIZED)

        supplied = header[7:]
        if not hmac.compare_digest(supplied, AUTH_TOKEN):
            raise HttpError("unauthorized", "Invalid bearer token.", HTTPStatus.UNAUTHORIZED)

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("content-length", "0") or "0")
        raw = self.rfile.read(length) if length else b""
        if not raw:
            return {}
        payload = json.loads(raw.decode("utf-8"))
        if not isinstance(payload, dict):
            raise RuntimeError("Request body must be a JSON object.")
        return payload

    def _read_private_json_body(self, max_bytes: int) -> dict[str, Any]:
        if self.headers.get("transfer-encoding"):
            raise HttpError("invalid_request", "The Codex request body length is ambiguous.", HTTPStatus.BAD_REQUEST)
        lengths = self.headers.get_all("content-length") or []
        if len(lengths) != 1:
            raise HttpError("invalid_request", "The Codex request body length is required.", HTTPStatus.BAD_REQUEST)
        raw_length = str(lengths[0]).strip()
        if not raw_length.isdigit():
            raise HttpError("invalid_request", "The Codex request body length is invalid.", HTTPStatus.BAD_REQUEST)
        length = int(raw_length)
        if length <= 0:
            raise HttpError("invalid_request", "The Codex request body is required.", HTTPStatus.BAD_REQUEST)
        if length > max_bytes:
            raise HttpError(
                "request_too_large",
                "The Codex request exceeded the allowed size.",
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
            )
        raw = self.rfile.read(length)
        if len(raw) != length:
            raise HttpError("invalid_request", "The Codex request body was incomplete.", HTTPStatus.BAD_REQUEST)
        try:
            payload = parse_strict_workspace_json(raw.decode("utf-8"), max_bytes=max_bytes)
        except (ValueError, UnicodeDecodeError):
            raise HttpError("invalid_request", "The Codex request body is not valid JSON.", HTTPStatus.BAD_REQUEST) from None
        if not isinstance(payload, dict):
            raise HttpError("invalid_request", "The Codex request body must be a JSON object.", HTTPStatus.BAD_REQUEST)
        return payload

    def _json_response(self, payload: dict[str, Any], status: int = HTTPStatus.OK, *, max_bytes: int | None = None) -> None:
        encoded = json.dumps(payload, indent=2).encode("utf-8")
        if max_bytes is not None and len(encoded) > max_bytes:
            raise HttpError(
                "image_edit_failed",
                "The Codex image edit response exceeded the allowed size.",
                HTTPStatus.BAD_GATEWAY,
            )
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def _json_error(self, code: str, message: str, status: int, *, data: dict[str, Any] | None = None) -> None:
        error: dict[str, Any] = {"code": code, "message": message}
        if data is not None:
            error["data"] = data
        self._json_response({"error": error}, status=status)


def main() -> None:
    ensure_storage_root()
    server = ThreadingHTTPServer((HOST, PORT), RuntimeHandler)
    server.serve_forever()


if __name__ == "__main__":
    main()
