=== Scriptorium AI Provider for Codex ===
Contributors: htperkins
Tags: ai, codex, wordpress-ai-client
Requires at least: 7.0
Tested up to: 7.2
Requires PHP: 7.4
Stable tag: 2.1.7
License: GPL-2.0-or-later
License URI: https://www.gnu.org/licenses/gpl-2.0.html

Local-runtime Codex provider for the WordPress AI Client.

== Description ==

Scriptorium AI Provider for Codex adds a `codex` provider to the WordPress AI Client and sends text-generation and capability-gated text-to-image requests through a localhost runtime that runs on the same host as WordPress.

Text models accept image inputs for tasks such as alt text. The separate `codex-image` model becomes available only when the connected user's runtime reports image-generation support. It generates images from text. Editing a reference image is implemented but stays unavailable until a Codex release provides a verified edit-only operation, so image refinement is refused without falling back to a new generation. Masks and variations are not supported.

With WordPress AI 1.6, Codex supports language-model content classification and can serve AI Workspace chat. General Chat holds a multi-turn conversation without site access. Site Chat reads permitted site content through the WordPress abilities that Workspace admits for the current user, and every proposed change waits for that user's approval in WordPress. Workspace runs on any text model listed for the user's linked ChatGPT account. Refresh the connection after updating both the plugin and sidecar to obtain version 2 workflow evidence. Replies follow the Codex model's own limit. An administrator can require WordPress AI's maximum of 16,384 tokens per model round, but Codex 0.179.0 cannot enforce it, so Workspace is then unavailable. Text to speech and embedding-based classification remain unavailable.

This plugin is intended for self-managed environments that can run a local service. It is not intended for shared hosting or managed hosts that cannot run background processes.

Codex and ChatGPT are products of OpenAI. This plugin is an independent integration and is not affiliated with, endorsed by, or sponsored by OpenAI.

Features:

* registers a `codex` provider with the WordPress AI Client
* adds a `Codex` connector card to `Settings > Connectors`
* stores site-level runtime settings in WordPress
* lets each WordPress user connect their own Codex or ChatGPT account with a device-code flow
* stores per-user connection metadata and cached runtime snapshots in WordPress
* discovers available models from each user's local runtime snapshot, with site fallback models before a user connects
* exposes `codex-image` for text-to-image generation when the user's Codex runtime advertises image-generation capability
* serves WordPress AI Workspace General and Site chat on models verified for the user's linked account
* lets administrators turn Workspace and image editing off independently and choose the Workspace output policy
* exposes local status and connect, disconnect, and refresh flows for the admin UI

Runtime requirements:

* WordPress 7.0 or newer with AI Client SDK 1.0 or newer. If the standalone WordPress AI plugin provides the client, WordPress AI plugin 1.0 or newer is also required.
* PHP 7.4 or newer
* Python 3.11 or newer on the same host as WordPress
* the latest stable `codex` CLI installed on the same host. The sidecar checks its effective generation policy before each turn.
* permission to run a localhost-only background service or daemon
* administrator access to configure the bundled sidecar runtime after plugin install

== Installation ==

Important: activating the plugin in wp-admin is only the first step. An administrator also needs terminal access on the same host as WordPress to start the bundled local sidecar.

1. Upload the plugin to `/wp-content/plugins/`.
2. Activate the plugin through the WordPress admin.
3. On the same host as WordPress, install Python 3.11+ and the `codex` CLI.
4. Create a localhost service for the bundled sidecar. Use `sidecar/systemd/codex-wp-sidecar.service` as a systemd template and replace `/path/to/wp-content/plugins/scriptorium-ai-provider-for-codex` with the installed plugin directory.
5. Create `/etc/codex-wp-sidecar.env` with the runtime values documented in `sidecar/README.md`, start the service, and make the file readable by PHP if you want the plugin to auto-detect the Runtime URL and Runtime bearer token.
6. In WordPress, open `Settings > Codex Provider`. If the values were not auto-detected, enter them manually. The default Runtime URL is `http://127.0.0.1:4317`.
7. Open `Settings > Connectors` and confirm that the `Codex` connector reports a healthy local runtime.
8. Each user who wants to use Codex should open `Users > Codex Provider`, click `Connect Codex account`, complete the device-code login, and then refresh status.

If you are not using systemd, you can still run the bundled sidecar manually with the environment variables documented in `sidecar/README.md`.

