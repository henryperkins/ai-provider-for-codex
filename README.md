# AI Provider for Codex

WordPress AI Client provider plugin for Codex text models, capability-gated Codex image generation and WordPress AI Workspace chat, using a local sidecar runtime and ChatGPT-managed authentication and billing.

## Architecture

- `LOCAL-SIDECAR-SPEC.md` is the implementation spec for the localhost sidecar architecture.
- The WordPress plugin stores site runtime settings and per-user connection state locally.
- A localhost sidecar wraps `codex app-server`, handles device-code login, and keeps auth isolated per WordPress user.
- The plugin talks only to the local runtime for health checks, account snapshots, text generation, capability-gated text-to-image generation, Workspace model rounds and capability-gated image edits.
- WordPress AI owns Workspace conversations, tools, approvals and media import. The provider supplies a model client for verified Codex turns and converts each structured Codex reply into one typed ability call or a final answer. It never executes an ability itself.
- Workspace and image-edit capabilities come from per-user, per-model evidence in the linked account snapshot, bound to an opaque session revision and valid for at most two hours. Catalog membership alone never grants them.
- Status screens stay read-only and use stored local connection state; explicit connect checks, snapshot refreshes, and live runtime requests reconcile auth against the sidecar.
- Billing plan display is informational only and mirrors the latest account snapshot; if the runtime stops reporting a plan, the stored value is cleared.
- If the WordPress AI plugin's experimental Connector Approval feature is enabled, this plugin performs a one-time approval for its own `codex` connector during activation or the next normal boot. AI 1.4 attributes generation requests to the consuming extension: direct AI abilities require approval for `ai/ai.php`, while MCP-mediated abilities require approval for `mcp-adapter/mcp-adapter.php`. Revoking the provider's self-approval does not block provider-owned control requests under that policy. Administrators manage consumer approvals under `Tools > Connector Approvals`.

## Included

- `scriptorium-ai-provider-for-codex.php` bootstrap with WordPress and AI Client checks
- provider registration for `codex`
- Connectors integration for runtime status and user connection actions
- site settings for runtime base URL, bearer token, and fallback models
- local tables for per-user connections and connection snapshots
- snapshot-backed text model catalogs and a synthetic `codex-image` model when Codex reports image support
- an AI Workspace integration for General and Site chat on verified models, with Site tools limited to the reviewed set WordPress AI admits for the current user
- an image-editing path for `codex-image` that stays withheld until a Codex release provides a verified edit-only operation
- site controls for Workspace, the Workspace output policy and image editing under `Settings > Codex Provider`
- per-user device-code connect, refresh, and disconnect flows
- REST endpoints for connect, status, refresh, disconnect, and readiness checks
- local sidecar app under `sidecar/`
- repeatable verification scripts in `scripts/verify.php` and `scripts/verify.sh`

## Current Status

