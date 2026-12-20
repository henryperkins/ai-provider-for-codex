#!/usr/bin/env bash
# Offline qualification only. Inputs are local, checksum-verified release assets.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SIDECAR="$(cd "$HERE/../.." && pwd)"
PROBE_VERSION="${PROBE_VERSION:-0.179.0}"
sdk_mount=()
case "$*" in
  "") script=probe.py ;;
  --all-models) script=probe.py ;;
  --delivery) script=delivery.py ;;
  --interfaces) script=interfaces.py ;;
  --sdks)
    script=sdk_clients.py
    : "${PROBE_SDK_DIR:?Set PROBE_SDK_DIR to the pinned SDK package directory}"
    # Only the isolated SDK check needs to map the pinned Pydantic native library.
    sdk_mount=(--mount "type=bind,source=$(realpath "$PROBE_SDK_DIR"),target=/packages,readonly"
               --tmpfs "/sdk:rw,exec,nosuid,nodev,size=128m,mode=0700,uid=$(id -u),gid=$(id -g)")
    ;;
  *) echo "Usage: run.sh [--all-models|--delivery|--interfaces|--sdks]" >&2; exit 2 ;;
esac
: "${CODEX_BIN:?Set CODEX_BIN to the official Linux x86_64 musl executable}"
: "${CODEX_CODE_MODE_HOST_BIN:?Set CODEX_CODE_MODE_HOST_BIN to the matching code-mode host executable}"
: "${MODELS_JSON:?Set MODELS_JSON to models-manager/models.json from the matching source tag}"
CODEX_BIN="$(realpath "$CODEX_BIN")"
CODEX_CODE_MODE_HOST_BIN="$(realpath "$CODEX_CODE_MODE_HOST_BIN")"
MODELS_JSON="$(realpath "$MODELS_JSON")"

# Require one complete, pinned set. A comparison release cannot replace the
# default, supply its own digests, or relax the audited surface assertions.
python3 -I - "$HERE/releases.json" "$PROBE_VERSION" "$CODEX_BIN" "$CODEX_CODE_MODE_HOST_BIN" "$MODELS_JSON" <<'PY'
import hashlib, json, sys
with open(sys.argv[1], encoding="utf-8") as manifest:
    release = json.load(manifest).get(sys.argv[2])
if not release:
    sys.exit("Unknown probe version: " + sys.argv[2])
for name, path in zip(("cli", "host", "models"), sys.argv[3:]):
    with open(path, "rb") as binary:
        if hashlib.file_digest(binary, "sha256").hexdigest() != release[name]:
            sys.exit(f"Invalid {name} SHA-256 for Codex {sys.argv[2]}")
PY

IMAGE="${PROBE_IMAGE:-node:24-bookworm}"
# Resolve a local image first; starting the offline run never pulls an image.
IMAGE_ID="$(docker image inspect "$IMAGE" --format '{{.Id}}')"
OUT="${PROBE_OUT:-$(mktemp -d "${TMPDIR:-/tmp}/codex-tool-surface.XXXXXXXX")}"
mkdir -p "$OUT"
OUT="$(realpath "$OUT")"
CONTAINER="codex-tool-probe-$(id -u)-$$"
cleanup() {
  docker rm --force "$CONTAINER" >/dev/null 2>&1 || true
}
# docker run --rm can outlive a terminated CLI; always remove our named container.
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

docker run --rm --pull never --name "$CONTAINER" --network none \
  --memory 3g --pids-limit 128 --read-only --cap-drop ALL \
  --security-opt no-new-privileges --user "$(id -u):$(id -g)" \
  --tmpfs /tmp:rw,nosuid,size=1g,mode=1777 \
  --tmpfs "/home/fixture:rw,nosuid,size=1g,mode=0700,uid=$(id -u),gid=$(id -g)" \
  -e HOME=/home/fixture -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONUNBUFFERED=1 \
  -e PATH=/codex:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
  -e SSL_CERT_FILE=/tmp/probe-tls/ca.crt -e PROBE_IMAGE_ID="$IMAGE_ID" -e PROBE_VERSION="$PROBE_VERSION" \
  --mount "type=bind,source=$SIDECAR/app,target=/sidecar/app,readonly" \
  --mount "type=bind,source=$HERE,target=/harness,readonly" \
  --mount "type=bind,source=$CODEX_BIN,target=/codex/codex,readonly" \
  --mount "type=bind,source=$CODEX_CODE_MODE_HOST_BIN,target=/codex/codex-code-mode-host,readonly" \
  --mount "type=bind,source=$MODELS_JSON,target=/inputs/models.json,readonly" \
  --mount "type=bind,source=$OUT,target=/out" \
  "${sdk_mount[@]}" \
  "$IMAGE_ID" bash -c '
    set -euo pipefail
    bash /harness/fixture-tls.sh
    python3 -I "/harness/$1" "$2"
  ' bash "$script" "${1:-}"

printf 'Probe evidence: %s\n' "$OUT"
