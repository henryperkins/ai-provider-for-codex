#!/usr/bin/env python3
"""Exercise native Codex image delivery and edit selection on loopback, with fixed PNGs and no external network.

Generation delivery: on a direct-tool image turn the mock asks for one fixed,
file-free image call and supplies the output fixture C.

Edit observations (plan task I1): one inline reference (A or B) is attached to
an image turn that also carries the proposed ``imageEdit`` constraint. The
scripted model then selects one history image, omits the selection, or asks
for two images when one was supplied. A recording image service decodes every
image part it receives and compares the bytes with the fixtures. On a stock
CLI none of these turns may pass the sidecar's edit verification: there is no
edit-only operation and no receipt binding a result to the reference.
"""

import base64
import hashlib
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import probe  # noqa: E402

main = probe.main
import image_edit  # noqa: E402  (the sidecar app directory is on sys.path via probe)

# Distinct checksum-valid, decodable 2x2 fixtures: references A and B, service output C.
PNG_A = "iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAYAAABytg0kAAAAF0lEQVR4nAXBAQEAAACCIKb33EBMQlUOQdcIeSY7ddsAAAAASUVORK5CYII="
PNG_B = "iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAYAAABytg0kAAAAGklEQVR4nGPgEpE7wdDw/z8jQ8P//wwMDAwAOBcGAvblkqEAAAAASUVORK5CYII="
PNG_C = "iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAFklEQVR4nGPkUbJgYGBgYmBg2OP0CwAIeAJieHFEfQAAAABJRU5ErkJggg=="
# The previous delivery fixture. Its IDAT checksum is wrong; negative case only.
PNG_BAD_CRC = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/p9sAAAAASUVORK5CYII="
FIXTURES = {"A": PNG_A, "B": PNG_B, "C": PNG_C}
FIXTURE_BY_SHA256 = {hashlib.sha256(base64.b64decode(value)).hexdigest(): name for name, value in FIXTURES.items()}

IMAGE_PATH = "/backend-api/codex/images/generations"
EDIT_PATH = "/backend-api/codex/images/edits"
IMAGE_SERVICE_PATHS = frozenset({IMAGE_PATH, EDIT_PATH})
EDIT_PROMPT = "fixture edit"
EDIT_OPERATION_ID = "op_probe_fixture"

# name -> (reference, imagegen arguments chosen by the scripted model)
EDIT_SCENARIOS = {
    "select-one-a": ("A", {"prompt": EDIT_PROMPT, "num_last_images_to_include": 1, "transparent_background": False}),
    "select-one-b": ("B", {"prompt": EDIT_PROMPT, "num_last_images_to_include": 1, "transparent_background": False}),
    "selection-omitted": ("A", {"prompt": EDIT_PROMPT, "transparent_background": False}),
    "two-requested": ("A", {"prompt": EDIT_PROMPT, "num_last_images_to_include": 2, "transparent_background": False}),
}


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
        self._send(200, json.dumps({"created": 1234567890, "data": [{"b64_json": PNG_C}]}).encode())


def fixture_name(data: bytes) -> str | None:
    return FIXTURE_BY_SHA256.get(hashlib.sha256(data).hexdigest())


def decode_data_url(value):
    """Returns (mime, bytes) for a base64 data URL, or None. Never fetches."""
    if not isinstance(value, str) or not value.startswith("data:"):
        return None
    header, separator, payload = value.partition(",")
    if not separator or not header.endswith(";base64"):
        return None
    try:
        return header[5:].split(";")[0], base64.b64decode(payload, validate=True)
    except ValueError:
        return None


def image_service_observation(path: str, data) -> dict:
    """Hashes and fixture identities of the image parts, never the bytes themselves."""
    body = data if isinstance(data, dict) else {}
    parts = body.get("images") if isinstance(body.get("images"), list) else []
    images = []
    for part in parts:
        url = part.get("image_url") if isinstance(part, dict) else None
        decoded = decode_data_url(url)
        if decoded is None:
            images.append({"decoded": False, "fixture": None, "sha256": None, "mime": None})
            continue
        mime, raw = decoded
        images.append({"decoded": True, "fixture": fixture_name(raw), "sha256": hashlib.sha256(raw).hexdigest(),
                       "mime": mime})
    return {
        "endpoint": "edits" if path == EDIT_PATH else "generations",
        "fields": sorted(body),
        "prompt_matches": body.get("prompt") == EDIT_PROMPT,
        "images": images,
        "file_references": any(key in body for key in ("image", "mask", "referenced_image_paths")),
    }


