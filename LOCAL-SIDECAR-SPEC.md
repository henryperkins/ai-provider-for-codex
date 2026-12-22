# Local Sidecar Implementation Spec

## Purpose

This document defines the runtime-native architecture for `scriptorium-ai-provider-for-codex`.

Goals:

- ChatGPT-managed Codex login and billing
- per-user account isolation
- WordPress AI Client compatibility
- a first-party WordPress.org-style provider UX

## Product Constraints

The plugin should behave like an official WordPress AI provider plugin wherever possible.

That means:

- provider registration stays simple and conventional
- the Connectors screen remains the main discovery and action surface
- settings look like provider settings, not service onboarding
- user account linking stays lightweight and in wp-admin
- the plugin does not expose installation exchange, site registration, site secrets, or external connect pages

The product must continue to use Codex and ChatGPT-managed billing rather than direct API billing.

Each WordPress user must connect their own account. Shared auth for all users is out of scope.

## End-State Architecture

Runtime flow:

`WordPress AI Client -> AI Provider for Codex -> localhost sidecar -> codex app-server -> ChatGPT/Codex`

Core components:

- the WordPress plugin
- a localhost sidecar service
- `codex app-server` over stdio
- per-user auth storage on disk
- device-code login
- a shared bearer token between WordPress and the sidecar

## Non-Goals

This design does not try to:

- support generic shared hosting with no daemon or container support
- support a single shared Codex account for all WordPress users
- let the browser talk directly to the sidecar
- store sidecar auth state in WordPress options or user meta
- add a public callback-based login flow

## Current Implementation Status

- Phase 1 functional cutover is complete.
- Phase 2 terminology cleanup is complete.
- Active plugin code is runtime-only.
- Schema version `6` stores account capabilities in connection snapshots so image generation can fail closed when unsupported.
- Snapshots also carry version 2 workflow evidence (`capabilities.workflows`) that gates WordPress AI Workspace and image editing per user, per model and per CLI release. Workspace is available for every text model the account lists. Replies follow the model's own limit unless an administrator requires the 16,384-token maximum, which stock Codex 0.179.0 cannot enforce. Image editing stays unavailable on that release. Refresh after updating the plugin and sidecar to replace version 1 evidence. See the [workflow remediation record](docs/workflow-remediation-2026-12-21.md).

## Core Design Decisions

### 1. Local Runtime Required

Codex auth state must live in a local runtime on the WordPress host.

The sidecar is the supported runtime boundary for:

- auth storage
- device-code login orchestration
- account snapshot reads
- text generation requests
- capability-gated text-to-image generation requests

### 2. Device Code Login

The plugin uses ChatGPT device-code login as the default server-side auth flow.

Reasons:

- works for remotely hosted WordPress sites
- avoids redirect and callback complexity
- fits a lightweight in-admin connection flow

### 3. Per-User Isolation

Every WordPress user gets isolated Codex auth storage.

This is required for:

- billing attribution
- account separation
- avoiding shared auth corruption
- preserving the product model

### 4. Provider-Style UX

The plugin should present as a normal provider plugin with one extra local runtime requirement.

The runtime complexity stays behind:

- one settings page
- one user connection page
- the Connectors screen

## Naming and Terminology

Preferred terms:

- runtime
- local runtime
- Codex runtime
- connect account
- account snapshot
- runtime status

Avoid terms that imply external onboarding or hosted control-plane setup.

## Sidecar Specification

### Runtime Form

Current runtime shape:

- Python HTTP service
- binds to `127.0.0.1` only
- wraps `codex app-server` over stdio
- stores auth state on disk
- requires a shared bearer token from the WordPress plugin

### Default Network Configuration

- host: `127.0.0.1`
- port: `4317`
- base URL: `http://127.0.0.1:4317`

Port can be configurable, but `4317` is the documented default.

### Runtime Auth Between Plugin and Sidecar

The sidecar requires a bearer token for every request except `GET /healthz`.

Required behavior:

- reject missing token with `401`
- reject invalid token with `401`
- compare tokens in constant time where practical
- never accept requests from non-local interfaces by default

### Storage Layout

Default storage root:

- `/var/lib/codex-wp`

Per-user storage layout:

- `/var/lib/codex-wp/users/<wp_user_id>/auth.json`
- `/var/lib/codex-wp/users/<wp_user_id>/state_*.sqlite` (Codex runtime state)
- `/var/lib/codex-wp/users/<wp_user_id>/models_cache.json`

Codex creates and refreshes `auth.json`; the sidecar uses it as the stored-auth marker and deletes it on disconnect. Codex may also create other runtime state and artifacts. The sidecar never writes per-user configuration such as `config.toml` or `hooks.json`.

If multisite needs stronger isolation later, a site-scoped storage prefix can be introduced.

### File Permissions

The sidecar must ensure:

- data is created outside webroot
- auth files use owner-only permissions where supported
- directories use restrictive permissions where supported

### Generation Isolation Contract

Every `codex app-server` subprocess and generation thread enforces isolation across process environment, process features, and thread policies:

1. **Process environment allowlist:** Child processes receive only `PATH`, `PATHEXT`, `SYSTEMROOT`, `WINDIR`, the CA trust paths `SSL_CERT_FILE`, `SSL_CERT_DIR`, and `CODEX_CA_CERTIFICATE`, and the proxy settings `HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY`, and `NO_PROXY` (any letter case) from the parent environment, plus `CODEX_HOME`, `HOME`, and `USERPROFILE` set to the user's directory. Secrets, credentials, and every other variable are strictly excluded.
2. **Process launch flags:** `codex app-server --disable apps --disable plugins` is used for all child processes. This prevents exposure of ChatGPT account connectors (Apps) and disables synchronizing installed plugins or executing plugin-declared MCP servers on the host. The `--disable` flag fails closed on unrecognized flags; when the child exits during startup, the sidecar reports the exit code together with the last lines Codex wrote to stderr.
3. **Generation catalog.** The scoped CLI supplies its current model metadata via `debug models` with the same launch opt-outs. The sidecar uses a private temporary `model_catalog_json` per session, setting `apply_patch_tool_type` to null, `supports_search_tool` to false and `experimental_supported_tools` to an empty list. It verifies the active path via `config/read` and checks that the effective thread model belongs to that list. Diagnostics use the bundled catalog only. Control sessions do not override model metadata.
4. **Thread generation policy.** Every ephemeral generation thread requests the following settings.
   - `approvalPolicy: "never"`
   - `sandbox: "read-only"`
   - `environments: []`
   - `features.shell_tool: false`
   - `features.goals: false`
   - `features.send_message_to_user_async: false`
   - `tools.experimental_request_user_input.enabled: false`
   - `features.stable_environment_tools: false`
   - `features.view_image: false`
   - `features.multi_agent: false`
   - `features.multi_agent_v2: false`
   - `agents.enabled: false`
   - `web_search: "disabled"`
   - `features.image_generation: true` (only for image threads when advertised)
5. **Policy confirmation.** Before each turn, the sidecar requires the expected `experimentalFeature/list` values including the thread-specific image flag and inspects the `thread/start` result. If Codex does not echo `approvalPolicy: "never"`, `sandbox.type: "readOnly"`, and `thread.environments: []`, the turn is immediately refused with HTTP 502 `runtime_policy_rejected`.
6. **Turn deadline.** `CODEX_RUNTIME_TURN_TIMEOUT` (default 300s) is the wall-clock budget from `turn/start` through completion. It is not reset by notifications. On expiry the sidecar attempts `turn/interrupt` for up to five seconds, closes the process and returns HTTP 504 `request_timeout` without partial output. Setup and post-turn account reads retain their own RPC budgets.

The host must not define MCP servers, hooks or plugin marketplaces in any applicable Codex configuration layer. Separately configured servers and enabled, trusted or managed hooks run as ordinary host processes outside the thread policy; `--disable plugins` covers account-synced plugins only. Diagnostics warn about per-user `config.toml`, `hooks.json`, `.env`, `AGENTS.md` and `AGENTS.override.md` without reading contents, but do not audit every host configuration layer. Directories under one service account separate state without providing OS-level isolation.

## Sidecar API Contract

All sidecar routes are localhost-only and plugin-authenticated.

### `GET /healthz`

Purpose:

- runtime availability check
- used by plugin settings and readiness checks

