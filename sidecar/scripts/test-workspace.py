#!/usr/bin/env python3
"""Regression tests for the Workspace contract and reply collection.

Run: python3 sidecar/scripts/test-workspace.py
No Codex process, credentials, or generation is performed.
"""

from __future__ import annotations

import http.client
import io
import json
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

import main  # noqa: E402


ACCOUNT_A = {
    "account": {
        "type": "chatgpt",
        "email": "a@example.test",
        "planType": "plus",
        "workspaceName": "Workspace A",
    },
    "userId": "user-a",
}
ACCOUNT_B = {
    "account": {
        "type": "chatgpt",
        "email": "b@example.test",
        "planType": "plus",
        "workspaceName": "Workspace B",
    },
    "userId": "user-b",
}
RATE_A = {"accountId": "acct-a", "rateLimits": {}}
RATE_B = {"accountId": "acct-b", "rateLimits": {}}
MODELS = {
    "data": [
        {"id": "gpt-5.5", "model": "gpt-5.5", "isDefault": True},
        {"id": "unknown-model", "model": "unknown-model"},
    ]
}


def qualified_thread(thread_id: str, model: str | None = None) -> dict:
    result = {
        "thread": {"id": thread_id, "environments": []},
        "approvalPolicy": "never",
        "sandbox": {"type": "readOnly", "networkAccess": False},
    }
    if model is not None:
        result["model"] = model
    return result


def final_item(item_id: str = "msg_final", text: str = "Final answer", **extra) -> dict:
    item = {"type": "agentMessage", "id": item_id, "text": text}
    item.update(extra)
    return item


def completed_item(item: dict, turn_id: str = "turn_ws", thread_id: str = "thread_ws") -> dict:
    return {
        "method": "item/completed",
        "params": {"threadId": thread_id, "turnId": turn_id, "item": item},
    }


def terminal(turn_id: str = "turn_ws", items: list | None = None, status: str = "completed",
             thread_id: str = "thread_ws", error=None) -> dict:
    return {
        "method": "turn/completed",
        "params": {
            "threadId": thread_id,
            "turn": {"id": turn_id, "items": items or [], "status": status, "error": error},
        },
    }


class FakeSession:
    def __init__(
        self,
        *,
        account: dict | None = None,
        rate_limits: dict | None = None,
        models: dict | None = None,
        started: dict | None = None,
        turn_started: dict | None = None,
        notifications: list | None = None,
        on_wait=None,
    ) -> None:
        self.account = ACCOUNT_A if account is None else account
        self.rate_limits = RATE_A if rate_limits is None else rate_limits
        self.models = MODELS if models is None else models
        self.started = qualified_thread("thread_ws") if started is None else started
        self.turn_started = {"turn": {"id": "turn_ws"}} if turn_started is None else turn_started
        self.notifications = list(notifications or [])
        self.on_wait = on_wait
        self.requests: list[tuple[str, dict]] = []

    def request(self, method, params=None, *, timeout=None):
        params = params or {}
        self.requests.append((method, params))
        if method == "account/read":
            return self.account
        if method == "account/rateLimits/read":
            return self.rate_limits
        if method == "model/list":
            return self.models
        if method == "thread/start":
            return self.started
        if method == "experimentalFeature/list":
            config = next(p["config"] for name, p in self.requests if name == "thread/start")
            return {
                "data": [
                    {"name": name, "enabled": False}
                    for name in main.GENERATION_DISABLED_FEATURES
                ] + [{"name": "image_generation", "enabled": config["features.image_generation"]}]
            }
        if method == "turn/start":
            return self.turn_started
        if method == "turn/interrupt":
            return {}
        raise AssertionError(f"Unexpected app-server request: {method}")

    def wait_for_notification(self, predicate, *, timeout=None):
        if self.on_wait is not None:
            self.on_wait(self, timeout)
        for index, notification in enumerate(self.notifications):
            if predicate(notification):
                return self.notifications.pop(index)
        raise TimeoutError("No matching notification in the protocol fixture")


class WorkspaceTestCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.storage = Path(directory.name)
        self.user_home = self.storage / "users" / "123"
        self.user_home.mkdir(parents=True)
        (self.user_home / "auth.json").write_text("{}", encoding="utf-8")
        patcher = mock.patch.object(main, "STORAGE_ROOT", self.storage)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.state = main.RuntimeState()
        self.revision_a = self.state.ensure_session_revision(123, ACCOUNT_A, RATE_A)
        self.assertTrue(self.revision_a)

    @contextmanager
    def sessions(self, preflight: FakeSession, generation_session: FakeSession | None = None, opened: list | None = None):
        calls = opened if opened is not None else []

        @contextmanager
        def open_session(codex_home, *, generation=False, private=False, binary=None):
            self.assertTrue(private)
            self.assertIsNotNone(binary)
            calls.append("generation" if generation else "preflight")
            yield preflight if not generation else generation_session

        with mock.patch.object(main, "app_server_session", open_session):
            yield calls

    def valid_payload(self, **overrides):
        payload = {
            "wpUserId": 123,
            "requestId": "11111111-1111-4111-8111-111111111111",
            "contractVersion": 1,
            "sessionRevision": self.revision_a,
            "scope": "general",
            "outputPolicy": "model_default",
            "timeoutMs": 5000,
            "model": "gpt-5.5",
            "input": "Hello",
        }
        payload.update(overrides)
        return payload

    def generate(self, payload, preflight=None, generation=None, cli="0.179.0"):
        preflight = preflight or FakeSession()
        generation = generation or FakeSession(
            notifications=[
                completed_item(final_item()),
                terminal(items=[final_item()]),
            ]
        )
        with mock.patch.object(main, "codex_cli_version", return_value=cli):
            with self.sessions(preflight, generation):
                try:
                    result = self.state.generate_workspace(123, payload)
                except Exception as error:  # noqa: BLE001
                    result = error
        return result, preflight, generation


class WorkspaceRequestValidationTest(WorkspaceTestCase):
    def test_rejects_unknown_versions_contradictions_and_out_of_range_fields(self):
        cases = [
            {"contractVersion": 2},
            {"contractVersion": "1"},
            {"contractVersion": True},
            {"sessionRevision": ""},
            {"scope": "other"},
            {"outputPolicy": "other"},
            {"outputPolicy": "required"},
            {"outputPolicy": "required", "maxOutputTokens": 0},
            {"outputPolicy": "required", "maxOutputTokens": True},
            {"outputPolicy": "required", "maxOutputTokens": "512"},
            {"outputPolicy": "required", "maxOutputTokens": main.WORKSPACE_MAX_OUTPUT_TOKENS + 1},
            {"maxOutputTokens": None},
            {"timeoutMs": 0},
            {"timeoutMs": main.WORKSPACE_MAX_TIMEOUT_MS + 1},
            {"timeoutMs": True},
            {"model": ""},
            {"input": "   "},
            {"responseFormat": {"type": "text"}},
            {"responseFormat": {"type": "json_schema"}},
        ]
        for overrides in cases:
            with self.subTest(overrides=overrides):
                with self.assertRaises(main.HttpError) as caught:
                    main.normalize_workspace_request(self.valid_payload(**overrides))
                self.assertEqual(caught.exception.code, "invalid_request")
                self.assertEqual(caught.exception.status, 400)

    def test_general_has_no_tools(self):
        schema = {
            "type": "object",
            "additionalProperties": False,
            "required": ["name", "arguments", "text"],
            "properties": {
                "name": {"type": "string", "enum": ["wpab__ai__get-site-info"]},
                "arguments": {"type": "string"},
                "text": {"type": "string"},
            },
        }
        for response_format in ({"type": "json_schema", "schema": schema}, {"type": "json_object"}):
            with self.subTest(response_format=response_format["type"]):
                payload = self.valid_payload(scope="general", responseFormat=response_format)
                with mock.patch.object(main, "codex_cli_version", return_value="0.179.0"), \
                    mock.patch.object(main, "app_server_session") as open_session:
                    with self.assertRaises(main.HttpError) as caught:
                        self.state.generate_workspace(123, payload)
                self.assertEqual(caught.exception.code, "invalid_request")
                self.assertEqual(caught.exception.status, 400)
                open_session.assert_not_called()
                site = main.normalize_workspace_request(self.valid_payload(scope="site", responseFormat=response_format))
                self.assertEqual(site["responseFormat"], response_format)

        result, _preflight, generation = self.generate(self.valid_payload(scope="general"))
        self.assertIsInstance(result, dict)
        turn = next(params for method, params in generation.requests if method == "turn/start")
        self.assertNotIn("outputSchema", turn)
        self.assertNotIn("tools", turn)
        thread = next(params for method, params in generation.requests if method == "thread/start")
        self.assertNotIn("dynamicTools", thread)

    def test_accepts_required_and_model_default_shapes(self):
        default = main.normalize_workspace_request(self.valid_payload())
        self.assertIsNone(default["maxOutputTokens"])
        required = main.normalize_workspace_request(
            self.valid_payload(outputPolicy="required", maxOutputTokens=512)
        )
        self.assertEqual(required["maxOutputTokens"], 512)


