#!/usr/bin/env python3
"""Local Codex provider qualification. Only preparation downloads public inputs."""

import argparse
import contextlib
import datetime
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time

from artifacts import (
    HARNESS, PROBE, ROOT, SLUG, codex_assets, export, fetch, freeze, git, manifest, save, sha256, verify_zip,
)
from codex_release import UPSTREAM, activate, latest_release

QUALIFIED = "0.179.0"
PUBLISHED = "85e490f340d6cc6c80875a3deeb225dbc0c0bb66"
RELEASE_SHA = "9b85178eedf590a27abe236ce82b9fe5556af130d2956b0c01118677ec810a6d"
LATEST = ("7.2", "8.4", "1.6.0", "0.7.4")
WORKFLOWS = ("general", "site", "image_edit")
# Chat reports each output policy separately. Editing has one: the verified edit contract.
WORKFLOW_POLICIES = {"general": ("required", "model_default"), "site": ("required", "model_default"),
                     "image_edit": ("verified_edit",)}
# Each test type can report only its own kind of success, so a fixture or a
# simulated receipt can never stand in for the real CLI or a live account.
WORKFLOW_SUCCESS = {"fixture": "simulated_success", "browser": "simulated_success",
                    "cli": "scripted_success", "live": "authenticated_success"}
WORKFLOW_OUTCOMES = ("expected_refusal", "failed", "skipped", "inconclusive")
WORKFLOW_CALLS = ("workspace", "text", "image", "image_edit")
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def browser_workflow_calls(intercepted, reported):
    """Match each runtime call browser.php intercepted during the browser workflow
    pass to a Request Log row the browser read back, by kind and request ID.
    Editing is withheld, so any edit call fails even when both sides agree."""
    calls = []
    for line in intercepted:
        kind, _, request_id = line.partition(" ")
        if kind not in WORKFLOW_CALLS[:3] or not UUID.fullmatch(request_id):
            raise ValueError(f"Unexpected intercepted workflow call: {line!r}")
        calls.append((kind, request_id))
    if not isinstance(reported, list) or not all(
            isinstance(row, list) and len(row) == 2 and all(isinstance(value, str) for value in row) for row in reported):
        raise ValueError("Malformed browser workflow calls")
    if len(set(calls)) != len(calls) or sorted(calls) != sorted(tuple(row) for row in reported):
        raise ValueError("Browser workflow calls do not match the intercepted runtime calls")
    counts = {kind: sum(1 for call in calls if call[0] == kind) for kind in WORKFLOW_CALLS}
    if not counts["workspace"] or not counts["image"]:
        raise ValueError("The browser workflow pass made no Workspace or image call")
    return counts


def workflow_record(data, step):
    """Validate one workflow evidence record and tag it with the step that produced it."""
    fields = ("workflow", "source", "outcome", "policy")
    if not isinstance(data, dict) or not all(isinstance(data.get(key), str) for key in fields):
        raise ValueError("Malformed workflow evidence")
    workflow, source, outcome, policy = (data[key] for key in fields)
    if (workflow not in WORKFLOWS or source not in WORKFLOW_SUCCESS
            or outcome not in (WORKFLOW_SUCCESS[source], *WORKFLOW_OUTCOMES)
            or policy not in WORKFLOW_POLICIES[workflow]):
        raise ValueError(f"Malformed workflow evidence: {workflow}/{source}/{outcome}/{policy}")
    actions, reason, cap = data.get("actions", {}), data.get("reason", ""), data.get("capEnforced", False)
    if not isinstance(actions, dict) or not all(
            isinstance(key, str) and type(count) is int and count >= 0 for key, count in actions.items()):
        raise ValueError("Workflow action counts must be non-negative integers")
    if not isinstance(reason, str) or (outcome != WORKFLOW_SUCCESS[source] and not reason):
        raise ValueError("Workflow evidence other than a success must name its reason")
    if type(cap) is not bool:
        raise ValueError("Workflow capEnforced must be a boolean")
    return {"workflow": workflow, "source": source, "outcome": outcome, "policy": policy,
            "runtime": str(data.get("runtime", "")), "model": str(data.get("model", "")),
            "actions": actions, "reason": reason, "capEnforced": cap, "step": step}


