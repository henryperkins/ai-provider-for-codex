<?php
/** Common guards, test identity, real log reader and inert loopback transport. */

use AIProviderForCodex\Auth\ConnectionRepository;
use AIProviderForCodex\Auth\ConnectionSnapshotRepository;
use AIProviderForCodex\Runtime\HealthMonitor;
use AIProviderForCodex\Runtime\Settings;
use WordPress\AI\Logging\Logging_Integration;

if ( ! defined( 'CODEX_DISPOSABLE_SITE' ) || ! CODEX_DISPOSABLE_SITE || 'http://codex.test' !== get_option( 'siteurl' )
	|| ! defined( 'WP_CLI' ) || ! WP_CLI || 'reviewer' !== wp_get_current_user()->user_login
	|| ! defined( 'WP_HTTP_BLOCK_EXTERNAL' ) || ! WP_HTTP_BLOCK_EXTERNAL || ! WP_CLI::get_config( 'user' ) ) {
	throw new RuntimeException( 'Run through scripts/qualification/run.py on its disposable site.' );
}

$check = static function ( bool $ok, string $message ): void {
	if ( ! $ok ) {
		throw new RuntimeException( $message );
	}
	echo "OK: $message\n";
};
if ( has_filter( 'codex_provider_request_log_sink' ) ) {
	throw new RuntimeException( 'The real WordPress AI log sink is required.' );
}
$table = Logging_Integration::get_log_manager()->get_schema()->get_table_name();
$rows  = static function () use ( $table ): array {
	global $wpdb;
	// Count all Codex rows, including any fallback with a different type, model or user.
	return $wpdb->get_results( $wpdb->prepare( 'SELECT * FROM %i WHERE provider = %s ORDER BY id', $table, 'codex' ), ARRAY_A );
};
if ( in_array( $args[0] ?? '', [ 'readback', 'bridge-readback' ], true ) ) {
	return;
}

$actor = get_current_user_id();
$model = 'codex-consumer-fixture';
$ai    = 'ai/ai.php';
$mcp   = 'mcp-adapter/mcp-adapter.php';
$base  = 'http://127.0.0.1:4317';
$png   = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/p9sAAAAASUVORK5CYII=';
update_option( Settings::OPTION_RUNTIME_BASE_URL, $base );
update_option( Settings::OPTION_RUNTIME_BEARER, 'inert-consumer-fixture' );
HealthMonitor::record_success();

if ( in_array( $args[0] ?? '', [ 'bridge', 'bridge-workflows' ], true ) ) {
	// The installed provider must reach its real Python HTTP server. Leave
	// connection setup to the caller and do not install the transport fixture.
	if ( ! getenv( 'CODEX_BRIDGE_TEST' ) ) {
		throw new RuntimeException( 'The isolated sidecar fixture is required.' );
	}
	// Workspace runs on the default model, which has a code tool. The text and
	// image phase keeps a model without one, so the real CLI serves both kinds.
	$model = 'bridge-workflows' === $args[0] ? 'gpt-6.2-sol' : 'gpt-5.5';
	// The scripted image service returns delivery.py's checksum-valid fixture C.
	$png = 'iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAFklEQVR4nGPkUbJgYGBgYmBg2OP0CwAIeAJieHFEfQAAAABJRU5ErkJggg==';
	return;
}

$requests = [];
$blocked  = [];
$failure  = false;
$answer   = 'Synthetic title';
// AI's real HTTP guard runs first. Do not turn its WP_Error into a mock success.
add_filter(
	'pre_http_request',
	static function ( $preempt, $http, $url ) use ( &$requests, &$blocked, &$failure, &$answer, $base, $png ) {
		if ( false !== $preempt ) {
			if ( is_wp_error( $preempt ) && 'wpai_connector_not_approved' === $preempt->get_error_code() ) {
				$blocked[] = $preempt->get_error_data()['caller']['basename'];
			}
			return $preempt;
		}
		$image = "$base/v1/responses/image" === $url;
		if ( 'POST' !== $http['method'] || ( ! $image && "$base/v1/responses/text" !== $url ) ) {
			throw new RuntimeException( 'Unexpected HTTP in consumer fixture.' );
		}
		$body       = json_decode( $http['body'], true );
		if ( $body['wpUserId'] !== get_current_user_id() || ! wp_is_uuid( $body['requestId'] )
			|| 'Bearer inert-consumer-fixture' !== $http['headers']['Authorization'] ) {
			throw new RuntimeException( 'Incorrect sidecar identity, request ID or bearer.' );
		}
		$body['_kind'] = $image ? 'image' : 'text';
		$requests[]   = $body;
		if ( $failure ) {
			return new WP_Error( 'http_request_failed', 'cURL error 7: fixture connection refused' );
		}
		$output = $image
			? [ 'mimeType' => 'image/png', 'imageBase64' => $png, 'artifacts' => [ 'savedPath' => '/fixture/private.png' ] ]
			: [ 'outputText' => is_array( $answer ) ? wp_json_encode( $answer ) : $answer ];
		return [
			'headers'  => [],
			'response' => [ 'code' => 200, 'message' => 'OK' ],
			'body'     => wp_json_encode( $output + [
				'requestId'    => $body['requestId'],
				'finishReason' => 'stop',
				'usage'        => [ 'inputTokens' => 3, 'outputTokens' => 5, 'reasoningOutputTokens' => 2 ],
			] ),
			'cookies'  => [],
			'filename' => null,
		];
	},
	PHP_INT_MAX,
	3
);

$connection = 'fixture-' . wp_generate_uuid4();
ConnectionRepository::upsert( $actor, [
	'connectionId' => $connection, 'status' => 'linked', 'sessionExpiresAt' => gmdate( 'c', time() + HOUR_IN_SECONDS ),
] );
ConnectionSnapshotRepository::upsert( $connection, [
	'models'       => [ [ 'id' => $model, 'label' => 'Consumer fixture' ] ],
	'defaultModel' => $model,
	'capabilities' => [ 'imageGeneration' => true ],
] );
