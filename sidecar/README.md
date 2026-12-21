# Codex WordPress Sidecar

Local runtime service for `scriptorium-ai-provider-for-codex`.

It wraps `codex app-server`, stores per-user ChatGPT/Codex auth state on disk, and exposes a localhost-only HTTP API for the WordPress plugin. Text-to-image generation is available through this sidecar only when the connected user's Codex runtime reports image-generation capability. WordPress AI Workspace model rounds run only on models qualified for the installed CLI release. Reference-image editing stays unavailable until a CLI release provides a verified edit-only operation.

## Requirements

- Python 3.11+
- the latest stable `codex` CLI and its matching code-mode host. The current verification reference is **0.179.0**.
- a host that can run a local service or daemon

## Updating Codex

Set `CODEX_BIN` to the latest stable CLI on the sidecar host. For Linux x86_64,
the source checkout includes a verifier that resolves the official GitHub
stable release, verifies both archives and tests the actual binaries with
loopback fixtures. Run it as an unprivileged user with Docker access.

```sh
evidence=$(mktemp -d "$HOME/codex-check.XXXXXXXX")
python3 -B scripts/qualification/run.py --suite codex --out "$evidence/latest" \
  --runtime-dir "$HOME/.local/share/codex-wp-runtime"
```

For a sidecar running as that user, set `CODEX_BIN` to the absolute path
printed on success. Repeat the command to update. The `current` symlink
moves only after the checks pass. Keep the runtime and its parents protected
from writes by less privileged users. Use a trusted system installation for
a system service running under another account. A service started with a
new environment needs a restart. The sidecar never downloads CLI updates
during WordPress requests.

## Recommended Quick Start

1. On the same host as WordPress, confirm Python 3.11+ and the `codex` CLI are installed.
2. Copy `sidecar/systemd/codex-wp-sidecar.service` to `/etc/systemd/system/codex-wp-sidecar.service` and replace `/path/to/wp-content/plugins/scriptorium-ai-provider-for-codex` with the installed plugin directory.
3. Create `/etc/codex-wp-sidecar.env` with the environment values below, then enable and start the service.
4. In WordPress, open `Settings > Codex Provider`. If the values were not auto-detected, enter them manually.
5. Run **Settings > Codex Provider > Diagnostics** and confirm all rows pass, then check the Codex card under **Settings > Connectors**.
6. Each user finishes setup from `Users > Codex Provider` by connecting their own account.

## Environment

- `CODEX_BIN` default: `/usr/local/bin/codex`
- `CODEX_WP_STORAGE_ROOT` default: `/var/lib/codex-wp`
- `CODEX_WP_HOST` default: `127.0.0.1`
- `CODEX_WP_PORT` default: `4317`
- `CODEX_WP_BEARER_TOKEN` required
- `CODEX_RUNTIME_REQUEST_TIMEOUT` default: `60`
- `CODEX_RUNTIME_TURN_TIMEOUT` default: `300` (wall-clock budget from `turn/start` through turn completion, rather than a fresh timeout between events)
- `CODEX_RUNTIME_LOGIN_TIMEOUT` default: `1800`
- `CODEX_WP_IMAGE_PYTHON` optional: the interpreter for the bounded reference-image decoder. It defaults to the sidecar's own interpreter. The source checkout's `sidecar/scripts/image-edit-requirements.lock` pins the reviewed Pillow release with hashes; the plugin ZIP does not include it. Install it into a separate environment with `pip install --require-hashes --only-binary=:all: -r` and point this variable at that environment's `python`. The sidecar never installs packages. Without the decoder, image editing is unavailable and everything else keeps working.

### Generation isolation

The sidecar applies the following controls to generation.

1. **Process environment:** Codex child processes receive only `PATH`, `PATHEXT`, `SYSTEMROOT`, `WINDIR`, the CA trust paths `SSL_CERT_FILE`, `SSL_CERT_DIR` and `CODEX_CA_CERTIFICATE`, and the proxy settings `HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY` and `NO_PROXY` (in any letter case) when present, plus `CODEX_HOME`, `HOME` and `USERPROFILE` set to the user's directory. Provider keys, sidecar tokens, database credentials and every other variable are not forwarded. If the host requires a private CA or reaches `chatgpt.com` through a proxy, set those variables in the sidecar's environment; Codex honors them by default.
2. **Process features:** The sidecar launches `codex app-server --disable apps --disable plugins`. This prevents generations from accessing account-backed ChatGPT Apps connectors or downloading and executing plugin-declared MCP servers on the host. The `--disable` flag fails closed on unrecognized feature flags.
3. **Model tools.** Before generation the scoped CLI runs `debug models`. The sidecar keeps model identities and metadata in a private, per-session catalog. It clears patch support, tool discovery and experimental tool opt-ins. It passes the path via `model_catalog_json`, confirms the path with `config/read` and checks the selected model. The temporary directory is removed on session close. Login and account snapshots retain the regular catalog.
4. **Thread policy.** Each ephemeral thread must echo `approvalPolicy: "never"`, `sandbox.type: "readOnly"` and `environments: []`. The sidecar checks disabled features for that thread before starting a turn. Native image generation must be disabled for text and enabled for image turns only after the capability check. Unconfirmed policies fail with HTTP 502 `runtime_policy_rejected`.

On timeout, the sidecar attempts `turn/interrupt` for up to five seconds, closes the process, and returns HTTP 504 `request_timeout` without partial output. The default 300-second turn budget stays below the WordPress-side 360-second generation fallback. Setup and post-turn account reads have separate RPC budgets; explicit consumer timeouts and hosting deadlines still apply.

### Workspace and image editing

