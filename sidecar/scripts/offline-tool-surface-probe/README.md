# Offline Codex verification

From an unprivileged Linux x86_64 checkout with Docker, run the
[local runner](../../../docs/local-release-gate.md) against the latest stable
Codex release. The resolver verifies OpenAI's published checksums for both
the CLI and the code-mode host. The actual turns run in network-disabled
containers using synthetic account data and a loopback HTTPS backend.

```bash
evidence=$(mktemp -d "$HOME/codex-check.XXXXXXXX")
python3 -B scripts/qualification/run.py --suite codex --out "$evidence/latest"
python3 -B scripts/qualification/run.py --suite codex --offline --out "$evidence/reference"
```

The second command uses cached inputs for the repository's tested
reference, **0.179.0**. Online runs can test a newer release without
editing [releases.json](releases.json). A missing digest, changed digest
for a known release, unavailable dependency or unsupported protocol must
be investigated. Check `results.json` and the logs for the resolved release
and individual outcomes.

## What each check establishes

- The real CLI smoke checks generated login and account schemas, ephemeral
  threads, approval and sandbox policy, empty environments, feature status,
  image capability, diagnostics and process restart. It never logs in.
- The [observational probe](probe.py) exercises text and image threads
  through the sidecar. Each fresh synthetic account receives the matching
  model catalog with one modified display name. The marker checks that
  account metadata survives the sidecar's tool restrictions. The probe
  checks catalog acknowledgement, cleanup and policy echoes, then inspects
  the actual HTTP request. It requires a single successful model request,
  a completed turn, and no Apps, Plugins or unexpected backend paths.
  WebSocket upgrades to the model endpoint are refused with HTTP 426.
- Direct text requires an explicit empty `tools` array. Direct image allows
  only `image_gen.imagegen`. Code-mode tools are limited to `functions.exec`
  and `functions.wait`. The nested declarations may expose only
  `list_mcp_resources`, `list_mcp_resource_templates` and `read_mcp_resource`,
  plus `image_gen__imagegen` on image threads. Both image modes must expose
  the image tool. Missing observations, invalid tool declarations and
  tool results fail the observational check. It returns only fixed text
  and verifies that an image turn rejects that text.
- [Native image delivery](delivery.py) uses a separate container. On a
  direct-tool image turn its mock asks for one fixed, file-free image call,
  supplies known PNG bytes at the image endpoint, then receives the tool
  result. The sidecar must return those bytes and the request ID after a
  completed image item. This verifies the CLI path with an inert backend.
  No real image service, user account or model-supplied program is used.
- [Interface observations](interfaces.py) compare a control image-input
  turn with one adding an inert dynamic function and two prospective token
  fields. The raw app-server schema, CLI help and observed wire fields go
  to `interfaces-<version>/`. These experiments grant no WordPress capabilities.
- The separate `--suite sdks` uses [locked packages](sdk-lock.json) and the
  corresponding CLI. It exercises the Python and TypeScript clients with a
  local PNG. See [the results and limits](../../../docs/compatibility-2026-12-20.md).

## Standalone replay

The lower-level `run.sh` never downloads an image or assets. It requires
a locally installed `node:24-bookworm` image (or `PROBE_IMAGE`), Bash and
Python 3.11+. Choose a complete set of matching files from
[releases.json](releases.json). It records archive and executable hashes
and identifies the source commit for the model fixture. The lower-level
runner checks the three extracted input hashes and actual CLI version.

```bash
PROBE_VERSION=0.179.0 \
CODEX_BIN=/path/to/codex-x86_64-unknown-linux-musl \
CODEX_CODE_MODE_HOST_BIN=/path/to/codex-code-mode-host-x86_64-unknown-linux-musl \
MODELS_JSON=/path/to/models.json \
PROBE_OUT=/path/to/new-evidence-directory \
bash sidecar/scripts/offline-tool-surface-probe/run.sh --all-models
```

With no flag, this runs the four representative cases for `gpt-5.5` and
`gpt-6-astra`. The full verification command adds the other models in the
release catalog, including hidden entries. This does not establish that an
account can use those models. Use `--delivery` or `--interfaces` to run
those checks individually. The `--sdks` run also needs `PROBE_SDK_DIR`.
A temporary CA, the mock server key and all synthetic homes live in the
container's temporary filesystems. The reports retain offered tool specs
and diagnostic metadata. Keep the reports separate from the distributable
ZIP, which excludes `sidecar/scripts`.