The plugin can also auto-detect the runtime URL and bearer token from `/etc/codex-wp-sidecar.env` when that file is readable by PHP. The sidecar setup guide includes an example systemd unit.

Architecture notes for reviewers:

* provider availability is based on local sidecar health rather than a remote `/v1/models` request
* each user connects their own Codex or ChatGPT account, so the plugin stores per-user connection and snapshot records
* REST endpoints under `codex-provider/v1/*` power the local status, connection, disconnect, and refresh flows
* WordPress/ai credential filters are used because Codex does not rely on a site-wide API key
* if the WordPress AI plugin's experimental Connector Approval feature is enabled, this plugin performs a one-time approval for its own `codex` connector during activation or the next normal boot. It does not pre-approve while the experiment is disabled, and if the approval is later revoked, runtime calls stay blocked until an administrator re-approves it under `Tools > Connector Approvals` or disables the experiment.

Developers can filter `codex_provider_runtime_request_timeout` to change local runtime HTTP timeouts.

When `codex-image` is the first preferred image model for the connected user, the WordPress AI image-generation feature's standard 90-second budget is extended to 360 seconds. Nondefault feature budgets, other preferred providers, and explicit SDK request options retain their existing limits. Site administrators can override this feature budget, including retaining 90 seconds, with `wpai_default_request_timeout` at priority 20 or later. The runtime timeout filter applies only when the caller does not supply a timeout.

Generation remains synchronous. A longer WordPress request budget does not extend a hosting or reverse-proxy deadline; remote deployments need to account for every timeout between WordPress and the sidecar.

== Frequently Asked Questions ==

= Does this plugin work without a local runtime? =

No. The plugin requires a localhost sidecar runtime and the `codex` CLI on the same host as WordPress.

= Is the sidecar included in the plugin zip? =

Yes. The plugin bundle includes the sidecar source, setup guide, systemd service template, and environment example in the `sidecar/` directory. An administrator still needs to configure and run that local service on the same host as WordPress.

= Does every user share one Codex account? =

No. Each WordPress user connects their own Codex or ChatGPT account. The plugin keeps WordPress-side metadata per user, and the sidecar keeps Codex auth files per user on disk.

= What kind of hosting is supported? =

This plugin is intended for self-managed environments where you control the server and can run local background processes. It is usually not a fit for typical shared hosting.

== External services ==

This plugin requires a local sidecar runtime that wraps `codex app-server`. That local runtime connects to OpenAI's Codex and ChatGPT services after an administrator configures the runtime and a user starts the connection flow.

When a user connects an account or sends a request through the provider, data exchanged with OpenAI's Codex and ChatGPT services can include:

* prompt text and system instructions submitted through the WordPress AI Client
* image prompts submitted through the WordPress AI Client when `codex-image` is selected
* AI Workspace conversation history, the Workspace system instruction, the names and schemas of the abilities offered for the turn, and the site content those abilities return to the model
* a reference image and its edit instructions, when image editing is available and a user refines an image
* the selected model ID and optional response-format schema
* generated image data returned by Codex for requested image results
* account, capability, model-catalog, and rate-limit metadata returned by the Codex runtime
* authentication data needed to complete the user-initiated device-code login flow

OpenAI Terms of Use: https://openai.com/policies/terms-of-use/

OpenAI Privacy Policy: https://openai.com/policies/privacy-policy/

== Privacy ==

This plugin stores the following data in WordPress:

* the local runtime URL
* the shared bearer token, unless it is managed externally
* a locally generated suggested bearer token, shown only as setup guidance and never transmitted; removed on uninstall
* per-user connection metadata such as connection ID, account email, plan type, auth mode, and session expiry
* cached model, capability, and rate-limit snapshots
* pending device-code session metadata
* each user's preferred model selection
* verified Workspace and image-editing capabilities inside each snapshot, including an opaque session revision that contains no email address or token
* the Workspace, Workspace output policy and image editing site settings

WordPress AI stores Workspace conversations, proposals and imported images. This plugin does not copy them.

When WordPress AI Request Logging is enabled, ordinary text and image entries can contain prompt and response previews according to the site's content setting. The provider passes only metadata to the `wpai_request_log_context` filter. It withholds previews and error messages from both filter arguments. Workspace and image-edit entries always exclude previews, images and file paths. They record the operation, user, model, duration, token usage, final status, request ID and a fixed reason for failures.

