# Upstream contracts for Workspace and image editing — 2026-12-20

This document prepares three upstream changes the [Workspace and image editing plan](superpowers/plans/2026-12-20-codex-workspace-and-image-editing.md) depends on. It specifies behavior and contract cases only. No upstream code, issue, pull request or modified binary has been produced, and none is authorized by this document.

Pins: Codex [`rust-v0.179.0`](https://github.com/openai/codex/tree/rust-v0.179.0), WordPress AI [1.6.0](https://github.com/WordPress/ai/tree/1.6.0) and develop [`10b549a`](https://github.com/WordPress/ai/tree/10b549abb93e7cc4d23ae9d0c45830aa3eb8b54c), PHP AI Client 1.5.1. Recheck each pin before use.

| Change | Owner | Unlocks in this provider | Provider state on stock 0.179.0 |
| --- | --- | --- | --- |
| Enforced output maximum per turn | Codex app-server and backend | Workspace `required` policy (16,384 per model round) | Refused before inference with `workspace_output_policy_unavailable`. `QUALIFIED_HARD_MAX_OUTPUT_MODELS` is empty. |
| Edit-only image operation with a receipt | Codex image tool and app-server | `imageEditing: true` and the `[text, image]` input group on `codex-image` | Refused before any request with `unsupported_model`. `QUALIFIED_IMAGE_EDIT_VERSIONS` is empty. |
| Per-turn Workspace model client factory | WordPress AI | Retiring the `rest_dispatch_request` compatibility adapter | The adapter claims only the exact original route and handler. |

## 1. Codex: an enforced output maximum per turn

**Gap** — [`TurnStartParams`](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/app-server-protocol/src/protocol/v2/turn.rs#L181) has no output maximum. The stock CLI drops the trial fields `maxTokens` and `maxOutputTokens` before the backend request. `sidecar/scripts/test-workspace.py` (`test_limit_reaches_service_or_refuses`) and the offline probe record this.

**Contract** — An optional positive integer on `turn/start`, for example `maxOutputTokens`:

- carried through [turn processing](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/app-server/src/request_processors/turn_processor.rs#L822) to the [outbound request](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/codex-api/src/common.rs#L410) for every model call in that turn;
- covering reasoning, retries and any continuation within the turn, with documented backend enforcement for the selected account and model;
- rejected at `turn/start`, before any model call, when the value is invalid or the selected model or backend cannot enforce it;
- reported in the completed turn: the effective maximum, measured usage and a length termination reason.

A goal budget, deadline, prompt instruction or client-side truncation does not satisfy this contract.

**Contract cases** — each is a backend-spy or schema test against the real app-server.

| Case | Expected |
| --- | --- |
| Maximum 64 on a supported model | The outbound request carries 64. Output stops at the limit with a length reason. |
| Maximum 16,384 | The outbound request carries 16,384. Usage never exceeds it. |
| Reasoning model with a retry inside the turn | Every outbound call in the turn carries the maximum. |
| Zero, negative, non-integer, over the model limit | Rejected at `turn/start`. Zero backend requests. |
| Model or backend without enforcement | Rejected at `turn/start` with a distinct error. Zero backend requests. |
| Field absent | Unchanged current behavior. |

**Provider adoption** — Add each verified model to `QUALIFIED_HARD_MAX_OUTPUT_MODELS` for that exact CLI release. Then rerun the `policy` group, `test-workspace.py` and the bridge with a strict policy, and record `capEnforced: true` evidence.

## 2. Codex: an edit-only image operation bound to its input

**Gap** — The [image tool](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/ext/image-generation/src/tool.rs#L589-L706) chooses between generation and editing. With one inline image and `num_last_images_to_include=1`, the offline delivery probe observes exactly one `/images/edits` request carrying that image. Without that selection, a successful image item can come from `/images/generations`. The [completed image item](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/ext/items/src/image_generation.rs#L26-L65) cannot distinguish the two, and `inputImages` identifies file inputs only. The [internal raw events](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/app-server-protocol/src/protocol/v2/thread.rs#L181-L185) are not a supported proof.

**Contract** — An opt-in edit-only constraint on the submitted turn, or a dedicated edit method with equivalent guarantees:

- accepts exactly one inline reference image and verifies it at `request_for_call_args`;
- enforces `ImageRequest::Edit` before submission and calls the existing [edit backend](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/ext/image-generation/src/backend.rs#L121-L144);
- rejects an omitted selection, file paths, extra candidates and any attempted generation before contacting the image service;
- keeps image-service credentials inside Codex;
- emits one receipt from the actual submission path binding `operation=edit`, thread ID, turn ID, operation ID and the SHA-256 of the exact normalized bytes submitted (or an equivalent verifiable input ID);
- binds that receipt to exactly one completed image result.

An echoed client hash, a model assertion or a successful image item alone is insufficient.

**Contract cases** — backend-spy tests in `codex-rs/ext/image-generation/src/tests.rs`.

| Case | Expected |
| --- | --- |
| One inline PNG A | One `/images/edits` request carrying A byte for byte. One receipt with the hash of A, bound to one result. |
| A, then B in a fresh thread | Each request carries its own input. Receipts never cross threads. |
| Selection omitted | Refused before any image request. Zero `/images/generations` requests. |
| Two inputs, a file path or a URL | Refused before any image request. |
| Model attempts a generation | Refused before contacting the image service. |
| Two outputs, or completion without an image | The turn fails. No usable result. |
| Wrong turn ID, swapped hash, delayed or uncorrelated receipt | The receipt is rejected. |

The provider's fixture for this contract is `verify_edit_result` in `sidecar/app/image_edit.py`, with its negative cases in `sidecar/scripts/test-image-edit.py`.

**Provider adoption** — Replace the fixture with the qualified receipt. Add the CLI release to `QUALIFIED_IMAGE_EDIT_VERSIONS`. Rerun the delivery probe, `test-image-edit.py`, the `image-edit` group and the browser pass. Then complete the live visual check in Q2 before enabling editing.

## 3. WordPress AI: a per-turn Workspace model client factory

**Gap** — The [admin page](https://github.com/WordPress/ai/blob/1.6.0/includes/Experiments/AI_Workspace/Admin_Page.php#L400-L411) gates the whole Workspace UI, including General, on function-calling support. The [turn controller](https://github.com/WordPress/ai/blob/1.6.0/includes/Experiments/AI_Workspace/REST/Turn_Controller.php#L134-L141) constructs its model client internally. A provider can supply a client only by intercepting dispatch. `Prompt_Model_Client` restores 16,384 for a nonpositive filter result in both 1.6.0 and develop.

**Contract** — One filterable factory, used for both page availability and turn dispatch:

- receives the current user, conversation scope, selected provider and model, and the effective output policy;
- returns a `Model_Client_Interface` or null for the default client;
- requires function calling only for Site, so a text-only qualified model can serve General;
- runs after Core permission checks and AI's own feature and connector-approval guards, leaving the store, runner, cancellation and proposal routes under AI control.

**Contract cases** — AI unit or integration tests.

| Case | Expected |
| --- | --- |
| No factory callback | Unchanged 1.6.0 behavior. |
| Callback returns a client for General only | The General scope is available, Site is not, and the page explains why. |
| Callback returns null for a provider it does not own | The default client is used. |
| Revoked `ai/ai.php` approval | No client is constructed and no generation occurs. |
| Scope changed between turns | The factory receives the new scope. A Site-to-General reuse is refused before inference. |

**Provider adoption** — Implement the factory callback, test parity with `Integration::dispatch` against both builds, then remove the dispatch adapter.

## Related WordPress AI observation

In AI 1.6.0, a turn cancelled after a model round stores and returns the *previous* turn's reply as its own text. The [runner](https://github.com/WordPress/ai/blob/1.6.0/includes/Experiments/AI_Workspace/Turn_Runner.php#L436-L439) stops before appending the discarded reply. It then [stores](https://github.com/WordPress/ai/blob/1.6.0/includes/Experiments/AI_Workspace/Turn_Runner.php#L342) and [returns](https://github.com/WordPress/ai/blob/1.6.0/includes/Experiments/AI_Workspace/Turn_Runner.php#L355) `last_assistant_text( $history )`, the last reply already in the history. A cancelled entry should carry empty text. This provider is unaffected. The cancelled reply never becomes an action or a stored answer, and the fixture and browser checks assert the `cancelled` status rather than the entry text.