class WorkspaceCliIdentityTest(unittest.TestCase):
    def test_version_is_rechecked_when_the_executable_at_the_same_path_changes(self):
        with mock.patch.object(main, "CODEX_BIN", "/fictional/replaced/codex"), mock.patch.object(
            main.subprocess, "run", side_effect=[
                subprocess.CompletedProcess([], 0, stdout="codex-cli 0.179.0\n", stderr=""),
                subprocess.CompletedProcess([], 0, stdout="codex-cli 0.180.0\n", stderr=""),
            ],
        ):
            self.assertEqual(main.codex_cli_version(), "0.179.0")
            changed = main.codex_cli_version()
            self.assertEqual(changed, "0.180.0")

    def test_prerelease_or_unrecognized_version_cannot_grant_workspace(self):
        for index, output in enumerate(("codex-cli 0.179.0-canary.1", "codex-cli 0.179.0+custom", "unknown release")):
            with self.subTest(output=output), mock.patch.object(main, "CODEX_BIN", f"/fictional/version-{index}/codex"), \
                    mock.patch.object(main.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, stdout=output, stderr="")):
                self.assertIsNone(main.codex_cli_version())


class WorkspacePolicyTest(WorkspaceTestCase):
    def test_any_model_the_account_reports_can_serve_on_any_stable_cli(self):
        for model, cli in (("gpt-6.2-sol", "0.179.0"), ("gpt-6-astra", "0.179.0"), ("gpt-6.2-sol", "0.180.0")):
            with self.subTest(model=model, cli=cli):
                preflight = FakeSession(models={"data": [{"id": model, "model": model}]})
                result, _preflight, generation = self.generate(self.valid_payload(model=model), preflight=preflight, cli=cli)
                self.assertIsInstance(result, dict, result)
                self.assertEqual((result["model"], result["outputText"]), (model, "Final answer"))
                thread = next(params for method, params in generation.requests if method == "thread/start")
                self.assertEqual(thread["model"], model)

    def test_unidentified_cli_release_starts_no_session(self):
        result, preflight, generation = self.generate(self.valid_payload(), cli=None)
        self.assertIsInstance(result, main.HttpError)
        self.assertEqual(result.code, "workspace_unavailable")
        self.assertEqual((preflight.requests, generation.requests), ([], []))

    def test_strict_policy_refuses_stock_cli_before_any_session_or_turn(self):
        payload = self.valid_payload(outputPolicy="required", maxOutputTokens=16384)
        with mock.patch.object(main, "codex_cli_version", return_value="0.179.0"), \
            mock.patch.object(main, "app_server_session") as open_session:
            with self.assertRaises(main.HttpError) as caught:
                self.state.generate_workspace(123, payload)
        self.assertEqual(caught.exception.code, "workspace_unavailable")
        self.assertEqual(caught.exception.status, 409)
        open_session.assert_not_called()

    def test_limit_reaches_service_or_refuses(self):
        payload = self.valid_payload(outputPolicy="required", maxOutputTokens=16384)
        with mock.patch.object(main, "codex_cli_version", return_value="0.179.0"), \
            mock.patch.object(main, "app_server_session") as open_session:
            with self.assertRaises(main.HttpError) as caught:
                self.state.generate_workspace(123, payload)
        self.assertEqual(caught.exception.code, "workspace_unavailable")
        open_session.assert_not_called()

        payload["maxOutputTokens"] = 512
        with mock.patch.object(main, "QUALIFIED_HARD_MAX_OUTPUT_MODELS", {"0.179.0": frozenset({"gpt-5.5"})}):
            result, _preflight, generation = self.generate(payload)
        self.assertIsInstance(result, dict)
        turn = next(params for method, params in generation.requests if method == "turn/start")
        self.assertEqual(turn["maxOutputTokens"], 512)

    def test_required_policy_forwards_exact_maximum_when_runtime_supports_it(self):
        payload = self.valid_payload(outputPolicy="required", maxOutputTokens=512)
        for maximum in (512, 16384):
            with self.subTest(maximum=maximum):
                payload["maxOutputTokens"] = maximum
                with mock.patch.object(main, "QUALIFIED_HARD_MAX_OUTPUT_MODELS", {"0.179.0": frozenset({"gpt-5.5"})}):
                    result, _preflight, generation = self.generate(payload)
                self.assertIsInstance(result, dict)
                self.assertEqual(result["outputPolicy"], "required")
                self.assertEqual(result["maxOutputTokens"], maximum)
                turn = next(params for method, params in generation.requests if method == "turn/start")
                self.assertEqual(turn["maxOutputTokens"], maximum)
                self.assertEqual(result["outputText"], "Final answer")

    def test_model_default_never_sends_trial_turn_limit_fields(self):
        payload = self.valid_payload(outputPolicy="model_default")
        result, _preflight, generation = self.generate(payload)
        self.assertIsInstance(result, dict)
        self.assertEqual(result["outputPolicy"], "model_default")
        self.assertNotIn("maxOutputTokens", result)
        turn = next(params for method, params in generation.requests if method == "turn/start")
        self.assertNotIn("maxOutputTokens", turn)
        self.assertNotIn("maxTokens", turn)
        thread = next(params for method, params in generation.requests if method == "thread/start")
        self.assertEqual(thread["model"], "gpt-5.5")
        self.assertIs(thread["ephemeral"], True)

    def test_decision_schema_reaches_turn_and_duplicate_json_is_rejected(self):
        schema = {
            "type": "object",
            "additionalProperties": False,
            "required": ["name", "arguments", "text"],
            "properties": {
                "name": {"type": "string", "enum": ["wpab__ai__get-site-info"]},
                "arguments": {"type": "string"},
                "text": {"type": "string"},
            },
        }
        payload = self.valid_payload(scope="site", responseFormat={"type": "json_schema", "schema": schema})
        decision = '{"name":"","arguments":"{}","text":"Answer"}'
        generation = FakeSession(
            notifications=[completed_item(final_item(text=decision)), terminal(items=[final_item(text=decision)])]
        )
        result, _preflight, generation = self.generate(payload, generation=generation)
        self.assertIsInstance(result, dict)
        turn = next(params for method, params in generation.requests if method == "turn/start")
        self.assertEqual(turn["outputSchema"], schema)
        self.assertNotIn("tools", turn)
        thread = next(params for method, params in generation.requests if method == "thread/start")
        self.assertNotIn("dynamicTools", thread)

        for text in (
            '{"name":"","name":"","arguments":"{}","text":"Answer"}',
            '{"name":"wpab__ai__get-site-info","arguments":"{\\"a\\":1,\\"a\\":2}","text":""}',
        ):
            with self.subTest(text=text):
                generation = FakeSession(
                    notifications=[
                        completed_item(final_item(text=text)),
                        terminal(items=[final_item(text=text)]),
                    ]
                )
                result, _preflight, _generation = self.generate(payload, generation=generation)
                self.assertIsInstance(result, main.HttpError)
                self.assertEqual(result.code, "invalid_json_output")

    def test_model_the_account_does_not_report_starts_no_turn(self):
        missing_catalog = FakeSession(models={"data": [{"id": "gpt-5.5-other", "model": "gpt-5.5-other"}]})
        result, _preflight, generation = self.generate(self.valid_payload(), preflight=missing_catalog)
        self.assertIsInstance(result, main.HttpError)
        self.assertEqual(result.code, "workspace_unavailable")
        self.assertNotIn("turn/start", [method for method, _ in generation.requests])

    def test_mismatched_model_echo_is_refused_before_turn(self):
        generation = FakeSession(
            started=qualified_thread("thread_ws", model="other-model"),
            notifications=[terminal(items=[final_item()])],
        )
        result, _preflight, generation = self.generate(self.valid_payload(), generation=generation)
        self.assertIsInstance(result, main.HttpError)
        self.assertEqual(result.code, "workspace_unavailable")
        self.assertNotIn("turn/start", [method for method, _ in generation.requests])

        generation = FakeSession(
            turn_started={"turn": {"id": "turn_ws"}, "model": "other-model"},
            notifications=[terminal(items=[final_item()])],
        )
        result, _preflight, generation = self.generate(self.valid_payload(), generation=generation)
        self.assertIsInstance(result, main.HttpError)
        self.assertEqual(result.code, "workspace_unavailable")
        self.assertIn("turn/start", [method for method, _ in generation.requests])