def summarize_workflows(workflows, identity):
    """Report each workflow and policy separately. A policy passes only with an
    installed-browser pass and real CLI or live contract evidence, and strict
    mode only when that runtime enforced the cap."""
    for name in WORKFLOWS:
        entry = workflows.setdefault(name, {"evidence": []})
        policies = {}
        for policy in WORKFLOW_POLICIES[name]:
            rows = [row for row in entry["evidence"] if row["policy"] == policy]
            if not rows:
                continue
            outcomes = {}
            for row in rows:
                key = row["source"] + ":" + row["outcome"]
                outcomes[key] = outcomes.get(key, 0) + 1
            browser = any(row["source"] == "browser" and row["outcome"] == WORKFLOW_SUCCESS["browser"] for row in rows)
            contract = any(row["source"] in ("cli", "live") and row["outcome"] == WORKFLOW_SUCCESS[row["source"]]
                           and (policy != "required" or row["capEnforced"]) for row in rows)
            missing = ([] if browser else ["installed-browser pass"]) + ([] if contract else [
                "real CLI contract evidence" + (" with an enforced cap" if policy == "required" else "")])
            failures = sorted({row["reason"] for row in rows if row["outcome"] == "failed"})
            policies[policy] = {"result": "failed" if failures else "insufficient" if missing else "passed",
                                "missing": missing, "failures": failures, "outcomes": outcomes}
        results = [value["result"] for value in policies.values()]
        passed = [policy for policy, value in policies.items() if value["result"] == "passed"]
        failed = "failed" in results
        entry.update(identity, policies=policies, result="failed" if failed else "passed" if passed else "insufficient",
                     policy=None if failed or not passed else passed[0])
    return workflows


def requirements_failed(report, all_features, workflows):
    """Unmet gate requirements. An unrelated AI feature gap never decides a workflow."""
    failed = []
    if all_features and report.get("feature_support") != "full":
        failed.append("Complete WordPress AI coverage by the Codex provider")
    for name in workflows:
        entry = report.get("workflows", {}).get(name, {})
        if entry.get("result") == "passed":
            continue
        details = [policy + " " + value["result"] + (": " + ", ".join(value["missing"] + value["failures"])
                                                     if value["missing"] or value["failures"] else "")
                   for policy, value in entry.get("policies", {}).items()]
        failed.append(f"Workflow {name}: " + ("; ".join(details) or "no evidence"))
    return failed


def workflow_names(value):
    names = list(dict.fromkeys(name.strip() for name in value.split(",") if name.strip()))
    if not names or any(name not in WORKFLOWS for name in names):
        raise argparse.ArgumentTypeError("Use one or more of: " + ", ".join(WORKFLOWS))
    return names


def matrix(latest):
    """Include the previous gate, the report's dependency pair, and the latest pair."""
    if latest:
        return [LATEST]
    rows = []
    for core in ("7.0.7", "7.1.3", "7.2"):
        for php in (("7.4", "8.3", "8.4") if core == "7.2" else ("7.4", "8.3")):
            rows.append((core, php, "", ""))
            if core != "7.2":
                rows.append((core, php, "1.4.0", "0.7.0"))
            rows.append((core, php, "1.6.0", "0.7.4"))
    rows.append(("7.2", "8.4", "1.6.0", "0.7.3"))
    return rows


def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def bind(path, target, writable=False):
    return ["--mount", f"type=bind,source={path},target={target}" + ("" if writable else ",readonly")]


def container(network="none", pids=180):
    return ["docker", "run", "--rm", "--pull", "never", "--network", network,
            "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--user", f"{os.getuid()}:{os.getgid()}", "--memory", "3g", "--pids-limit", str(pids),
            "--tmpfs", "/tmp:rw,exec,nosuid,size=2g,mode=1777", "-e", "HOME=/tmp",
            "-e", "PYTHONDONTWRITEBYTECODE=1"]


