# Local release gate

GitHub Actions and billing resolution are outside this repository's release qualification. Use saved local evidence. A passing fixture, package build, or startup smoke test does not establish authenticated generation or deployment stability.

## Reproduce the December 20 checks

Use an unprivileged Linux x86_64 account (WSL works), a local Docker Engine
with BuildKit, Git with `archive --mtime`, Bash, curl and Python 3.11.4+ with tar extraction
filters. Run from the Git checkout with a fresh output directory outside it.
The optional published comparison also needs the local `v2.1.4` tag and its
objects. The [dated compatibility record](compatibility-2026-12-20.md)
describes what the tests establish.

```bash
evidence=$(mktemp -d "$HOME/codex-evidence.XXXXXXXX")
python3 -B scripts/qualification/run.py --suite release --browser --published --out "$evidence/release"
python3 -B scripts/qualification/run.py --suite comparisons --out "$evidence/comparisons"
python3 -B scripts/qualification/run.py --suite sdks --out "$evidence/sdk-clients"
```

The release command checks the latest stable CLI, Composer, PHPStan, SDK
contracts, 19 source configurations and the locally built ZIP. `--published`
adds the downloaded 2.1.4 ZIP as a separate installation. `--browser` checks
the installed **local candidate** in Chromium, first with the default flags
and then with `--enable-blink-features=WebMCP`. The second session compares
registered tools and reads the same draft. Use `--suite latest` for the 7.2 /
PHP 8.4 source and ZIP checks. Both suites exercise the actual candidate PHP
and Python across loopback with Codex, a synthetic account and a fixed model
backend. The unchanged published ZIP receives the WordPress fixtures only.
Use `--suite wordpress` for the PHP matrix without the real CLI.

### Latest stable Codex

