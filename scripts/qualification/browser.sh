#!/usr/bin/env bash
# Executed inside the offline browser container after the ZIP tests.
set -euo pipefail
cd /out
cat > /tmp/browser.json <<'JSON'
{"browser":{"browserName":"chromium","launchOptions":{"executablePath":"/ms-playwright/chromium-1260/chrome-linux64/chrome","headless":true,"args":["--no-sandbox","--disable-dev-shm-usage"]},"contextOptions":{"viewport":{"width":1440,"height":1000}}}}
JSON
trap 'playwright-cli close >/dev/null 2>&1 || true' EXIT
for mode in browser webmcp; do
    if [[ "$mode" == webmcp ]]; then
        sed 's/"--disable-dev-shm-usage"/"--disable-dev-shm-usage","--enable-blink-features=WebMCP"/' \
            /tmp/browser.json > /tmp/webmcp.json
    fi
    playwright-cli open "http://127.0.0.1:8090/wp-login.php#$mode" --config="/tmp/$mode.json"
    playwright-cli run-code --filename=/tests/browser.js | tee "/tmp/$mode.log"
    # The CLI can return zero on an exception. Require an actual returned result.
    grep -A1 '^### Result$' "/tmp/$mode.log" | grep '^{"checked":true,' > "$mode.json"
    playwright-cli close
done
