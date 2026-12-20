#!/usr/bin/env python3
"""Replay the two official Codex SDKs against the offline probe's inert HTTPS mock."""
import base64
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tarfile
import zipfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import interfaces  # noqa: E402
import probe  # noqa: E402


def unpack(version):
    """Only the pinned archives enter the container. Never run an installer."""
    lock = json.loads((HERE / "sdk-lock.json").read_text())
    if version != lock["version"]:
        raise ValueError("The SDKs require their matching CLI version")
    target = Path("/sdk")
    for name, (_, expected) in lock["packages"].items():
        path = Path("/packages") / name
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError(f"Invalid SDK package: {name}")
        if name.endswith(".whl"):
            with zipfile.ZipFile(path) as archive:
                archive.extractall(target)
        else:
            with tarfile.open(path) as archive:
                for file in ("package/package.json", "package/dist/index.js"):
                    (target / file).parent.mkdir(parents=True, exist_ok=True)
                    (target / file).write_bytes(archive.extractfile(file).read())
    sys.path.insert(0, str(target))


def python_client(home, version):
    from openai_codex.client import CodexClient, CodexConfig, SDK_VERSION, V2ThreadStartParams, V2TurnStartParams

    class ObservedClient(CodexClient):
        def _request_raw(self, method, params=None):
            response = super()._request_raw(method, params)
            if method == "thread/start":
                # Check the actual echo before the SDK discards any experimental fields.
                probe.main.require_generation_policy(response)
                self.policy = probe.main.thread_policy_echo(response)
            return response

    config = CodexConfig(launch_args_override=tuple(probe.main.codex_app_server_command()),
                         env=probe.main.codex_process_environment(home), cwd="/home/fixture")
    with ObservedClient(config) as client:
        client.initialize()
        if SDK_VERSION != version or client._runtime_version != version:
            raise ValueError("Python SDK and actual runtime version disagree")
        params = probe.main.generation_thread_params()
        params.update(model=probe.DIRECT_MODEL, dynamicTools=[interfaces.FUNCTION])
        thread = client.thread_start(params)
        typed = thread.model_dump(by_alias=True, mode="json")
        turn = client.turn_start(thread.thread.id, [
            {"type": "text", "text": "Respond with text only."},
            {"type": "image", "url": interfaces.IMAGE},
        ], params=interfaces.LIMITS)
        result = client.wait_for_turn_completed(turn.turn.id)
        if result.turn.status.value != "completed":
            raise ValueError("The SDK turn did not complete")
        return {
            "version": SDK_VERSION, "input": "image", "status": result.turn.status.value,
            "raw_policy": client.policy, "typed_policy": probe.main.thread_policy_echo(typed),
            "typed_thread_has_environments": "environments" in typed["thread"],
            "typed_policy_mismatch": probe.main.generation_policy_mismatch(typed),
            "added_turn_fields": interfaces.LIMITS, "added_tool": interfaces.TOOL,
            "typed_fields": {t.__name__: sorted(f.alias or k for k, f in t.model_fields.items())
                             for t in (V2ThreadStartParams, V2TurnStartParams)},
        }


def typescript_client(home, version):
    Path("/home/fixture/fixture.png").write_bytes(base64.b64decode(interfaces.IMAGE.split(",")[1]))
    result = json.loads(subprocess.check_output(
        ["node", HERE / "sdk_client.mjs", probe.DIRECT_MODEL], cwd="/home/fixture", timeout=45,
        env=probe.main.codex_process_environment(home), text=True))
    if result["version"] != version:
        raise ValueError("TypeScript SDK and CLI version disagree")
    return result


def run():
    signal.alarm(120)
    probe.main.CODEX_BIN = "/codex/codex"
    version = probe.binary_version(os.environ["PROBE_VERSION"])
    unpack(version)
    data = {"cli": version, "model": probe.DIRECT_MODEL}
    server = probe.start_backend(interfaces.Capture)
    try:
        for name, client in [("python", python_client), ("typescript", typescript_client)]:
            home = probe.prepare_user_home(probe.DIRECT_MODEL)
            start = len(probe.STATE["requests"])
            result = client(home, version)
            wire = interfaces.captured_request(start)
            if not wire["input_image"] or (interfaces.TOOL in wire["offered"]) != (name == "python"):
                raise ValueError(f"Unexpected image input or function declaration from {name}")
            data[name] = {"result": result, "request": wire}
    finally:
        server.shutdown()
        server.server_close()
    (probe.OUT / "clients.json").write_text(json.dumps(data, indent=2) + "\n")
    print(f"SDK clients completed: Python and TypeScript {version} with inert image inputs")


if __name__ == "__main__":
    run()