The online `codex`, `latest` and `release` commands resolve
[OpenAI's latest stable release](https://github.com/openai/codex/releases/latest)
each time. The runner rejects drafts, pre-releases, a version older than the
verified reference, ambiguous assets, missing SHA-256 digests and changes to
known digests. It builds download URLs from the stable version and official
filenames. The resulting `codex-<version>.json` identifies both archives,
both executables and the model catalog used.

For a new stable version, the runner extracts the model catalog using the
verified binary's `debug models --bundled` in an isolated container. It stages
a temporary hash manifest with an unchanged probe. No repository files change.
`--suite release` tests the reference too when the versions differ. The
`--offline` flag skips resolution and replays the repository reference
**0.179.0** using the documented cache. `--suite comparisons` checks only
0.162.1 and 0.177.4. The primary suite saves CLI help, generated protocol
inventories and synthetic request observations under `interfaces-<version>/`.
See the [feature assessment](compatibility-2026-12-20.md#codex-01790-cli-and-sdks).

```bash
python3 -B scripts/qualification/run.py --suite codex --out "$evidence/codex" \
  --runtime-dir "$HOME/.local/share/codex-wp-runtime"
```

Omit `--runtime-dir` for verification only. This option requires an online
`codex` run, an owner-only Linux directory separate from the checkout, cache
and outputs, and a passing result for every step. It verifies the copied
executables again and atomically switches `current`. Repeating the command
with fresh evidence updates that path without removing prior versions.
Set the sidecar's `CODEX_BIN` to the printed absolute path if it runs under
the same trusted account. A CLI version difference raises a warning.
A model or thread policy mismatch blocks generation.

On Windows x64 the following independent smoke checks both installed .exe
files against current GitHub release digests and uses a temporary home.

```powershell
$env:CODEX_BIN = (Get-Command codex.exe).Source
python -B sidecar/scripts/test-codex-compatibility.py --latest-windows
```

The optional `sdks` run downloads the [pinned SDK packages](../sidecar/scripts/offline-tool-surface-probe/sdk-lock.json)
and uses the corresponding Codex executable. The Python client talks to
app-server. The TypeScript package runs `codex exec`. Both run in an isolated
container without a real account. Compare the raw and typed policy echoes,
image input, tool declarations and token fields in `sdks/clients.json`.
Only this test mounts temporary executable storage for the Python native
dependency. The WordPress plugin and sidecar have no added runtime dependencies.

To repeat without any downloads, keep the downloaded files and built images.
Use the same `--cache` directory (default `~/.cache/codex-wp-qualification`).
The following stricter check also fails on known unsupported feature paths.

```bash
python3 -B scripts/qualification/run.py --suite latest --browser --offline \
  --require-all-features --out "$evidence/feature-requirement"
```

Exit 0 means the selected contracts passed. Exit 1 indicates a failed check
or unmet feature requirement. Exit 2 indicates incomplete setup or execution.
Check `results.json` for each command's status, diagnostic count, resolved
versions, tested feature IDs, rejected operations and log paths. The checks
deliberately verify refusals. A green regression run can coexist with
`feature_support: partial`. The stricter flag makes that distinction blocking.

### Workflow gate

General Chat, Site Chat and Image Editing are reported separately under
`workflows` in `results.json`. Each record names its source (`fixture`,
`browser`, `cli` or `live`), outcome, policy, runtime, model and the
Workspace, text, image and edit calls it made. A policy passes only with an
installed-browser success and a real CLI or live success in the same run.
Only the candidate ZIP's steps produce browser and CLI evidence, and each
result records the source tree and candidate ZIP hash it refers to. The
`required` Workspace policy also needs evidence of an enforced output
maximum. Refusals and fixture successes never complete a workflow.

```bash
python3 -B scripts/qualification/run.py --suite latest --browser --offline \
  --require-workflows general,site,image_edit --out "$evidence/workflows"
```

The browser pass compares the Workspace, image and edit calls the fixture
runtime received with the actor's new Request Log rows and requires them to
match exactly. The bridge step drives General and Site turns through the
installed plugin, the real sidecar and Codex 0.179.0 against a scripted
model backend. It checks that each qualified Workspace model has an empty
native tool surface and that the account-listed Code Mode model, strict
policies and reference edits are refused before any generation. The privacy
group exercises the actual REST and ability paths, context hook, sink, health
cache and database rows with content logging enabled and disabled.

On 0.179.0 this command exits 1, and `requirements_failed` names only
`image_edit`. General and Site are qualified under `model_default` for the
account-listed `gpt-5.5` on stock Codex 0.179.0. Their `required`
policy is insufficient until an upstream output-maximum contract exists. See the
[workflow qualification record](workflow-qualification-2026-12-20.md), the
[remediation record](workflow-remediation-2026-12-21.md) and
the [upstream contracts](upstream-contracts-2026-12-20.md).

### Inputs and isolation

- Preparation fetches SHA-256 pinned WordPress, plugin and tooling archives
  from [inputs.json](../scripts/qualification/inputs.json) and official CLI
  assets using release metadata and the [reference manifests](../sidecar/scripts/offline-tool-surface-probe/releases.json).
  Docker builds use pinned base digests, the Composer lock and, for packaging,
  Debian rsync and zip. Build-time package repositories can change. The
  evidence records resolved Docker image IDs. Offline reuse requires trusted
  local images and fails if the matching build tag or a required input is absent.
- The runner writes a temporary Git index and object directory, normalizes
  checkout line endings and exports tracked edits plus explicitly named
  qualification files. Review `source.patch`, `source.json` and `source.sha256`
  before sharing. Unrelated tracked edits are part of the snapshot. Untracked
  release paths stop the build. The runner does not stage or commit user files.
- Each WordPress install has a new table prefix, a temporary filesystem and
  a short-lived MySQL 8.4 database shared only over isolated loopback. The
  harness enables features and writes fixture data there. Never copy the
  qualification PHP files into an existing site's must-use plugins directory.
  The browser and WordPress containers join the database's network namespace
  with no external interface or published ports. The CLI checks use their own
  network-disabled containers, temporary homes and a local HTTPS mock.
- Two candidate builds run with `SOURCE_DATE_EPOCH` set to the source commit
  time. The ZIPs must be byte-identical. A separate path and byte comparison
  checks both the candidate and, optionally, the published ZIP against their
  respective sources. Installed files must then match the manifests. The
  candidate retains the working tree's version number and has its own hash.
- Preserve `logs/`, the probe JSON and Markdown, both package manifests and
  `output/playwright/` with the results. A clean installed ZIP must pass
  Plugin Check without exclusions. The development wrapper excludes the
  same non-shipping workflow and test directories as the packager.

## Audited upstream baseline (2026-10-11)

| Dependency | Stable target | Exact upstream commit |
| --- | --- | --- |
| WordPress AI | 1.4.0 | e44ed4956da2ab8a419024818cb3fcf08e77a31f |
| PHP AI Client | 1.5.0 standalone; Core's bundled SDK checked separately | 77a59957763d550a9c92025a15bf565048b977b5 |
| MCP Adapter | 0.7.0 | 54ed266a8c46b71fdb8e5b8a7d35668f90fb8994 |
| Codex CLI | 0.162.1 | 092d3acd6bec3e3a14bdc7e7a2810ab628ab759d |

This table records the historical October environment. The current reference
is [Codex 0.179.0](https://github.com/openai/codex/releases/tag/rust-v0.179.0)
at `def35dcf1e9d26e96d542cbe87d9db15d088cb6b`. See the
[December matrix](compatibility-2026-12-20.md#versions-and-artifacts)
for the full WordPress, SDK and plugin versions.

## Local checks

1. Preserve the source revision, full patch including new files, and a manifest of source hashes. Record tool versions, container image digests, dependency locks and every command's actual exit code.
2. Run Composer validation, PHPStan, and `scripts/verify.sh` on WordPress 7.0, 7.1 and 7.2 with PHP 7.4 and 8.3. Include PHP 8.4 on WordPress 7.2. Check Core's bundled SDK without loading a second SDK globally.
3. Repeat integration with AI 1.4 and MCP 0.7. Use WordPress 7.0.3 or newer for that stack. Run the focused SDK contracts with both the baseline SDK and standalone 1.5.0.
4. Exercise the default logging sink against a real disposable database: persisted success and error entries, disabled logging, failed INSERTs, and duplicate counts. Keep the bridge until the upstream replacement meets these contracts.
5. Run checksum-verified stable Codex startup/protocol checks without credentials or inference. Cover terminal status, streamed output recovery on ephemeral threads, capability errors, quota/reset failures, and complete-turn usage with deterministic regressions. Save preview results separately.
6. Run `scripts/package-release.sh`, inspect the exact ZIP against source and exclusions, record SHA-256, and install/activate that ZIP on a disposable site. Run release-style Plugin Check and document any remaining findings.
7. For sidecar isolation changes or a Codex version bump, also run the [offline tool-surface probe](../sidecar/scripts/offline-tool-surface-probe/README.md). Qualify model-facing and nested code-mode tool names, policy echoes and absence of Apps/Plugins traffic. The observational probe sends no tool calls. Separately check the native CLI image tool with the fixed loopback PNG. Document authenticated live generation independently.

## Intended-host gate

Confirm the intended deployment category before deciding on authentication migration. Select the actual host and service configuration, then validate sidecar startup, loopback/bearer restrictions, per-user isolation, real device-code login, forced refresh, and bounded authorized text/image generation. Record the installed package checksum and Codex version. Do not store credentials in evidence.

After updating both the plugin and sidecar, refresh the linked account to obtain version 2 workflow evidence. Before enabling Workspace on a host, run one authenticated General turn and one Site turn under the chosen output policy. Confirm the Request Log rows, the proposal approval in WordPress and the disable switch. Image editing additionally needs a qualified CLI release and a visual check of a real edit. The [workflow qualification record](workflow-qualification-2026-12-20.md) lists these steps. None has been run for this candidate.

Windows requires its own security qualification. Disabling the shell tool does
not establish confinement of code-mode `functions.exec`; the observational probe
does not run model-supplied programs. Confirm the actual Windows restrictions and
process cleanup before relying on the candidate for shared-host generation.

Publication follows successful qualification and explicit release authorization. A local candidate is not a published release.

Windows intended-host qualification for the original 2.1.4 completed on October 21, 2026. That result does not carry over to a different sidecar or CLI.
See the latest section of [the qualification record](release-qualification-2.1.4.md)
for the actual code-mode execution checks, managed-auth text/image results and
requalified package hash. Production verification remains a separate step.
