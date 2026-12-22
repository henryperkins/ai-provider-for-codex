# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A WordPress plugin (`scriptorium-ai-provider-for-codex`) that registers a `codex` provider with the **WordPress AI Client** (WP 7.0+, `wordpress/php-ai-client` SDK 1.0+). Once registered, the `codex` provider becomes available to every consumer of `wp_ai_client_prompt()` and appears as a card under **Settings → Connectors**.

The defining constraint: **the PHP plugin never talks to OpenAI/Codex directly.** It talks only to a **localhost sidecar** over loopback HTTP. The sidecar (Python, `sidecar/app/main.py`) wraps the `codex` CLI's `app-server` over JSON-RPC, performs device-code login, and keeps each WordPress user's auth isolated in its own `CODEX_HOME`. Auth and billing are ChatGPT-managed; WordPress stores only connection metadata and cached snapshots, never tokens. Text generation is always model-catalog backed; text-to-image generation is exposed through `codex-image` only when the connected user's snapshot reports `imageGeneration: true`.

`LOCAL-SIDECAR-SPEC.md` is the implementation spec for this architecture.

## Two processes, one HTTP contract

Everything important happens across two processes that meet at a small loopback HTTP contract (Bearer-authed, 127.0.0.1-only). Understanding a change usually means tracing across this boundary:

```
WordPress (PHP, src/)  ──HTTP──>  Sidecar (Python, sidecar/app/main.py)  ──JSON-RPC/stdio──>  codex app-server
        Runtime\Client                RuntimeHandler                              per-user CODEX_HOME
```

Sidecar endpoints (the full contract; see `sidecar/app/main.py` `RuntimeHandler._dispatch`):
- `GET /healthz`, `GET /ping` — health (no auth)
- `POST /v1/login/start` → device-code (`verificationUrl`, `userCode`)
- `GET  /v1/login/status` → `pending|completed|error|missing`
- `GET  /v1/account/snapshot` → account + capabilities + `model/list` + rate limits (requires stored `auth.json`)
- `POST /v1/responses/text` → text generation (ephemeral thread → turn → streamed deltas)
- `POST /v1/responses/image` → image generation (capability probe → ephemeral thread → imageGeneration item result)
- `POST /v1/responses/workspace` → one private General or Site round for an account-listed model and verified session revision
- `POST /v1/responses/image/edit` → private reference edit when an edit-only receipt contract is qualified (withheld on stock 0.179.0)
- `POST /v1/session/clear` → deletes the user's `auth.json`

Per-user auth lives at `${CODEX_WP_STORAGE_ROOT}/users/<wp_user_id>/auth.json` (default `/var/lib/codex-wp`). The sidecar enforces loopback-only clients and `hmac`-compares the bearer token.

## PHP architecture (`src/`, PSR-4 `AIProviderForCodex\`)

Boot: `scriptorium-ai-provider-for-codex.php` runs version/SDK gates (`check_php_version`/`check_wp_version`/`check_ai_client`) then `Plugin::init()` wires all hooks. `register_provider()` registers `CodexProvider` on `init` (priority 5), gated by `wp_supports_ai()`.

