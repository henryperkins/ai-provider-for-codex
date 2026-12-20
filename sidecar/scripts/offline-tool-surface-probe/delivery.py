#!/usr/bin/env python3
"""Exercise native Codex image delivery on loopback with a fixed PNG and no external network."""

import base64
import hashlib
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import probe  # noqa: E402

main = probe.main
PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/p9sAAAAASUVORK5CYII="
IMAGE_PATH = "/backend-api/codex/images/generations"


class DeliveryBackend(probe.MockBackend):
    """Only the exact direct image spec can trigger this fixed, file-free call."""

    def completion_items(self):
        request = self.entry.get("model_request") or {}
        if (request.get("model") == probe.DIRECT_MODEL and request.get("tool_names") == [probe.IMAGE_TOOL]
                and "function_call_output" not in request["input_types"] and not self.entry["model_request_error"]):
            return [{"type": "function_call", "call_id": "fixture-image", "namespace": "image_gen",
                     "name": "imagegen", "arguments": json.dumps({"prompt": "fixture image",
                                                                 "transparent_background": False})}]
        return super().completion_items()

    def do_POST(self):  # noqa: N802
        if self.path.split("?")[0] != IMAGE_PATH:
            return super().do_POST()
        raw = self.rfile.read(int(self.headers.get("content-length") or 0))
        self._record(raw)
        data = json.loads(raw)
        if data.get("prompt") != "fixture image" or any(k in data for k in ("image", "images", "referenced_image_paths")):
            self._send(400, b'{"error":"unexpected image request"}')
            return
        self._send(200, json.dumps({"created": 1234567890, "data": [{"b64_json": PNG}]}).encode())


def verify(text_count):
    observed = []
    for row in probe.STATE["requests"]:
        path = row["path"].split("?")[0]
        if (path not in probe.EXPECTED_PATHS | {IMAGE_PATH} or row["model_request_error"] or row["invalid_json"]
                or row["status"] == 101 or row.get("content_encoding") not in (None, "identity")):
            raise ValueError("Unexpected request during the isolated image test")
        if row["method"] != "POST":
            continue
        if path == IMAGE_PATH:
            if row["status"] != 200:
                raise ValueError("Native image tool sent an unexpected image request")
            observed.append("image")
        elif path == "/backend-api/codex/responses":
            request = row["model_request"] or {}
            if (row["status"] != 200 or request.get("model") != probe.DIRECT_MODEL
                    or request.get("additional_tools") or request.get("code_mode_nested_tools")):
                raise ValueError("Unexpected model request during image delivery")
            if request["tool_names"] == [probe.IMAGE_TOOL]:
                observed.append("returned" if "function_call_output" in request["input_types"] else "requested")
            elif request["explicit_empty_tools"] and request["tool_names"] == []:
                observed.append("text")
            else:
                raise ValueError("Unexpected tools during image delivery")
    if observed != ["text"] * text_count + ["requested", "image", "returned"]:
        raise ValueError(f"Unexpected model and native image call sequence: {observed}")
    if len([n for n in probe.RPC_LOG if n.get("method") == "item/completed" and n.get("itemType") == "imageGeneration"]) != 1:
        raise ValueError("Expected one completed app-server image item")
    return {"sequence": observed, "png_sha256": hashlib.sha256(base64.b64decode(PNG)).hexdigest()}


def run():
    version = probe.binary_version(os.environ["PROBE_VERSION"])
    main.CODEX_BIN = "/codex/codex"
    main.JsonRpcSession = probe.ObservingSession
    main.REQUEST_TIMEOUT, main.TURN_TIMEOUT = 30, 60
    server = probe.start_backend(DeliveryBackend)
    try:
        home = probe.prepare_user_home(probe.DIRECT_MODEL)
        state = main.RuntimeState()
        snapshot = state.account_snapshot(123)
        if snapshot["capabilities"]["imageGeneration"] is not True:
            raise ValueError("The synthetic account did not advertise image generation")
        result = state.generate_image(123, {"prompt": "One square.", "requestId": "fixture-123"})
        if (result["imageBase64"] != PNG or result["imageCount"] != 1 or result["mimeType"] != "image/png"
                or result["requestId"] != "fixture-123" or any(home.glob(".wp-models-*"))):
            raise ValueError("Unexpected image bytes, request identity or catalog cleanup")
        report = dict(verify(0), codex_version=version, model=probe.DIRECT_MODEL, source="fixed loopback PNG")
        (probe.OUT / "delivery.json").write_text(json.dumps(report, indent=2) + "\n")
        print(f"Image delivery passed: Codex {version} returned the exact fixture PNG.")
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    run()