class WorkspaceBindingTest(WorkspaceTestCase):
    def test_generation_process_must_match_the_same_workspace_before_submission(self):
        # The preflight account is unchanged, but the generation process sees
        # a different selected workspace for the same person.
        generation = FakeSession(rate_limits=RATE_B, notifications=[
            completed_item(final_item()), terminal(items=[final_item()]),
        ])
        result, _, generation = self.generate(self.valid_payload(), generation=generation)
        self.assertIsInstance(result, main.HttpError)
        self.assertEqual(result.code, "session_revision_mismatch")
        self.assertNotIn("turn/start", [name for name, _ in generation.requests])

    def test_lost_binding_cannot_reuse_old_revision_after_recovery(self):
        result, _, generation = self.generate(self.valid_payload(), preflight=FakeSession(rate_limits={"rateLimits": {}}))
        self.assertIsInstance(result, main.HttpError)
        self.assertEqual(result.code, "session_revision_mismatch")
        self.assertEqual(generation.requests, [])
        self.assertNotEqual(self.revision_a, self.state.ensure_session_revision(123, ACCOUNT_A, RATE_A))

    def test_pending_login_blocks_the_old_revision_before_a_turn(self):
        self.state._login_sessions["auth_pending"] = {"wpUserId": 123, "status": "pending"}
        result, _, generation = self.generate(self.valid_payload())
        self.assertIsInstance(result, main.HttpError)
        self.assertEqual(result.code, "session_revision_mismatch")
        self.assertNotIn("turn/start", [name for name, _ in generation.requests])

    def test_stale_revision_is_refused_before_submission(self):
        result, preflight, generation = self.generate(self.valid_payload(sessionRevision="sr_stale"))
        self.assertIsInstance(result, main.HttpError)
        self.assertEqual(result.code, "session_revision_mismatch")
        self.assertEqual(generation.requests, [])
        self.assertEqual([method for method, _ in preflight.requests], [
            "account/read", "account/rateLimits/read", "model/list",
        ])

    def test_revision_change_during_turn_discards_result(self):
        generation = FakeSession(
            notifications=[
                completed_item(final_item()),
                terminal(items=[final_item()]),
            ]
        )

        def rotate(_fixture, _timeout):
            self.state.ensure_session_revision(123, ACCOUNT_B, RATE_B)

        generation.on_wait = rotate
        result, _preflight, _generation = self.generate(self.valid_payload(), generation=generation)
        self.assertIsInstance(result, main.HttpError)
        self.assertEqual(result.code, "session_revision_mismatch")

    def test_missing_active_binding_is_refused_before_submission(self):
        self.state._remove_session_record(self.user_home)
        result, preflight, generation = self.generate(self.valid_payload())
        self.assertIsInstance(result, main.HttpError)
        self.assertEqual(result.code, "session_revision_mismatch")
        self.assertEqual(generation.requests, [])

    def test_byte_limits_refuse_oversize_input_and_output(self):
        oversize_input = self.valid_payload(input="x" * (main.WORKSPACE_MAX_INPUT_BYTES + 1))
        result, preflight, generation = self.generate(oversize_input)
        self.assertIsInstance(result, main.HttpError)
        self.assertEqual(result.code, "request_too_large")
        self.assertEqual(result.status, 413)
        self.assertEqual(preflight.requests, [])
        self.assertEqual(generation.requests, [])


