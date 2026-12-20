<?php
/** Loopback fixture for the disposable PHP development server only. */

if ( ! defined( 'CODEX_DISPOSABLE_SITE' ) || ! CODEX_DISPOSABLE_SITE || 'cli-server' !== PHP_SAPI ) {
	return;
}

add_filter(
	'pre_http_request',
	static function ( $preempt, $http, $url ) {
		if ( false !== $preempt ) {
			return $preempt;
		}
		if ( 'http://127.0.0.1:4317/healthz' === $url ) {
			$data = [ 'ok' => true, 'version' => AIProviderForCodex\VERSION ];
		} elseif ( 'http://127.0.0.1:4317/v1/responses/text' === $url && 'POST' === $http['method'] ) {
			$body = json_decode( $http['body'], true );
			if ( get_current_user_id() !== $body['wpUserId'] || 'codex-consumer-fixture' !== $body['model']
				|| 'Bearer inert-consumer-fixture' !== $http['headers']['Authorization'] ) {
				throw new RuntimeException( 'Unexpected generation identity.' );
			}
			file_put_contents( '/tmp/intercepted.txt', $body['requestId'] . "\n", FILE_APPEND | LOCK_EX );
			$data = [ 'requestId' => $body['requestId'], 'outputText' => 'Walking the Lake Trail', 'finishReason' => 'stop' ];
		} else {
			return new WP_Error( 'offline', 'The qualification site cannot make external requests.' );
		}
		return [
			'headers' => [], 'cookies' => [], 'filename' => null, 'response' => [ 'code' => 200, 'message' => 'OK' ],
			'body' => wp_json_encode( $data ),
		];
	},
	PHP_INT_MAX,
	3
);
