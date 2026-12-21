<?php
/** Loopback fixture for the disposable PHP development server only. */

if ( ! defined( 'CODEX_DISPOSABLE_SITE' ) || ! CODEX_DISPOSABLE_SITE || 'cli-server' !== PHP_SAPI ) {
	return;
}

// Workspace and image calls are logged apart from the three text request IDs.
$codex_browser_record = static function ( string $kind, string $request_id ): void {
	file_put_contents( '/tmp/workflow-intercepted.txt', "$kind $request_id\n", FILE_APPEND | LOCK_EX );
};

// Simulated Site model: acknowledge a proposal outcome or answer after a tool
// result, otherwise call the tool the newest user message asks for. The
// browser pass reports only simulated evidence.
$codex_browser_site = static function ( string $last ): array {
	// AI 1.6.0 records the person's decision as a JSON user message, then runs a
	// follow-up turn. Name the recorded outcome so the transcript shows it arrived.
	$outcome = 0 === strpos( $last, '{"wp_' ) ? json_decode( $last, true ) : null;
	if ( isset( $outcome['wp_proposal_discarded'] ) ) {
		return [ 'name' => '', 'arguments' => '{}', 'text' => 'BROWSER-PROPOSAL-DISCARDED' ];
	}
	if ( isset( $outcome['wp_write_result'] ) ) {
		$write = $outcome['wp_write_result'];
		$text  = ( $write['updated'] ?? 0 ) > 0 ? 'BROWSER-PROPOSAL-APPLIED'
			: ( ( $write['stale'] ?? 0 ) > 0 ? 'BROWSER-PROPOSAL-STALE' : 'BROWSER-PROPOSAL-UNCHANGED' );
		return [ 'name' => '', 'arguments' => '{}', 'text' => $text ];
	}
	// The runner prefixes the next message after a dismissed question with this note.
	if ( 0 === strpos( $last, '(The person closed your previous question' ) ) {
		return [ 'name' => '', 'arguments' => '{}', 'text' => 'BROWSER-QUESTION-DISMISSED' ];
	}
	if ( false !== strpos( $last, 'BROWSER-ASK' ) ) {
		$question = [ 'question' => 'Which color should the header be?', 'choices' => [ 'Blue', 'Green' ] ];
		return [ 'name' => 'wpab__ai__ask-user', 'arguments' => wp_json_encode( $question ), 'text' => '' ];
	}
	if ( preg_match( '/^TOOL_RESULT id=\S+ name=(\S+)/', $last, $result ) ) {
		$text = 'wpab__ai__get-site-info' === $result[1] ? 'BROWSER-SITE-ANSWER' : 'BROWSER-TOOL-ANSWER';
		return [ 'name' => '', 'arguments' => '{}', 'text' => $text ];
	}
	if ( preg_match( '/^Rename the draft (.+) to (.+)$/', $last, $rename ) ) {
		$posts = get_posts( [ 'title' => $rename[1], 'post_status' => 'draft', 'numberposts' => 1, 'fields' => 'ids' ] );
		$items = [ [ 'post_id' => (int) ( $posts[0] ?? 0 ), 'field' => 'title', 'value' => $rename[2] ] ];
		return [ 'name' => 'wpab__ai__propose-post-changes', 'arguments' => wp_json_encode( [ 'items' => $items ] ), 'text' => '' ];
	}
	return [ 'name' => 'wpab__ai__get-site-info', 'arguments' => '{}', 'text' => '' ];
};