class CollectWorkspaceReplyTest(unittest.TestCase):
    def collect(self, notifications, *, deadline=10.0, on_wait=None, turn_id="turn_ws"):
        session = FakeSession(notifications=notifications, on_wait=on_wait)
        absolute_deadline = time.monotonic() + deadline
        return main.collect_workspace_reply(session, "thread_ws", turn_id, absolute_deadline)

    def test_returns_one_final_item_and_deduplicates_identical_copies(self):
        item = final_item()
        text = self.collect([completed_item(item), terminal(items=[item])])
        self.assertEqual(text, "Final answer")

        # Terminal-only is also one identifiable final item.
        self.assertEqual(self.collect([terminal(items=[final_item()])]), "Final answer")

    def test_excludes_commentary_hidden_suppressed_and_reasoning(self):
        notifications = [
            completed_item(final_item("msg_commentary", "Working on it", phase="commentary")),
            completed_item(final_item("msg_hidden", "Hidden text", hidden=True)),
            completed_item(final_item("msg_suppressed", "Suppressed text", suppressed=True)),
            completed_item({"type": "reasoning", "id": "reason_1", "summary": "thinking"}),
            completed_item(final_item("msg_final", "Final answer", phase="final_answer")),
            terminal(items=[
                final_item("msg_commentary", "Working on it", phase="commentary"),
                final_item("msg_final", "Final answer", phase="final_answer"),
            ]),
        ]
        self.assertEqual(self.collect(notifications), "Final answer")

    def test_rejects_missing_identifier_conflicting_copies_and_two_final_messages(self):
        with self.assertRaises(main.HttpError) as caught:
            self.collect([terminal(items=[{"type": "agentMessage", "text": "Final"}])])
        self.assertEqual(caught.exception.code, "workspace_generation_failed")

        with self.assertRaises(main.HttpError) as caught:
            self.collect([
                completed_item(final_item("msg_1", "First copy")),
                completed_item(final_item("msg_1", "Conflicting copy")),
                terminal(items=[final_item("msg_1", "Conflicting copy")]),
            ])
        self.assertEqual(caught.exception.code, "workspace_generation_failed")

        with self.assertRaises(main.HttpError) as caught:
            self.collect([terminal(items=[
                final_item("msg_1", phase="final_answer"), final_item("msg_2", phase="final_answer"),
            ])])
        self.assertEqual(caught.exception.code, "workspace_generation_failed")

    def test_last_message_is_the_reply_when_codex_does_not_label_it(self):
        # A model with a code tool can write a lead-in, run code, then answer.
        lead_in, answer = final_item("msg_1", "Let me check"), final_item("msg_2", "Final answer")
        self.assertEqual(self.collect([completed_item(lead_in), completed_item(answer), terminal()]), "Final answer")
        self.assertEqual(self.collect([completed_item(lead_in), completed_item(answer),
                                       terminal(items=[lead_in, answer])]), "Final answer")
        # A declared answer wins, whichever unlabelled text surrounds it.
        declared = final_item("msg_3", "Declared answer", phase="final_answer")
        self.assertEqual(self.collect([completed_item(lead_in), completed_item(declared), completed_item(answer), terminal()]),
                         "Declared answer")

    def test_rejects_delta_only_and_missing_final_output(self):
        notifications = [
            {"method": "item/agentMessage/delta", "params": {
                "threadId": "thread_ws", "turnId": "turn_ws", "itemId": "msg_1", "delta": "Final answer",
            }},
            terminal(),
        ]
        with self.assertRaises(main.HttpError) as caught:
            self.collect(notifications)
        self.assertEqual(caught.exception.code, "workspace_generation_failed")

        with self.assertRaises(main.HttpError) as caught:
            self.collect([terminal(items=[final_item(text=" \n\t ")])])
        self.assertEqual(caught.exception.code, "workspace_generation_failed")

    def test_accepts_the_code_tools_own_helper_calls(self):
        # Recorded from Codex 0.179.0: exec code calling tools.list_mcp_resources().
        call = {"type": "mcpToolCall", "id": "exec-1", "server": "codex", "tool": "list_mcp_resources", "arguments": {}}
        started = {"method": "item/started", "params": {"threadId": "thread_ws", "turnId": "turn_ws",
                                                        "item": {**call, "status": "inProgress"}}}
        self.assertEqual(self.collect([
            started, completed_item({**call, "status": "completed"}), completed_item(final_item()),
            terminal(items=[{**call, "status": "completed"}, final_item()]),
        ]), "Final answer")

    def test_rejects_unrequested_tool_events(self):
        for item in (
            {"type": "commandExecution", "id": "cmd_1", "command": "ls"},
            {"type": "mcpToolCall", "id": "call_1", "tool": "fixture"},
            {"type": "mcpToolCall", "id": "call_3", "server": "other", "tool": "list_mcp_resources"},
            {"type": "dynamicToolCall", "id": "call_2", "tool": "fixture"},
        ):
            with self.subTest(item=item["type"]):
                with self.assertRaises(main.HttpError) as caught:
                    self.collect([completed_item(item), terminal(items=[final_item()])])
                self.assertEqual(caught.exception.code, "workspace_generation_failed")

    def test_rejects_mismatched_turn_completion(self):
        with self.assertRaises(TimeoutError):
            self.collect([terminal(turn_id="other_turn", items=[final_item()])])

    def test_rejects_oversize_output_with_byte_limit(self):
        with self.assertRaises(main.HttpError) as caught:
            self.collect([terminal(items=[final_item(text="x" * (main.WORKSPACE_MAX_OUTPUT_BYTES + 1))])])
        self.assertEqual(caught.exception.code, "request_too_large")
        self.assertEqual(caught.exception.status, 502)

    def test_rejects_late_completion(self):
        clock = [0.0]

        def late(_fixture, _timeout):
            clock[0] = 11.0

        with mock.patch.object(main.time, "monotonic", side_effect=lambda: clock[0]):
            with self.assertRaises(TimeoutError):
                self.collect([terminal(items=[final_item()])], deadline=10.0, on_wait=late)


