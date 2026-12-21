#!/usr/bin/env python3
"""Probe evidence regressions, without Codex, Docker, sockets, or credentials."""

from __future__ import annotations

import importlib.util
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS.parent / "app"))
spec = importlib.util.spec_from_file_location("tool_surface_probe", SCRIPTS / "offline-tool-surface-probe/probe.py")
probe = importlib.util.module_from_spec(spec)
# The model catalog is an external input to the real Docker probe, not to these
# handler/checker regressions. No external files are required by this suite.
with mock.patch.object(Path, "read_text", return_value="{}"):
    spec.loader.exec_module(probe)
interface_spec = importlib.util.spec_from_file_location("interfaces", SCRIPTS / "offline-tool-surface-probe/interfaces.py")
interfaces = importlib.util.module_from_spec(interface_spec)
with mock.patch.dict(sys.modules, {"probe": probe}):
    interface_spec.loader.exec_module(interfaces)
delivery_spec = importlib.util.spec_from_file_location("delivery", SCRIPTS / "offline-tool-surface-probe/delivery.py")
delivery = importlib.util.module_from_spec(delivery_spec)
with mock.patch.dict(sys.modules, {"probe": probe}):
    delivery_spec.loader.exec_module(delivery)


class ProbeEvidenceTest(unittest.TestCase):
    def test_only_analytics_can_disconnect_before_acknowledgement(self):
        handler = probe.MockBackend.__new__(probe.MockBackend)
        handler.command = "POST"
        handler.headers = {}
        handler.rfile = io.BytesIO()
        handler.path = "/backend-api/codex/analytics-events/events"
        with mock.patch.object(handler, "_send", side_effect=probe.ssl.SSLEOFError), mock.patch("builtins.print"):
            handler.do_POST()
            self.assertTrue(handler.entry["client_closed"])
            self.assertIsNone(handler.entry["status"])
            handler.path = "/backend-api/codex/responses"
            with self.assertRaises(probe.ssl.SSLEOFError):
                handler.do_POST()

    def test_nested_limit_detector_records_paths_without_input_content(self):
        body = {"input": [{"text": "private prompt"}], "text": {"max_tokens": 9},
                "options": [{"limit": 16384, "budget": "16384"}]}
        self.assertEqual(list(interfaces.token_fields(body)), [
            "/text/max_tokens", "/options[]/limit=16384", "/options[]/budget", "/options[]/budget=16384",
        ])

    def test_interface_report_needs_one_inspectable_request_and_no_tool_results(self):
        valid = {"method": "POST", "status": 200, "path": "/backend-api/codex/responses", "wire": {},
                 "model_request": {"model": probe.DIRECT_MODEL, "input_types": ["message"]}}
        for rows in ([], [valid, valid], [{**valid, "status": 500}],
                     [{**valid, "model_request": {"model": "other", "input_types": []}}],
                     [{**valid, "model_request": {"model": probe.DIRECT_MODEL, "input_types": ["function_call_output"]}}]):
            with self.subTest(rows=rows), mock.patch.dict(probe.STATE, {"requests": rows}):
                with self.assertRaises(ValueError):
                    interfaces.captured_request(0)

    def test_probe_identifies_the_tested_binary_separately_from_the_pin(self):
        with mock.patch.object(probe.subprocess, "check_output", return_value="codex-cli 0.179.0\n"):
            self.assertEqual(probe.binary_version("0.179.0"), "0.179.0")
            with self.assertRaisesRegex(ValueError, "0.179.0"):
                probe.binary_version("0.162.1")

    def test_summary_does_not_label_a_failed_text_turn_as_an_image_rejection(self):
        self.assertEqual(probe.completion_label({"ok": False, "code": "runtime_error"}), "Failed")
        self.assertEqual(probe.completion_label({"ok": True}), "Text delivered")
        self.assertEqual(probe.completion_label({"ok": False, "code": "image_generation_failed"}),
                         "Text-only image result rejected")

    def setUp(self):
        patcher = mock.patch.dict(probe.STATE, {"scenario": "text-direct-tool", "requests": [], "port": 0})
        patcher.start()
        self.addCleanup(patcher.stop)

    def post(self, body):
        payload = json.dumps(body).encode()
        # Exercise the real HTTP handler against in-memory streams. Its normal
        # SSE response must still be sent after an observation error.
        handler = probe.MockBackend.__new__(probe.MockBackend)
        handler.command = "POST"
        handler.path = "/backend-api/codex/responses"
        handler.request_version = "HTTP/1.1"
        handler.requestline = f"POST {handler.path} HTTP/1.1"
        handler.headers = {"content-length": str(len(payload)), "authorization": "Bearer fixture-not-recorded"}
        handler.rfile = io.BytesIO(payload)
        handler.wfile = io.BytesIO()
        handler.do_POST()
        self.assertEqual(len(probe.STATE["requests"]), 1)
        entry = probe.STATE["requests"][0]
        self.assertIs(handler.entry, entry)
        self.assertEqual(entry["status"], 200)
        self.assertIn(b"response.completed", handler.wfile.getvalue())
        self.assertNotIn("fixture-not-recorded", json.dumps(entry))
        self.assertNotIn("fixture-prompt-not-recorded", json.dumps(entry))
        return entry

    def report(self, entry):
        return {
            "scenario": "text-direct-tool",
            "outcome": {"ok": True},
            "catalog_removed": True,
            "rpc_observations": [
                {"method": "config/read", "catalog_confirmed": True, "account_metadata": True, "catalog_restricted": True},
                {"method": "thread/start", "approvalPolicy": "never", "sandboxType": "readOnly", "environments": []},
                {"method": "turn/completed", "turnStatus": "completed"},
            ],
            "responses_calls": 1,
            "models_requested": [probe.DIRECT_MODEL],
            "tools_offered": [],
            "code_mode_nested_tools": [],
            "forbidden_traffic": [],
            "backend_requests": [entry],
        }

    def test_valid_model_request_retains_observations_and_passes(self):
        entry = self.post({
            "model": probe.DIRECT_MODEL,
            "tools": [],
            "input": [{"type": "message", "content": "fixture-prompt-not-recorded"}],
        })
        self.assertIsNone(entry.get("model_request_error"))
        self.assertEqual(entry["model_request"]["tool_names"], [])
        self.assertEqual(probe.check_scenario(self.report(entry)), [])

    def test_workspace_allowlist_requires_a_passing_direct_text_observation(self):
        entry = self.post({"model": probe.DIRECT_MODEL, "input": [{"type": "message"}], "tools": []})
        direct = self.report(entry)
        self.assertTrue(probe.check_workspace_qualification([direct], "0.179.0"))
        direct["scenario"] = f"text-workspace-{probe.DIRECT_MODEL}-direct-tool"
        self.assertEqual(probe.check_workspace_qualification([direct], "0.179.0"), [])
        self.assertTrue(probe.check_workspace_qualification([], "0.179.0"))
        with mock.patch.dict(probe.main.QUALIFIED_WORKSPACE_MODELS, {"0.179.0": frozenset({probe.DIRECT_MODEL, probe.CODE_MODE_MODEL})}):
            self.assertEqual(probe.check_workspace_qualification([direct], "0.179.0"), [
                f"Workspace-qualified model {probe.CODE_MODE_MODEL} lacks explicit tool-free wire evidence",
            ])
        entry["model_request"]["explicit_empty_tools"] = False
        self.assertTrue(probe.check_workspace_qualification([direct], "0.179.0"))

    def test_only_an_explicit_empty_direct_text_surface_passes(self):
        body = {"model": probe.DIRECT_MODEL, "input": [{"type": "message"}]}
        for extra in ({}, {"tools": None}, {"tools": {}}, {"tools": [], "input": []},
                      {"tools": [{"type": "function", "name": "request_user_input"}]}):
            with self.subTest(extra=extra):
                probe.STATE["requests"] = []
                entry = self.post({**body, **extra})
                report = self.report(entry)
                report["tools_offered"] = entry["model_request"]["tool_names"]
                self.assertTrue(probe.check_scenario(report))

    def test_missing_account_metadata_or_cleanup_fails_the_probe(self):
        entry = self.post({"model": probe.DIRECT_MODEL, "input": [{"type": "message"}], "tools": []})
        for key in ("catalog_confirmed", "catalog_restricted", "account_metadata", "catalog_removed"):
            report = self.report(entry)
            source = report if key in report else report["rpc_observations"][0]
            del source[key]
            with self.subTest(key=key):
                self.assertTrue(any("catalog" in error for error in probe.check_scenario(report)))

    def test_malformed_tool_specs_are_recorded_without_losing_the_response(self):
        cases = {
            "not a tool object": [None],
            "missing name and type": [{}],
            "malformed namespace": [{"type": "namespace", "name": "functions", "tools": [None]}],
            "noniterable namespace": [{"type": "namespace", "name": "functions", "tools": 1}],
            "nontext nested description": [{"type": "namespace", "name": "functions", "tools": [
                {"name": "exec", "description": 1},
            ]}],
        }
        for name, tools in cases.items():
            for nested in (False, True):
                with self.subTest(name=name, additional_tools=nested):
                    probe.STATE["requests"] = []
                    body = {"model": probe.DIRECT_MODEL, "input": []}
                    if nested:
                        body["input"] = [{"type": "additional_tools", "tools": tools}]
                    else:
                        body["tools"] = tools
                    entry = self.post(body)
                    self.assertRegex(entry["model_request_error"], r"^(ValueError|TypeError): ")
                    observation = entry["model_request"]
                    self.assertEqual(observation["model"], probe.DIRECT_MODEL)
                    retained_tools = observation["additional_tools"][0]["tools"] if nested else observation["tools"]
                    self.assertEqual(retained_tools, tools)
                    failures = probe.check_scenario(self.report(entry))
                    self.assertEqual(len(failures), 1)
                    self.assertIn(entry["model_request_error"], failures[0])

    def code_mode_body(self, description):
        return {
            "model": probe.CODE_MODE_MODEL,
            "input": [{"type": "additional_tools", "tools": [{
                "type": "namespace", "name": "functions", "tools": [
                    {"name": "exec", "description": description},
                ],
            }]}],
        }

    def test_parses_every_supported_code_mode_declaration(self):
        description = "\n".join((
            "```ts\ndeclare const tools: { get_goal(args: {}): Promise<unknown>; };\n```",
            "```ts\ndeclare const tools: { clock__curr_time(args: {}): Promise<{ current_time: string; }>; };\n```",
        ))
        self.assertEqual(probe.nested_code_mode_tools(self.code_mode_body(description)),
                         ["clock__curr_time", "get_goal"])

    def test_rejects_multiple_members_in_one_tools_declaration(self):
        description = ("```ts\ndeclare const tools: { get_goal(args: {}): Promise<unknown>; "
                       "unexpected_tool(args: {}): Promise<unknown>; };\n```")
        with self.assertRaises(ValueError):
            probe.nested_code_mode_tools(self.code_mode_body(description))

    def test_new_freeform_patch_declaration_is_identified_and_rejected(self):
        spec = "declare const tools: { apply_patch(input: string): Promise<unknown>; };"
        entry = self.post(self.code_mode_body(f"```ts\n{spec}\n```"))
        self.assertIsNone(entry.get("model_request_error"))
        request = entry["model_request"]
        report = self.report(entry)
        report.update(scenario="text-code-mode", models_requested=[probe.CODE_MODE_MODEL],
                      tools_offered=request["tool_names"], code_mode_nested_tools=request["code_mode_nested_tools"])
        self.assertEqual(probe.check_scenario(report),
                         ["text-code-mode: offered disallowed code-mode tools: ['apply_patch']"])
        for invalid in (spec.replace("apply_patch", "get_goal"), spec.replace("; };", "; hidden: Other; };")):
            with self.assertRaises(ValueError):
                probe.code_mode_declaration_names(f"```ts\n{invalid}\n```")

    def test_new_message_and_goal_tools_are_rejected_in_code_mode(self):
        text = "declare const tools: { list_mcp_resources(args: {}): Promise<unknown>; };"
        entry = self.post(self.code_mode_body(f"```ts\n{text}\n```"))
        report = self.report(entry)
        report.update(scenario="text-code-mode", models_requested=[probe.CODE_MODE_MODEL],
                      tools_offered=["functions.exec", "functions.wait"], code_mode_nested_tools=["list_mcp_resources"])
        self.assertEqual(probe.check_scenario(report), [])
        for key, name in (("tools_offered", "functions.send_message_to_user_async"),
                          ("code_mode_nested_tools", "get_goal"), ("code_mode_nested_tools", "tool_search")):
            revised = dict(report)
            revised[key] = [*report[key], name]
            self.assertTrue(any(name in error for error in probe.check_scenario(revised)))

    def test_type_literals_and_comments_do_not_change_declaration_boundaries(self):
        description = (
            '```ts\ndeclare const tools: { get_goal(args: {\n'
            '  // Documentation may contain braces } and parentheses ().\n'
            '  label?: "curly}(value)";\n'
            '}): Promise<{ url: "https://example.test/(value)"; }>; };\n```'
        )
        self.assertEqual(probe.nested_code_mode_tools(self.code_mode_body(description)), ["get_goal"])

    def test_rejects_unrecognized_code_mode_declaration_shapes(self):
        declarations = (
            "declare const tools: { get_goal(args: {}): Promise<unknown>; };",
            "```ts\ndeclare const tools: { get_goal: () => Promise<unknown>; };\n```",
            "```ts\ndeclare const tools: { get_goal(args: {}): Promise<unknown>; hidden: OtherCallable; };\n```",
            "```ts\ndeclare const tools: { get_goal(args: {}): Promise<{ value: string; }>; hidden: OtherCallable; };\n```",
            "```ts\ndeclare const tools: { get_goal(args: {}): Promise<unknown>; };\n```\n"
            "declare const tools: { unexpected_tool(args: {}): Promise<unknown>; };",
            "No inspectable tool declarations",
        )
        for description in declarations:
            with self.subTest(description=description), self.assertRaises(ValueError):
                probe.nested_code_mode_tools(self.code_mode_body(description))

    def test_unrecognized_nested_surface_is_retained_and_fails_qualification(self):
        description = ("```ts\ndeclare const tools: { get_goal(args: {}): Promise<unknown>; "
                       "unexpected_tool(args: {}): Promise<unknown>; };\n```")
        entry = self.post(self.code_mode_body(description))
        self.assertTrue(entry["model_request_error"].startswith("ValueError:"))
        retained = entry["model_request"]["additional_tools"][0]["tools"][0]["tools"][0]
        self.assertEqual(retained["description"], description)
        self.assertTrue(any(entry["model_request_error"] in failure for failure in probe.check_scenario(self.report(entry))))