- [WordPress 7.2 compatibility](docs/compatibility-2026-12-20.md) covers AI 1.6.0 and MCP Adapter 0.7.4, with 0.7.3 retained for comparison. The [CLI and SDK review](docs/compatibility-2026-12-20.md#codex-01790-cli-and-sdks) explains the available Codex interfaces. Online verification now resolves the latest stable CLI. The last verified reference is 0.179.0.
- The [workflow qualification record](docs/workflow-qualification-2026-12-20.md) and [remediation record](docs/workflow-remediation-2026-12-21.md) report General Chat, Site Chat and Image Editing separately. They cover 2.1.6, which limited Workspace to `gpt-5.5`. Workspace now runs on any text model the linked account reports, once its account/workspace identity is verified. Replies follow the model's own limit; the stock app-server cannot enforce the optional 16,384-token maximum. Refresh the connection after upgrading the plugin and sidecar to obtain version 2 workflow evidence. Image editing stays withheld until the edit-only operation is verified. Speech and embeddings remain unsupported. The [upstream contracts](docs/upstream-contracts-2026-12-20.md) specify the missing Codex and WordPress AI changes.
- v2.1.2 completed the eight-configuration local qualification matrix against the audited WordPress AI 1.4.0, MCP Adapter 0.7.0 and PHP AI Client 1.5.0 targets, with Codex stable 0.162.1. See the [retained findings and qualification report](docs/upstream-remediation-2026-10-11.md).
- Intended-host device-code authentication, forced refresh and one WordPress text generation succeeded, with a persisted success log. Live image generation, complete production error/de-duplication coverage and reboot recovery remain unverified; the logging bridge remains.
- Phase 1 functional cutover to the localhost runtime is complete.
- Phase 2 cleanup removed the remaining legacy compatibility aliases from the active plugin code and docs.
- Pending device-code sessions now recover cleanly after a sidecar restart when `auth.json` already exists for that user.
- Text-to-image generation is exposed through `codex-image` only for connected users whose current Codex app-server snapshot reports `imageGeneration: true`. The capability flag does not establish account entitlement or remaining image quota.

## Quick Start On A WordPress Host

1. Install and activate the plugin in WordPress.
2. On the same host as WordPress, install Python 3.11+ and the `codex` CLI.
3. Create a localhost systemd service from `sidecar/systemd/codex-wp-sidecar.service` and write `/etc/codex-wp-sidecar.env` with the runtime settings.
4. Open `Settings > Codex Provider` and confirm the runtime URL and bearer token were auto-detected from `/etc/codex-wp-sidecar.env`, or enter them manually.
5. Open `Settings > Connectors` and confirm Codex reports a healthy local runtime.
6. Each user then opens `Users > Codex Provider`, clicks `Connect Codex account`, and completes the device-code login.

## Verification

- `WP_PATH=/path/to/site ./scripts/verify.sh`
- `CODEX_VERIFY_FLAVOR_AGENT=1 WP_PATH=/path/to/disposable-site ./scripts/verify.sh` also verifies Codex, Flavor Agent, and WordPress AI together. Activate all three plugins and AI Request Logging first. The test uses real SDK results and database persistence with intercepted sidecar HTTP, then removes its fixture data. It checks request/log correlation, request IDs, outcome attribution, failures, disabled logging, and rejected inserts without making live model requests.
- `wp --path=/path/to/site eval-file wp-content/plugins/scriptorium-ai-provider-for-codex/scripts/verify.php`
- `python3 sidecar/scripts/test-image-generation.py`

Run the [local release gate](docs/local-release-gate.md) on Linux x86_64 or WSL
with Docker. It records a frozen working-tree patch, checksummed inputs, test
logs and ZIP manifests. Test sites and the database use isolated loopback.
No existing site, GitHub Actions runner, device login or model account is needed.

```sh
python3 -B scripts/qualification/run.py --suite latest --browser --out "$HOME/codex-wp-latest"
python3 -B scripts/qualification/run.py --suite release --browser --published --out "$HOME/codex-wp-release"
python3 -B scripts/qualification/run.py --suite comparisons --out "$HOME/codex-wp-comparisons"
python3 -B scripts/qualification/run.py --suite sdks --out "$HOME/codex-sdk-clients"
```

Each command needs a new output path. Use `--offline` after preparing the
corresponding cache and images. Add `--require-all-features` to a WordPress run
to fail on unsupported AI capabilities as well as regressions. Add
`--require-workflows general,site,image_edit` to a `--browser` run to require,
for each named workflow, an installed-browser pass and real CLI contract
evidence under one recorded policy. On stock 0.179.0 that gate fails for
`image_edit` by design. The comparison
command checks two earlier releases. The separate `sdks` command exercises
the official Python and TypeScript clients against a local mock.

### Use the latest stable Codex CLI

Run this from the repository on Linux x86_64 with Docker access. The optional
`--runtime-dir` installs a private CLI and matching code-mode host only after
the checks pass. Use a new evidence path each time.

```sh
evidence=$(mktemp -d "$HOME/codex-check.XXXXXXXX")
python3 -B scripts/qualification/run.py --suite codex --out "$evidence/latest" \
  --runtime-dir "$HOME/.local/share/codex-wp-runtime"
export CODEX_BIN="$HOME/.local/share/codex-wp-runtime/current/codex"
"$CODEX_BIN" --version
```

For a sidecar running as the same OS user, set `CODEX_BIN` to the printed
absolute path. Use a trusted system installation if the service runs as a more
privileged user. Repeat the command to update the pair. A failed check leaves the current selection unchanged. The online
`codex`, `latest` and `release` suites resolve the official stable tag on
each run. `--offline` replays the repository's verified reference, currently
**0.179.0**, without changing the installed CLI. A version difference produces
a diagnostic warning. The sidecar refuses a turn if the installed CLI cannot
confirm the requested policy.

On Windows x64, verify the installed native pair against the current official
release and run credential-free app-server checks from PowerShell.

```powershell
$env:CODEX_BIN = (Get-Command codex.exe).Source
python -B sidecar/scripts/test-codex-compatibility.py --latest-windows
```

The [offline probe](sidecar/scripts/offline-tool-surface-probe/README.md)
checks model-facing tools on text and image threads. A separate test invokes
Codex's native image tool with a fixed loopback PNG. The latest-stack and
release runs also exercise the installed provider and sidecar over HTTP.
All use synthetic identities and isolated services. Save the source snapshot,
version and digest records, logs and exit codes. Intended-host authentication
and live generation need separate evidence.

Generation honors the consumer's SDK request timeout and redirect limit. Explicit
SDK options take precedence over the provider timeout filter; absent options keep
the provider defaults. WordPress Core's prompt builder supplies a 30-second timeout
by default; the provider's 360-second generation fallback applies when the caller
supplies no SDK timeout. Consumers requesting a long generation should supply a
matching timeout. A separate SDK connection timeout has no portable WordPress
HTTP mapping. JSON output without a schema uses a JSON-only instruction and
validates the returned text; invalid output fails instead of being accepted as
plain text. Codex always asks OpenAI for strict output, so the provider sets
`additionalProperties` to `false` on schema objects whose caller left it out.

Codex answers only users with a linked account. The provider adds Codex to
WordPress AI's text, vision and image preferences for those users alone, so
another connected provider can answer visitors and everyone else.

## Automated Sidecar Setup

- `sidecar/systemd/codex-wp-sidecar.service` provides a systemd template for running the sidecar.
- The plugin can auto-detect the runtime URL and bearer token from `/etc/codex-wp-sidecar.env` when PHP can read that file.
- The runtime status probe now checks `GET /healthz`, so Connectors can report `Runtime unreachable` before a user hits the connect action.