Response:

```json
{
  "ok": true,
  "service": "codex-wp-sidecar",
  "version": "0.1.3",
  "codexBin": "/usr/local/bin/codex"
}
```

### `POST /v1/login/start`

Purpose:

- start ChatGPT device-code login for one WordPress user

Request:

```json
{
  "wpUserId": 123,
  "displayName": "Jane Doe",
  "email": "jane@example.com"
}
```

Response:

```json
{
  "authSessionId": "auth_abc123",
  "status": "pending",
  "verificationUrl": "https://chatgpt.com/device",
  "userCode": "ABCD-EFGH"
}
```

Behavior:

- initializes or reuses a login session for the user
- starts Codex `chatgptDeviceCode` login
- returns device-code details immediately

### `GET /v1/login/status?wpUserId=<id>&authSessionId=<id>`

Purpose:

- poll login completion

Response while pending:

```json
{
  "authSessionId": "auth_abc123",
  "status": "pending",
  "verificationUrl": "https://chatgpt.com/device",
  "userCode": "ABCD-EFGH",
  "error": null
}
```

Response when completed:

```json
{
  "authSessionId": "auth_abc123",
  "status": "completed",
  "verificationUrl": null,
  "userCode": null,
  "error": null,
  "authStored": true
}
```

Response when the sidecar lost the in-memory login session:

```json
{
  "authSessionId": "auth_abc123",
  "status": "missing",
  "verificationUrl": null,
  "userCode": null,
  "error": "Login session was not found in the local runtime.",
  "authStored": true
}
```

Compatibility note:

- The current sidecar returns this payload with HTTP `200`.
- During mixed rollouts, WordPress should also tolerate the previous HTTP `404` form of the same `status = "missing"` payload.

### `GET /v1/account/snapshot?wpUserId=<id>`

Purpose:

- fetch current account, model, and rate-limit state for one user

Response:

```json
{
  "account": {
    "email": "jane@example.com",
    "planType": "plus",
    "authMode": "chatgpt",
    "type": "chatgpt"
  },
  "authStored": true,
  "capabilities": {
    "imageGeneration": true,
    "namespaceTools": true,
    "webSearch": false
  },
  "defaultModel": "gpt-6.2-sol",
  "models": [
    {
      "id": "gpt-6.2-sol",
      "displayName": "GPT-6.2-Sol",
      "model": "gpt-6.2-sol",
      "inputModalities": ["text", "image"],
      "supportedReasoningEfforts": ["low", "medium", "high", "xhigh", "max", "ultra"],
      "isDefault": true
    }
  ],
  "rateLimits": {}
}
```

Notes:

- `planType` may be `null` or an empty string.
- WordPress treats this snapshot as the source of truth for displayed billing-plan information and clears stale local values when a fresh snapshot omits them.
- WordPress treats `capabilities.imageGeneration === true` as the only signal that the synthetic `codex-image` model can be advertised for that user.
- `capabilities.workflows` version 2 lists the account's text models, which can all serve Workspace, and whether image editing is verified. The sidecar requires the ChatGPT `userId` returned by `account/read` and the top-level `accountId` returned by `account/rateLimits/read`. It binds the random `sessionRevision` to a hash of both identifiers, rotates it on binding change or loss, and withholds evidence during pending login. WordPress rejects obsolete schema versions and expires the evidence after `validForSeconds` or connection expiry. A model list without this evidence never grants a workflow. [How it works](sidecar/HOW-IT-WORKS.md#workflow-qualification) describes every field.
- If this route returns `409 auth_required`, WordPress clears the local connection state and prompts the user to reconnect.

### `POST /v1/responses/text`

Purpose:

- run text generation for one user

Request:

```json
{
  "wpUserId": 123,
  "model": "gpt-6.2-sol",
  "input": "Write a short release note.",
  "systemInstruction": "Be concise.",
  "reasoningEffort": "medium",
  "requestId": "req_123",
  "responseFormat": null
}
```

Response:

```json
{
  "requestId": "req_123",
  "model": "gpt-6.2-sol",
  "outputText": "Added a local Codex runtime and simplified the provider flow.",
  "structuredOutput": null,
  "finishReason": "stop",
  "usage": {
    "inputTokens": 12,
    "outputTokens": 18,
    "reasoningOutputTokens": 0
  },
  "account": {
    "email": "jane@example.com",
    "planType": "plus",
    "authMode": "chatgpt",
    "type": "chatgpt"
  },
  "rateLimits": {}
}
```

### `POST /v1/responses/image`

Purpose:

- run text-to-image generation for one connected user

Request:

```json
{
  "wpUserId": 123,
  "prompt": "A watercolor header image of a quiet writing desk.",
  "systemInstruction": "Use soft natural light.",
  "requestId": "req_img_123"
}
```

Response:

```json
{
  "requestId": "req_img_123",
  "model": "codex-image",
  "runtimeModel": null,
  "mimeType": "image/png",
  "imageBase64": "iVBORw0KGgo...",
  "revisedPrompt": "A watercolor header image of a quiet writing desk in soft natural light.",
  "finishReason": "stop",
  "usage": {
    "inputTokens": 0,
    "outputTokens": 0,
    "reasoningOutputTokens": 0
  },
  "account": {
    "email": "jane@example.com",
    "planType": "plus",
    "authMode": "chatgpt",
    "type": "chatgpt"
  },
  "rateLimits": {},
  "artifacts": {
    "savedPath": "/var/lib/codex-wp/users/123/generated_images/session/call.png"
  },
  "imageCount": 1
}
```

Notes:

- The request intentionally does not include `codex-image` as a Codex runtime model override. `codex-image` is the WordPress AI Client model ID.
- The sidecar calls `modelProvider/capabilities/read` before starting the turn and returns `409 image_generation_unavailable` if image generation is false or unavailable.
- The returned `imageBase64` is the result passed back to WordPress. `artifacts.savedPath` is diagnostic local-runtime metadata, not a public URL.
- Token usage defaults to zeroes when Codex does not emit usable token data for an image turn.

### `POST /v1/responses/workspace`

Purpose:

- run one WordPress AI Workspace model round for one connected user

Request (contract version 1):

```json
{
  "contractVersion": 1,
  "wpUserId": 123,
  "requestId": "4f1c2d0e-8a51-4c3e-9d0a-2b7e6f1a9c55",
  "sessionRevision": "sr_...",
  "scope": "site",
  "outputPolicy": "model_default",
  "timeoutMs": 120000,
  "model": "gpt-6.2-sol",
  "input": "USER: What is this site called?",
  "systemInstruction": "...",
  "responseFormat": { "type": "json_schema", "schema": { "...": "..." } }
}
```

Response:

```json
{
  "contractVersion": 1,
  "requestId": "4f1c2d0e-8a51-4c3e-9d0a-2b7e6f1a9c55",
  "model": "gpt-6.2-sol",
  "scope": "site",
  "outputPolicy": "model_default",
  "outputText": "{\"name\":\"wpab__ai__get-site-info\",\"arguments\":\"{}\",\"text\":\"\"}",
  "structuredOutput": { "name": "wpab__ai__get-site-info", "arguments": "{}", "text": "" },
  "finishReason": "stop",
  "usage": { "inputTokens": 0, "outputTokens": 0, "reasoningOutputTokens": 0 },
  "account": {},
  "authStored": true,
  "rateLimits": {}
}
```

Notes:

- The model keeps the tool mode Codex reports, as in text generation. A Code Mode model can therefore run its `exec` tool while it reads site content. For Site rounds the decision schema travels as `outputSchema`. Its name enumeration includes the empty string for an answer and the declared function names for tool calls. WordPress validates each decision and dispatches any ability itself. General rounds cannot carry `responseFormat`.
- The round is refused before inference with `409 workspace_unavailable` for a model missing from the account or a CLI that is not an identified stable release. It is also refused for a `required` policy (which carries `maxOutputTokens`) that the release cannot enforce. A changed account binding returns `409 session_revision_mismatch`.
- The body limit is 8 MiB with one exact `Content-Length`. The 1 MiB input limit counts UTF-8 bytes of the final `input` string including role prefixes and separators. The output limit is 256 KiB and `timeoutMs` is at most 300,000. For `request_too_large`, HTTP 413 indicates oversized input and HTTP 502 indicates oversized output. A separate `response_too_large` failure concerns the HTTP response.
- A busy conversation returns HTTP 409 with `workspace_conversation_busy`. WordPress holds a per-site, per-conversation advisory lock through the scope check and controller save, including provider fallback. A first-round size refusal leaves the history and any pending follow-up available for retry. Later rounds preserve tool outcomes. Compacted search and read results retain the upstream retrieval summary and untrusted provenance.
- WordPress keeps conversation scope fixed, including when evidence is absent or a different provider is selected. Before submission and after the response it re-resolves the current actor, connection revision, selected model, effective output policy and maximum, Workspace permission and connector approval. The local connection mutation lock serializes the final link comparison and database writes with disconnect and stale authentication cleanup. An opaque user-meta epoch detects a concurrent disconnect even when the previous local link was absent.
- Private errors use allowlisted codes and fixed messages. WordPress excludes raw transport errors from the health cache and the sidecar drains private child stderr without recording its content in the service journal.

### `POST /v1/responses/image/edit`

Purpose:

- edit one reference image for one connected user, once a CLI release provides a verified edit-only operation

Request (contract version 1, no other fields accepted):

```json
{
  "contractVersion": 1,
  "wpUserId": 123,
  "requestId": "0b6f1f5e-3c1a-4d8e-a2f4-7d9e0c1b2a33",
  "sessionRevision": "sr_...",
  "prompt": "Make the sky overcast.",
  "systemInstruction": null,
  "reference": { "mimeType": "image/png", "dataBase64": "iVBORw0KGgo...", "sha256": "..." }
}
```

Response:

```json
{
  "contractVersion": 1,
  "requestId": "0b6f1f5e-3c1a-4d8e-a2f4-7d9e0c1b2a33",
  "model": "codex-image",
  "operation": "edit",
  "sourceSha256": "...",
  "mimeType": "image/png",
  "imageBase64": "iVBORw0KGgo...",
  "imageCount": 1,
  "finishReason": "stop",
  "usage": { "inputTokens": 0, "outputTokens": 0, "reasoningOutputTokens": 0 },
  "account": {},
  "authStored": true,
  "rateLimits": {}
}
```

Notes:

- While `QUALIFIED_IMAGE_EDIT_VERSIONS` is empty, which covers every released CLI so far, the route returns `409 image_edit_unavailable` before starting Codex. WordPress refuses first, because `capabilities.workflows.imageEditing` is false.
- A qualified result requires a receipt from Codex's edit path that binds the operation, thread, turn and normalized input hash to exactly one image. The required upstream behavior is in [the upstream contracts](docs/upstream-contracts-2026-12-20.md).
- Limits: one PNG, JPEG or WebP reference of up to 8 MiB, 4096 px per side and 12 million pixels, and 12 MiB requests and responses. Decoding needs the optional reviewed decoder (`CODEX_WP_IMAGE_PYTHON`).
- The sidecar removes the turn's generated files after each request. WordPress binds a selected Codex reference to the original digest, actor and account revision after prompt-builder filters, including when editing is unavailable, and rechecks the native image ability permission and connector consumer approval. Stripped or replaced references are refused with zero ordinary generation calls. On WordPress 7.0 the native image ability uses a validation adapter because the Abilities API validation hook was introduced in 7.1.

### `POST /v1/session/clear`

Purpose:

- clear a user session and delete local auth state

Request:

```json
{
  "wpUserId": 123
}
```

Response:

```json
{
  "ok": true
}
```

## Sidecar Error Contract

All sidecar failures should be normalized to:

```json
{
  "error": {
    "code": "runtime_unavailable",
    "message": "Codex runtime is not available."
  }
}
```

Suggested error codes:

- `unauthorized`
- `invalid_request`
- `missing_user`
- `auth_required`
- `login_pending`
- `runtime_unavailable`
- `runtime_error`
- `invalid_model`
- `image_generation_unavailable`
- `image_generation_failed`
- `request_timeout`
- `request_too_large`
- `session_revision_mismatch`
- `workspace_unavailable`
- `workspace_generation_failed`
- `invalid_json_output`
- `image_edit_unavailable`
- `image_edit_failed`
- `invalid_reference`