add_filter(
	'pre_http_request',
	static function ( $preempt, $http, $url ) use ( $codex_browser_record, $codex_browser_site ) {
		if ( false !== $preempt ) {
			return $preempt;
		}
		$usage   = [ 'inputTokens' => 3, 'outputTokens' => 5, 'reasoningOutputTokens' => 0 ];
		$runtime = 0 === strpos( $url, 'http://127.0.0.1:4317/' ) && 'POST' === $http['method'];
		$body    = $runtime ? json_decode( $http['body'], true ) : null;
		if ( $runtime && ( ! is_array( $body ) || get_current_user_id() !== ( $body['wpUserId'] ?? null )
			|| ! wp_is_uuid( (string) ( $body['requestId'] ?? '' ) )
			|| 'Bearer inert-consumer-fixture' !== ( $http['headers']['Authorization'] ?? null ) ) ) {
			throw new RuntimeException( 'Unexpected runtime identity.' );
		}
		if ( 'http://127.0.0.1:4317/healthz' === $url ) {
			$data = [ 'ok' => true, 'version' => AIProviderForCodex\VERSION ];
		} elseif ( 'http://127.0.0.1:4317/v1/responses/text' === $url && 'POST' === $http['method'] ) {
			if ( 'codex-consumer-fixture' !== $body['model'] ) {
				throw new RuntimeException( 'Unexpected generation identity.' );
			}
			// browser.js sets this cookie after the three original text checks. Later text calls,
			// such as alt text for a saved image, are workflow calls and are recorded apart.
			if ( isset( $_COOKIE['codex_browser_phase'] ) ) {
				$codex_browser_record( 'text', $body['requestId'] );
			} else {
				file_put_contents( '/tmp/intercepted.txt', $body['requestId'] . "\n", FILE_APPEND | LOCK_EX );
			}
			$data = [ 'requestId' => $body['requestId'], 'outputText' => 'Walking the Lake Trail', 'finishReason' => 'stop' ];
		} elseif ( 'http://127.0.0.1:4317/v1/responses/workspace' === $url && 'POST' === $http['method'] ) {
			$general = 'general' === $body['scope'];
			if ( 'codex-consumer-fixture' !== $body['model'] || 1 !== $body['contractVersion']
				|| 'sr_browser_fixture' !== $body['sessionRevision'] || 'model_default' !== $body['outputPolicy']
				|| isset( $body['maxOutputTokens'] ) || ! in_array( $body['scope'], [ 'general', 'site' ], true )
				|| $general === isset( $body['responseFormat'] ) ) {
				throw new RuntimeException( 'Unexpected Workspace model, policy or scope.' );
			}
			$codex_browser_record( 'workspace', $body['requestId'] );
			preg_match_all( '/^USER: (.*)$/m', (string) $body['input'], $users );
			$last = (string) end( $users[1] );
			if ( false !== strpos( $last, 'BROWSER-SLOW' ) ) {
				// Long enough for the person to press Stop while this reply is in flight.
				sleep( 8 );
			}
			// General replies count the user turns they received, so a follow-up shows its history arrived.
			// Markers avoid underscores and other Markdown the transcript would render.
			$text = $general
				? 'BROWSER-GENERAL-REPLY-' . preg_match_all( '/^USER: (?!TOOL_RESULT)/m', (string) $body['input'] )
				: wp_json_encode( $codex_browser_site( $last ) );
			$data = [
				'requestId'       => $body['requestId'],
				'outputText'      => $text,
				'finishReason'    => 'stop',
				'contractVersion' => 1,
				'model'           => $body['model'],
				'scope'           => $body['scope'],
				'outputPolicy'    => $body['outputPolicy'],
				'usage'           => $usage,
			];
		} elseif ( 'http://127.0.0.1:4317/v1/responses/image' === $url && 'POST' === $http['method'] ) {
			if ( isset( $body['reference'] ) || isset( $body['inputImages'] ) ) {
				throw new RuntimeException( 'An edit reached the text-to-image route.' );
			}
			$codex_browser_record( 'image', $body['requestId'] );
			$data = [
				'requestId'    => $body['requestId'],
				'mimeType'     => 'image/png',
				'imageBase64'  => 'iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAFklEQVR4nGPkUbJgYGBgYmBg2OP0CwAIeAJieHFEfQAAAABJRU5ErkJggg==',
				'finishReason' => 'stop',
				'usage'        => $usage,
			];
		} elseif ( 'http://127.0.0.1:4317/v1/responses/image/edit' === $url && 'POST' === $http['method'] ) {
			// Editing is withheld, so the provider must never send this.
			$codex_browser_record( 'image_edit', $body['requestId'] );
			return new WP_Error( 'offline', 'Image editing is withheld in the browser pass.' );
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
