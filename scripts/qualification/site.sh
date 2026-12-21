#!/usr/bin/env bash
# Invoked only in the disposable container created by run.py.
set -euo pipefail
version="$1"
sdk="$2"
prefix="$3"
mode="$4"
export MCP_VERSION="$5"
export AI_VERSION="${6:-1.6.0}"
export EXPECTED_PHP="$7"
slug=scriptorium-ai-provider-for-codex
export WP_PATH=/tmp/wordpress
plugins="$WP_PATH/wp-content/plugins"

# Keep the actual command and its exit code even when a later step fails.
run() {
    printf '+'; printf ' %q' "$@"; echo
    local rc=0
    "$@" || rc=$?
    echo "exit=$rc"
    return "$rc"
}

mkdir /tmp/source
cd /tmp/source
cp -R /source/. .
cp -R /dependencies/vendor .
php -r 'file_put_contents("/tmp/fixture.key", base64_encode(random_bytes(32)));'
tar xzf "/inputs/wordpress-$version.tar.gz" -C /tmp
cd "$WP_PATH"
run wp config create --dbname=fixture --dbuser=fixture --dbpass=fixture --dbhost=127.0.0.1 \
    --dbprefix="$prefix" --skip-check --skip-salts --extra-php <<'WP'
define( 'DISABLE_WP_CRON', true );
define( 'WP_HTTP_BLOCK_EXTERNAL', true );
define( 'WP_ACCESSIBLE_HOSTS', '127.0.0.1' );
define( 'CODEX_DISPOSABLE_SITE', true );
define( 'WP_SECRETS_KEY', file_get_contents( '/tmp/fixture.key' ) );
WP
run wp core install --url=http://codex.test --title=Fixture --admin_user=fixture \
    --admin_password=local-only --admin_email=fixture@example.test --skip-email

if [[ "$mode" == zip ]]; then
    python3 -m zipfile -e /package.zip "$plugins"
    test ! -L "$plugins/$slug"
    cd "$plugins/$slug"
    sha256sum --check --strict /manifest.sha256
    cd "$WP_PATH"
else
    ln -s /tmp/source "$plugins/$slug"
fi
run wp plugin activate "$slug"
if [[ "$mode" != core ]]; then
    python3 -m zipfile -e "/inputs/ai.$AI_VERSION.zip" "$plugins"
    python3 -m zipfile -e "/inputs/mcp-adapter.$MCP_VERSION.zip" "$plugins"
    run wp plugin activate ai mcp-adapter
    run wp option update wpai_feature_ai-request-logging_enabled 1
fi

# Assert the classes WordPress resolved, including the SDK bundled by Core.
export EXPECTED_CORE="$version" EXPECTED_SDK="$sdk" SITE_MODE="$mode"
run wp eval '
    global $wpdb;
    $stack = "core" !== getenv("SITE_MODE");
    $versions = [get_bloginfo("version"), WordPress\AiClient\AiClient::VERSION,
                 defined("WPAI_VERSION") ? WPAI_VERSION : null, defined("WP_MCP_VERSION") ? WP_MCP_VERSION : null];
    $class = (new ReflectionClass(WordPress\AiClient\AiClient::class))->getFileName();
    echo wp_json_encode(["php"=>PHP_VERSION, "core_sdk_ai_mcp"=>$versions, "sdk_file"=>$class,
                         "provider"=>AIProviderForCodex\PLUGIN_FILE, "version"=>AIProviderForCodex\VERSION,
                         "mysql"=>$wpdb->db_version()]) . "\n";
    if (getenv("EXPECTED_PHP") !== PHP_MAJOR_VERSION . "." . PHP_MINOR_VERSION
        || $versions !== [getenv("EXPECTED_CORE"),getenv("EXPECTED_SDK"),$stack ? getenv("AI_VERSION") : null,$stack ? getenv("MCP_VERSION") : null]
        || 0 !== strpos($class, ABSPATH . WPINC . "/php-ai-client/")
        || realpath(AIProviderForCodex\PLUGIN_FILE) !== realpath(WP_PLUGIN_DIR . "/scriptorium-ai-provider-for-codex/scriptorium-ai-provider-for-codex.php")) {
        WP_CLI::error("Unexpected runtime or plugin installation");
    }'

cd /tmp/source
run bash scripts/verify.sh
if [[ "$mode" != core ]]; then
    run wp --path="$WP_PATH" eval-file scripts/test-persisted-request-logs.php
fi
if [[ "$mode" != core && "$AI_VERSION" == 1.6.0 ]]; then
    # Observe the real registry. Enable the AI plugin's own MCP Access feature.
    mkdir -p "$WP_PATH/wp-content/mu-plugins"
    cp scripts/qualification/registry.php "$WP_PATH/wp-content/mu-plugins/"
    run wp --path="$WP_PATH" user create reviewer reviewer@example.test --role=administrator --user_pass=local-only
    run wp --path="$WP_PATH" --user=reviewer eval '
        foreach ($GLOBALS["codex_fixture_registry"]->get_all_features() as $id => $feature) {
            update_option("wpai_feature_{$id}_enabled", true);
        }'
    for phase in exercise readback; do
        run wp --path="$WP_PATH" --user=reviewer eval-file scripts/qualification/consumers.php "$phase"
    done
    if [[ -n "${CODEX_BRIDGE_TEST:-}" ]]; then
        run bash /harness/fixture-tls.sh
        run env PATH="/codex:$PATH" SSL_CERT_FILE=/tmp/probe-tls/ca.crt python3 -I scripts/qualification/bridge.py
    fi
    run wp --path="$WP_PATH" --user=reviewer eval-file scripts/qualification/features.php
    for workflow_group in baseline capabilities dispatch policy general site-read proposals surface image-edit privacy; do
        run wp --path="$WP_PATH" --user=reviewer eval-file scripts/qualification/workflows.php "$workflow_group"
    done
fi

if [[ "$mode" == zip || ( "$mode" == stack && "$version" == 7.2 && "$MCP_VERSION" == 0.7.4 && "$AI_VERSION" == 1.6.0 ) ]]; then
    python3 -m zipfile -e /inputs/plugin-check.2.2.0.zip "$plugins"
    run wp --path="$WP_PATH" plugin activate plugin-check
    test "$(wp --path="$WP_PATH" plugin get plugin-check --field=version)" = "2.2.0"
    # Plugin Check 2.2 prints a plain-text success message even with --format=json.
    # Its exit status alone cannot distinguish findings from a clean result.
    if [[ "$mode" == zip ]]; then
        wp --path="$WP_PATH" plugin check "$slug" --format=json | tee /tmp/plugin-check.txt
    else
        bash scripts/plugin-check-release.sh --format=json | tee /tmp/plugin-check.txt
    fi
    python3 -c 'from pathlib import Path
if Path("/tmp/plugin-check.txt").read_text().strip() not in ("Success: Checks complete. No errors found.", "[]", "{}"):
    raise SystemExit("Plugin Check reported findings or an unexpected response")'
fi
