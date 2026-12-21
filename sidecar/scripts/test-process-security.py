#!/usr/bin/env python3
"""Exercise the real child-process boundary with an inert app-server fixture.

No Codex process, credentials, login, or billable generation is used.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import main  # noqa: E402


class ProcessSecurityTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="codex-process-security-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.home = self.root / "users" / "123"
        self.environment_report = self.root / "child-environment.json"
        fixture = self.root / "app-server-fixture.py"
        fixture.write_text(
            "import json, os, sys\n"
            "from pathlib import Path\n"
            # Tests clear the parent environment, so __ARGV__ cannot collide with
            # an inherited variable; they pop it before comparing environments.
            f"Path({str(self.environment_report)!r}).write_text(json.dumps({{**os.environ, '__ARGV__': sys.argv[1:]}}))\n"
            "if '--version' in sys.argv:\n"
            "    print('codex-cli fixture')\n"
            "    sys.exit(0)\n"
            "home = Path(os.environ['CODEX_HOME'])\n"
            "if 'debug' in sys.argv:\n"
            "    (home / 'debug-args').write_text(json.dumps(sys.argv[1:]))\n"
            "    models = [{'slug': 'account-model', 'display_name': 'Account model',\n"
            "         'apply_patch_tool_type': 'freeform', 'experimental_supported_tools': ['send_message_to_user_async'], 'supports_search_tool': True}, {'slug': 'other'}]\n"
            "    if (home / 'workspace-direct').exists(): models[0]['tool_mode'] = None\n"
            "    if (home / 'workspace-code-mode').exists(): models[0]['tool_mode'] = 'code_mode_only'\n"
            "    print(json.dumps({'models': models}))\n"
            "    sys.exit(0)\n"
            "if (home / 'private-failure').exists():\n"
            "    print('INVENTED-PRIVATE-CHILD-STDERR', file=sys.stderr, flush=True)\n"
            "    sys.exit(7)\n"
            "for line in sys.stdin:\n"
            "    message = json.loads(line)\n"
            "    if 'id' in message:\n"
            "        result = {}\n"
            "        if message['method'] == 'config/read' and not (home / 'ignore-config').exists():\n"
            "            key, path = sys.argv[-1].split('=', 1)\n"
            "            result = {'config': {key: json.loads(path)}}\n"
            "        if message['method'] == 'thread/start':\n"
            "            result = {'model': message['params'].get('model')}\n"
            "            if (home / 'substitute').exists():\n"
            "                result = {'model': 'other'}\n"
            "        print(json.dumps({'id': message['id'], 'result': result}), flush=True)\n",
            encoding="utf-8",
        )
        real_popen = subprocess.Popen
        self.real_popen = real_popen

        def launch_fixture(command, **kwargs):
            # Replace the external executable, keeping real environment, pipes,
            # reader thread, initialization and process cleanup behavior.
            return real_popen([sys.executable, str(fixture), *command[1:]], **kwargs)

        for patcher in (
            mock.patch.object(main.subprocess, "Popen", side_effect=launch_fixture),
            mock.patch.object(main, "STORAGE_ROOT", self.root),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def start_session(self, environment):
        with mock.patch.dict(os.environ, environment, clear=True):
            session = main.JsonRpcSession(self.home)
            try:
                session.start(initialize_timeout=5)
            finally:
                process = session._proc
                reader = session._reader
                session.close()
                if reader is not None:
                    reader.join(timeout=5)
                if process is not None and process.stdout is not None:
                    self.assertTrue(process.stdout.closed, "The app-server reader owns its output stream")
        return json.loads(self.environment_report.read_text(encoding="utf-8"))

    def test_generation_catalog_is_scoped_private_and_checked_before_use(self):
        with main.app_server_session(self.home, generation=True) as first:
            args = json.loads((self.home / "debug-args").read_text())
            self.assertEqual(args, ["--disable", "apps", "--disable", "plugins", "debug", "models"])
            path = Path(first._catalog_dir.name) / "models.json"
            self.assertEqual(path.parent.parent, self.home)
            if os.name == "posix":
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
            self.assertEqual(json.loads(path.read_text()), {"models": [
                {"slug": "account-model", "display_name": "Account model",
                 "apply_patch_tool_type": None, "supports_search_tool": False, "experimental_supported_tools": []},
                {"slug": "other", "apply_patch_tool_type": None, "supports_search_tool": False, "experimental_supported_tools": []},
            ]})
            args = json.loads(self.environment_report.read_text())["__ARGV__"]
            self.assertEqual(args[:-1], ["app-server", "--disable", "apps", "--disable", "plugins", "--config"])
            self.assertEqual(args[-1], "model_catalog_json=" + json.dumps(str(path.resolve()), ensure_ascii=False))
            self.assertEqual(first.request("thread/start", {"model": "account-model"})["model"], "account-model")
            for model in (None, "unknown", [], {}):
                with self.subTest(model=model), self.assertRaises(main.HttpError) as error:
                    first.request("thread/start", {"model": model})
                self.assertEqual(error.exception.code, "runtime_policy_rejected")
            (self.home / "substitute").touch()
            for requested in ("unknown", "account-model"):
                with self.subTest(requested=requested), self.assertRaises(main.HttpError) as error:
                    first.request("thread/start", {"model": requested})
                self.assertEqual(error.exception.code, "runtime_policy_rejected")
            self.assertEqual(first.request("thread/start", {})["model"], "other")
            with main.app_server_session(self.home, generation=True) as second:
                other = Path(second._catalog_dir.name)
                child = second._proc
                self.assertNotEqual(path.parent, other)
                self.assertTrue(path.is_file())
            for thread in (second._reader, second._stderr_reader):
                thread.join(timeout=5)
                self.assertFalse(thread.is_alive())
            self.assertTrue(all(stream.closed for stream in (child.stdin, child.stdout, child.stderr)))
            self.assertFalse(other.exists())
            self.assertTrue(path.is_file())
        self.assertFalse(path.parent.exists())

    def test_configuration_ignored_is_fatal_and_cleans_up(self):
        self.home.mkdir(parents=True)
        (self.home / "ignore-config").touch()
        with self.assertRaises(main.HttpError) as error:
            with main.app_server_session(self.home, generation=True):
                self.fail("Must not start a turn")
        self.assertEqual(error.exception.code, "runtime_policy_rejected")
        self.assertEqual(list(self.home.glob(".wp-models-*")), [])

    def test_workspace_rejects_changed_or_unconfirmed_direct_tool_metadata(self):
        self.home.mkdir(parents=True)
        for marker, allowed in (("workspace-direct", True), ("workspace-code-mode", False), (None, True)):
            with self.subTest(marker=marker):
                if marker:
                    (self.home / marker).touch()
                try:
                    if allowed:
                        with main.app_server_session(self.home, generation=True, workspace_model="account-model") as session:
                            self.assertEqual(session.request("thread/start", {"model": "account-model"})["model"], "account-model")
                            catalog = json.loads((Path(session._catalog_dir.name) / "models.json").read_text())
                            self.assertEqual(catalog["models"][0]["tool_mode"], "direct")
                    else:
                        with self.assertRaises(main.HttpError), main.app_server_session(
                            self.home, generation=True, workspace_model="account-model"
                        ):
                            self.fail("Workspace accepted a model without verified direct-tool metadata")
                finally:
                    if marker:
                        (self.home / marker).unlink()
                self.assertEqual(list(self.home.glob(".wp-models-*")), [])

    def test_private_app_server_failure_does_not_write_child_stderr_to_the_journal(self):
        self.home.mkdir(parents=True)
        (self.home / "private-failure").touch()
        for private in (False, True):
            with self.subTest(private=private), contextlib.redirect_stderr(io.StringIO()) as journal:
                with self.assertRaises(RuntimeError) as caught:
                    with main.app_server_session(self.home, private=private):
                        self.fail("Fixture should exit before the handshake")
                self.assertEqual("INVENTED-PRIVATE-CHILD-STDERR" in str(caught.exception), not private)
                self.assertEqual("INVENTED-PRIVATE-CHILD-STDERR" in journal.getvalue(), not private)

    @unittest.skipUnless(os.name == "posix", "The optional atomic runtime installer targets Linux")
    def test_runtime_upgrade_during_model_discovery_keeps_the_same_cli_for_launch(self):
        current = self.root / "current"
        for folder in ("first", "second"):
            (self.root / folder).mkdir()
        current.symlink_to("first", target_is_directory=True)
        original = main.write_generation_catalog

        def switch(*args, **kwargs):
            models = original(*args, **kwargs)
            current.unlink()
            current.symlink_to("second", target_is_directory=True)
            return models

        with mock.patch.object(main, "CODEX_BIN", str(current / "codex")):
            with mock.patch.object(main, "write_generation_catalog", side_effect=switch):
                with main.app_server_session(self.home, generation=True):
                    pass
            with main.app_server_session(self.home, generation=True):
                pass
        self.assertEqual([call.args[0][0] for call in main.subprocess.Popen.call_args_list],
                         [str(self.root / folder / "codex") for folder in ("first", "first", "second", "second")])

    def test_diagnostic_catalog_is_bundled_and_control_session_needs_no_catalog(self):
        with main.app_server_session(self.home):
            self.assertFalse((self.home / "debug-args").exists())
        session = main.JsonRpcSession(self.home, catalog="diagnostic")
        try:
            session.start()
            self.assertEqual(json.loads((self.home / "debug-args").read_text())[-1], "--bundled")
        finally:
            session.close()

    def test_invalid_or_unavailable_catalog_never_falls_back_to_unrestricted_generation(self):
        for data in (b"private-output", b"null", b"{}", b'{"models":[]}', b'{"models":[null]}',
                     b'{"models":[{"slug":" " }]}', b'{"models":[{"slug":"x"},{"slug":"x"}]}',
                     subprocess.TimeoutExpired("private-output", 1), OSError("private-output"),
                     subprocess.CalledProcessError(1, "private-output")):
            with self.subTest(data=data), mock.patch.dict(os.environ, {"CODEX_WP_BEARER_TOKEN": "private-secret"}):
                with mock.patch.object(main.subprocess, "run", return_value=mock.Mock(stdout=data),
                                       side_effect=data if isinstance(data, Exception) else None) as run:
                    with self.assertRaises(main.HttpError) as error, main.app_server_session(self.home, generation=True):
                        self.fail("Missing policy should prevent any app-server launch")
                    self.assertNotIn("CODEX_WP_BEARER_TOKEN", run.call_args.kwargs["env"])
                    self.assertEqual(run.call_args.kwargs["env"]["CODEX_HOME"], str(self.home))
                    self.assertEqual(run.call_args.kwargs["stderr"], subprocess.DEVNULL)
                    self.assertEqual(error.exception.code, "runtime_policy_rejected")
                    self.assertNotIn("private", str(error.exception))
                    self.assertEqual(list(self.home.glob(".wp-models-*")), [])
                    self.assertFalse(self.environment_report.exists())

    def test_app_server_child_receives_only_runtime_paths_and_scoped_homes(self):
        environment = self.start_session({
            "PATH": "/fixture/bin",
            "PATHEXT": ".EXE;.CMD",
            "SYSTEMROOT": "C:\\Windows",
            "WINDIR": "C:\\Windows",
            "SSL_CERT_FILE": "/etc/ssl/certs/custom-ca.pem",
            "SSL_CERT_DIR": "/etc/ssl/certs",
            "CODEX_CA_CERTIFICATE": "/etc/ssl/certs/codex-ca.pem",
            "HOME": "/shared/service-home",
            "USERPROFILE": "C:\\Users\\service",
            "CODEX_HOME": "/shared/codex-home",
            "CODEX_WP_BEARER_TOKEN": "fixture-bearer",
            "OPENAI_API_KEY": "fixture-api-key",
            "DATABASE_PASSWORD": "fixture-password",
            "UNCLASSIFIED_CREDENTIAL": "fixture-credential",
            "HTTPS_PROXY": "https://fixture-credential@proxy.example.test",
            "HTTP_PROXY": "http://proxy.example.test:3128",
            "ALL_PROXY": "socks5://proxy.example.test:1080",
            "no_proxy": "127.0.0.1,localhost",
            "CODEX_WP_STORAGE_ROOT": "/shared/storage",
            "TEMP": "/shared/temp",
        })
        # The real child receives the account-backed feature opt-outs.
        self.assertEqual(
            environment.pop("__ARGV__"),
            ["app-server", "--disable", "apps", "--disable", "plugins"],
        )
        # CPython may add LC_CTYPE while coercing the fixture's empty locale.
        environment.pop("LC_CTYPE", None)
        self.assertEqual(environment, {
            "PATH": "/fixture/bin",
            "PATHEXT": ".EXE;.CMD",
            "SYSTEMROOT": "C:\\Windows",
            "WINDIR": "C:\\Windows",
            "SSL_CERT_FILE": "/etc/ssl/certs/custom-ca.pem",
            "SSL_CERT_DIR": "/etc/ssl/certs",
            "CODEX_CA_CERTIFICATE": "/etc/ssl/certs/codex-ca.pem",
            # Proxy settings are operator network configuration: Codex honors
            # them by default and proxy-only hosts cannot reach chatgpt.com
            # without them. Lowercase spellings pass through as written.
            "HTTPS_PROXY": "https://fixture-credential@proxy.example.test",
            "HTTP_PROXY": "http://proxy.example.test:3128",
            "ALL_PROXY": "socks5://proxy.example.test:1080",
            # Windows os.environ canonicalizes names to uppercase; POSIX keeps
            # the operator's original spelling.
            ("NO_PROXY" if os.name == "nt" else "no_proxy"): "127.0.0.1,localhost",
            "HOME": str(self.home),
            "USERPROFILE": str(self.home),
            "CODEX_HOME": str(self.home),
        })

    def test_app_server_starts_without_optional_parent_path_variables(self):
        environment = self.start_session({"CODEX_WP_BEARER_TOKEN": "fixture-bearer"})
        environment.pop("__ARGV__")
        environment.pop("LC_CTYPE", None)
        self.assertEqual(environment, {
            "HOME": str(self.home),
            "USERPROFILE": str(self.home),
            "CODEX_HOME": str(self.home),
        })

    def test_version_diagnostic_also_excludes_parent_secrets_and_shared_homes(self):
        with mock.patch.dict(os.environ, {
            "PATH": "/fixture/bin",
            "HOME": "/shared/service-home",
            "CODEX_WP_BEARER_TOKEN": "fixture-bearer",
            "UNCLASSIFIED_CREDENTIAL": "fixture-credential",
        }, clear=True):
            result = main._check_codex_cli()
        self.assertEqual(result["status"], "pass")
        environment = json.loads(self.environment_report.read_text(encoding="utf-8"))
        self.assertEqual(environment.pop("__ARGV__"), ["--version"])
        environment.pop("LC_CTYPE", None)
        self.assertEqual(environment, {
            "PATH": "/fixture/bin",
            "HOME": str(self.root / "_diagnostics"),
            "USERPROFILE": str(self.root / "_diagnostics"),
            "CODEX_HOME": str(self.root / "_diagnostics"),
        })

    def test_login_start_failures_terminate_the_real_child(self):
        # start_login owns the app-server until its watcher thread takes over.
        # A child that never answers initialize, or a failed device-code
        # request, must not leave that child running with the user's CODEX_HOME.
        login_fixture = self.root / "login-error-fixture.py"
        login_fixture.write_text(
            "import json, sys\n"
            "for line in sys.stdin:\n"
            "    message = json.loads(line)\n"
            "    if 'id' not in message:\n"
            "        continue\n"
            "    if message.get('method') == 'initialize':\n"
            "        print(json.dumps({'id': message['id'], 'result': {}}), flush=True)\n"
            "    else:\n"
            "        print(json.dumps({'id': message['id'], 'error': {'code': -32000, 'message': 'login unavailable'}}), flush=True)\n",
            encoding="utf-8",
        )
        scenarios = {
            "initialize timeout": ([sys.executable, "-c", "import time; time.sleep(30)"], TimeoutError, 0.3),
            "device-code request error": ([sys.executable, str(login_fixture)], main.JsonRpcError, 10),
        }
        for name, (argv, expected, request_timeout) in scenarios.items():
            with self.subTest(name):
                processes = []

                def launch(_command, **kwargs):
                    process = self.real_popen(argv, **kwargs)
                    processes.append(process)
                    return process

                state = main.RuntimeState()
                try:
                    with mock.patch.object(main.subprocess, "Popen", side_effect=launch), \
                        mock.patch.object(main, "REQUEST_TIMEOUT", request_timeout):
                        with self.assertRaises(expected):
                            state.start_login(123)
                    self.assertEqual(len(processes), 1)
                    self.assertIsNotNone(processes[0].poll(), f"{name} left the login child running")
                    self.assertEqual(state._login_sessions, {})
                finally:
                    for process in processes:
                        if process.poll() is None:
                            process.kill()
                        process.wait(timeout=5)
                        for stream in (process.stdout, process.stderr):
                            if stream is not None:
                                stream.close()

    def test_launch_failure_reports_codex_stderr(self):
        # Codex explains a refused launch (for example an unknown `--disable`
        # feature name) only on stderr and exits before answering initialize.
        # The session must surface a short tail of it instead of just the code.
        script = (
            "import sys\n"
            "for index in range(1, 9):\n"
            "    print(f'line-{index} ' + 'x' * 300, file=sys.stderr)\n"
            "print('Error: Unknown feature flag: apps', file=sys.stderr)\n"
            "sys.exit(1)\n"
        )
        processes = []

        def launch(_command, **kwargs):
            process = self.real_popen([sys.executable, "-c", script], **kwargs)
            processes.append(process)
            return process

        session = main.JsonRpcSession(self.home)
        journal = io.StringIO()
        try:
            with mock.patch.object(main.subprocess, "Popen", side_effect=launch), \
                contextlib.redirect_stderr(journal):
                with self.assertRaises(RuntimeError) as raised:
                    session.start(initialize_timeout=5)
                # The journal line is written by the reader thread after the
                # waiter wakes; join it while stderr is still redirected.
                if session._reader is not None:
                    session._reader.join(timeout=5)
        finally:
            session.close()
            for thread in (session._reader, session._stderr_reader):
                if thread is not None:
                    thread.join(timeout=5)
            for process in processes:
                if process.stdout is not None:
                    process.stdout.close()
        message = str(raised.exception)
        self.assertIn("exited unexpectedly with code 1", message)
        self.assertIn("Codex reported:", message)
        self.assertIn("Unknown feature flag: apps", message)
        # Only a short, bounded tail is kept: the oldest lines drop out and
        # each retained line is truncated.
        self.assertNotIn("line-1 ", message)
        self.assertIn("line-8", message)
        self.assertLess(len(message), 1400)
        # The same message reaches the service journal once.
        self.assertEqual(journal.getvalue().count("Unknown feature flag: apps"), 1)

    def test_initialize_timeout_terminates_the_real_child(self):
        # An inert real child never answers initialize. A failed session must
        # not leave it running after the context manager raises the timeout.
        session = main.JsonRpcSession(self.home)
        processes = []

        def launch_unresponsive_child(_command, **kwargs):
            process = self.real_popen([sys.executable, "-c", "import time; time.sleep(30)"], **kwargs)
            processes.append(process)
            return process

        try:
            with mock.patch.object(main.subprocess, "Popen", side_effect=launch_unresponsive_child), \
                mock.patch.object(main, "JsonRpcSession", return_value=session), \
                mock.patch.object(main, "REQUEST_TIMEOUT", 0.1):
                with self.assertRaises(TimeoutError):
                    with main.app_server_session(self.home):
                        self.fail("An unanswered initialize must not enter the session")
            self.assertEqual(len(processes), 1)
            self.assertIsNotNone(processes[0].poll(), "Timed-out initialization left a child running")
        finally:
            # Keep the regression test hygienic even before the fix is applied.
            session.close()
            if session._reader is not None:
                session._reader.join(timeout=5)
            for process in processes:
                if process.stdout is not None:
                    process.stdout.close()


if __name__ == "__main__":
    unittest.main()