class EditBackend(probe.MockBackend):
    """Scripted model for one edit scenario and a recording image service."""

    def completion_items(self):
        request = self.entry.get("model_request") or {}
        arguments = probe.STATE.get("edit_arguments")
        if (arguments is not None and request.get("model") == probe.DIRECT_MODEL
                and request.get("tool_names") == [probe.IMAGE_TOOL]
                and "function_call_output" not in request["input_types"] and not self.entry["model_request_error"]):
            return [{"type": "function_call", "call_id": "fixture-edit", "namespace": "image_gen",
                     "name": "imagegen", "arguments": json.dumps(arguments)}]
        return super().completion_items()

    def do_POST(self):  # noqa: N802
        path = self.path.split("?")[0]
        if path not in IMAGE_SERVICE_PATHS:
            return super().do_POST()
        raw = self.rfile.read(int(self.headers.get("content-length") or 0))
        self._record(raw)
        try:
            data = json.loads(raw)
        except ValueError:
            data = None
        self.entry["image_service"] = image_service_observation(path, data)
        if not isinstance(data, dict) or data.get("prompt") != EDIT_PROMPT:
            self._send(400, b'{"error":"unexpected image request"}')
            return
        self._send(200, json.dumps({"created": 1234567890, "data": [{"b64_json": PNG_C}]}).encode())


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
    return {"sequence": observed, "png_sha256": hashlib.sha256(base64.b64decode(PNG_C)).hexdigest()}


def image_items(events) -> list[dict]:
    items = []
    for event in events:
        params = event.get("params") if isinstance(event, dict) else None
        item = params.get("item") if isinstance(params, dict) else None
        if event.get("method") != "item/completed" or not isinstance(item, dict):
            continue
        if item.get("type") not in ("imageGeneration", "image_generation_call"):
            continue
        result = item.get("result")
        fixture = None
        if isinstance(result, str):
            try:
                fixture = fixture_name(base64.b64decode(result, validate=True))
            except ValueError:
                fixture = None
        items.append({"status": item.get("status"), "has_result": isinstance(result, str) and bool(result),
                      "result_fixture": fixture, "operation_bound": "operationId" in item,
                      "saved_path_reported": bool(item.get("savedPath"))})
    return items


def saved_images(home: Path) -> list[str]:
    """Relative names under the CLI's image directory, never their contents."""
    root = home / main.GENERATED_IMAGES_DIR
    if not root.is_dir():
        return []
    return sorted(path.relative_to(home).as_posix() for path in root.rglob("*")
                  if path.is_file() or path.is_symlink())


def saved_path_locations(events, home: Path, thread_id: str | None) -> list[str]:
    """Where each reported savedPath points: the per-request directory, or elsewhere."""
    expected = os.path.realpath(home / main.GENERATED_IMAGES_DIR / (thread_id or "-"))
    locations = []
    for event in events:
        params = event.get("params") if isinstance(event, dict) else None
        item = params.get("item") if isinstance(params, dict) else None
        if event.get("method") != "item/completed" or not isinstance(item, dict) or not item.get("savedPath"):
            continue
        parent = os.path.dirname(os.path.realpath(str(item["savedPath"])))
        locations.append("thread-dir" if parent == expected else "elsewhere")
    return locations


