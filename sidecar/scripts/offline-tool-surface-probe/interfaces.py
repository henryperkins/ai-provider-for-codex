#!/usr/bin/env python3
"""Inspect Codex interfaces separately from the unmodified sidecar policy test.

Run with run.sh --interfaces. This is a synthetic client, never a provider
capability declaration. The mock only returns fixed text and has no tools.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import probe  # noqa: E402

main = probe.main
IMAGE = ("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42m"
         "Nk+A8AAQUBAScY42YAAAAASUVORK5CYII=")
TOOL = "fixture_read_label"
FUNCTION = {
    "type": "function", "name": TOOL, "description": "An inert fixture with no handler.",
    "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    "deferLoading": False,
}
LIMITS = {"maxTokens": 16384, "maxOutputTokens": 16384}


def token_fields(value, path=""):
    """Record paths, never the prompt, including a limit under an unfamiliar key."""
    if isinstance(value, dict):
        for key, child in value.items():
            if "token" in key.lower() or "budget" in key.lower():
                yield f"{path}/{key}"
            yield from token_fields(child, f"{path}/{key}")
    elif isinstance(value, list):
        for child in value:
            yield from token_fields(child, path + "[]")
    elif value in (16384, "16384"):
        yield path + "=16384"


def protocol(experimental):
    with tempfile.TemporaryDirectory() as work:
        cmd = [*main.codex_app_server_command(), "generate-json-schema", "--out", work]
        subprocess.run(cmd + (["--experimental"] if experimental else []), check=True, timeout=30)

        def schema(name):
            return json.loads((Path(work) / (name + ".json")).read_text())

        fields = {kind: sorted(schema("v2/" + kind)["properties"])
                  for kind in ("ThreadStartParams", "TurnStartParams", "ThreadGoalSetParams")}
        for kind in ("ClientRequest", "ServerRequest", "ServerNotification"):
            fields[kind] = sorted(method for row in schema(kind)["oneOf"]
                                  for method in row["properties"]["method"]["enum"])
        return fields


class Capture(probe.MockBackend):
    """Keep only field names and observations on the synthetic inputs."""

    def _record(self, body_bytes):
        entry = super()._record(body_bytes)
        if entry["model_request"] is not None:
            body = json.loads(body_bytes)
            entry["wire"] = {
                "body_fields": sorted(body),
                "token_fields_or_limit_values": sorted(set(token_fields(body))),
                "input_image": any(part.get("type") == "input_image" and part.get("image_url") == IMAGE
                                   for item in body["input"] if item["type"] == "message"
                                   for part in item["content"]),
                "offered": probe.tool_names(body),
                "image_parameters": sorted(field for tool in probe.offered_tools(body)
                                           if tool.get("name") == "image_gen"
                                           for fn in tool["tools"] if fn["name"] == "imagegen"
                                           for field in fn["parameters"]["properties"]),
            }
        return entry


def observe(inject):
    home = probe.prepare_user_home(probe.DIRECT_MODEL)
    start = len(probe.STATE["requests"])
    with main.app_server_session(home) as session:
        params = main.generation_thread_params(image_generation=True)
        if inject:
            params["dynamicTools"] = [FUNCTION]
        thread = session.request("thread/start", params, timeout=30)
        main.require_generation_policy(thread)
        turn = {"threadId": thread["thread"]["id"], "input": [
            {"type": "text", "text": "Respond with text only."},
            {"type": "image", "url": IMAGE},
        ]}
        if inject:
            # Unknown JSON fields may be silently ignored. Check the wire before
            # drawing any conclusions from a successful turn/start response.
            turn.update(LIMITS)
        started = session.request("turn/start", turn, timeout=30)
        done = session.wait_for_notification(
            lambda msg: msg.get("method") == "turn/completed"
            and msg["params"]["turn"]["id"] == started["turn"]["id"], timeout=60)
        main.require_completed_turn(done["params"]["turn"])

    wire = captured_request(start)
    return {"added_turn_fields": LIMITS if inject else {}, "added_tool": TOOL if inject else None, **wire}


def captured_request(start):
    records = probe.STATE["requests"][start:]
    if any(req["path"].split("?")[0] not in probe.EXPECTED_PATHS or req["status"] == 101 for req in records):
        raise ValueError("Unexpected request or websocket upgrade during inspection")
    requests = [row for row in records if row["method"] == "POST"
                and row["path"].split("?")[0] == "/backend-api/codex/responses"]
    if len(requests) != 1 or "wire" not in requests[0] or requests[0]["status"] != 200:
        raise ValueError("Expected exactly one successful inspectable response request")
    observed = requests[0]["model_request"]
    if observed["model"] != probe.DIRECT_MODEL:
        raise ValueError("Unexpected model during interface inspection")
    if any(kind.endswith("_output") for kind in observed["input_types"]):
        raise ValueError("Unexpected tool output during interface inspection")
    return {**requests[0]["wire"], "requests": [
        {"method": row["method"], "path": row["path"].split("?")[0],
         "status": row["status"], "client_closed": row.get("client_closed", False)}
        for row in records
    ]}


def run():
    version = probe.binary_version(os.environ["PROBE_VERSION"])
    main.CODEX_BIN = "/codex/codex"
    data = {"version": version, "model": probe.DIRECT_MODEL, "stable": protocol(False),
            "experimental": protocol(True)}
    for args, name in [([], "codex"), (["exec"], "exec"), (["app-server"], "app-server")]:
        help_text = subprocess.check_output([main.CODEX_BIN, *args, "--help"], text=True, timeout=10)
        (probe.OUT / (name + "-help.txt")).write_text(help_text)
    server = probe.start_backend(Capture)
    try:
        data["control"] = observe(False)
        data["experiment"] = observe(True)
    finally:
        server.shutdown()
        server.server_close()
    (probe.OUT / "interfaces.json").write_text(json.dumps(data, indent=2) + "\n")
    for mode in ("control", "experiment"):
        wire = data[mode]
        if not wire["input_image"] or (TOOL in wire["offered"]) != (mode == "experiment"):
            raise ValueError(f"Image input or dynamic tool control failed for {mode}")
    print(f"Interface observations recorded: Codex {version}, no tools invoked")


if __name__ == "__main__":
    run()
