# Workflow qualification, December 20, 2026

This record reports General Chat, Site Chat and Image Editing separately for the uncommitted working tree based on [`22f4ff3`](https://github.com/henryperkins/ai-provider-for-codex/commit/22f4ff39636684aa2143b7974ea5315ff2a7c0de). It is local verification, not a release. The plugin and sidecar still report version 2.1.5. Nothing was deployed or published, and **no authenticated live check has run**.

Targets: WordPress 7.2, WordPress AI 1.6.0, MCP Adapter 0.7.4, PHP AI Client 1.5.1 and Codex CLI 0.179.0. The [local release gate](local-release-gate.md#workflow-gate) explains how to reproduce the runs. The [earlier compatibility record](compatibility-2026-12-20.md) remains as historical evidence.

## Support decision by workflow

| Workflow | On Codex 0.179.0 | Evidence | Still missing |
| --- | --- | --- | --- |
| General Chat | Runs after an administrator chooses the model-default output policy. Refused under the default `required` policy. | Fixture groups, two real-CLI turns against a scripted model service, and the installed-browser pass. | Enforcement of the 16,384-token maximum ([upstream contract 1](upstream-contracts-2026-12-20.md#1-codex-an-enforced-output-maximum-per-turn)). Authenticated live checks. |
| Site Chat | Same as General Chat. | Fixture groups, a real-CLI read through one typed ability call, and the installed-browser pass. | Same as General Chat. |
| Image Editing | Unavailable. A reference image is refused with `unsupported_model` and never falls back to generation. | Refusals in the fixture, CLI and browser checks. Successful edits are fixture-only. | A Codex edit-only operation with a receipt ([upstream contract 2](upstream-contracts-2026-12-20.md#2-codex-an-edit-only-image-operation-bound-to-its-input)), then a live visual check. |

In `results.json`, a passing workflow needs an installed-browser success with the fixture runtime and a real CLI turn against a scripted model service, both in the same run. That is candidate evidence, not a live-service result. Under the model-default policy, Workspace does not enforce WordPress AI's 16,384-token maximum per model round, and the Workspace screen says so.

## What the evidence shows

### General Chat

- **Browser.** Five rounds in the installed candidate, with real cookies and nonces: a multi-turn conversation, Stop (stored as `cancelled`), the next turn, a second tab and a reload. A missing nonce returned 401 `rest_forbidden` and an invalid one 403 `rest_cookie_invalid_nonce`. Neither added a Request Log row.
- **Real CLI.** Two turns, one round each and no tools, through the installed plugin, the real sidecar and Codex 0.179.0. Each model request used the selected model with an explicitly empty tool list and no output schema. The follow-up carried the first reply in its history.
- **Strict policy.** Refused with `workspace_output_policy_unavailable` before any request, in the fixture groups and through the real sidecar.

### Site Chat

- **Browser.** Ten rounds: a read (two rounds); an approved title change handed off to the editor and applied once; a declined change that left the post untouched; a stale change left as it was; and a dismissed question.
- **Real CLI.** The decision schema reached the model intact as its JSON output schema: three required fields, no additional properties, and the offered ability in the name enum. The native tool list was explicitly empty. The model's decision produced one typed `ai/get-site-info` call through WordPress AI, and the answer came in the second round.
- **Fixture groups.** Round counts for read and search-plus-read; `tools_unavailable`; the round cap; a concurrent duplicate approval that writes nothing; approval after the edit permission was revoked (`cannot_edit_post`); reusing a Site conversation as General (refused with 409); and a revoked `ai/ai.php` connector approval.

### Image Editing

- **Codex 0.179.0 delivery probe** (offline, loopback services):
  - One selected inline image produced one `/images/edits` request carrying exactly that image.
  - Omitting the selection produced `/images/generations` with a successful image item.
  - Requesting two images when one was supplied produced no image request.
  - No receipt binds a result to its input, so `imageEditing` stays false.
- **Sidecar.** The edit route refused with `image_edit_unavailable` and zero backend requests.
- **Browser.** In the Media Library: generate, then a refused refinement with no runtime call, then save. The new attachment is a 2-pixel-wide PNG marked as generated, with the expected alt text. In the editor: generate, a refused refinement, then close without saving.
- **Fixture groups.** With a simulated receipt, the WordPress path covers edit, refine, save and discard, binding to the original reference, swapped or invalid receipts, and SDK-only edits. These results count only as fixture evidence.

### Request Log and privacy

- **Browser.** During the workflow pass, the fixture runtime received Workspace, image and alt-text calls. These matched the actor's new Request Log rows by request ID, with no duplicates and no edit call. The three original text request IDs were unaffected.
- **Bridge.** Four Workspace request IDs matched across sidecar requests, sidecar replies and log rows (operation `codex:responses/workspace`, model, user and status).
- **Fixture groups.** Workspace and edit log rows carry no prompt, reply, image or file path. A rejected write (a full log) or a throwing log sink leaves Workspace replies and edit results unchanged.

### Upstream observation

AI 1.6.0 stores the previous turn's reply as the text of a cancelled entry. The provider is unaffected. See [the upstream contracts](upstream-contracts-2026-12-20.md#related-wordpress-ai-observation).

## Controls and rollback

All three controls are under **Settings > Codex Provider**. They are ordinary site options with no constant or environment override, and they take effect on the next request.

| Control | Option | Default | Effect when changed |
| --- | --- | --- | --- |
| Allow AI Workspace when verified capabilities are available | `codex_workspace_enabled` | on | Off: the Workspace screen stops counting Codex as a function-calling provider, and any Workspace turn routed to Codex is refused with 403 `workspace_disabled` before a Codex request. |
| Workspace output policy | `codex_workspace_output_policy` | `required` | `required` refuses Workspace wherever the runtime cannot enforce the 16,384-token maximum, which includes every 0.179.0 model. `model_default` runs Workspace without that maximum. Any `wpai_workspace_max_output_tokens` filter keeps the policy at `required`. |
| Allow Codex image editing when verified capabilities are available | `codex_image_editing_enabled` | on | Off: reference edits are refused with `unsupported_model`. Image generation is unaffected. On 0.179.0, editing is already unavailable. |

The same changes with WP-CLI:

```bash
wp option update codex_workspace_enabled 0          # stop Workspace turns now
wp option update codex_workspace_output_policy required   # back to the strict policy
wp option update codex_image_editing_enabled 0      # stop image edits now
wp option delete codex_workspace_enabled            # restore each default
wp option delete codex_workspace_output_policy
wp option delete codex_image_editing_enabled
```

None of these controls changes user connections, snapshots, WordPress AI conversations, proposals, media, or ordinary text and image generation. WordPress AI's conversation and proposal routes are never intercepted. Re-enabling restores Workspace only for users whose snapshot still carries valid evidence for the selected model. Evidence lasts at most two hours, ends with the connection, and is replaced on each refresh. After a CLI change or a failed refresh, use **Refresh status** under **Users > Codex Provider**, or wait for the hourly refresh. Uninstalling the plugin deletes all three options.

Fixture checks cover both switches, stale and changed evidence, an older sidecar and a failed refresh. A live rollback on an installation, including what the Workspace screen offers for an open proposal while Codex is off, has not been run.

## Final runs

All three runs used `--offline` with the pinned cache, on WSL with Docker. They share source tree `9c87e3c2a4e75811bb561cdcc17baaa499e93b32` (base `22f4ff3`) and candidate ZIP SHA-256 `1be41b0453d2530352806d77a3aef66cea509703fed69bd5f3fa56de3fecc1fb`. No file in that tree changed after the runs began.

| Command | Exit | Result |
| --- | --- | --- |
| `run.py --suite codex` | 0 | All six steps passed, including the smoke test, isolation probe, delivery probe and interface observations for Codex 0.179.0. |
| `run.py --suite latest --browser` | 0 | Thirteen steps passed, including both browser steps. Plugin Check 2.2.0 found no errors for the source or the installed ZIP. General and Site pass under `model_default`, and Image Editing is insufficient. The browser recorded 15 Workspace, 2 image, 1 text and 0 edit calls. |
| `run.py --suite latest --browser --require-workflows general,site,image_edit` | 1 | The same thirteen steps passed. `requirements_failed` lists only `image_edit`, which lacks an installed-browser pass and real CLI contract evidence. |

The full harness command lines are in the [local release gate](local-release-gate.md#workflow-gate).

Other checks on the same tree:

- PHPStan level 5 reported no errors.
- The five standalone PHP suites passed on PHP 7.4.33, 8.3.38 and 8.4.29.
- A second WordPress 7.2 stack site on PHP 8.3, with AI 1.6.0 and MCP Adapter 0.7.4, passed `verify.sh`, all ten workflow groups (194 checks) and Plugin Check on the source.
- The Node asset tests passed (26), as did the runner's own tests (12).
- Every sidecar suite passed on Python 3.14.
- The documented decoder install from the hash-locked file succeeded on a clean Python 3.11. `test-image-edit.py` passed all 53 tests with the decoder and skipped 8 decoder-only tests without it.