def fixture_traces(home: Path) -> list[str]:
    """Files anywhere in the per-user home, CLI logs included, holding fixture image bytes or base64."""
    needles = []
    for data in FIXTURES.values():
        needles += [base64.b64decode(data), data.encode(), data.replace("/", "\\/").encode()]
    hits = []
    for path in sorted(home.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        relative = path.relative_to(home).as_posix()
        try:
            if path.stat().st_size > 256 * 1024 * 1024:
                hits.append(relative + " (too large to scan)")
                continue
            content = path.read_bytes()
        except OSError:
            continue
        if any(needle in content for needle in needles):
            hits.append(relative)
    return hits


def observe_edit(name: str, reference: str, arguments: dict) -> dict:
    """Runs one scripted turn exactly as the fixture edit contract would submit it."""
    probe.STATE["scenario"] = "edit-" + name
    probe.STATE["edit_arguments"] = arguments
    home = probe.prepare_user_home(probe.DIRECT_MODEL)
    start = len(probe.STATE["requests"])
    data = FIXTURES[reference]
    digest = hashlib.sha256(base64.b64decode(data)).hexdigest()
    events: list[dict] = []
    constraint = "ignored"
    thread_id = turn_id = None
    try:
        with main.app_server_session(home, generation=True) as session:
            thread = session.request("thread/start", main.generation_thread_params(image_generation=True),
                                     timeout=main.REQUEST_TIMEOUT)
            thread_id = main.require_generation_thread(session, thread, image=True)
            turn = {"threadId": thread_id, "input": [
                {"type": "text", "text": main.build_image_edit_prompt("Add a tree.")},
                {"type": "image", "url": "data:image/png;base64," + data},
            ], "imageEdit": {"contractVersion": main.IMAGE_EDIT_CONTRACT_VERSION, "operation": "edit",
                             "operationId": EDIT_OPERATION_ID, "normalizedSha256": digest}}
            try:
                started = session.request("turn/start", turn, timeout=main.REQUEST_TIMEOUT)
            except main.JsonRpcError:
                constraint = "rejected"
                started = None
            if started is not None:
                turn_id = started["turn"]["id"]
                while True:
                    message = session.wait_for_notification(
                        lambda m: isinstance(m, dict) and (m.get("method") == "imageEdit/receipt"
                                                           or main.notification_matches_turn(m, turn_id)),
                        timeout=main.TURN_TIMEOUT)
                    events.append(message)
                    if message.get("method") == "turn/completed":
                        break
    finally:
        probe.STATE["edit_arguments"] = None

    evidence = [event for event in events if event.get("method") in main.IMAGE_EDIT_EVIDENCE_METHODS]
    try:
        image_edit.verify_edit_result(evidence, {
            "operation": "edit", "threadId": thread_id or "", "turnId": turn_id or "",
            "operationId": EDIT_OPERATION_ID, "normalizedSha256": digest})
        verified = True
    except image_edit.ImageEditError:
        verified = False

    # The session has exited: apply the sidecar's own cleanup to what the stock CLI saved.
    # The pre-cleanup scan is the positive control: it must find each saved image.
    saved_before = saved_images(home)
    traces_before = fixture_traces(home)
    removed = main.discard_thread_image_artifacts(home, thread_id)
    storage = {
        "saved_before_cleanup": saved_before,
        "fixture_traces_before_cleanup": traces_before,
        "saved_path_locations": saved_path_locations(events, home, thread_id),
        "cleanup_removed": removed,
        "saved_after_cleanup": saved_images(home),
        "fixture_traces_after_cleanup": fixture_traces(home),
    }

    rows = probe.STATE["requests"][start:]
    terminal = next((event for event in events if event.get("method") == "turn/completed"), None)
    return {
        "storage": storage,
        "scenario": name,
        "reference": reference,
        "selection": arguments.get("num_last_images_to_include"),
        "constraint_field": constraint,
        "paths": sorted({row["path"].split("?")[0] for row in rows}),
        "unexpected_paths": sorted({row["path"].split("?")[0] for row in rows}
                                   - probe.EXPECTED_PATHS - IMAGE_SERVICE_PATHS),
        "image_requests": [dict(row["image_service"], status=row["status"]) for row in rows
                           if row.get("image_service") is not None],
        "model_tools": [row["model_request"]["tool_names"] for row in rows
                        if row.get("model_request") and not row.get("model_request_error")],
        "image_items": image_items(events),
        "receipts": sum(1 for event in events if event.get("method") == "imageEdit/receipt"),
        "turn_status": ((terminal or {}).get("params") or {}).get("turn", {}).get("status") if terminal else None,
        "verified": verified,
    }


def storage_problems(storage) -> list[str]:
    """Problems with one scenario's per-user storage evidence."""
    if not isinstance(storage, dict):
        return ["per-user storage was not inspected"]
    problems = []
    saved = storage.get("saved_before_cleanup") or []
    if any(location != "thread-dir" for location in storage.get("saved_path_locations") or []):
        problems.append("an image was saved outside the per-request directory")
    if not set(saved) <= set(storage.get("fixture_traces_before_cleanup") or []):
        problems.append("the storage scan missed a saved image")
    if storage.get("cleanup_removed") != len(saved):
        problems.append("cleanup did not remove every saved image")
    if storage.get("saved_after_cleanup") or storage.get("fixture_traces_after_cleanup"):
        problems.append("image data remains in per-user storage after cleanup")
    return problems


def check_edit_observations(report: dict) -> list[str]:
    """Problems with the stock-CLI edit evidence. An empty list means the expected limitation was observed."""
    problems: list[str] = []
    scenarios = {row.get("scenario"): row for row in report.get("scenarios") or []}
    if set(scenarios) != set(EDIT_SCENARIOS):
        return ["Missing or unexpected edit scenarios"]
    if report.get("capability", {}).get("imageEditing") is not False:
        problems.append("The stock CLI must not report image editing")
    if report.get("capability", {}).get("imageModel") is not None:
        problems.append("The stock CLI must not report an edit-capable image model")
    refusal = report.get("sidecar_refusal") or {}
    if refusal.get("code") != "image_edit_unavailable" or refusal.get("backend_requests") != 0:
        problems.append("The sidecar must refuse a stock edit before any backend request")
    if report.get("bad_crc_rejected") is not True:
        problems.append("The corrupt PNG fixture must be rejected")
    for name, row in scenarios.items():
        reference = EDIT_SCENARIOS[name][0]
        requests = row.get("image_requests") or []
        edits = [r for r in requests if r.get("endpoint") == "edits"]
        generations = [r for r in requests if r.get("endpoint") == "generations"]
        if row.get("unexpected_paths"):
            problems.append(f"{name}: unexpected backend paths")
        if any(tools not in ([probe.IMAGE_TOOL], []) for tools in row.get("model_tools") or []):
            problems.append(f"{name}: unexpected model tools")
        if row.get("verified") is not False or row.get("receipts") != 0:
            problems.append(f"{name}: a stock turn must not produce verified edit evidence")
        if any(item.get("operation_bound") for item in row.get("image_items") or []):
            problems.append(f"{name}: a stock image item must not carry an operation binding")
        if any(r.get("file_references") or not r.get("prompt_matches") for r in requests):
            problems.append(f"{name}: unexpected image service request fields")
        problems += [f"{name}: {problem}" for problem in storage_problems(row.get("storage"))]
        if name.startswith("select-one"):
            if (len(edits) != 1 or generations or [image.get("fixture") for image in edits[0].get("images", [])]
                    != [reference] or edits[0].get("status") != 200):
                problems.append(f"{name}: expected exactly one edit request carrying reference {reference}")
        elif name == "selection-omitted":
            items = row.get("image_items") or []
            if edits or len(generations) != 1 or generations[0].get("images"):
                problems.append(f"{name}: expected one fresh generation request and no edit request")
            if not any(item.get("status") == "completed" and item.get("result_fixture") == "C" for item in items):
                problems.append(f"{name}: expected the fresh generation to look like a successful image item")
        elif name == "two-requested":
            if generations:
                problems.append(f"{name}: an unsatisfiable selection must not fall back to generation")
            for request in edits:
                if any(image.get("fixture") != reference for image in request.get("images", [])):
                    problems.append(f"{name}: an edit request carried an image other than the reference")
    return problems


def observe_stock_refusal(version: str) -> dict:
    """The sidecar's own edit endpoint must refuse before contacting anything."""
    home = probe.prepare_user_home(probe.DIRECT_MODEL)
    start = len(probe.STATE["requests"])
    payload = {"wpUserId": 123, "contractVersion": main.IMAGE_EDIT_CONTRACT_VERSION,
               "requestId": "fixture-edit-123", "sessionRevision": "sr_probe", "prompt": "Add a tree.",
               "reference": {"mimeType": "image/png", "dataBase64": PNG_A,
                             "sha256": hashlib.sha256(base64.b64decode(PNG_A)).hexdigest()}}
    try:
        main.RuntimeState().edit_image(123, payload)
        code = None
    except main.HttpError as error:
        code = error.code
    return {"code": code, "backend_requests": len(probe.STATE["requests"]) - start,
            "home_files": sorted(path.name for path in home.iterdir()), "cli": version}


def run_edit_observations(version: str) -> dict:
    report = {"codex_version": version, "model": probe.DIRECT_MODEL,
              "scenarios": [observe_edit(name, *spec) for name, spec in EDIT_SCENARIOS.items()]}
    report["sidecar_refusal"] = observe_stock_refusal(version)
    workflows = main.build_workflow_capabilities(
        cli_version=version, session_revision="sr_probe", models_payload={"data": []}, image_generation=True)
    report["capability"] = {"imageEditing": workflows["imageEditing"], "imageModel": workflows["imageModel"],
                            "qualifiedVersions": sorted(main.QUALIFIED_IMAGE_EDIT_VERSIONS),
                            "decoder": image_edit.decoder_status()}
    try:
        image_edit.validate_image_structure(base64.b64decode(PNG_BAD_CRC), "image/png")
        report["bad_crc_rejected"] = False
    except image_edit.ImageEditError:
        report["bad_crc_rejected"] = True
    report["problems"] = check_edit_observations(report)
    return report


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
        if (result["imageBase64"] != PNG_C or result["imageCount"] != 1 or result["mimeType"] != "image/png"
                or result["requestId"] != "fixture-123" or any(home.glob(".wp-models-*"))):
            raise ValueError("Unexpected image bytes, request identity or catalog cleanup")
        report = dict(verify(0), codex_version=version, model=probe.DIRECT_MODEL, source="fixed loopback PNG")
        (probe.OUT / "delivery.json").write_text(json.dumps(report, indent=2) + "\n")
        print(f"Image delivery passed: Codex {version} returned the exact fixture PNG.")
    finally:
        server.shutdown()
        server.server_close()

    server = probe.start_backend(EditBackend)
    try:
        edit_report = run_edit_observations(version)
    finally:
        server.shutdown()
        server.server_close()
    (probe.OUT / "image-edit.json").write_text(json.dumps(edit_report, indent=2) + "\n")
    if edit_report["problems"]:
        raise ValueError("Unexpected image edit evidence: " + "; ".join(edit_report["problems"]))
    print(f"Image edit observations recorded: Codex {version} has no verified edit operation; "
          "image editing stays unavailable.")


if __name__ == "__main__":
    run()
