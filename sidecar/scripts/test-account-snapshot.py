#!/usr/bin/env python3
"""Regression tests for managed-auth refresh during account snapshots."""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

import main  # noqa: E402


class AccountSnapshotTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.storage_root = Path(temp.name)
        self.codex_home = self.storage_root / "users" / "123"
        self.codex_home.mkdir(parents=True)
        # Placeholder only: no real credentials or Codex process are used.
        (self.codex_home / "auth.json").write_text("{}", encoding="utf-8")
        patcher = mock.patch.object(main, "STORAGE_ROOT", self.storage_root)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_snapshot_requests_managed_token_refresh_before_reading_metadata(self):
        with mock.patch.object(main, "app_server_session") as open_session:
            session = open_session.return_value.__enter__.return_value
            session.request.side_effect = [
                {"account": {"type": "chatgpt", "email": "test@example.test", "planType": "plus"}},
                {"rateLimits": {"remaining": 5}},
                {"data": [{"model": "test-model", "isDefault": True}]},
                {"imageGeneration": False},
            ]

            snapshot = main.RuntimeState().account_snapshot(123)

        self.assertEqual(
            session.request.call_args_list,
            [
                mock.call("account/read", {"refreshToken": True}, timeout=main.REQUEST_TIMEOUT),
                mock.call("account/rateLimits/read", timeout=main.REQUEST_TIMEOUT),
                mock.call("model/list", {"includeHidden": False}, timeout=main.REQUEST_TIMEOUT),
                mock.call("modelProvider/capabilities/read", {}, timeout=main.REQUEST_TIMEOUT),
            ],
        )
        self.assertEqual(snapshot["account"]["authMode"], "chatgpt")
        self.assertEqual(snapshot["defaultModel"], "test-model")
        self.assertEqual(snapshot["rateLimits"], {"remaining": 5})

    def test_missing_auth_does_not_start_an_app_server(self):
        with mock.patch.object(main, "app_server_session") as open_session:
            with self.assertRaises(main.HttpError) as caught:
                main.RuntimeState().account_snapshot(456)

        self.assertEqual(caught.exception.code, "auth_required")
        open_session.assert_not_called()

    def test_failed_refresh_does_not_read_further_account_metadata(self):
        with mock.patch.object(main, "app_server_session") as open_session:
            session = open_session.return_value.__enter__.return_value
            session.request.side_effect = main.JsonRpcError("Refresh failed.")

            with self.assertRaisesRegex(main.JsonRpcError, "Refresh failed"):
                main.RuntimeState().account_snapshot(123)

        session.request.assert_called_once_with(
            "account/read", {"refreshToken": True}, timeout=main.REQUEST_TIMEOUT
        )

    def _snapshot(self, state, account, models=None, rate_limits=None, capabilities=None):
        with mock.patch.object(main, "app_server_session") as open_session:
            session = open_session.return_value.__enter__.return_value
            session.request.side_effect = [
                account,
                rate_limits if rate_limits is not None else {"accountId": "acct-a", "rateLimits": {}},
                {"data": models if models is not None else [
                    {"id": "gpt-5.5", "model": "gpt-5.5", "isDefault": True},
                    {"id": "unknown-model", "model": "unknown-model"},
                ]},
                capabilities if capabilities is not None else {"imageGeneration": True},
            ]
            return state.account_snapshot(123)

    def test_snapshot_publishes_workflow_capabilities_and_opaque_revision(self):
        account = {"account": {"type": "chatgpt", "email": "test@example.test", "planType": "plus",
                               "workspaceName": "Fixture Workspace"}, "userId": "user-a"}
        state = main.RuntimeState()
        with mock.patch.object(main, "codex_cli_version", return_value="0.179.0"):
            snapshot = self._snapshot(state, account)

        workflows = snapshot["capabilities"]["workflows"]
        self.assertEqual(workflows["version"], 2)
        self.assertEqual(workflows["cli"], "0.179.0")
        self.assertEqual(workflows["validForSeconds"], 7200)
        self.assertEqual(workflows["runtime"], "codex")
        self.assertTrue(workflows["text"]["gpt-5.5"]["workspace"])
        self.assertTrue(workflows["text"]["gpt-5.5"]["decisions"])
        self.assertFalse(workflows["text"]["gpt-5.5"]["hardMaxOutputTokens"])
        self.assertEqual(workflows["text"]["unknown-model"], workflows["text"]["gpt-5.5"])
        self.assertFalse(workflows["imageEditing"])
        self.assertIsNone(workflows["imageModel"])
        self.assertNotIn("test@example.test", workflows["sessionRevision"])
        self.assertTrue(snapshot["capabilities"]["imageGeneration"])
        self.assertEqual(snapshot["capabilities"]["webSearch"], False)
        self.assertTrue(state.matches_session_revision(123, workflows["sessionRevision"], account, {"accountId": "acct-a", "rateLimits": {}}))

    def test_revision_is_stable_for_same_binding_and_rotates_on_account_change_or_clear(self):
        account_a = {"account": {"type": "chatgpt", "email": "a@example.test", "planType": "plus",
                                 "workspaceName": "Workspace A"}, "userId": "user-a"}
        account_b = {"account": {"type": "chatgpt", "email": "b@example.test", "planType": "plus",
                                 "workspaceName": "Workspace B"}, "userId": "user-b"}
        state = main.RuntimeState()
        with mock.patch.object(main, "codex_cli_version", return_value="0.179.0"):
            first = self._snapshot(state, account_a)
            second = self._snapshot(state, account_a)
            changed = self._snapshot(state, account_b)
        rev_a = first["capabilities"]["workflows"]["sessionRevision"]
        self.assertEqual(rev_a, second["capabilities"]["workflows"]["sessionRevision"])
        rev_b = changed["capabilities"]["workflows"]["sessionRevision"]
        self.assertNotEqual(rev_a, rev_b)
        self.assertFalse(state.matches_session_revision(123, rev_a, account_b, {"accountId": "acct-a", "rateLimits": {}}))
        state.clear_session(123)
        self.assertFalse(state.matches_session_revision(123, rev_b, account_b, {"accountId": "acct-a", "rateLimits": {}}))
        self.assertFalse((self.codex_home / main.SESSION_RECORD_FILE).exists())

    def test_same_person_switching_workspace_rotates_revision_and_missing_id_withholds_workflows(self):
        # The stock v2 usage response has an optional TOP-LEVEL accountId.
        # Both workspaces can share the same person, plan and display name.
        account = {"account": {"type": "chatgpt", "email": "same@example.test", "planType": "plus",
                               "workspaceName": None}, "userId": "same-user"}
        state = main.RuntimeState()
        rate_a = {"accountId": "workspace-a", "rateLimits": {}}
        rate_b = {"accountId": "workspace-b", "rateLimits": {}}
        with mock.patch.object(main, "codex_cli_version", return_value="0.179.0"):
            first = self._snapshot(state, account, rate_limits=rate_a)
            second = self._snapshot(state, account, rate_limits=rate_b)
            revision_a = first["capabilities"]["workflows"]["sessionRevision"]
            revision_b = second["capabilities"]["workflows"]["sessionRevision"]
            self.assertNotEqual(revision_a, revision_b)
            self.assertFalse(state.matches_session_revision(123, revision_a, account, rate_b))
            self.assertTrue(state.matches_session_revision(123, revision_b, account, rate_b))
            for missing in ({"rateLimits": {}}, {"accountId": None, "rateLimits": {"accountId": "workspace-b"}}):
                with self.subTest(missing=missing):
                    snapshot = self._snapshot(state, account, rate_limits=missing)
                    self.assertNotIn("workflows", snapshot["capabilities"])
                    self.assertFalse(state.matches_session_revision(123, revision_b, account, rate_b))
                    self.assertFalse((self.codex_home / main.SESSION_RECORD_FILE).exists())
            for routing in ([], {}, {"chatgptAccountId": "workspace-a"}):
                self.assertIsNone(main.account_binding_fingerprint({**account, "workspaceRouting": routing}, rate_b))
            self.assertEqual(
                main.account_binding_fingerprint({**account, "workspaceRouting": {"chatgptAccountId": "workspace-b"}}, rate_b),
                main.account_binding_fingerprint(account, rate_b),
            )
            recovered = self._snapshot(state, account, rate_limits=rate_b)
            self.assertNotEqual(revision_b, recovered["capabilities"]["workflows"]["sessionRevision"])

    def test_active_login_cannot_recreate_a_workflow_revision(self):
        account = {"account": {"type": "chatgpt", "email": "test@example.test", "planType": "plus"},
                   "userId": "user-a"}
        state = main.RuntimeState()
        with mock.patch.object(main, "codex_cli_version", return_value="0.179.0"):
            original = self._snapshot(state, account)["capabilities"]["workflows"]["sessionRevision"]
            state._login_sessions["auth_pending"] = {"wpUserId": 123, "status": "pending"}
            pending = self._snapshot(state, account)
            self.assertNotIn("workflows", pending["capabilities"])
            self.assertFalse(state.matches_session_revision(123, original, account, {"accountId": "acct-a", "rateLimits": {}}))
            state._login_sessions["auth_pending"]["status"] = "completed"
            refreshed = self._snapshot(state, account)
            self.assertNotEqual(original, refreshed["capabilities"]["workflows"]["sessionRevision"])

    def test_disconnect_stops_pending_login_before_removing_auth(self):
        state = main.RuntimeState()
        # Simulate the helper's final file write during process shutdown. If
        # auth is removed first, an overlapping login resurrects the session.
        rpc = mock.Mock()
        rpc.close.side_effect = lambda: (self.codex_home / "auth.json").write_text("{}", encoding="utf-8")
        state._login_sessions["auth_pending"] = {"wpUserId": 123, "status": "pending", "_rpc": rpc}
        state.clear_session(123)
        rpc.close.assert_called_once_with()
        self.assertFalse((self.codex_home / "auth.json").exists())
        self.assertNotEqual(state._login_sessions["auth_pending"]["status"], "pending")

    def test_workspace_snapshot_advertises_every_model_the_account_lists(self):
        account = {"account": {"type": "chatgpt", "email": "test@example.test", "planType": "plus"},
                   "userId": "user-a"}
        listed = ["gpt-6.2-sol", "gpt-6-astra", "gpt-5.5"]
        for cli in ("0.179.0", "0.180.0"):
            with self.subTest(cli=cli), mock.patch.object(main, "codex_cli_version", return_value=cli):
                snapshot = self._snapshot(main.RuntimeState(), account, models=[{"id": m, "model": m} for m in listed])
                text = snapshot["capabilities"]["workflows"]["text"]
                self.assertEqual(list(text), listed)
                self.assertTrue(all(facts["workspace"] and facts["decisions"] for facts in text.values()))

    def test_unverified_binding_or_unknown_cli_withholds_workflows(self):
        api_key_account = {"account": {"type": "apiKey"}}
        state = main.RuntimeState()
        with mock.patch.object(main, "codex_cli_version", return_value="0.179.0"):
            snapshot = self._snapshot(state, api_key_account)
        self.assertNotIn("workflows", snapshot["capabilities"])

        chatgpt_account = {"account": {"type": "chatgpt", "email": "test@example.test", "planType": "plus"}, "userId": "user-a"}
        with mock.patch.object(main, "codex_cli_version", return_value=None):
            snapshot = self._snapshot(state, chatgpt_account)
        self.assertNotIn("workflows", snapshot["capabilities"])

    def test_untested_stable_cli_keeps_workspace_and_withholds_image_editing(self):
        account = {"account": {"type": "chatgpt", "email": "test@example.test", "planType": "plus"}, "userId": "user-a"}
        with mock.patch.object(main, "codex_cli_version", return_value="9.9.9"):
            snapshot = self._snapshot(main.RuntimeState(), account)
        workflows = snapshot["capabilities"]["workflows"]
        self.assertTrue(workflows["text"]["gpt-5.5"]["workspace"])
        self.assertFalse(workflows["imageEditing"])
        self.assertIsNone(workflows["imageModel"])


if __name__ == "__main__":
    unittest.main()