Authentication and model availability checks can reject a request before generation. Sites may count these refusals with the `codex_provider_preflight_rejected` action. It receives only the type (`text` or `image`) and reason (`authentication_required` or `model_unavailable`). The provider stores no separate audit history.

This plugin stores the following data outside WordPress in the local sidecar storage directory, typically under `/var/lib/codex-wp/users/<wp_user_id>/`:

* per-user Codex auth files such as `auth.json`
* Codex-managed generated image artifacts, when the runtime writes them for image-generation turns. Edit turns discard theirs after each request.
* other Codex-managed local runtime files created by the `codex` CLI for that user

The sidecar is designed for localhost-only communication between WordPress and the runtime. It uses a shared bearer token for authentication and does not send data to external services until an administrator configures the runtime and a user initiates account connection or request execution.

== Support ==

Support is limited to documented, self-managed environments that can run the local sidecar runtime and the `codex` CLI on the same host as WordPress.

== Changelog ==

= 2.1.7 =
* Run AI Workspace on any text model the linked ChatGPT account lists, not only gpt-5.5. Code Mode models such as gpt-6.2-sol can run scripts in Codex's code tool while they answer; WordPress still performs every site action and asks for approval of proposed changes.
* Accept Workspace replies in which Codex writes a short lead-in before its answer.
* Send Workspace requests to the configured runtime address, like other Codex requests. Image editing still requires a loopback address.
* Fix Workspace refusing every message when Codex was chosen as its provider and the model was left on default. It now uses the model you selected for Codex.
* Follow the Codex model's own output limit in Workspace by default. Requiring WordPress AI's 16,384-token maximum keeps Workspace unavailable on Codex 0.179.0, which cannot enforce it.
* Make gpt-6.2-sol the built-in fallback model and remove retired models from the fallback list.
* Offer Codex to WordPress AI only for users with a linked account, so the site's other AI providers can answer everyone else. Automatic comment moderation now works for visitors who comment.
* Fix WordPress AI's Content Gap Suggestions. OpenAI refused the request because its JSON schema did not rule out extra properties.
* Update the plugin and bundled sidecar together, then refresh account status.

= 2.1.6 =
* Add capability-gated General and Site chat for WordPress AI 1.6. Site chat uses reviewed WordPress abilities and requires approval for proposed changes. Stock Codex 0.179.0 supports Workspace on account-listed gpt-5.5 with the model-default output policy explicitly selected by an administrator.
* Bind verified workflow capabilities to the linked ChatGPT account and workspace, serialize local connection updates, and reject responses when the connection or authorization changes.
* Permit final text answers in structured Site decisions and replay validated summaries of compacted search and read results across turns.
* Serialize concurrent Workspace turns for each conversation, preserve scope isolation, and reject oversized first-round input without saving it or consuming a pending follow-up. Count role prefixes and separators in the 1 MiB UTF-8 input limit.
* Preserve distinct authentication, access, size, invalid JSON and runtime policy errors. Record one correlated private generation outcome after Workspace decision and authorization checks.
* Keep request-log previews and raw errors out of context callbacks. Provide a metadata-only action for authentication and model availability refusals before generation.
* Bind image-edit intent to its original reference and authorization. Reference-image editing requires a verified edit-only operation and is unavailable on stock Codex 0.179.0.
* Update the plugin and bundled sidecar together, then refresh account status to obtain version 2 workflow evidence.

= 2.1.5 =
* Restrict the per-session Codex model catalog and check the selected model and tool policy before generation.
* Update runtime diagnostics and compatibility checks for Codex CLI 0.179.0.
* Pass Codex request context through WordPress AI's logging filter so consuming plugins can correlate their requests.

= 2.1.4 =
* Harden sidecar generation sessions: minimal child-process environment, explicit approval/sandbox/tool policies, ChatGPT Apps and account-synced Plugins disabled for sidecar-owned Codex processes.
* Refuse generation when Codex does not confirm the requested policy; new diagnostics rows for Codex version qualification, policy enforcement, and per-user configuration overrides.
* Allow diagnostics 30 seconds so policy failures can be reported after Codex process cleanup; other control requests retain their 20-second timeout.
* Distinguish proxy, tunnel, and gateway errors from sidecar responses so failed upstream requests no longer pass the sidecar reachability check.
* Forward CA bundle and proxy variables (HTTP_PROXY, HTTPS_PROXY, ALL_PROXY, NO_PROXY) to Codex; apply the turn timeout as a wall-clock limit.
* The original 2.1.4 release was tested with Codex CLI 0.162.1 and added Codex launch errors to diagnostics.
* Stop a Codex process that was started for device-code login when the app-server fails to start or the login request fails.

