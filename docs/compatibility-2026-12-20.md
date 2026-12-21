# WordPress 7.2 compatibility, December 20, 2026

> Historical record of the provider before the Workspace and image-editing
> work. The [workflow qualification record](workflow-qualification-2026-12-20.md)
> reports the current General Chat, Site Chat and Image Editing results.

**This provider covers part of WordPress AI 1.6.0.** The supported
generation paths work with inert responses on WordPress 7.2 and MCP Adapter
0.7.4. The strict all-features check fails on five paths. Online verification
now resolves the latest stable Codex CLI. The December 20 run used **0.179.0**.

This is local verification of the working tree based on
[`797b329`](https://github.com/henryperkins/ai-provider-for-codex/commit/797b32975cb7e8c9972a60df346a8e902fc59c61).
This working tree changes the sidecar generation policy, updates diagnostics
and adds verification. The historical release ZIP remains unchanged.
The [runner](../scripts/qualification/run.py) records the full patch,
source tree ID, exact artifacts, per-step logs and resolved versions.
Follow the [local release gate](local-release-gate.md) to reproduce the runs.

## Five paths this provider cannot serve

| AI 1.6 path | Observed with only Codex connected |
| --- | --- |
| Workspace, general | HTTP 400 with `prompt_invalid_argument`. The same text builder succeeded without a limit and failed with `using_max_tokens(16384)`. [Workspace applies this option](https://github.com/WordPress/ai/blob/1.6.0/includes/Experiments/AI_Workspace/Prompt_Model_Client.php) and Codex does not advertise it. |
| Workspace, site | The [turn controller](https://github.com/WordPress/ai/blob/1.6.0/includes/Experiments/AI_Workspace/REST/Turn_Controller.php) returned `model_unavailable`, reason `no_function_calling`, with zero rounds. Even without the token cap, adding just the `ai/get-site-info` ability failed model selection. |
| Text to Speech | The model picker returned no speech model. The ability returned `unsupported_model`. |
| Image Generation and Editing | Text-to-image passed with a capable snapshot. A reference image returned `unsupported_model`. Text models can still take image input for alt text. |
| Content Classification | Language-model classification returned a new tag. The embedding picker was empty. Classification returned `ai_embeddings_not_ready` on a site without term vectors. A separate call to AI's [embedding client](https://github.com/WordPress/ai/blob/1.6.0/includes/Embeddings/Sync/Embedding_Client.php) on 7.2 confirmed that the Codex text model lacks embedding generation. |

Each rejection stopped before generation HTTP. The provider's [model
catalog](../src/Provider/ModelCatalog.php) remains unchanged. The strict
`--require-all-features` run returns exit 1. A regression pass checks the
expected refusal behavior as well as successful responses.

## Codex 0.179.0 CLI and SDKs

The latest stable [Codex release](https://github.com/openai/codex/releases/tag/rust-v0.179.0)
on December 20 was 0.179.0, published December 17. The npm CLI, npm
[`@openai/codex-sdk`](https://www.npmjs.com/package/@openai/codex-sdk/v/0.179.0)
and Python [`openai-codex`](https://pypi.org/project/openai-codex/0.179.0/)
also resolved to 0.179.0. The [sidecar](../sidecar/app/main.py) speaks
directly to `codex app-server`. WordPress uses its own PHP AI Client.

The [TypeScript SDK](https://github.com/openai/codex/blob/rust-v0.179.0/sdk/typescript/README.md)
wraps the CLI and passes local image attachments via
[`--image`](https://developers.openai.com/codex/cli/reference/).
The [Python SDK](https://github.com/openai/codex/blob/rust-v0.179.0/sdk/python/docs/api-reference.md)
accepts inline image data and local images, and its low-level client can
issue app-server requests. Both [SDK clients](../sidecar/scripts/offline-tool-surface-probe/sdk_clients.py)
completed a mock-backed turn with the same PNG on 0.179.0. TypeScript
sent the file as inline image data. Python used an inline data URL and
raw request dictionaries to supply experimental fields.

The Python SDK's typed response omitted `environments`. The underlying
app-server reply had the required `[]` alongside `never` and `readOnly`.
The test checked that raw reply before letting the turn proceed. The
provider's existing JSON-RPC client already checks the raw response.
Checking the typed object alone would fail the sidecar's policy check.

| Need | Interface evidence | Implication for WordPress |
| --- | --- | --- |
| Maximum output tokens | Neither the stable nor experimental [turn parameters](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/app-server-protocol/src/protocol/v2/turn.rs#L181) declared a token maximum. The [thread goal](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/app-server-protocol/src/protocol/v2/thread.rs#L971) has a `tokenBudget` for the goal. | Adding `maxTokens` and `maxOutputTokens` to the test turn succeeded. The captured JSON contained no key with “token” or “budget” and no numeric or string value equal to 16384, including nested fields. A goal budget or timeout cannot guarantee a per-response cap. |
| Site tool calls | Experimental [dynamic tools](https://developers.openai.com/codex/app-server/) let a client declare functions on `thread/start` and handle `item/tool/call`. The synthetic function appeared only in the experiment. | The provider has no WordPress function declaration, call and result bridge. MCP Adapter makes abilities available to external clients. The sidecar would need a separate integration respecting the acting user's permissions and confirmations. |
| Speech output | Experimental [`thread/realtime/appendSpeech`](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/app-server-protocol/src/protocol/v2/realtime.rs#L460) supplies text to a realtime session. The protocol also has output audio deltas. | The provider has no speech model or conversion to the audio file the AI plugin expects. No audio was synthesized. |
| Reference images | The inline PNG reached the mock. The [image tool](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/ext/image-generation/src/tool.rs#L589) offers `num_last_images_to_include` and `referenced_image_paths`. Both were also present on 0.162.1. | [Image generation](../src/Models/CodexImageGenerationModel.php) accepts only text. An edit integration would have to forward a validated in-memory reference, preserve empty environments and verify the edit result. No local file access or edit was attempted. |
| Embeddings | No embedding request appeared among the 110 stable or 196 experimental-inclusive app-server client methods. The [OpenAI embeddings API](https://developers.openai.com/api/docs/guides/embeddings) is a separate interface. | This connector does not expose an embedding model. Use the language-model classifier or an embedding-capable connector with indexed terms. |

The [interface check](../sidecar/scripts/offline-tool-surface-probe/interfaces.py)
compares two isolated synthetic clients on 0.179.0. Both send
the same tiny inline PNG. Only the second adds a tool declaration and
two candidate token fields. The HTTPS mock records field names and tool
parameters, sends fixed text and requests no tool calls. Offering a function
or accepting an input does not demonstrate execution. The sidecar policy is checked in separate containers, as detailed below.

## Coverage of the 29 features

The AI plugin registered 29 enabled features and 32 `ai/*` abilities.
The [feature test](../scripts/qualification/features.php) compares its executed
inventory to the active registry. It verifies 20 generation cases plus automatic
comment moderation and a control prompt. Those 22 intercepted requests produced
22 matching Codex rows. The inputs include a tiny PNG, local posts, comments,
revisions and an inert statistics provider. Output quality, external analytics
and real image-tool execution are outside this test.

| Feature or group | Evidence |
| --- | --- |
| Title Generation, Excerpt Generation, Slug Generation, Meta Description Generation | Parsed titles, excerpts, slugs and description text. Also exercised the editor's Generate excerpt action. |
| Block Container Label Generation, Content Resizing, Content Summarization, Content Translation, Type-ahead Text | Checked each consumer's result including the structured suggestion and confidence. |
| Editorial Notes, Editorial Updates, Revision Change Summary | Checked filtered suggestions, rewritten copy and the IDs of the compared revisions. |
| Comment Moderation, Suggest Reply | Automatic moderation stored sentiment. Analysis and reply abilities returned the fixture values. |
| Content Gap Suggestions | Synthetic search counts reached the prompt and the email-shaped term was filtered. No Jetpack connection. |
| Content Classification, Text to Speech | Language-model tagging passed. See the capability limits above. |
| Alt Text Generation, Image Generation and Editing, Content Verification | Verified the PNG sent for alt text, generated bytes, media import and C2PA monitor record. No claim about signed provenance. |
| AI Workspace | Command search, site information, content search, raw reads and admin screen discovery passed. Direct, synthetic turn contexts exercised questions and four proposals. Outside a turn they were denied. Proposals required confirmation and the target content stayed unchanged. The chat endpoint results are listed above. |
| Abilities Explorer, Custom Abilities | The explorer rejected non-browser access. The authenticated browser displayed title details and schemas. Queried a category through the WordPress experimental terms ability. |
| Connector Approval, AI Request Logging | Verified caller-specific approval and denial, opt-out, distinct log types, real SQL success and error writes, disabled logging and failed inserts. |
| Key Encryption | Round-tripped a dummy connector value through the test keyring with no plaintext in its connector option. The Codex loopback bearer is outside that API-key mechanism. |
| MCP Access | Checked both wire revisions, HTTP exposure changes and the setting in the admin screen. |
| Markdown Feeds | Feed and individual post returned Markdown containing the public fixture post. |
| WebMCP | The plugin API exposed 14 editor tools and read the draft. Native Chromium discovery and the read-only document tool require the experimental WebMCP flag in the tested build. No editor write or publication tool was invoked. |

### Attribution and persistence

The [consumer test](../scripts/qualification/consumers.php) invokes the real AI
title ability and MCP Adapter's request processor. The excluded role reached
neither generation nor the Request Log. Direct calls required `ai/ai.php`
approval. MCP calls required `mcp-adapter/mcp-adapter.php` approval and
succeeded with the AI caller revoked. Denied requests identified the caller
in pending approvals and error messages.

The dedicated actor gained seven unique records across five intercepted
requests and two approval blocks. A new WP-CLI process checked the complete
row digest, including the prior fixtures. Successful rows identify the user,
provider, model, operation, token counts and request ID. Standard success
context identifies the WordPress AI Client surface without a separate
caller-plugin field. Separate tests checked that unlinked users and unavailable
image capability stop before generation logging, and that agent audit events
stay distinct from `ai_client` rows.

The [candidate bridge test](../scripts/qualification/bridge.py) exercises
the installed ZIP end to end in a network-disabled environment. A real PHP
HTTP request refreshes a synthetic user's account snapshot via the packaged
sidecar and Codex app-server. The AI title ability and an MCP title call
reach the fixed text backend. The second call runs with the adapter approved
and the AI caller revoked. The image ability receives the exact fixture PNG
via the native image tool. A new WP-CLI process checks every stored Codex
row against the previous digest. The sidecar's three request and response
IDs must match the three new Request Log rows for the same user.

The [Chromium check](../scripts/qualification/browser.js) uses a disposable
WordPress login on the installed candidate. It compares the request IDs of
one editor excerpt and two MCP HTTP calls with the Request Log REST response.
It covers the 2025-11-25 session handshake and 2026-07-28 stateless requests.
Hiding the ability in MCP Access blocked its use. The test uses no external
client account or WordPress application password.

## Versions and artifacts

| WordPress and bundled SDK | PHP | Configurations |
| --- | --- | --- |
| 7.0.7 and 7.1.3, SDK 1.3.1 | 7.4.33, 8.3.38 | Each Core alone, AI 1.4.0 with MCP 0.7.0, AI 1.6.0 with MCP 0.7.4 |
| 7.2, SDK 1.5.1 | 7.4.33, 8.3.38, 8.4.29 | Each Core alone and AI 1.6.0 with MCP 0.7.4 |
| 7.2, SDK 1.5.1 | 8.4.29 | AI 1.6.0 with MCP 0.7.3, plus the two separate ZIP installations with MCP 0.7.4 |

The matrix uses MySQL 8.4.11 and WP-CLI 2.12.0 in Linux containers on WSL.
It runs `scripts/verify.sh` on every site, with persistence tests on AI sites
and the full inventory on AI 1.6. Standalone SDK 1.5.0 and 1.5.1 each passed
53 contract assertions on PHP 8.3 outside WordPress. Composer validation,
platform checks and PHPStan also passed. Plugin Check 2.2.0 scans the
installed ZIPs without development exclusions.

| Artifact | Files | SHA-256 |
| --- | ---: | --- |
| [Published 2.1.4](https://github.com/henryperkins/ai-provider-for-codex/releases/tag/v2.1.4) at `85e490f` | 48 | `9b85178eedf590a27abe236ce82b9fe5556af130d2956b0c01118677ec810a6d` |
| Local candidate, built twice from the frozen working tree | 48 | `19d13de09ff6bc548ee0da0a5eb8cdba2ac764a56d300f27c1289b763a94eae2` |

Both carry version 2.1.4. The candidate includes the unreleased request-context
hook, updated diagnostics, generation policy and documentation. Compare the file manifests and hashes before using
an artifact. No version bump, publication, installation on an existing site,
or production qualification was performed.

## Codex update and tool policy

The sidecar uses the CLI selected by `CODEX_BIN`. Version drift generates a
warning. Online verification and the optional Linux x86_64 runtime update
resolve the [latest stable release](https://github.com/openai/codex/releases/latest).
The tested reference for reproducible offline replay is 0.179.0. See
[the update command](local-release-gate.md#latest-stable-codex).

The previous sidecar policy allowed 0.177.4 and 0.179.0 to offer `apply_patch`
and, in direct mode, `tool_search`. Both CLIs still echoed the expected
thread settings. Codex [selects these tools from model metadata](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/core/src/tools/spec_plan.rs#L1799).
The [legacy switches](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/features/src/lib.rs#L1472)
alone cannot establish the effective tool list.

The sidecar now reads the scoped CLI's model catalog, clears patch and
tool-search support and clears experimental tool opt-ins. It passes the
private catalog via [`model_catalog_json`](https://developers.openai.com/codex/config-reference/).
It requires a matching config path and catalog model, the expected policy
echo and disabled features before each turn. It rejects model substitutions
and inherits the confirmed thread model for the turn. The expanded test caught
`send_message_to_user_async` on three additional models before the experimental
opt-ins were removed. [Codex registers that tool from either the feature or the model](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/core/src/tools/spec_plan.rs#L1677).

| Scope | Local result |
| --- | --- |
| Linux x86_64, Codex 0.179.0 | Passed startup and protocol checks. All 15 catalog entries, including hidden models, passed text and image probes for 30 cases. |
| Linux comparisons, 0.162.1 and 0.177.4 | Both passed startup and four representative cases under the revised policy. |
| Windows x64, 0.179.0 | The native CLI and code-mode host matched the official executable digests. Startup, protocol and policy checks passed with a temporary home. No native generation or Windows host confinement claim. |

The [observational probe](../sidecar/scripts/offline-tool-surface-probe/README.md)
found an explicit empty direct-text tool list. Direct image offered only
`image_gen.imagegen`. Code mode offered `functions.exec`, `functions.wait`,
three nested MCP resource helpers and, for images only, `image_gen__imagegen`.
The fixture returns fixed text and checks rejection on image threads. A
separate [delivery probe](../sidecar/scripts/offline-tool-surface-probe/delivery.py)
invokes the native image handler once, serves a fixed PNG on loopback and
checks exact bytes, MIME type, request identity and app-server completion.
It does not exercise image editing or code-mode program execution.

These runs used no real account login or external generation. Intended-host
auth, live model outputs, production sidecar identity and production log
completeness remain unverified for this candidate.
