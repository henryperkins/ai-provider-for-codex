from __future__ import annotations

import collections
import hmac
import io
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Literal
from urllib.parse import parse_qs, urlparse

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


def write_generation_catalog(home: Path, path: Path, *, binary: str, bundled: bool, timeout: float) -> frozenset[str]:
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
            # Codex 0.179.0 selects these from ModelInfo. The legacy
            # stable_environment_tools and tool_search switches are no-ops.
            model["apply_patch_tool_type"] = None
            model["supports_search_tool"] = False
            # A model can opt into messaging and new tools even with the
            # corresponding global feature off. This service has no UI for them.
            model["experimental_supported_tools"] = []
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
    def __init__(self, codex_home: Path, *, catalog: Literal["generation", "diagnostic"] | None = None) -> None:
        self._codex_home = codex_home
        self._catalog = catalog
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
                    "version": "2.1.4",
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
                str(error.get("message") or f"{method} failed."),
                code=error.get("code") if isinstance(error.get("code"), int) else None,
                data=error.get("data"),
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
        if tail:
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
                if text:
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
    return {"service": "codex-wp-sidecar", "version": "2.1.4"}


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


def now_timestamp() -> int:
    return int(time.time())


@contextmanager
def app_server_session(codex_home: Path, *, generation: bool = False) -> Any:
    session = JsonRpcSession(codex_home, catalog="generation" if generation else None)
    try:
        session.start()
        yield session
    finally:
        session.close()


class RuntimeState:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._login_sessions: dict[str, dict[str, Any]] = {}

    def start_login(self, wp_user_id: int) -> dict[str, Any]:
        with self._lock:
            existing = self._find_active_login_session(wp_user_id)
            if existing is not None:
                return self._public_login_payload(existing)

            auth_session_id = f"auth_{uuid.uuid4().hex[:20]}"
            codex_home = user_codex_home(wp_user_id)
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
        if not auth_file_path(codex_home).is_file():
            raise HttpError(
                "auth_required",
                "No stored ChatGPT or Codex auth is available for this WordPress user.",
                HTTPStatus.CONFLICT,
            )

        with app_server_session(codex_home) as session:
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

        return {
            "account": account_payload,
            "authStored": auth_file_path(codex_home).is_file(),
            "capabilities": normalize_capabilities_payload(capabilities),
            "defaultModel": select_default_model(models),
            "models": normalize_models_payload(models),
            "rateLimits": normalize_rate_limits_payload(rate_limits),
        }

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

    def clear_session(self, wp_user_id: int) -> None:
        clear_auth_json(user_codex_home(wp_user_id))

    def _watch_login_completion(self, auth_session_id: str) -> None:
        session_record: dict[str, Any] | None = None
        rpc_session: JsonRpcSession | None = None
        login_id = ""

        try:
            with self._lock:
                session_record = self._login_sessions.get(auth_session_id)
                if not session_record:
                    return
                rpc_session = session_record.get("_rpc")
                login_id = str(session_record.get("loginId") or "")

            if not rpc_session or not login_id:
                raise RuntimeError("Runtime login watcher could not access the app-server session.")

            notification = rpc_session.wait_for_notification(
                lambda message: is_login_completed_notification(message, login_id),
                timeout=LOGIN_TIMEOUT,
            )
            params = notification.get("params")
            if not isinstance(params, dict):
                raise RuntimeError("Login completion notification was malformed.")

            with self._lock:
                current = self._login_sessions.get(auth_session_id)
                if not current:
                    return
                current["updatedAt"] = now_timestamp()
                if params.get("success") is True:
                    current["status"] = "completed"
                    current["error"] = None
                else:
                    current["status"] = "error"
                    current["error"] = optional_string(params.get("error")) or "Device-code login failed."
        except Exception as exc:
            with self._lock:
                current = self._login_sessions.get(auth_session_id)
                if current:
                    current["status"] = "error"
                    current["error"] = str(exc)
                    current["updatedAt"] = now_timestamp()
        finally:
            if rpc_session is not None:
                rpc_session.close()
            with self._lock:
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
    server_version = "CodexWPSidecar/2.1.4"

    def do_GET(self) -> None:  # noqa: N802
        self._dispatch()

    def do_POST(self) -> None:  # noqa: N802
        self._dispatch()

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A003
        return

    def _dispatch(self) -> None:
        try:
            parsed = urlparse(self.path)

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
            self._json_error(exc.code, str(exc), exc.status, data=exc.data)
        except TimeoutError as exc:
            self._json_error("request_timeout", str(exc), HTTPStatus.GATEWAY_TIMEOUT)
        except JsonRpcError as exc:
            self._json_error(
                "runtime_error", str(exc), HTTPStatus.BAD_GATEWAY,
                data={"rpcCode": exc.code} if exc.code is not None else None,
            )
        except Exception as exc:
            self._json_error("runtime_error", str(exc), HTTPStatus.BAD_GATEWAY)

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

    def _json_response(self, payload: dict[str, Any], status: int = HTTPStatus.OK) -> None:
        encoded = json.dumps(payload, indent=2).encode("utf-8")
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