= 2.1.3 =
* Extend WordPress AI's standard image-generation timeout from 90 to 360 seconds when Codex is the first preferred image model.
* Preserve nondefault feature budgets, other preferred providers, and explicit SDK timeout and redirect options.
* Document site timeout overrides and separate hosting/reverse-proxy deadlines.

= 2.1.2 =
* Correct forced account refresh using the current Codex app-server protocol.
* Restore AI 1.4 request logging and report persistence failures accurately while keeping generation best-effort.
* Honor JSON output, SDK request options, current reasoning effort choices, and complete token usage.
* Reject unsuccessful turns, recover output from ephemeral-thread notifications, and preserve image quota and capability errors.
* Align Connector Approval documentation with consumer attribution and document reproducible local qualification.

= 2.1.1 =
* Fix Request Log entries being dropped by WordPress AI plugin 1.3.0 and newer: Codex text and image requests are now recorded with the `ai_client` type the AI plugin accepts, with text or image carried as `request_kind` in the entry context.
* Verify against WordPress 7.1 as well as 7.0 in CI, and check request-log entries against the AI plugin's accepted types when that plugin is installed.

= 2.1 =
* Recognize codex-image support through the WordPress AI plugin's `wpai_has_image_generation_support` filter (AI plugin 1.1.0+), alongside the existing script-based override for older AI plugin versions.

= 2.0 =
* Add snapshot-gated text-to-image generation through the local Codex runtime when the connected account reports image-generation capability.
* Add Codex text and image requests to the WordPress AI plugin's Request Log, including non-fatal success and error details without generated image payloads.
* Add runtime diagnostics for the local Python runtime, Codex CLI, storage path, and app-server handshake.
* Refresh the Codex Provider settings and user connection screens with shared, core-aligned admin styles and clearer status details.
* Harden release packaging and verification with untracked release-path guards plus expanded JavaScript, Python, PHP, and Plugin Check coverage.

= 0.1.5 =
* Rename the plugin to Scriptorium AI Provider for Codex and the main plugin file to scriptorium-ai-provider-for-codex.php.
* Carry the connector approval across the plugin rename (preserving any prior admin revocation) for sites using the WordPress AI Connector Approval experiment.
* Deliver admin screen styles through wp_add_inline_style() and the connection-page config through script module data instead of inline style/script tags.
* Document that the plugin is an independent integration not affiliated with OpenAI.

= 0.1.4 =
* Add an explicit capability check to the dismiss-notice AJAX handler before updating user metadata.
* Add release-gate coverage for the dismiss-notice authorization contract.

= 0.1.3 =
* Add Connector Approval self-approval handling so the Codex connector can unblock itself when the WordPress AI experiment is active.
* Improve Connectors status messaging and local runtime health recovery for routed admin screens.

= 0.1.2 =
* Improve the Codex account connection flow with inline device-code approval, automatic status checks, copy-code support, and retry actions.

= 0.1.1 =
* Build the Connectors logo path through `WP_PLUGIN_DIR` so symlinked plugin installs render the logo correctly.
* Refresh linked-connection snapshots hourly so cached model lists and account metadata stay current without manual refresh.
* Align provider and connector registration with the canonical WordPress AI Client registration flow.
* Move the "How Codex Provider works" overview into the standard WordPress contextual Help tab on `Users > Codex Provider`.
* Internal hardening of the local runtime client, settings, and response mapping.

= 0.1.0 =
* Initial local-runtime release with Connectors integration, per-user account linking, local runtime snapshots, and Codex provider support for the WordPress AI Client.

== Upgrade Notice ==

= 2.0 =
After updating, refresh connected Codex accounts so the plugin can discover image-generation capability and expose codex-image when available.

= 0.1.5 =
Renaming the main plugin file means an in-place update deactivates the plugin (its previous file no longer exists). Reactivate it from the Plugins screen after updating; your settings and connections are preserved. Fresh installs are unaffected.