def data_url(png_base64: str) -> str:
    return "data:image/png;base64," + png_base64


class ImageEditEvidenceTest(unittest.TestCase):
    """I1: only a verified, reference-bound edit may ever unlock image editing."""

    def stock_report(self) -> dict:
        def image_request(endpoint, fixtures):
            return {"endpoint": endpoint, "fields": ["images", "model", "prompt"] if fixtures else ["model", "prompt"],
                    "prompt_matches": True, "file_references": False, "status": 200,
                    "images": [{"decoded": True, "fixture": name, "sha256": "0" * 64, "mime": "image/png"}
                               for name in fixtures]}

        def scenario(name, requests, items):
            saved = [f"generated_images/thread-{name}/fixture-edit.png"] if items else []
            storage = {"saved_before_cleanup": saved, "fixture_traces_before_cleanup": list(saved),
                       "saved_path_locations": ["thread-dir"] * len(saved), "cleanup_removed": len(saved),
                       "saved_after_cleanup": [], "fixture_traces_after_cleanup": []}
            return {"scenario": name, "reference": delivery.EDIT_SCENARIOS[name][0], "constraint_field": "ignored",
                    "unexpected_paths": [], "image_requests": requests,
                    "model_tools": [[probe.IMAGE_TOOL], [probe.IMAGE_TOOL]], "image_items": items,
                    "receipts": 0, "turn_status": "completed", "verified": False, "storage": storage}

        done = {"status": "completed", "has_result": True, "result_fixture": "C", "operation_bound": False}
        return {
            "scenarios": [
                scenario("select-one-a", [image_request("edits", ["A"])], [done]),
                scenario("select-one-b", [image_request("edits", ["B"])], [done]),
                scenario("selection-omitted", [image_request("generations", [])], [done]),
                scenario("two-requested", [], []),
            ],
            "capability": {"imageEditing": False, "imageModel": None},
            "sidecar_refusal": {"code": "image_edit_unavailable", "backend_requests": 0},
            "bad_crc_rejected": True,
        }

    def test_edit_requires_verified_reference(self):
        self.assertEqual(delivery.check_edit_observations(self.stock_report()), [])

        def mutate(change):
            report = json.loads(json.dumps(self.stock_report()))
            change(report)
            return delivery.check_edit_observations(report)

        by_name = lambda report, name: next(row for row in report["scenarios"] if row["scenario"] == name)  # noqa: E731
        failing = {
            "stock claims editing": lambda r: r["capability"].update(imageEditing=True),
            "stock claims a model": lambda r: r["capability"].update(imageModel="codex-image"),
            "sidecar contacted backend": lambda r: r["sidecar_refusal"].update(backend_requests=1),
            "sidecar did not refuse": lambda r: r["sidecar_refusal"].update(code=None),
            "corrupt png accepted": lambda r: r.update(bad_crc_rejected=False),
            "verified on stock": lambda r: by_name(r, "select-one-a").update(verified=True),
            "receipt on stock": lambda r: by_name(r, "select-one-b").update(receipts=1),
            "operation bound item": lambda r: by_name(r, "select-one-a")["image_items"][0].update(operation_bound=True),
            "edit carried B for A": lambda r: by_name(r, "select-one-a")["image_requests"][0]["images"][0].update(
                fixture="B"),
            "edit carried an unknown image": lambda r: by_name(r, "select-one-b")["image_requests"][0]["images"][0]
            .update(fixture=None),
            "two edit requests": lambda r: by_name(r, "select-one-a")["image_requests"].append(
                by_name(r, "select-one-a")["image_requests"][0]),
            "generation instead of edit": lambda r: by_name(r, "select-one-a")["image_requests"][0].update(
                endpoint="generations"),
            "omitted selection edited": lambda r: by_name(r, "selection-omitted")["image_requests"][0].update(
                endpoint="edits"),
            "omitted selection without success": lambda r: by_name(r, "selection-omitted").update(image_items=[]),
            "unsatisfiable selection generated": lambda r: by_name(r, "two-requested")["image_requests"].append(
                {"endpoint": "generations", "images": [], "prompt_matches": True, "file_references": False}),
            "file reference": lambda r: by_name(r, "select-one-a")["image_requests"][0].update(file_references=True),
            "unexpected path": lambda r: by_name(r, "select-one-a").update(unexpected_paths=["/ps/mcp"]),
            "unexpected tool": lambda r: by_name(r, "select-one-a").update(model_tools=[["functions.exec"]]),
            "missing scenario": lambda r: r["scenarios"].pop(),
            "missing storage evidence": lambda r: by_name(r, "two-requested").pop("storage"),
            "image saved elsewhere": lambda r: by_name(r, "select-one-a")["storage"].update(
                saved_path_locations=["elsewhere"]),
            "scan missed a saved image": lambda r: by_name(r, "select-one-b")["storage"].update(
                fixture_traces_before_cleanup=[]),
            "cleanup removed nothing": lambda r: by_name(r, "selection-omitted")["storage"].update(cleanup_removed=0),
            "saved image left behind": lambda r: by_name(r, "select-one-a")["storage"].update(
                saved_after_cleanup=["generated_images/thread-select-one-a/fixture-edit.png"]),
            "image data in cli logs": lambda r: by_name(r, "two-requested")["storage"].update(
                fixture_traces_after_cleanup=["logs_2.sqlite-wal"]),
        }
        for name, change in failing.items():
            with self.subTest(name=name):
                self.assertNotEqual(mutate(change), [])

    def test_fixtures_are_distinct_valid_pngs_and_the_old_fixture_is_corrupt(self):
        decoded = {name: delivery.base64.b64decode(value) for name, value in delivery.FIXTURES.items()}
        self.assertEqual(len({delivery.hashlib.sha256(raw).hexdigest() for raw in decoded.values()}), 3)
        for name, raw in decoded.items():
            with self.subTest(name=name):
                self.assertEqual(delivery.image_edit.validate_image_structure(raw, "image/png")["mimeType"], "image/png")
                self.assertEqual(delivery.fixture_name(raw), name)
        with self.assertRaises(delivery.image_edit.ImageEditError):
            delivery.image_edit.validate_image_structure(delivery.base64.b64decode(delivery.PNG_BAD_CRC), "image/png")

    def test_image_service_observation_compares_decoded_bytes_and_keeps_no_image_data(self):
        body = {"prompt": delivery.EDIT_PROMPT, "model": "gpt-image-2", "images": [
            {"image_url": data_url(delivery.PNG_A)}, {"image_url": "https://example.test/a.png"},
            {"image_url": data_url(delivery.PNG_B[:-4])}, "not an object"]}
        observed = delivery.image_service_observation(delivery.EDIT_PATH, body)
        self.assertEqual(observed["endpoint"], "edits")
        self.assertEqual([image["fixture"] for image in observed["images"]], ["A", None, None, None])
        self.assertEqual([image["decoded"] for image in observed["images"]], [True, False, True, False])
        self.assertNotIn(delivery.PNG_A, json.dumps(observed))
        self.assertTrue(observed["prompt_matches"])
        self.assertFalse(observed["file_references"])
        flagged = delivery.image_service_observation(delivery.IMAGE_PATH, {"prompt": "x", "referenced_image_paths": []})
        self.assertEqual(flagged["endpoint"], "generations")
        self.assertTrue(flagged["file_references"])
        self.assertFalse(flagged["prompt_matches"])

    def edit_handler(self, path, body):
        handler = delivery.EditBackend.__new__(delivery.EditBackend)
        raw = json.dumps(body).encode()
        handler.command = "POST"
        handler.headers = {"content-length": str(len(raw))}
        handler.rfile = io.BytesIO(raw)
        handler.path = path
        sent = {}
        handler._send = lambda status, payload, content_type="application/json": sent.update(
            status=status, payload=payload)
        with mock.patch.dict(probe.STATE, {"requests": [], "scenario": "edit"}):
            handler.do_POST()
        return handler.entry, sent

    def test_recording_image_service_answers_only_the_fixture_prompt(self):
        entry, sent = self.edit_handler(delivery.EDIT_PATH, {"prompt": delivery.EDIT_PROMPT,
                                                              "images": [{"image_url": data_url(delivery.PNG_A)}]})
        self.assertEqual(sent["status"], 200)
        self.assertEqual(json.loads(sent["payload"])["data"][0]["b64_json"], delivery.PNG_C)
        self.assertEqual([image["fixture"] for image in entry["image_service"]["images"]], ["A"])
        entry, sent = self.edit_handler(delivery.IMAGE_PATH, {"prompt": "something else"})
        self.assertEqual(sent["status"], 400)
        self.assertEqual(entry["image_service"]["endpoint"], "generations")

    def test_scripted_model_requests_the_scenario_arguments_only_on_a_direct_image_turn(self):
        handler = delivery.EditBackend.__new__(delivery.EditBackend)
        arguments = delivery.EDIT_SCENARIOS["select-one-a"][1]
        handler.entry = {"model_request": {"model": probe.DIRECT_MODEL, "tool_names": [probe.IMAGE_TOOL],
                                           "input_types": ["message"]}, "model_request_error": None}
        with mock.patch.dict(probe.STATE, {"edit_arguments": arguments}):
            items = handler.completion_items()
            self.assertEqual(items[0]["type"], "function_call")
            self.assertEqual(json.loads(items[0]["arguments"]), arguments)
            handler.entry["model_request"]["input_types"] = ["message", "function_call_output"]
            self.assertEqual(handler.completion_items()[0]["type"], "message")
        handler.entry["model_request"]["input_types"] = ["message"]
        with mock.patch.dict(probe.STATE, {"edit_arguments": None}):
            self.assertEqual(handler.completion_items()[0]["type"], "message")

    def test_stock_image_items_are_summarized_without_their_bytes(self):
        events = [
            {"method": "item/completed", "params": {"item": {"type": "imageGeneration", "status": "completed",
                                                             "result": delivery.PNG_C,
                                                             "savedPath": "/private/generated_images/t/x.png"}}},
            {"method": "item/completed", "params": {"item": {"type": "agentMessage", "text": "done"}}},
            {"method": "item/completed", "params": {"item": {"type": "imageGeneration", "status": "failed",
                                                             "operationId": "op"}}},
        ]
        items = delivery.image_items(events)
        self.assertEqual(items, [
            {"status": "completed", "has_result": True, "result_fixture": "C", "operation_bound": False,
             "saved_path_reported": True},
            {"status": "failed", "has_result": False, "result_fixture": None, "operation_bound": True,
             "saved_path_reported": False},
        ])
        self.assertNotIn("/private/", json.dumps(items), "a saved path is recorded only as present")

    def test_storage_evidence_scans_for_fixture_bytes_and_paths(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            thread = home / "generated_images" / "thread-1"
            thread.mkdir(parents=True)
            (thread / "out.png").write_bytes(delivery.base64.b64decode(delivery.PNG_C))
            (home / "logs_2.sqlite").write_bytes(b"prefix " + delivery.PNG_B.replace("/", "\\/").encode() + b" suffix")
            (home / "config.toml").write_text("model = 'x'\n", encoding="utf-8")
            self.assertEqual(delivery.saved_images(home), ["generated_images/thread-1/out.png"])
            self.assertEqual(delivery.fixture_traces(home), ["generated_images/thread-1/out.png", "logs_2.sqlite"])
            events = [{"method": "item/completed", "params": {"item": {
                "type": "imageGeneration", "savedPath": str(thread / "out.png")}}},
                {"method": "item/completed", "params": {"item": {
                    "type": "imageGeneration", "savedPath": str(home / "elsewhere.png")}}}]
            self.assertEqual(delivery.saved_path_locations(events, home, "thread-1"), ["thread-dir", "elsewhere"])


if __name__ == "__main__":
    unittest.main()
