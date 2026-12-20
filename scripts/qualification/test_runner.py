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
from run import LATEST, QUALIFIED, Run, matrix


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


if __name__ == "__main__":
    unittest.main()
