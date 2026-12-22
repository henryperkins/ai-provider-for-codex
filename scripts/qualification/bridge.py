#!/usr/bin/env python3
"""Exercise the installed ZIP's PHP and Python with real CLI processes and a fixed HTTPS backend."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

WP = Path("/tmp/wordpress")
PLUGIN = WP / "wp-content/plugins/scriptorium-ai-provider-for-codex"
sys.path.insert(0, str(PLUGIN / "sidecar/app"))
import main  # noqa: E402

sys.path.insert(0, "/harness")
import delivery  # noqa: E402
from delivery import probe  # noqa: E402

WORKSPACE_PATH = "/v1/responses/workspace"
GENERAL_TEXT = "BRIDGE_GENERAL_OK"
SITE_TEXT = "BRIDGE_SITE_OK"
SITE_FUNCTION = "wpab__ai__get-site-info"
# Scripted Workspace replies run only during the Workspace phase, so the text
# and image phase sees exactly the backend it always has.
WORKSPACE = {"active": False}


def assistant_message(text):
    return {"type": "message", "role": "assistant", "id": f"msg_{time.monotonic_ns()}",
            "content": [{"type": "output_text", "text": text}]}


def user_texts(body):
    texts = []
    for item in body.get("input") or []:
        if isinstance(item, dict) and item.get("type") == "message" and item.get("role") == "user":
            texts += [part["text"] for part in item.get("content") or []
                      if isinstance(part, dict) and isinstance(part.get("text"), str)]
    return texts


class WorkspaceBackend(delivery.DeliveryBackend):
    """A General answer, or a Site decision chosen from the output schema the CLI
    forwarded and the tool results already in the projected history."""

    def _record(self, body_bytes):
        entry = super()._record(body_bytes)
        try:
            body = json.loads(body_bytes) if body_bytes else None
        except ValueError:
            body = None
        if WORKSPACE["active"] and isinstance(body, dict) and "input" in body:
            controls = body.get("text") if isinstance(body.get("text"), dict) else {}
            fmt = controls.get("format") if isinstance(controls.get("format"), dict) else {}
            texts = user_texts(body)
            entry["workspace"] = {
                "format": fmt.get("type"),
                "schema": fmt.get("schema") if fmt.get("type") == "json_schema" else None,
                "code_ran": any(isinstance(item, dict) and item.get("type") == "custom_tool_call_output" for item in body["input"]),
                "tool_results": sum(text.count("TOOL_RESULT id=") for text in texts),
                "follow_up": any(GENERAL_TEXT in text for text in texts),
            }
        return entry

    def completion_items(self):
        observed = self.entry.get("workspace")
        if observed is None:
            return super().completion_items()
        if observed["schema"] is None:
            if not observed["follow_up"] and not observed["code_ran"]:
                # A model with a code tool can write a lead-in and run a script first.
                return [assistant_message("Let me check."), {
                    "type": "custom_tool_call", "call_id": "call_bridge", "namespace": "functions", "name": "exec",
                    "input": "text(await tools.list_mcp_resources({}));"}]
            return [assistant_message(GENERAL_TEXT)]
        decision = ({"name": "", "arguments": "{}", "text": SITE_TEXT} if observed["tool_results"]
                    else {"name": SITE_FUNCTION, "arguments": "{}", "text": ""})
        schema = observed["schema"]
        if (schema.get("type") != "object" or set(schema["required"]) != set(decision)
                or set(schema["properties"]) != set(decision) or schema.get("additionalProperties") is not False):
            raise ValueError("Unexpected decision object schema")
        for key, value in decision.items():
            rule = schema["properties"][key]
            if rule.get("type") != "string" or not isinstance(value, str) or ("enum" in rule and value not in rule["enum"]):
                raise ValueError(f"The scripted Site response violates the forwarded schema for {key}")
        return [assistant_message(json.dumps(decision))]


def verify_workspace(rows, model):
    """Model traffic of the Workspace phase: a General turn that runs a script and
    its follow-up with no output schema, then a Site call and answer under the
    decision schema. All use the bridge model and offer only its audited code tool."""
    sequence = []
    for row in rows:
        path = row["path"].split("?")[0]
        if (path not in probe.EXPECTED_PATHS or row["model_request_error"] or row["invalid_json"]
                or row["status"] == 101 or row.get("content_encoding") not in (None, "identity")):
            raise ValueError("Unexpected request during the Workspace bridge")
        if row["method"] != "POST" or path != "/backend-api/codex/responses":
            continue
        request, observed = row["model_request"] or {}, row.get("workspace")
        if (row["status"] != 200 or observed is None or request.get("model") != model
                or set(request.get("tool_names") or []) != probe.AUDITED_TOOL_ALLOWLIST
                or not set(request.get("code_mode_nested_tools") or []) <= probe.CODE_MODE_ALLOWLIST):
            raise ValueError("A Workspace model request offered an unexpected tool or used another model")
        schema = observed["schema"]
        if schema is None:
            sequence.append("general-follow-up" if observed["follow_up"] else "general" if observed["code_ran"] else "general-code")
            continue
        names = ((schema.get("properties") or {}).get("name") or {}).get("enum") or []
        if (schema.get("required") != ["name", "arguments", "text"] or schema.get("additionalProperties") is not False
                or "" not in names or SITE_FUNCTION not in names or observed["tool_results"] > 1):
            raise ValueError("The Site decision schema or history did not reach the model intact")
        sequence.append("site-answer" if observed["tool_results"] else "site-call")
    if sequence != ["general-code", "general", "general-follow-up", "site-call", "site-answer"]:
        formats = [row["workspace"]["format"] for row in rows if row.get("workspace")]
        raise ValueError(f"Unexpected Workspace model sequence {sequence} with formats {formats}")
    return sequence


def workspace_phase(wp, actor, cli, requests, replies, snapshots, home):
    """General and Site turns, strict refusals and a withheld edit through the
    installed plugin, the real sidecar and the real CLI. Returns the evidence and
    the CLI workflow records it supports."""
    start = len(requests), len(replies), len(snapshots), len(probe.STATE["requests"])
    WORKSPACE["active"] = True
    try:
        subprocess.run([*wp, "eval-file", "scripts/qualification/consumers.php", "bridge-workflows"],
                       check=True, timeout=600)
    except subprocess.CalledProcessError:
        observed = [{"path": row["path"].split("?")[0], "status": row["status"],
                     "model": (row["model_request"] or {}).get("model"),
                     "format": (row.get("workspace") or {}).get("format"),
                     "tool_results": (row.get("workspace") or {}).get("tool_results")}
                    for row in probe.STATE["requests"][start[3]:] if row["method"] == "POST"]
        print("WORKSPACE BACKEND " + json.dumps(observed))
        raise
    finally:
        WORKSPACE["active"] = False
    php = json.loads(Path("/tmp/bridge-workflows.json").read_text())
    logged = [row for turn in php["general"] for row in turn["logged"]] + php["site"]["logged"]
    ids = [row.get("request_id") for row in logged]
    rows = [{"request_id": request_id, "operation": "codex:responses/workspace", "status": "success",
             "model": php["model"], "user_id": actor} for request_id in ids]
    refused = {"status": 400, "code": "workspace_output_policy_unavailable", "logged": 0}
    checks = {
        "CLI identity": php["cli"] == cli,
        "rounds": ([turn["rounds"] for turn in php["general"]] == [1, 1] and php["site"]["rounds"] == 2
                   and php["site"]["tool_calls"] == 1),
        "log rows": len(ids) == 4 and len(set(ids)) == 4 and logged == rows,
        "sidecar requests": requests[start[0]:] == [(WORKSPACE_PATH, actor, request_id) for request_id in ids],
        "sidecar replies": replies[start[1]:] == [(WORKSPACE_PATH, 200, request_id) for request_id in ids],
        "snapshots": snapshots[start[2]:] == [200],
        "cleanup": not any(home.glob(".wp-models-*")),
        "refusals": php["strict"] == {"general": refused, "site": refused} and php["edit"] == "unsupported_model",
    }
    failed = [name for name, passed in checks.items() if not passed]
    if failed:
        # Fixture identities only: request IDs, paths, statuses and file names.
        detail = {"cli": [php["cli"], cli], "requests": requests[start[0]:], "replies": replies[start[1]:],
                  "snapshots": snapshots[start[2]:], "logged": logged,
                  "leftover": sorted(path.name for path in home.glob(".wp-models-*"))}
        raise ValueError(f"Workspace bridge mismatch ({', '.join(failed)}): {json.dumps(detail)}")
    sequence = verify_workspace(probe.STATE["requests"][start[3]:], php["model"])
    idle = {"workspace": 0, "text": 0, "image": 0, "image_edit": 0}
    base = {"source": "cli", "runtime": cli, "model": php["model"], "capEnforced": False, "reason": ""}
    records = [
        dict(base, workflow="general", outcome="scripted_success", policy="model_default",
             actions=dict(idle, workspace=2)),
        dict(base, workflow="site", outcome="scripted_success", policy="model_default",
             actions=dict(idle, workspace=2)),
        # Stock CLIs cannot enforce the output maximum, so strict mode refuses first.
        dict(base, workflow="general", outcome="expected_refusal", policy="required", actions=idle,
             reason="workspace_output_policy_unavailable"),
        dict(base, workflow="site", outcome="expected_refusal", policy="required", actions=idle,
             reason="workspace_output_policy_unavailable"),
        # Stock CLIs have no edit-only operation or receipt, so editing stays withheld.
        dict(base, workflow="image_edit", outcome="expected_refusal", policy="verified_edit", model="codex-image",
             actions=idle, reason="unsupported_model"),
    ]
    return {"sequence": sequence, "ids": ids}, records


def run():
    if Path(main.__file__) != PLUGIN / "sidecar/app/main.py" or main is not probe.main:
        raise RuntimeError("Expected the installed sidecar")
    version = probe.binary_version(os.environ["CODEX_BRIDGE_TEST"])
    wp = ["wp", f"--path={WP}", "--user=reviewer"]
    actor = int(subprocess.check_output([*wp, "user", "get", "reviewer", "--field=ID"], timeout=20))
    main.CODEX_BIN = "/codex/codex"
    main.AUTH_TOKEN = "inert-consumer-fixture"
    main.JsonRpcSession = probe.ObservingSession
    main.REQUEST_TIMEOUT, main.TURN_TIMEOUT = 30, 60
    requests = []
    replies = []
    snapshots = []

    class Observer(main.RuntimeHandler):
        # Public routes read through _read_json_body; the Workspace and edit
        # routes use the size-limited private reader. Observe both.
        def _observe(self, body):
            requests.append((self.path, body.get("wpUserId"), body.get("requestId")))
            return body

        def _read_json_body(self):
            return self._observe(super()._read_json_body())

        def _read_private_json_body(self, max_bytes):
            return self._observe(super()._read_private_json_body(max_bytes))

        def _json_response(self, payload, status=200, **options):
            if self.path.startswith("/v1/responses/"):
                replies.append((self.path, status, payload.get("requestId")))
            if self.path.startswith("/v1/account/snapshot?"):
                snapshots.append(status)
            return super()._json_response(payload, status, **options)

    with main.ThreadingHTTPServer(("127.0.0.1", 4317), Observer) as sidecar:
        backend = probe.start_backend(WorkspaceBackend)
        threading.Thread(target=sidecar.serve_forever, daemon=True).start()
        try:
            home = probe.prepare_user_home(probe.DIRECT_MODEL, actor)
            for phase in ("bridge", "bridge-readback"):
                subprocess.run([*wp, "eval-file", "scripts/qualification/consumers.php", phase],
                               check=True, timeout=160)
            ids = json.loads(Path("/tmp/bridge-ids").read_text())
            paths = ["/v1/responses/text"] * 2 + ["/v1/responses/image"]
            if (len(ids) != 3 or len(set(ids)) != 3 or snapshots != [200]
                    or requests != list(zip(paths, [actor] * 3, ids))
                    or replies != list(zip(paths, [200] * 3, ids)) or any(home.glob(".wp-models-*"))):
                raise ValueError("Sidecar actor, requests, replies, SQL rows or cleanup did not match")
            evidence = dict(delivery.verify(2), actor=actor, ids=ids, cli=version,
                            sidecar_sha256=hashlib.sha256(Path(main.__file__).read_bytes()).hexdigest())
            workspace, records = workspace_phase(wp, actor, version, requests, replies, snapshots, home)
            print("BRIDGE " + json.dumps(dict(evidence, workspace=workspace)))
            for record in records:
                print("WORKFLOW_RESULT " + json.dumps(record))
        finally:
            sidecar.shutdown()
            backend.shutdown()
            backend.server_close()


if __name__ == "__main__":
    run()