- **`Provider/`** — AI Client integration. `CodexProvider` (extends `AbstractApiProvider`; wires model factory, metadata, availability, catalog; metadata is version-gated against SDK 1.2.0/1.3.0 for description/logo). `CodexProviderAvailability::isConfigured()` = has runtime config **and** `HealthMonitor` not `unreachable`. `ModelCatalog`/`ModelCatalogState`, `SupportChecks`.
- **`Models/CodexTextGenerationModel`** — the text generation path. Flattens prompt messages, POSTs `/v1/responses/text`, maps reasoning effort + JSON-schema output (closing objects whose caller left `additionalProperties` out, because Codex always requests strict output), and calls `ConnectionService::invalidate_local_connection()` on an `auth_required` runtime error. Mirrors each attempt (success **and** failure) into the AI plugin's Request Log via `RequestLogWriter`.
- **`Models/CodexImageGenerationModel`** — the image generation and verified refinement paths. Text-only prompts use `/v1/responses/image`. A reference edit requires verified capability evidence, validated inline raster bytes and a matching receipt from `/v1/responses/image/edit`. Edit intent is bound to the original image and account. WordPress Core before 7.1 uses a narrow native image ability validation adapter. Both paths return an AI Client image `File`.
- **`Logging/RequestLogWriter`** — best-effort bridge that records codex generations into the WordPress AI plugin's **AI Request Logging** experiment. Codex reaches its sidecar over its own loopback `Runtime\Client`, bypassing the SDK HTTP transporter the experiment decorates — so without this, codex calls are invisible to the Request Log. Writes from the model's own call site instead. On AI 1.3+ the active shared manager gates logging; older APIs retain their global and feature option gates. Explicit sink failures return false and never throw into generation; void custom sinks remain compatible. The sink is overridable via `codex_provider_request_log_sink`. Standalone regressions and `scripts/test-persisted-request-logs.php` cover sink and real database behavior.
- **`Runtime/`** — the HTTP boundary. `Client` (WordPress HTTP API, Bearer auth, **20s control-plane timeout / 30s diagnostics / 360s generation default**, explicit SDK timeout/redirect options take precedence; extensive transport+runtime error normalization including Connector-Approval blocks and proxy/tunnel/gateway responses). `Settings` (option names + the config precedence chain below). `HealthMonitor` (transient-cached health, probes `/healthz`; `unknown` counts as available). `ResponseMapper`, `RuntimeRequestException` (carries status/code/payload; transport failures have status 0; `is_auth_required()`; `is_proxy_response()` marks an error response without the sidecar's JSON `error` envelope (empty, non-JSON, or envelope-less JSON; an older sidecar's missing-login 404 is exempt), which names the HTTP status/host and never counts as sidecar reachability in diagnostics).
- **`Auth/`** — connection lifecycle. `ConnectionService` (start/poll/refresh/disconnect; reuses a still-valid stored `auth.json` before starting a new device-code login; recovers sidecar "missing session" after a restart). `ConnectionRepository`, `ConnectionSnapshotRepository`, `PendingConnectionRepository`, `ConnectionRefreshScheduler` (hourly cron `codex_provider_refresh_connection_snapshots`).
- **`Database/Installer`** — creates two custom tables (`{prefix}codex_provider_connections`, `{prefix}codex_provider_connection_snapshots`). `maybe_upgrade()` re-runs `activate()` when `codex_provider_schema_version` (currently `'6'`) drifts, and cleans up legacy schema/options. Snapshots include `capabilities_json`, used to gate `codex-image`.
- **`Admin/`** — `SiteSettings` (**Settings → Codex Provider**: runtime URL, bearer, fallback models). `UserConnectionPage` (**Users → Codex Provider**: per-user device-code connect UI; this is the provider's `credentialsUrl`). `ConnectorsIntegration` (the **Settings → Connectors** card + the `wpai_*` credential-bridge filters + script-module data + admin notices). `ConnectorApprovalIntegration` (optional experiment, see below).
- **`REST/`** — namespace `codex-provider/v1`: `ConnectController` (`/connect/start|status|disconnect|refresh`) and `StatusController` (`/status`). Permission callback = logged in + `read`.

Runtime uses a **hand-rolled autoloader** (`src/autoload.php`), not Composer's. Composer is dev-only (PHPStan + the SDK for static analysis/stubs); the SDK is expected to be provided by WordPress / the WordPress AI plugin at runtime.

## Invariants worth preserving (and that tests enforce)

- **Status reads are passive.** `SupportChecks` / the `/status` route / the Connectors card use stored state + a cheap `/healthz` probe only. They must **not** trigger live `account/snapshot` or generation calls — only explicit connect/refresh/generate do. `scripts/verify.php` asserts this.
- **Effective model catalog is two sources, no cascade** (`ModelCatalogState`): the user's runtime snapshot if they're linked and it has models, otherwise the admin **fallback** list (`codex_runtime_allowed_models`, default `gpt-6.2-sol`). Snapshot `models` remain text models; `codex-image` is appended only when `capabilities.imageGeneration === true`. Selected text model = user meta `codex_provider_preferred_model` → first text model, and text preferences must never emit `codex-image`. `Plugin` adds Codex to WordPress AI's preference lists only for a user with a linked account; the models refuse everyone else, so another provider must be able to answer them.
- **Bearer token must match raw** between WordPress and the sidecar's `CODEX_WP_BEARER_TOKEN`. `Settings::normalize_bearer_token_value()` strips a pasted `Bearer ` prefix and surrounding quotes but preserves opaque contents — keep that behavior.
- **Sidecar isolation and launch flags** (`main.py`): `CODEX_DISABLED_FEATURES = ("apps", "plugins")` must be passed via `--disable` to every `codex app-server` launch. Generation threads must enforce `approvalPolicy: "never"`, `sandbox: "read-only"`, and `environments: []`; the sidecar refuses turns on mismatch. `QUALIFIED_CODEX_VERSION = "0.179.0"` must match the reproducible CI reference. The online Codex suite resolves the latest stable release and diagnostics warn on drift. The CLI supplies a private per-session catalog without patch, search or experimental tool opt-ins. The sidecar checks the catalog path, chosen model and effective thread features before generation. Child processes get an allowlisted environment only (`codex_process_environment`: OS path variables, CA trust paths, proxy variables, scoped `HOME`/`USERPROFILE`/`CODEX_HOME`); `test-process-security.py` pins the exact set. Legacy sessions retain a short child stderr tail for unexpected-exit diagnostics. Private Workspace and edit sessions drain stderr without retaining that content or forwarding it to the sidecar journal.
- **Private workflow authorization** (`Provider/WorkflowCapabilities`, `Workspace/Integration`, `Workspace/Round`, `Provider/ImageEditing`): require version 2 workflow evidence for the current connection's verified account/workspace revision. Every text model the account lists can serve Workspace and keeps the tool mode Codex gives it. Workspace uses the configured runtime address; only image editing requires a literal loopback origin. The `model_default` output policy is the default, and `required` is refused while the runtime cannot enforce the maximum. Guard the existing Workspace conversation scope before any fallback. Re-evaluate model, policy, maximum, permission, approval and revision around the blocking call. Bind every selected Codex reference edit to its original digest, actor and revision after the builder filters, including when editing is unavailable. Both private routes use fixed error codes and messages in the provider log, runtime health and sidecar response. `ConnectionService` serializes local link writes and guarded invalidation using a short per-user database advisory lock; the local mutation epoch also detects intervening empty-to-empty disconnects.

## Runtime config precedence (`Runtime\Settings`)

For each setting, the first non-empty wins: **PHP constant → environment variable → shared env file → stored WP option.** When a value is supplied externally, the corresponding Settings field is locked in the UI. The shared env file defaults to `/etc/codex-wp-sidecar.env` (override with `CODEX_WP_RUNTIME_ENV_FILE`) and is the basis for "auto-detected" runtime settings.

Keys: `CODEX_WP_RUNTIME_BASE_URL` (or `CODEX_WP_HOST` + `CODEX_WP_PORT`), `CODEX_WP_BEARER_TOKEN`. WP option names: `codex_runtime_base_url`, `codex_runtime_bearer_token`, `codex_runtime_allowed_models`. Sidecar env contract: `sidecar/config.example.env`.

## Connector Approval (optional WP AI experiment)

If the WordPress AI plugin's **Connector Approval** experiment is enabled, `ConnectorApprovalIntegration::maybe_self_approve()` grants the plugin's own `codex` connector a one-time approval (on activation and ordinary boot). It does **not** pre-approve while the experiment is off. AI 1.4 attributes runtime requests to consuming extensions: AI abilities require approval for `ai/ai.php`, and MCP-mediated abilities require approval for `mcp-adapter/mcp-adapter.php`. Provider-owned control requests remain possible after self-approval revocation under that policy. Transport errors carrying `wpai_connector_not_approved` are rewritten into an actionable message in `Client::normalize_connector_approval_error_message()`.

## Commands

Static analysis (PHPStan level 5 + `szepeviktor/phpstan-wordpress`; baseline in `phpstan-baseline.neon`):
```bash
composer install        # dev deps only (PHPStan + SDK for analysis/stubs)
composer phpstan
```

Full verification — run this before claiming a change works. Orchestrates `php -l` on all non-vendor PHP, release-exclude/Plugin-Check consistency checks, a `composer.lock` SDK-version guard, scriptorium-ai-provider-for-codex.php↔readme.txt "Requires at least" parity, JS `node --check` + `node --test`, then the big WP-CLI end-to-end check:
```bash
WP_PATH=/path/to/site ./scripts/verify.sh
```

JS asset tests (no `package.json`; uses Node's built-in runner directly):
```bash
node --test assets/connection-flow.test.mjs
node --test assets/user-connection.test.mjs
```

WP-CLI end-to-end check on its own (the ~1.5k-line `scripts/verify.php` exercises the whole plugin with mocked HTTP via `pre_http_request`):
```bash
wp --path=/path/to/site eval-file wp-content/plugins/scriptorium-ai-provider-for-codex/scripts/verify.php
```

Release-style Plugin Check (mirrors the release zip's exclusions against a symlinked dev checkout):
```bash
WP_PATH=/path/to/wordpress bash scripts/plugin-check-release.sh
```

Build the distributable zip (refuses to build on version drift; writes to `../plugin-builds/`):
```bash
bash scripts/package-release.sh
```

Sidecar (separate process, same host): Python 3.11+ and the `codex` CLI; configure via env (`sidecar/config.example.env`) and run `sidecar/app/main.py`. Systemd template: `sidecar/systemd/codex-wp-sidecar.service`.

Sidecar unit tests:
```bash
python3 sidecar/scripts/test-diagnostics.py
python3 sidecar/scripts/test-token-usage.py
python3 sidecar/scripts/test-image-generation.py
```

## Releasing — version sync gotcha

A release must keep these in lockstep:
- `scriptorium-ai-provider-for-codex.php`: the `Version:` header **and** the `const VERSION` (and `MIN_WP_VERSION` if it changes)
- `readme.txt`: `Stable tag:` (must equal the scriptorium-ai-provider-for-codex.php `Version:`) and `Requires at least:` (must equal scriptorium-ai-provider-for-codex.php's, and be referenced in `PLUGIN-SUBMISSION-READINESS-CHECKLIST.md`)
- `sidecar/app/main.py`: the reported `version` strings (`clientInfo`, the `/healthz` payload, `server_version`), plus `QUALIFIED_CODEX_VERSION` and `CODEX_DISABLED_FEATURES`
- `.github/workflows/verify.yml`: the tested Codex reference and digest in the compatibility job. Keep the online latest-stable suite independent of that reference

`package-release.sh` enforces scriptorium-ai-provider-for-codex.php `Version:` == readme `Stable tag:`, and `verify.sh` enforces the `Requires at least:` parity (scriptorium-ai-provider-for-codex.php ↔ readme.txt ↔ checklist). `verify.sh` also checks the three sidecar version strings; bump them together by hand. Bumping `QUALIFIED_CODEX_VERSION` requires re-running the compatibility smoke and offline tool-surface probe.

`PLUGIN-SUBMISSION-READINESS-CHECKLIST.md` is the WordPress.org submission gate. Planning/spec artifacts live in `docs/superpowers/plans/` and `docs/superpowers/specs/`.