Workspace rounds use the same isolation as text generation. Each round runs in a new ephemeral thread with native image generation disabled. Workspace requires verified empty native tool declarations. On stock 0.179.0 only `gpt-5.5` qualifies; Code Mode models remain available for ordinary text generation. WordPress AI keeps its ability tools. For Site chat, WordPress sends the round's decision schema as `outputSchema`, and the sidecar returns the structured reply unchanged for WordPress to validate. The sidecar never runs a WordPress ability.

Before inference, the sidecar refuses a Workspace round with HTTP 409 `workspace_unavailable` when:

- the model is not qualified for the freshly checked exact stable CLI release (`QUALIFIED_WORKSPACE_MODELS`) or its current catalog metadata no longer confirms direct tool mode;
- the linked account no longer reports the model; or
- the `required` output policy is requested and the release cannot enforce the output maximum.

A changed account binding fails with `session_revision_mismatch` before the round and again when the account is read back after it. Workflow evidence version 2 requires the linked ChatGPT user ID and top-level account ID, with no pending login. The generation process must confirm the same binding. Refresh the WordPress connection after updating the plugin and sidecar. Stock 0.179.0 cannot enforce the maximum, so `QUALIFIED_HARD_MAX_OUTPUT_MODELS` is empty and only the administrator's model-default policy runs. Limits are 1 MiB of input text, 256 KiB of output and a timeout of at most 300,000 ms.

Image editing accepts one PNG, JPEG or WebP reference of up to 8 MiB, 4096 px per side and 12 million pixels, and normalizes it in a bounded worker that runs at most two at a time. Requests and responses are capped at 12 MiB. The sidecar accepts an edit only with proof that Codex's edit path received exactly that image. No released CLI provides such proof, so `QUALIFIED_IMAGE_EDIT_VERSIONS` is empty and `capabilities.imageEditing` stays `false`. Edit turns discard their generated files after each request.

Both routes return fixed error messages and allowlisted error codes. Their app-server sessions drain stderr without retaining child content in the diagnostic tail or the service journal.

### Host Configuration And Diagnostics

The offline probe inspects offered tools in captured model requests. It found no shell, patch, tool-search or local image viewing tools in the tested catalog. Codex itself still reads authentication and writes runtime state and generated artifacts.

The host must not define MCP servers, hooks or plugin marketplaces in any Codex configuration layer. Such MCP servers and enabled, trusted or managed hooks run as ordinary processes under the sidecar's OS account, outside the per-thread policy. This includes system configuration (`/etc/codex/` on Unix or `%ProgramData%\\OpenAI\\Codex\\` on Windows), user configuration and any applicable managed or project configuration. `--disable plugins` removes account-synced plugins; it does not suppress separately configured MCP servers or hooks.

Per-user directories should contain authentication and Codex runtime state only. Diagnostics warn when they contain `config.toml`, `hooks.json`, `.env`, `AGENTS.md` or `AGENTS.override.md`, listing up to five paths to review. Codex loads these files when present; `.env` can reintroduce variables excluded from the parent environment, and the AGENTS files add instructions. The check reports file paths without reading their contents. It does not scan every system or managed configuration layer.

If `codex app-server` exits while starting (for example because the installed release does not know the `apps` or `plugins` feature flag), the error returned to WordPress and the diagnostics `app-server handshake` row include the last lines Codex wrote to stderr, and the sidecar prints the same line to its own stderr (the service journal).

Diagnostics compare the installed CLI to the last verified reference, **0.179.0**. Version drift is a warning. The policy check uses the bundled catalog in an unauthenticated ephemeral thread. Only an administrator action runs these checks. Passive status reads use health checks only.

Per-user directories separate state under one OS account; they are not an OS isolation boundary. Separate service accounts or filesystem confinement are needed for that boundary.

## Manual Run For Testing

```bash
export CODEX_WP_BEARER_TOKEN="replace-me"
python3 sidecar/app/main.py
```

## Install As A systemd Service

This is the recommended path for most installs. The included
`sidecar/systemd/codex-wp-sidecar.service` file is a template; replace the
placeholder plugin path with the real installed plugin directory before copying
it into `/etc/systemd/system/`.

Create `/etc/codex-wp-sidecar.env` with values similar to:

```text
CODEX_BIN=/usr/local/bin/codex
CODEX_WP_STORAGE_ROOT=/var/lib/codex-wp
CODEX_WP_HOST=127.0.0.1
CODEX_WP_PORT=4317
CODEX_WP_RUNTIME_BASE_URL=http://127.0.0.1:4317
CODEX_WP_BEARER_TOKEN=replace-me-with-a-long-random-token
```

Then run:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now codex-wp-sidecar
```

If PHP can read `/etc/codex-wp-sidecar.env`, the WordPress plugin can auto-detect both the Runtime URL and bearer token, and the settings fields become informational.

## WordPress Plugin Settings

Configure the plugin with:

- Runtime URL: `http://127.0.0.1:4317`
- Runtime bearer token: the same value used for `CODEX_WP_BEARER_TOKEN`

If `/etc/codex-wp-sidecar.env` is readable by PHP, the plugin can load both values automatically and the settings fields become informational.

## API Surface

- `GET /healthz`
- `GET /ping` (health alias)
- `GET /v1/diagnostics` (bearer-authenticated, explicit probe)
- `POST /v1/login/start`
- `GET /v1/login/status`
- `GET /v1/account/snapshot`
- `POST /v1/responses/text`
- `POST /v1/responses/image`
- `POST /v1/responses/workspace` (one Workspace model round, contract version 1)
- `POST /v1/responses/image/edit` (contract version 1; refused unless editing is verified)
- `POST /v1/session/clear`
