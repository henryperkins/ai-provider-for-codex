"""Negative controls for the local gate. No Docker, WordPress or network required."""

import argparse
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest import mock
import zipfile

from artifacts import ROOT, SLUG, fetch, sha256, verify_zip
from codex_release import BINARIES, UPSTREAM, activate, latest_release
from run import LATEST, QUALIFIED, WORKFLOWS, Run, browser_workflow_calls, matrix, requirements_failed, summarize_workflows


class GateTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.source = self.root / "source"
        self.source.mkdir()
        (self.source / "src").mkdir()
        (self.source / "src/test.php").write_text("hello")
        (self.source / "readme.txt").write_text("readme")
        self.zip = self.root / "plugin.zip"
        self.manifest = self.root / "manifest"
        self.files = {"src/test.php": "hello", "readme.txt": "readme"}

    def package(self, files):
        with zipfile.ZipFile(self.zip, "w") as archive:
            for name, data in files.items():
                archive.writestr(f"{SLUG}/{name}", data)
        return verify_zip(self.zip, self.source, self.manifest)

    def test_zip_requires_exact_bytes_and_file_set(self):
        self.assertEqual(self.package(self.files)["files"], 2)
        for files in ({"readme.txt": "readme"}, {**self.files, "readme.txt": "README"},
                      {**self.files, "extra": "secret"}, {**self.files, "scripts/verify.php": "test"},
                      {**self.files, "../escape": ""}, {**self.files, "Readme.txt": "readme"}):
            with self.subTest(files=files), self.assertRaises(ValueError):
                self.package(files)

    def test_offline_cache_is_verified_without_fallback(self):
        path = self.source / "readme.txt"
        digest = sha256(path)
        with mock.patch("artifacts.subprocess.run") as download:
            self.assertEqual(fetch(path, "", digest, True), path)
            path.write_text("changed")
            with self.assertRaises(ValueError):
                fetch(path, "", digest, True)
            with self.assertRaises(ValueError):
                fetch(self.root / "absent", "", digest, True)
            download.assert_not_called()

    def test_matrix_contains_report_pair_and_newest_pair(self):
        rows = matrix(False)
        self.assertEqual(len(rows), len(set(rows)))
        self.assertIn(("7.2", "8.4", "1.6.0", "0.7.3"), rows)
        self.assertIn(LATEST, rows)
        self.assertEqual(matrix(True), [LATEST])
        for core in ("7.0.7", "7.1.3", "7.2"):
            for php in ("7.4", "8.3"):
                self.assertIn((core, php, "", ""), rows)
                self.assertIn((core, php, "1.6.0", "0.7.4"), rows)

    def test_online_resolves_new_stable_and_rejects_ambiguous_assets(self):
        assets = [{"name": binary + "-x86_64-unknown-linux-musl.tar.gz", "digest": "sha256:" + char * 64}
                  for (_, binary), char in zip(BINARIES, "ab")]
        data = {"tag_name": "rust-v0.200.1", "draft": False, "prerelease": False, "assets": assets}
        with mock.patch("codex_release.subprocess.check_output", return_value=json.dumps(data)) as get:
            self.assertEqual(latest_release("0.199.3", {}), ("0.200.1", {
                "cli_archive": "a" * 64, "host_archive": "b" * 64,
            }))
            self.assertEqual(get.call_args.args[0][-1], UPSTREAM)
            with self.assertRaises(ValueError):
                latest_release("0.200.1", {"0.200.1": {"cli_archive": "c" * 64}})
            for change in ({"draft": True}, {"prerelease": True}, {"tag_name": "rust-v0.200.2-beta"},
                           {"tag_name": "rust-v0.199.2"}, {"tag_name": "rust-v../../cli"},
                           {"assets": assets[:1]}, {"assets": assets * 2},
                           {"assets": [assets[0], dict(assets[1], digest="sha256:invalid")]}):
                with self.subTest(change=change), self.assertRaises(ValueError):
                    get.return_value = json.dumps({**data, **change})
                    latest_release("0.199.3", {})

    def test_activation_is_atomic_and_never_downgrades_or_overwrites_an_unmanaged_path(self):
        root = self.root / "runtime"
        release = {}
        for key, binary in BINARIES:
            (self.source / binary).write_bytes(key.encode())
            release[key] = sha256(self.source / binary)
        cli = activate(root, "1.0.1", self.source, release)
        self.assertEqual(cli.read_bytes(), b"cli")
        old = cli.resolve()
        for version, inputs in (("1.0.0", release), ("1.0.2", dict(release, host="0" * 64))):
            with self.assertRaises(ValueError):
                activate(root, version, self.source, inputs)
            self.assertEqual(cli.resolve(), old)
        linked = root / "rust-v1.0.3"
        linked.mkdir()
        (linked / "codex").symlink_to(old)
        (linked / "codex-code-mode-host").symlink_to(old.with_name("codex-code-mode-host"))
        with self.assertRaises(ValueError):
            activate(root, "1.0.3", self.source, release)
        self.assertEqual(cli.resolve(), old)
        activate(root, "1.0.2", self.source, release)
        self.assertEqual(cli.resolve().parent.name, "rust-v1.0.2")
        self.assertEqual(old.read_bytes(), b"cli")
        self.assertEqual((cli.parent / "codex-code-mode-host").read_bytes(), b"host")
        activate(root, "1.0.2", self.source, release)
        cli.parent.unlink()
        cli.parent.write_bytes(b"unmanaged")
        with self.assertRaises(ValueError):
            activate(root, "1.0.3", self.source, release)
        self.assertEqual(cli.parent.read_bytes(), b"unmanaged")

    def test_windows_selects_the_published_executables_and_ignores_zip_files(self):
        assets = [{"name": binary + "-x86_64-pc-windows-msvc.exe" + ext, "digest": "sha256:" + char * 64}
                  for _, binary in BINARIES for ext, char in (("", "c"), (".zip", "d"))]
        data = dict(tag_name="rust-v1.0.0", draft=False, prerelease=False, assets=assets)
        with mock.patch("codex_release.subprocess.check_output", return_value=json.dumps(data)):
            self.assertEqual(latest_release("0.1.0", {}, windows=True),
                             ("1.0.0", {"cli": "c" * 64, "host": "c" * 64}))

    def test_failed_surface_does_not_activate_even_if_later_checks_pass(self):
        args = argparse.Namespace(suite="codex", out=self.root, cache=self.root, offline=False)
        run = Run(args, self.root)
        run.source = ROOT

        def check(name, *args, **kwargs):
            run.report["steps"].append({"name": name, "status": "failed" if name.startswith("probe-") else "passed"})

        with (mock.patch("run.latest_release", return_value=(QUALIFIED, {})),
              mock.patch("run.codex_assets"), mock.patch.object(run, "step", side_effect=check),
              mock.patch.object(run, "image", return_value="local"), mock.patch("run.activate") as install,
              redirect_stdout(io.StringIO())):
            run.codex("codex", self.root / "runtime")
            self.assertEqual([s["status"] for s in run.report["steps"]], ["passed", "failed", "passed", "passed"])
            install.assert_not_called()

    def test_failed_probe_or_php_warning_survives_a_later_success(self):
        args = argparse.Namespace(suite="comparisons", out=self.root, cache=self.root, offline=True)
        run = Run(args, self.root)
        with redirect_stdout(io.StringIO()):
            for name, code, passed in (
                ("probe", "raise SystemExit(7)", False), ("php", "print('Warning: fixture')", False),
                ("mock", "print('Traceback (most recent call last):')", False),
                ("pipe", "print('../app/main.py:245: ResourceWarning: unclosed file')", False),
                ("smoke", "print('OK')", True),
            ):
                self.assertEqual(run.step(name, [sys.executable, "-c", code], required=False), passed)
        self.assertEqual([row["exit"] for row in run.report["steps"]], [7, 0, 0, 0, 0])
        self.assertEqual([row["status"] for row in run.report["steps"]], ["failed"] * 4 + ["passed"])

    def test_full_coverage_on_a_later_site_does_not_mask_a_gap(self):
        args = argparse.Namespace(suite="wordpress", out=self.root, cache=self.root, offline=True)
        run = Run(args, self.root)
        with redirect_stdout(io.StringIO()):
            for name, missing in [("first", '{"speech":"unsupported_model"}'), ("second", "{}")]:
                record = 'FEATURES {"unsupported":' + missing + '}'
                self.assertTrue(run.step(name, [sys.executable, "-c", f"print({record!r})"]))
        self.assertEqual(run.report["feature_support"], "partial")

    def test_requested_workflows_require_positive_evidence(self):
        names = list(WORKFLOWS)

        def record(workflow, source, outcome, **extra):
            return dict({"workflow": workflow, "source": source, "outcome": outcome,
                         "policy": "verified_edit" if workflow == "image_edit" else "model_default",
                         "runtime": QUALIFIED if source == "cli" else "fixture", "model": "fixture-model",
                         "actions": {"generations": 1}, "reason": "" if outcome.endswith("_success") else "fixture",
                         "capEnforced": False, "step": "fixture-step"}, **extra)

        def gate(records, all_features=False, feature_support="full"):
            report = {"feature_support": feature_support, "workflows": {}}
            for row in records:
                report["workflows"].setdefault(row["workflow"], {"evidence": []})["evidence"].append(row)
            summarize_workflows(report["workflows"], {"source_tree": "tree", "zip_sha256": "zip"})
            return report, requirements_failed(report, all_features, names)

        complete = [record(w, s, o) for w in names for s, o in (
            ("fixture", "simulated_success"), ("browser", "simulated_success"), ("cli", "scripted_success"))]
        report, failed = gate(complete)
        self.assertEqual(failed, [])
        self.assertEqual({n: (report["workflows"][n]["result"], report["workflows"][n]["policy"]) for n in names},
                         {"general": ("passed", "model_default"), "site": ("passed", "model_default"),
                          "image_edit": ("passed", "verified_edit")})
        self.assertEqual(report["workflows"]["site"]["zip_sha256"], "zip")

        # An unrelated speech gap neither masks nor fails the workflow gate.
        self.assertEqual(gate(complete, feature_support="partial")[1], [])
        self.assertEqual(gate(complete, all_features=True, feature_support="partial")[1],
                         ["Complete WordPress AI coverage by the Codex provider"])

        cases = {
            "missing browser result": ("site", [r for r in complete if (r["workflow"], r["source"]) != ("site", "browser")]),
            "only a successful refusal": ("image_edit", [r for r in complete if r["workflow"] != "image_edit"]
                                          + [record("image_edit", s, "expected_refusal") for s in ("fixture", "browser", "cli")]),
            "simulated edit receipt": ("image_edit", [r for r in complete if (r["workflow"], r["source"]) != ("image_edit", "cli")]
                                       + [record("image_edit", "fixture", "simulated_success", actions={"image_edit": 1})]),
            "unverified cap": ("general", [dict(r, policy="required") if r["workflow"] == "general" else r for r in complete]),
            "no evidence": ("general", [r for r in complete if r["workflow"] != "general"]),
            "failed check": ("site", complete + [record("site", "fixture", "failed")]),
        }
        for case, (workflow, records) in cases.items():
            with self.subTest(case=case):
                report, failed = gate(records)
                self.assertEqual(len(failed), 1, failed)
                self.assertTrue(failed[0].startswith(f"Workflow {workflow}: "), failed)
                self.assertNotEqual(report["workflows"][workflow]["result"], "passed")

        # Strict mode counts only when the real runtime enforced the cap.
        strict = [dict(r, policy="required", capEnforced=r["source"] == "cli") if r["workflow"] == "general" else r
                  for r in complete]
        report, failed = gate(strict)
        self.assertEqual(failed, [])
        self.assertEqual(report["workflows"]["general"]["policy"], "required")

    def test_workflow_evidence_is_validated_and_bound_to_its_source(self):
        args = argparse.Namespace(suite="latest", out=self.root, cache=self.root, offline=True)
        run = Run(args, self.root)
        run.source = ROOT
        run.report["codex"] = {"versions": [QUALIFIED]}
        bridge = "BRIDGE " + json.dumps({"cli": QUALIFIED, "sidecar_sha256": sha256(ROOT / "sidecar/app/main.py")})
        fixture = {"workflow": "general", "source": "fixture", "outcome": "simulated_success", "policy": "model_default",
                   "runtime": "fixture", "model": "fixture-model", "actions": {"generations": 2}}
        cli = dict(fixture, source="cli", outcome="scripted_success", runtime=QUALIFIED)

        def emit(*lines):
            return [sys.executable, "-c", "".join(f"print({line!r});" for line in lines)]

        def line(data):
            return "WORKFLOW_RESULT " + json.dumps(data)

        with redirect_stdout(io.StringIO()):
            self.assertTrue(run.step("fixture-step", emit(line(fixture))))
            self.assertTrue(run.step("bridge-step", emit(line(cli), bridge)))
            for case, lines in {
                "cli without a verified bridge": (line(cli),),
                "cli from another CLI release": (line(dict(cli, runtime="0.1.0")), bridge),
                "fixture claiming a scripted success": (line(dict(fixture, outcome="scripted_success")),),
                "browser record outside the browser result": (line(dict(fixture, source="browser")),),
                "live record from the local runner": (line(dict(fixture, source="live", outcome="authenticated_success")),),
                "unknown workflow": (line(dict(fixture, workflow="speech")),),
                "policy of another workflow": (line(dict(fixture, policy="verified_edit")),),
                "failure without a reason": (line(dict(fixture, outcome="failed")),),
                "negative action count": (line(dict(fixture, actions={"generations": -1})),),
                "not an object": ("WORKFLOW_RESULT []",),
            }.items():
                with self.subTest(case=case), self.assertRaises(ValueError):
                    run.step(case.replace(" ", "-"), emit(*lines))
        evidence = run.report["workflows"]["general"]["evidence"]
        self.assertEqual([(r["step"], r["source"], r["outcome"]) for r in evidence],
                         [("fixture-step", "fixture", "simulated_success"), ("bridge-step", "cli", "scripted_success")])

    def test_browser_workflow_calls_match_the_intercepted_runtime_calls(self):
        ids = [f"{n:08x}-0000-4000-8000-{n:012x}" for n in range(1, 6)]
        lines = [f"workspace {ids[0]}", f"workspace {ids[1]}", f"image {ids[2]}", f"text {ids[3]}"]
        logged = [["text", ids[3]], ["workspace", ids[1]], ["image", ids[2]], ["workspace", ids[0]]]
        self.assertEqual(browser_workflow_calls(lines, logged),
                         {"workspace": 2, "text": 1, "image": 1, "image_edit": 0})
        for case, (intercepted, reported) in {
            "an edit call, even when logged": (lines + [f"image_edit {ids[4]}"], logged + [["image_edit", ids[4]]]),
            "an intercepted call missing from the log": (lines, logged[:3]),
            "a logged call the runtime never received": (lines[:3], logged),
            "swapped kinds": (lines, [["image", ids[0]], ["workspace", ids[2]]] + logged[:2]),
            "a repeated call": (lines + lines[:1], logged + logged[3:]),
            "a malformed request ID": (["workspace not-a-uuid", f"image {ids[2]}"],
                                       [["workspace", "not-a-uuid"], ["image", ids[2]]]),
            "no reported calls": (lines, None),
            "no Workspace call": ([f"image {ids[2]}"], [["image", ids[2]]]),
            "no image call": (lines[:2], logged[1:2] + logged[3:]),
        }.items():
            with self.subTest(case=case), self.assertRaises(ValueError):
                browser_workflow_calls(intercepted, reported)


if __name__ == "__main__":
    unittest.main()