class WorkspaceHttpDispatchTest(WorkspaceTestCase):
    def dispatch(self, body):
        handler = object.__new__(main.RuntimeHandler)
        raw = json.dumps(body).encode()
        handler.command = "POST"
        handler.path = "/v1/responses/workspace"
        handler.client_address = ("127.0.0.1", 1)
        # Real parsed headers: the private reader rejects repeated Content-Length values.
        handler.headers = http.client.parse_headers(io.BytesIO(
            f"Authorization: Bearer fixture-token\r\nContent-Length: {len(raw)}\r\n\r\n".encode("latin-1")
        ))
        handler.rfile = io.BytesIO(raw)
        responses = []
        handler._json_response = lambda payload, status=200, max_bytes=None: responses.append((payload, status))
        with mock.patch.object(main, "AUTH_TOKEN", "fixture-token"), \
            mock.patch.object(main, "STATE", self.state), \
            mock.patch.object(main, "codex_cli_version", return_value="0.179.0"):
            handler._dispatch()
        return responses[0]

    def test_private_dispatch_sanitizes_invalid_and_unavailable_errors(self):
        payload, status = self.dispatch(self.valid_payload(contractVersion=2))
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"]["code"], "invalid_request")
        self.assertEqual(payload["error"]["message"], "The Codex Workspace request is invalid.")
        self.assertNotIn("data", payload["error"])

        payload, status = self.dispatch(
            self.valid_payload(outputPolicy="required", maxOutputTokens=16384)
        )
        self.assertEqual(status, 409)
        self.assertEqual(payload["error"]["code"], "workspace_unavailable")
        self.assertEqual(
            payload["error"]["message"],
            "Codex Workspace is not available for this account or model.",
        )

    def test_private_dispatch_reads_a_bounded_body_before_parsing(self):
        # An oversized declared length is refused before a single body byte is read.
        handler = object.__new__(main.RuntimeHandler)
        handler.command = "POST"
        handler.path = "/v1/responses/workspace"
        handler.client_address = ("127.0.0.1", 1)
        handler.headers = http.client.parse_headers(io.BytesIO(
            f"Authorization: Bearer fixture-token\r\nContent-Length: {main.WORKSPACE_MAX_REQUEST_BYTES + 1}\r\n\r\n"
            .encode("latin-1")
        ))
        handler.rfile = io.BytesIO(b"{}")
        responses = []
        handler._json_response = lambda payload, status=200, max_bytes=None: responses.append((payload, status))
        with mock.patch.object(main, "AUTH_TOKEN", "fixture-token"), \
            mock.patch.object(main, "STATE", self.state):
            handler._dispatch()
        payload, status = responses[0]
        self.assertEqual(status, 413)
        self.assertEqual(payload["error"]["code"], "request_too_large")
        self.assertEqual(handler.rfile.tell(), 0)


if __name__ == "__main__":
    unittest.main()