class Run:
    def __init__(self, options, temp):
        self.out = options.out
        self.cache = options.cache
        self.offline = options.offline
        self.temp = temp
        self.images = {}
        self.report = {"suite": options.suite, "started": now(), "offline": options.offline,
                       "python": platform.python_version(), "status": "incomplete", "images": self.images,
                       "steps": [], "packages": {}, "limitations": [], "workflows": {}}
        self.logs = self.out / "logs"
        self.logs.mkdir()
        self.flush()

    def flush(self):
        save(self.out / "results.json", self.report)

    def step(self, name, command, env=None, required=True, markers=()):
        log = self.logs / (name + ".log")
        print(f"Running {name}", flush=True)
        with log.open("x") as output:
            output.write("+ " + shlex.join(map(str, command)) + "\n")
            output.flush()
            process = subprocess.run(command, cwd=self.temp, stdout=output, stderr=subprocess.STDOUT,
                                     env={**os.environ, **(env or {})})
        text = log.read_text(errors="replace")
        problems = re.findall(
            r"^(?:(?:PHP )?(?:Fatal error|Warning|Notice|Deprecated|Parse error):"
            r"|Traceback \(most recent call last\):|Exception occurred during processing of request"
            r"|.*ResourceWarning: unclosed\b).*", text, re.M)
        missing = [marker for marker in markers if not any(line.startswith(marker) for line in text.splitlines())]
        failures = bool(process.returncode or problems or missing)
        entry = {"name": name, "exit": process.returncode, "status": "failed" if failures else "passed",
                 "log": str(log.relative_to(self.out)), "diagnostics": len(problems)}
        if missing:
            entry["missing"] = missing
        self.report["steps"].append(entry)
        records = []
        for line in text.splitlines():
            if line.startswith('{"php":'):
                entry["runtime"] = json.loads(line)
            if line.startswith("FEATURES "):
                entry["features"] = json.loads(line[9:])
                if entry["features"]["unsupported"]:
                    self.report["feature_support"] = "partial"
                else:
                    self.report.setdefault("feature_support", "full")
            if line.startswith("BRIDGE "):
                bridge = json.loads(line[7:])
                if (bridge["cli"] != self.report["codex"]["versions"][0]
                        or bridge["sidecar_sha256"] != sha256(self.source / "sidecar/app/main.py")):
                    raise ValueError("Bridge used an unexpected CLI or sidecar")
                entry["bridge"] = bridge
            if line.startswith("LIMITATIONS: ") and line[13:] not in self.report["limitations"]:
                self.report["limitations"].append(line[13:])
            if line.startswith("WORKFLOW_RESULT "):
                record = workflow_record(json.loads(line[16:]), name)
                if record["source"] in ("browser", "live"):
                    raise ValueError("Browser and live workflow evidence cannot come from a step log")
                records.append(record)
        # The bridge line closes the step's output, so check CLI claims afterwards.
        for record in records:
            if record["source"] == "cli" and record["runtime"] != entry.get("bridge", {}).get("cli"):
                raise ValueError("CLI workflow evidence requires the verified bridge and its CLI")
            self.report["workflows"].setdefault(record["workflow"], {"evidence": []})["evidence"].append(record)
        self.flush()
        if failures:
            print(f"FAILED {name} ({log})", flush=True)
            if required:
                raise RuntimeError(f"{name} failed, see {log}")
        return not failures

    def image(self, key):
        ref = self.lock["images"][key]
        if not self.offline:
            self.step("pull-" + key, ["docker", "pull", ref])
        image = subprocess.check_output(["docker", "image", "inspect", "--format", "{{.Id}}", ref], text=True).strip()
        self.images[key] = image
        return image

    def prepare_php(self, versions):
        build = self.temp / "build"
        build.mkdir()
        for name, (url, digest) in self.lock["tools"].items():
            shutil.copyfile(fetch(self.cache / name, url, digest, self.offline), build / name)
        for file in ("composer.json", "composer.lock", HARNESS / "Dockerfile"):
            shutil.copy(self.source / file, build)
        inputs = json.dumps(manifest(build), sort_keys=True)
        for version in versions:
            target = "package" if version == "8.3" else "tests"
            base = self.lock["images"][version]
            key = hashlib.sha256((inputs + base + target).encode()).hexdigest()
            tag = f"codex-wp-qualification:{version}-{key[:16]}"
            if not self.offline:
                self.step("build-" + version, ["docker", "build", "--build-arg", "PHP_IMAGE=" + base,
                                               "--target", target, "-t", tag, build])
            self.images[version] = subprocess.check_output(
                ["docker", "image", "inspect", "-f", "{{.Id}}", tag], text=True).strip()

    def prepare_wp(self, rows):
        self.image("mysql")
        self.prepare_php(sorted({"8.3", "8.4"} | {row[1] for row in rows}))
        self.inputs = self.temp / "inputs"
        self.inputs.mkdir()
        for version in {row[0] for row in rows}:
            name = f"wordpress-{version}.tar.gz"
            asset = fetch(self.cache / name, "https://wordpress.org/" + name,
                          self.lock["core"][version][1], self.offline)
            shutil.copyfile(asset, self.inputs / name)
        for name, digest in self.lock["plugins"].items():
            asset = fetch(self.cache / name, "https://downloads.wordpress.org/plugin/" + name, digest, self.offline)
            shutil.copyfile(asset, self.inputs / name)

    def package(self):
        dist = self.out / "candidate"
        rebuild = self.temp / "rebuild"
        epoch = json.loads((self.out / "source.json").read_text())["timestamp"]
        for name, folder in (("package", dist), ("rebuild", rebuild)):
            folder.mkdir()
            self.step(name, container() + bind(self.source, "/source") + bind(folder, "/out", writable=True)
                      + ["-e", "DIST_DIR=/out", "-e", f"SOURCE_DATE_EPOCH={epoch}", self.images["8.3"],
                         "/source/scripts/package-release.sh"])
        package, = dist.glob("*.zip")
        if sha256(package) != sha256(rebuild / package.name):
            raise ValueError("Candidate ZIP rebuild is not byte reproducible")
        self.report["packages"]["candidate"] = dict(
            verify_zip(package, self.source, dist / "manifest.sha256"), identical_rebuild=True)
        self.flush()
        return package

    def published(self):
        """Check the downloaded asset against the tagged source, never the current checkout."""
        name = f"{SLUG}-2.1.4.zip"
        url = "https://github.com/henryperkins/ai-provider-for-codex/releases/download/v2.1.4/" + name
        dist = self.out / "published"
        dist.mkdir()
        shutil.copyfile(fetch(self.cache / name, url, RELEASE_SHA, self.offline), dist / name)
        source = self.temp / "release"
        if git("rev-parse", "v2.1.4^{commit}").decode().strip() != PUBLISHED:
            raise ValueError("The local v2.1.4 tag does not match the published release")
        export(PUBLISHED, source, self.temp / "release.tar", "0")
        self.report["packages"]["published"] = dict(
            verify_zip(dist / name, source, dist / "manifest.sha256"), revision=PUBLISHED)
        self.flush()
        return dist / name

    @contextlib.contextmanager
    def mysql(self):
        # Each WP process joins only the database container's isolated loopback.
        db = subprocess.check_output([
            "docker", "run", "-d", "--rm", "--pull", "never", "--network", "none", "--memory", "2g",
            "--tmpfs", "/var/lib/mysql:rw,nosuid,size=2g", "-e", "MYSQL_ROOT_PASSWORD=fixture",
            "-e", "MYSQL_DATABASE=fixture", "-e", "MYSQL_USER=fixture", "-e", "MYSQL_PASSWORD=fixture",
            self.images["mysql"]], text=True).strip()
        try:
            for _ in range(90):
                query = subprocess.run(["docker", "exec", db, "mysql", "-h127.0.0.1", "-ufixture",
                                        "-pfixture", "-Nse", "SELECT VERSION()", "fixture"],
                                       capture_output=True, text=True)
                if query.returncode == 0:
                    self.report["mysql"] = query.stdout.strip()
                    yield "container:" + db
                    return
                time.sleep(1)
            raise RuntimeError("The disposable MySQL server did not start")
        finally:
            subprocess.run(["docker", "rm", "-f", db], check=True, stdout=subprocess.DEVNULL)

    def browser_image(self):
        context = self.temp / "browser"
        context.mkdir()
        recipe = self.source / HARNESS / "browser.Dockerfile"
        shutil.copy(recipe, context / "Dockerfile")
        tag = "codex-wp-browser:" + sha256(recipe)[:16]
        if not self.offline:
            self.step("build-browser", ["docker", "build", "-t", tag, context])
        self.images["browser"] = subprocess.check_output(
            ["docker", "image", "inspect", "-f", "{{.Id}}", tag], text=True).strip()

    def browser_site(self, name, network, cmd, args, markers):
        """Reuse the installed candidate and its test actor for an authenticated UI pass."""
        service = subprocess.check_output(cmd + ["-d", self.images["8.4"], "-c", "sleep infinity"], text=True).strip()
        try:
            execute = ["docker", "exec", service, "bash"]
            if not self.step(name, execute + args, required=False, markers=markers):
                self.report["browser"] = "skipped: installed candidate checks failed"
                return
            web = ["docker", "exec", "-w", "/tmp/wordpress", service]
            # Seed the Workspace and image fixtures while WP-CLI still uses the installed URL.
            self.step("browser-setup", web + ["bash", "-ec", """
                wp plugin deactivate plugin-check
                wp --user=reviewer eval-file /source/scripts/qualification/browser-setup.php
                wp option update show_avatars 0
                wp option update home http://127.0.0.1:8090
                wp option update siteurl http://127.0.0.1:8090
                cp /source/scripts/qualification/browser.php wp-content/mu-plugins/
            """])
            # Ingress must admit the largest edit reference: 11,184,812 base64
            # bytes inside a JSON ability call, under the 12 MiB edit bound.
            # Workers let Stop and a second tab reach WordPress while a turn runs.
            subprocess.run(["docker", "exec", "-d", "-w", "/tmp/wordpress", "-e", "PHP_CLI_SERVER_WORKERS=4", service,
                            "php", "-d", "post_max_size=16M", "-d", "upload_max_filesize=16M",
                            "-S", "127.0.0.1:8090"], check=True)
            folder = self.out / "output/playwright"
            folder.mkdir(parents=True)
            # Chromium threads count toward the PID limit, and the second tab needs its own renderer.
            ok = self.step("browser", container(network, pids=400) + bind(folder, "/out", writable=True)
                           + bind(self.source / HARNESS, "/tests")
                           + [self.images["browser"], "bash", "/tests/browser.sh"], required=False)
            if ok:
                result = json.loads((folder / "browser.json").read_text())
                webmcp = json.loads((folder / "webmcp.json").read_text())
                if (sorted(webmcp["native"]["operations"]) != sorted(result["web"]["operations"])
                        or result["web"]["post"] != webmcp["native"]["post"]):
                    raise ValueError("Native WebMCP tools or post do not match the editor")
                intercepted = subprocess.check_output(web + ["cat", "/tmp/intercepted.txt"], text=True).splitlines()
                if len(intercepted) != 3 or sorted(intercepted) != sorted(result["ids"]):
                    raise ValueError("Browser request IDs do not match the intercepted calls")
                # Workspace, image and later text calls are recorded apart from the three text IDs.
                logged = subprocess.run(web + ["cat", "/tmp/workflow-intercepted.txt"], capture_output=True, text=True)
                calls = browser_workflow_calls(logged.stdout.splitlines() if logged.returncode == 0 else [],
                                               result.pop("workflow_ids", None))
                # Only the installed-browser result supplies browser workflow evidence.
                for data in result.pop("workflows", []):
                    record = workflow_record(data, "browser")
                    if record["source"] != "browser":
                        raise ValueError("The browser result can only report browser evidence")
                    self.report["workflows"].setdefault(record["workflow"], {"evidence": []})["evidence"].append(record)
                self.report["browser"] = dict(result, intercepted=intercepted, workflow_calls=calls, flagged_webmcp=webmcp)
                if not result["web"]["native"]:
                    self.report["limitations"].append("Native WebMCP required a Chromium experimental flag.")
        finally:
            subprocess.run(["docker", "rm", "-f", service], check=True, stdout=subprocess.DEVNULL)

    def wordpress(self, latest, published, browser):
        rows = matrix(latest)
        self.prepare_wp(rows)
        if browser:
            self.browser_image()
        self.step("analysis", container() + bind(self.source, "/source") + [
            self.images["8.3"], "/source/scripts/qualification/checks.sh"], required=False)
        jobs = [(row, None) for row in rows] + [(LATEST, self.package())]
        if published:
            jobs.append((LATEST, self.published()))
        with self.mysql() as network:
            for i, ((core, php, ai, mcp), package) in enumerate(jobs):
                mode = "zip" if package else "stack" if ai else "core"
                name = f"wp-{core}-php-{php}" + (f"-ai-{ai}-mcp-{mcp}" if ai else "-core")
                cmd = container(network) + bind(self.source, "/source") + bind(self.inputs, "/inputs")
                if package:
                    name += "-" + package.parent.name
                    cmd += bind(package, "/package.zip") + bind(package.parent / "manifest.sha256", "/manifest.sha256")
                sdk = self.lock["core"][core][0]
                site = ["/source/scripts/qualification/site.sh", core, sdk, f"site{i}_", mode, mcp, ai, php]
                markers = ['{"php":', "Success: Scriptorium AI Provider for Codex verification passed."]
                if ai == "1.6.0":
                    markers += ["OK: Fresh WP-CLI process read back the same 7 Codex rows", "FEATURES "]
                if package and package.parent.name == "candidate" and "codex" in self.report:
                    cli = self.report["codex"]["versions"][0]
                    dest = self.temp / cli
                    shutil.copyfile(dest / "models.json", self.inputs / "models.json")
                    cmd += bind(dest, "/codex") + bind(self.source / PROBE, "/harness")
                    cmd += ["-e", "CODEX_BRIDGE_TEST=" + cli, "--tmpfs",
                            f"/home/fixture:rw,nosuid,size=1g,mode=0700,uid={os.getuid()},gid={os.getgid()}"]
                    markers += ["BRIDGE "]
                if browser and package and package.parent.name == "candidate":
                    self.browser_site(name, network, cmd, site, markers)
                else:
                    self.step(name, cmd + [self.images[php], *site], required=False, markers=markers)

    def codex(self, suite, runtime_dir=None):
        releases = json.loads((self.source / PROBE / "releases.json").read_text())
        pin = re.search(r'^QUALIFIED_CODEX_VERSION = "([^"]+)"', (self.source / "sidecar/app/main.py").read_text(), re.M)
        if not pin or pin[1] != QUALIFIED or QUALIFIED not in releases:
            raise ValueError("Reconcile the tested CLI reference with the sidecar before running")
        workflow = (self.source / ".github/workflows/verify.yml").read_text()
        if (f"test-codex-compatibility.py --version {QUALIFIED} " not in workflow
                or releases[QUALIFIED]["cli_archive"] not in workflow):
            raise ValueError("The compatibility job and audited CLI reference or digest disagree")
        versions = [v for v in releases if v != QUALIFIED] if suite == "comparisons" else [QUALIFIED]
        source = "repository reference"
        if suite in ("release", "latest", "codex") and not self.offline:
            version, release = latest_release(QUALIFIED, releases)
            versions = [version]
            releases[version] = release
            source = UPSTREAM
            if suite == "release" and version != QUALIFIED:
                versions.append(QUALIFIED)
        if suite == "sdks":
            sdk = json.loads((self.source / PROBE / "sdk-lock.json").read_text())
            versions = [sdk["version"]]
        self.report["codex"] = {"source": source, "versions": versions, "reference": QUALIFIED,
                                "inputs": {v: releases[v] for v in versions}}
        self.flush()
        print(f"Codex {', '.join(versions)} from {source}", flush=True)
        image = self.image("probe")

        def bundled_models(dest):
            return subprocess.check_output(container() + bind(dest, "/codex") + [
                "--tmpfs", f"/home/fixture:rw,nosuid,size=128m,mode=0700,uid={os.getuid()},gid={os.getgid()}",
                "-e", "CODEX_HOME=/home/fixture", image, "/codex/codex", "--disable", "apps",
                "--disable", "plugins", "debug", "models", "--bundled"], timeout=60)

        for version in versions:
            dest = self.temp / version
            codex_assets(self.cache, dest, version, releases[version], self.offline, bundled_models)
            probe = self.source / PROBE
            if releases[version].get("catalog_source"):
                # The release is newer than the repository. Stage its verified
                # hashes beside an unchanged probe in scratch, never in source.
                scratch = self.temp / ("probe-" + version)
                shutil.copytree(self.source / "sidecar", scratch / "sidecar")
                probe = scratch / PROBE
                save(probe / "releases.json", {version: releases[version]})
            save(self.out / ("codex-" + version + ".json"), {version: releases[version]})
            env = {
                "PROBE_VERSION": version, "CODEX_BIN": str(dest / "codex"),
                "CODEX_CODE_MODE_HOST_BIN": str(dest / "codex-code-mode-host"),
                "MODELS_JSON": str(dest / "models.json"), "PROBE_IMAGE": image,
            }
            runner = ["bash", probe / "run.sh"]
            if suite == "sdks":
                packages = self.temp / "packages"
                packages.mkdir()
                for file, (url, digest) in sdk["packages"].items():
                    package = fetch(self.cache / "codex-sdks" / file, url, digest, self.offline)
                    shutil.copyfile(package, packages / file)
                self.step("sdks-" + version, [*runner, "--sdks"], required=False,
                          env={**env, "PROBE_SDK_DIR": str(packages), "PROBE_OUT": str(self.out / "sdks")},
                          markers=["SDK clients completed:"])
                continue
            self.step("smoke-" + version, container() + bind(dest, "/codex")
                      + bind(self.source / "sidecar", "/sidecar") + [
                          "-e", "CODEX_BIN=/codex/codex", image, "python3", "-I",
                          "/sidecar/scripts/test-codex-compatibility.py", "--version", version],
                      required=False, markers=["OK: ephemeral app-server restarts cleanly"])
            probe_command = runner if suite == "comparisons" else [*runner, "--all-models"]
            self.step("probe-" + version, probe_command, required=False, markers=["PROBE PASSED:"],
                      env={**env, "PROBE_OUT": str(self.out / ("probe-" + version))})
            if suite != "comparisons":
                self.step("delivery-" + version, [*runner, "--delivery"], required=False,
                          env={**env, "PROBE_OUT": str(self.out / ("delivery-" + version))},
                          markers=["Image delivery passed:", "Image edit observations recorded:"])
                # Keep synthetic experimental inputs separate from the provider's generation policy.
                self.step("interfaces-" + version, [*runner, "--interfaces"], required=False,
                          env={**env, "PROBE_OUT": str(self.out / ("interfaces-" + version))},
                          markers=["Interface observations recorded:"])
        if runtime_dir and all(step["status"] == "passed" for step in self.report["steps"]):
            version, = versions
            binary = activate(runtime_dir, version, self.temp / version, releases[version])
            self.report["codex"]["runtime"] = str(binary)
            print(f"CODEX_BIN={binary}", flush=True)

    def identity(self):
        """The frozen source and candidate ZIP every workflow result refers to."""
        source = json.loads((self.out / "source.json").read_text())
        return {"source_revision": source["revision"], "source_tree": source["tree"],
                "zip_sha256": self.report["packages"].get("candidate", {}).get("sha256")}

    def execute(self, args):
        try:
            self.source = freeze(self.temp, self.out)
            self.lock = json.loads((self.source / HARNESS / "inputs.json").read_text())
            self.step("runner-controls", [sys.executable, "-B", self.source / HARNESS / "test_runner.py"])
            self.step("docker", ["docker", "version"])
            if args.suite in ("release", "latest", "codex", "comparisons", "sdks"):
                self.codex(args.suite, args.runtime_dir)
            if args.suite in ("release", "wordpress", "latest"):
                self.wordpress(args.suite == "latest", args.published, args.browser)
            passed = all(step["status"] == "passed" for step in self.report["steps"])
            if args.suite in ("release", "wordpress", "latest"):
                summarize_workflows(self.report["workflows"], self.identity())
            unmet = requirements_failed(self.report, args.require_all_features, args.require_workflows)
            if unmet:
                self.report["requirements_failed"] = unmet
                passed = False
            self.report["status"] = "passed" if passed else "failed"
            return 0 if passed else 1
        except Exception as exc:
            self.report["error"] = str(exc)
            print(f"INCOMPLETE: {exc}", file=sys.stderr)
            return 2
        finally:
            self.report["finished"] = now()
            self.flush()
            print(f"{self.report['status'].upper()} — {self.out / 'results.json'}")
            for limitation in self.report["limitations"]:
                print("LIMITATIONS:", limitation)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=["release", "wordpress", "latest", "codex", "comparisons", "sdks"], default="release")
    parser.add_argument("--out", required=True, type=Path, help="New evidence directory outside the checkout")
    parser.add_argument("--cache", type=Path, default=Path.home() / ".cache" / "codex-wp-qualification")
    parser.add_argument("--offline", action="store_true", help="Require populated cache and local Docker images")
    parser.add_argument("--runtime-dir", type=Path,
                        help="With online --suite codex, activate the tested latest CLI and host in a private directory")
    parser.add_argument("--published", action="store_true", help="Also verify and install the published v2.1.4 ZIP")
    parser.add_argument("--browser", action="store_true", help="Run Chromium against the candidate ZIP")
    parser.add_argument("--require-all-features", action="store_true",
                        help="Also fail when any tested AI modality or Workspace scope is unsupported")
    parser.add_argument("--require-workflows", type=workflow_names, default=[], metavar="IDS",
                        help="Fail unless each named workflow (" + ", ".join(WORKFLOWS) + ") has an installed-browser"
                             " pass and real CLI contract evidence under one recorded policy")
    args = parser.parse_args()
    if sys.platform != "linux" or platform.machine() != "x86_64" or os.getuid() == 0:
        parser.error("Use an unprivileged Linux x86_64 account, including WSL, with Docker access")
    args.out = args.out.resolve()
    args.cache = args.cache.resolve()
    if args.out.is_relative_to(ROOT) or args.cache.is_relative_to(ROOT) or args.out.exists():
        parser.error("Use a new output directory and keep both paths outside the checkout")
    if ((args.published or args.browser or args.require_all_features or args.require_workflows)
            and args.suite in ("codex", "comparisons", "sdks")):
        parser.error("WordPress options require a WordPress suite")
    if args.runtime_dir:
        if args.suite != "codex" or args.offline or args.runtime_dir.is_symlink():
            parser.error("--runtime-dir requires online --suite codex and a private directory")
        args.runtime_dir = args.runtime_dir.resolve()
        if any(args.runtime_dir.is_relative_to(p) or p.is_relative_to(args.runtime_dir)
               for p in (ROOT, args.out, args.cache)):
            parser.error("Keep the managed runtime separate from checkout, cache and output")
    args.out.mkdir(parents=True)
    with tempfile.TemporaryDirectory(prefix="codex-wp-") as temp:
        return Run(args, Path(temp)).execute(args)


if __name__ == "__main__":
    sys.exit(main())