## WordPress Plugin Specification

### Plugin UX Goals

The plugin aligns with first-party provider plugins released on WordPress.org.

Desired UX traits:

- simple provider registration
- Connectors-friendly discovery and status
- standard settings forms
- no custom external onboarding steps
- no hosted control-plane concepts in the UI

## Admin Screens

### 1. Connectors Screen

The Connectors card remains the primary entry point.

States:

- runtime not configured: show `Set up`
- runtime configured but unreachable: show `Set up`
- runtime reachable and user not connected: show `Connect`
- login pending: show `Continue connecting`
- connected: show `Connected` and `Manage`
- expired or revoked: show `Reconnect`

Action behavior:

- `Set up` links to plugin settings
- `Connect` starts an in-admin flow backed by WordPress REST
- `Manage` links to the user connection page

### 2. Site Settings Page

The site settings page is a provider settings screen.

Sections:

- Runtime
- Models
- Advanced

Runtime section fields:

- `Runtime URL`
- `Runtime bearer token`

Models section fields:

- `Fallback models`
- one model per line
- default list is `gpt-6.2-sol`

Optional advanced fields:

- `Force ChatGPT login`
- `Allowed ChatGPT workspace ID`

Settings page status cards:

- runtime status
- fallback models count
- last successful runtime check

### 3. User Connection Page

The user connection page manages the device-code flow.

Required page sections:

- current status
- connected account information
- available models and selected model
- connect or reconnect action
- disconnect action
- refresh snapshot action

When a login is pending, the page displays:

- verification URL
- user code
- copy-friendly code presentation
- polling status text

## WordPress REST Contract

Browser JavaScript must only call WordPress REST endpoints.

The browser must not talk directly to the sidecar.

### `POST /wp-json/codex-provider/v1/connect/start`

Starts the device-code flow for the current user.

### `GET /wp-json/codex-provider/v1/connect/status`

Returns pending or connected state for the current user.

### `POST /wp-json/codex-provider/v1/connect/disconnect`

Disconnects the current user and clears local runtime state.

### `POST /wp-json/codex-provider/v1/connect/refresh`

Refreshes the current user's snapshot from the local runtime.

### `GET /wp-json/codex-provider/v1/status`

Response shape:

```json
{
  "ready": true,
  "reason": "ready",
  "runtime": {
    "status": "healthy",
    "checked_at": "2026-04-03 16:00:00",
    "error": ""
  },
  "runtimeConfigured": true,
  "connection": {},
  "snapshot": {},
  "catalog": {}
}
```

## WordPress Data Model

### Connections Table

Fields:

- `wp_user_id`
- `connection_id`
- `status`
- `account_email`
- `plan_type`
- `auth_mode`
- `session_expires_at`
- `last_synced_at`
- timestamps

These fields mirror the latest successful account snapshot and must be clearable when the runtime stops returning a value such as `planType`.

### Snapshots Table

Fields:

- `connection_id`
- `models_json`
- `default_model`
- `reasoning_effort`
- `rate_limits_json`
- `readiness_status`
- `checked_at`
- timestamps

### User Meta

Used for:

- pending auth session state
- preferred model
- dismissible notices

### Removed Storage

The old short-lived callback-state table is not part of the runtime design.

- `codex_provider_auth_states`

## Runtime Status Model

Canonical readiness reasons:

- `ready`
- `runtime_unconfigured`
- `runtime_unreachable`
- `user_unlinked`
- `connection_expired`
- `login_pending`

Health statuses:

- `healthy`
- `unreachable`
- `unknown`

## WordPress Service Layer

### `Runtime\Settings`

Responsibilities:

- option names
- option sanitization
- runtime URL normalization
- bearer token storage
- allowed model storage
- optional enterprise configuration values
- runtime configuration completeness checks

Current option names:

- `codex_runtime_base_url`
- `codex_runtime_bearer_token`
- `codex_runtime_allowed_models`

### `Runtime\Client`

Responsibilities:

- local HTTP requests to the sidecar
- bearer token headers
- request timeout handling
- health recording
- normalized runtime exceptions

### `Runtime\HealthMonitor`

Responsibilities:

- health checks against `GET /healthz`
- transient-backed runtime status caching
- normalized health payloads for admin and REST consumers

### `Runtime\ResponseMapper`

Responsibilities:

- map sidecar account snapshots into connection and snapshot repositories
- map text responses into AI Client DTOs

### `Auth\PendingConnectionRepository`

Responsibilities:

- persist pending device-code login state in user meta
- clear pending state after completion or disconnect

### `Auth\ConnectionService`

Responsibilities:

- start local connect flow
- poll connect status
- refresh snapshot
- disconnect user
- persist connection and snapshot rows

Required public methods:

- `start_connect( int $wp_user_id ): array`
- `poll_connect_status( int $wp_user_id ): array`
- `refresh_snapshot( int $wp_user_id ): array`
- `disconnect( int $wp_user_id ): void`

### `Provider\SupportChecks`

Responsibilities:

- assemble readiness payloads for the current user
- report `runtimeConfigured`
- expose connection, snapshot, and catalog state consistently

## Connect Flow

### Start Connect

1. User clicks `Connect` from Connectors or the user page.
2. Browser calls `POST /wp-json/codex-provider/v1/connect/start`.
3. WordPress calls sidecar `POST /v1/login/start`.
4. WordPress stores pending state in user meta.
5. WordPress returns the device-code payload to the browser.
6. Browser renders verification URL and user code inline.

### Poll Connect Status

1. Browser calls `GET /wp-json/codex-provider/v1/connect/status`.
2. WordPress calls sidecar `GET /v1/login/status`.
3. If still pending, WordPress returns pending state.
4. If completed, WordPress calls sidecar `GET /v1/account/snapshot`.
5. If `status = "missing"`, WordPress also tries `GET /v1/account/snapshot` before asking the user to reconnect.
6. If the snapshot succeeds, WordPress persists connection and snapshot data and returns connected state.
7. If the snapshot returns `auth_required`, WordPress clears the stale local connection and returns an unlinked state.

### Disconnect

1. User clicks `Disconnect`.
2. WordPress calls sidecar `POST /v1/session/clear`.
3. WordPress deletes the local snapshot row.
4. WordPress deletes the local connection row.
5. WordPress clears preferred-model user meta.

## Provider Model Behavior

Model catalog behavior:

- user snapshot models are preferred when available
- configured fallback models are used before a user is linked
- user-selected model remains a user meta preference
- WordPress AI's preference lists name Codex only for a user with a linked account, so another connected provider can answer visitors and everyone else

This preserves a familiar provider experience while supporting live per-user model discovery.

## Security Requirements

### Plugin

- sanitize all settings and REST inputs
- require `read` for user connection actions
- require `manage_options` for runtime settings
- never store `auth.json` in WordPress options or user meta
- never expose the sidecar bearer token to non-admin users unless strictly required by a server-side call path

### Sidecar

- localhost-only binding by default
- bearer token required
- auth files outside webroot
- restrictive filesystem permissions
- no public callback endpoints
- no externally routable default config

## Packaging and Operations

The plugin should not install or manage OS services directly.

Expected deployment patterns:

- systemd service on VPS or dedicated hosts
- Docker container on container-friendly hosts

The sidecar is installed separately via documented systemd or Docker instructions.

## Acceptance Criteria

The implementation is complete when all of the following are true:

- the plugin uses a localhost sidecar only
- the plugin does not use installation exchange, site registration, or public callback concepts
- a logged-in WordPress user can connect a ChatGPT or Codex account entirely from wp-admin using device code
- per-user Codex auth is stored only in the sidecar storage directory
- the provider can generate text without direct API billing
- the provider can generate images only when the connected user's Codex runtime reports image-generation capability
- the Connectors and settings experience feels like a standard provider plugin
- browser calls stay pointed at WordPress REST, not the sidecar directly

## Optional Future Enhancements

- forced ChatGPT login support
- workspace restriction support
- multisite-aware storage if needed
- packaging automation and release helpers

## Implementation Principles

- prefer the smallest correct changes
- preserve existing repository structure when it still fits the runtime design
- avoid adding a heavy internal service framework around the sidecar
- avoid over-designing for unsupported hosting targets
- keep browser calls pointed at WordPress REST, not the sidecar directly
