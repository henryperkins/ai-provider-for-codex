#!/usr/bin/env bash
# Standalone SDK contracts. Keep these SDKs out of the WordPress bootstrap.
set -euo pipefail
mkdir /tmp/source
cd /tmp/source
cp -R /source/. .
cp -R /dependencies/vendor .
php -v
wp --info
node --version
python3 --version
composer --version
composer validate --strict
composer check-platform-reqs
composer phpstan
for version in 1.5.0 1.5.1; do
    case "$version" in
        1.5.0) commit=77a59957763d550a9c92025a15bf565048b977b5 ;;
        1.5.1) commit=f812546113ef3c9e887011eb95101df5ee135b6e ;;
    esac
    root="/opt/php-ai-client-$commit"
    CODEX_SDK_TEST_ROOT="$root" php scripts/test-sdk-contracts.php | tee "/tmp/sdk-$version.log"
    python3 - "$version" "$root" <<'PY'
import json, sys
with open(f"/tmp/sdk-{sys.argv[1]}.log") as log:
    info = json.loads(next(line[12:] for line in log if line.startswith("ENVIRONMENT ")))
if info["sdkVersion"] != sys.argv[1] or info["sdkSource"] != sys.argv[2] + "/src/AiClient.php":
    sys.exit("Unexpected standalone SDK")
PY
done
