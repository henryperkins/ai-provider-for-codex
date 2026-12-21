<?php
/**
 * Standalone unit tests for RequestLogWriter.
 *
 * Standalone logic and default-sink contract tests (no WordPress installation):
 *
 *   php scripts/test-request-log-writer.php
 *   php scripts/test-request-log-writer.php --legacy
 *   php scripts/test-request-log-writer.php --legacy-integration
 *
 * @package AIProviderForCodex
 */

declare( strict_types=1 );

// The class file guards on ABSPATH; satisfy it for standalone execution.
if ( ! defined( 'ABSPATH' ) ) {
	define( 'ABSPATH', __DIR__ . '/' );
}

require __DIR__ . '/../src/Logging/RequestLogWriter.php';

// Match the optional AI plugin boundary while keeping storage controlled.
class Codex_Log_Manager_Fixture {

	public static $entries = array();
	public static $fail = false;

	public function log( array $entry ) {
		if ( self::$fail ) {
			return false;
		}
		self::$entries[] = $entry;
		return 'fixture-log-' . count( self::$entries );
	}
}

class Codex_Logging_Integration_Fixture {

	public static $manager;

	public static function get_log_manager() {
		return self::$manager;
	}
}

// AI versions before 1.3 have the integration class but no public manager getter.
class Codex_Legacy_Logging_Integration_Fixture {}

class_alias( Codex_Log_Manager_Fixture::class, 'WordPress\\AI\\Logging\\AI_Request_Log_Manager' );
$codex_legacy_integration = in_array( '--legacy-integration', $argv, true );
$codex_modern_logging = ! in_array( '--legacy', $argv, true ) && ! $codex_legacy_integration;
if ( $codex_modern_logging ) {
	class_alias( Codex_Logging_Integration_Fixture::class, 'WordPress\\AI\\Logging\\Logging_Integration' );
} elseif ( $codex_legacy_integration ) {
	class_alias( Codex_Legacy_Logging_Integration_Fixture::class, 'WordPress\\AI\\Logging\\Logging_Integration' );
}
Codex_Logging_Integration_Fixture::$manager = new Codex_Log_Manager_Fixture();
$codex_options = array( 'wpai_feature_ai-request-logging_enabled' => true );

function get_option( $name, $default = false ) {
	global $codex_options;
	return $codex_options[ $name ] ?? $default;
}

$codex_filters = array();
function apply_filters( $name, $value, ...$args ) {
	global $codex_filters;
	return isset( $codex_filters[ $name ] ) ? $codex_filters[ $name ]( $value, ...$args ) : $value;
}

$codex_failures = 0;
$codex_tests    = 0;

/**
 * Minimal assertion helper.
 *
 * @param bool   $condition Result under test.
 * @param string $message   Description.
 */
$codex_assert = static function ( bool $condition, string $message ) use ( &$codex_failures, &$codex_tests ): void {
	++$codex_tests;
	if ( ! $condition ) {
		++$codex_failures;
		fwrite( STDERR, "FAIL: {$message}\n" );
	}
};

$writer = '\\AIProviderForCodex\\Logging\\RequestLogWriter';

// --- build_entry(): success shape ---------------------------------------
$entry = $writer::build_entry(
	array(
		'model'          => 'gpt-5-codex',
		'status'         => 'success',
		'duration_ms'    => 1234,
		'tokens_input'   => 10,
		'tokens_output'  => 20,
		'request_id'     => 'req-123',
		'input_preview'  => 'USER: hello',
		'output_preview' => 'hi there',
		'user_id'        => 7,
	)
);

$codex_assert( ( $entry['type'] ?? null ) === 'ai_client', 'success: type is ai_client (the AI plugin only accepts ai_client|mcp_tool|ability)' );
$codex_assert( ( $entry['context']['request_kind'] ?? null ) === 'text', 'success: request_kind defaults to text inside context' );
$codex_assert( ( $entry['operation'] ?? null ) === 'codex:responses/text', 'success: operation' );
$codex_assert( ( $entry['provider'] ?? null ) === 'codex', 'success: provider is codex' );
$codex_assert( ( $entry['status'] ?? null ) === 'success', 'success: status' );
$codex_assert( ( $entry['model'] ?? null ) === 'gpt-5-codex', 'success: model' );
$codex_assert( ( $entry['duration_ms'] ?? null ) === 1234, 'success: duration_ms (int)' );
$codex_assert( ( $entry['tokens_input'] ?? null ) === 10, 'success: tokens_input' );
$codex_assert( ( $entry['tokens_output'] ?? null ) === 20, 'success: tokens_output' );
$codex_assert( ( $entry['user_id'] ?? null ) === 7, 'success: user_id' );
$codex_assert( isset( $entry['context'] ) && is_array( $entry['context'] ), 'success: context is array' );
$codex_assert( ( $entry['context']['surface'] ?? null ) === 'wordpress-ai-client', 'success: context surface' );
$codex_assert( ( $entry['context']['input_preview'] ?? null ) === 'USER: hello', 'success: input_preview nested in context' );
$codex_assert( ( $entry['context']['output_preview'] ?? null ) === 'hi there', 'success: output_preview nested in context' );
$codex_assert( ( $entry['context']['request_id'] ?? null ) === 'req-123', 'success: request_id nested in context' );
$codex_assert( ! array_key_exists( 'error_message', $entry ), 'success: omits error_message' );

// --- build_entry(): image success shape -----------------------------------
$image_base64 = str_repeat( 'a', 120 );
$image        = $writer::build_entry(
	array(
		'request_kind'   => 'image',
		'operation'      => 'codex:responses/image',
		'model'          => 'codex-image',
		'status'         => 'success',
		'duration_ms'    => 2345,
		'request_id'     => 'img-123',
		'input_preview'  => 'USER: Draw a blue circle.',
		'output_preview' => 'Generated image/png image. Revised prompt: A small blue circle.',
		'image_base64'   => $image_base64,
		'artifacts'      => array(
			'savedPath' => '/home/dev/.codex/generated_images/session/call.png',
		),
		'user_id'        => 7,
	)
);

$codex_assert( ( $image['type'] ?? null ) === 'ai_client', 'image: type stays ai_client' );
$codex_assert( ( $image['context']['request_kind'] ?? null ) === 'image', 'image: request_kind is image inside context' );
$codex_assert( ( $image['operation'] ?? null ) === 'codex:responses/image', 'image: operation' );
$codex_assert( ( $image['model'] ?? null ) === 'codex-image', 'image: model' );
$codex_assert( ( $image['context']['output_preview'] ?? null ) === 'Generated image/png image. Revised prompt: A small blue circle.', 'image: output preview is safe text' );
$image_json = (string) json_encode( $image );
$codex_assert( false === strpos( $image_json, $image_base64 ), 'image: entry omits base64 payload' );
$codex_assert( false === strpos( $image_json, 'generated_images/session/call.png' ), 'image: entry omits local generated path' );

// --- build_entry(): error shape -----------------------------------------
$err = $writer::build_entry(
	array(
		'model'         => 'gpt-5-codex',
		'status'        => 'error',
		'duration_ms'   => 50,
		'error_message' => 'sidecar unreachable',
		'input_preview' => 'USER: hello',
		'user_id'       => 7,
	)
);

$codex_assert( ( $err['status'] ?? null ) === 'error', 'error: status' );
$codex_assert( ( $err['error_message'] ?? null ) === 'sidecar unreachable', 'error: error_message' );
$codex_assert( ! array_key_exists( 'tokens_input', $err ), 'error: omits tokens_input' );
$codex_assert( ! array_key_exists( 'tokens_output', $err ), 'error: omits tokens_output' );
$codex_assert( ! isset( $err['context']['output_preview'] ), 'error: omits output_preview' );
$codex_assert( ( $err['context']['input_preview'] ?? null ) === 'USER: hello', 'error: keeps input_preview' );

// --- build_entry(): omits absent optionals ------------------------------
$min = $writer::build_entry( array( 'status' => 'success' ) );

$codex_assert( ( $min['status'] ?? null ) === 'success', 'min: status' );
$codex_assert( ( $min['provider'] ?? null ) === 'codex', 'min: provider' );
$codex_assert( ! array_key_exists( 'model', $min ), 'min: omits model' );
$codex_assert( ! array_key_exists( 'duration_ms', $min ), 'min: omits duration_ms' );
$codex_assert( ! array_key_exists( 'tokens_input', $min ), 'min: omits tokens_input' );
$codex_assert( ! array_key_exists( 'user_id', $min ), 'min: omits user_id' );

// --- build_entry(): type is always within the AI plugin's accepted set --
// Mirrors AI_Request_Log_Manager::get_types() in the WordPress AI plugin
// (1.3.0+), which rejects any other value with _doing_it_wrong() and drops the
// entry without throwing, so the bridge would fail silently.
$codex_ai_plugin_log_types = array( 'ai_client', 'mcp_tool', 'ability' );

$legacy = $writer::build_entry( array( 'status' => 'success', 'type' => 'image' ) );

$codex_assert( ( $legacy['type'] ?? null ) === 'ai_client', 'whitelist: a caller-supplied type never overrides ai_client' );
$codex_assert( ( $legacy['context']['request_kind'] ?? null ) === 'text', 'whitelist: a caller-supplied type is not treated as request_kind' );

foreach ( array( 'success' => $entry, 'image' => $image, 'error' => $err, 'min' => $min, 'legacy' => $legacy ) as $shape => $shape_entry ) {
	$codex_assert( in_array( $shape_entry['type'] ?? null, $codex_ai_plugin_log_types, true ), "whitelist: {$shape} entry type is accepted by the AI plugin" );
}

// --- build_entry(): truncates oversized previews ------------------------
$big = $writer::build_entry(
	array(
		'status'        => 'success',
		'input_preview' => str_repeat( 'a', 5000 ),
	)
);

$codex_assert( strlen( (string) $big['context']['input_preview'] ) <= 2000, 'truncate: input_preview capped at 2000 chars' );

// --- build_private_entry(): content-free metadata only -------------------
$private_success = $writer::build_private_entry(
	array(
		'status'         => 'success',
		'request_kind'   => 'image',
		'operation'      => 'codex:responses/image/edit',
		'model'          => 'codex-image',
		'duration_ms'    => 42,
		'tokens_input'   => 11,
		'tokens_output'  => 7,
		'user_id'        => 9,
		'request_id'     => '11111111-2222-4333-8444-555555555555',
		'input_preview'  => 'PRIVATE-INPUT-MARKER',
		'output_preview' => 'PRIVATE-OUTPUT-MARKER',
		'error_message'  => 'PRIVATE-ERROR-MARKER',
		'artifacts'      => array( 'savedPath' => '/private/path.png' ),
		'revisedPrompt'  => 'PRIVATE-REVISED-MARKER',
	)
);
$private_json = (string) json_encode( $private_success );
$codex_assert( ( $private_success['status'] ?? null ) === 'success', 'private: status' );
$codex_assert( ( $private_success['operation'] ?? null ) === 'codex:responses/image/edit', 'private: operation' );
$codex_assert( ( $private_success['context']['request_kind'] ?? null ) === 'image', 'private: request kind' );
$codex_assert( ( $private_success['context']['request_id'] ?? null ) === '11111111-2222-4333-8444-555555555555', 'private: request UUID' );
$codex_assert( ( $private_success['user_id'] ?? null ) === 9 && ( $private_success['tokens_input'] ?? null ) === 11 && ( $private_success['tokens_output'] ?? null ) === 7, 'private: fixed metadata retained' );
$codex_assert( false === strpos( $private_json, 'PRIVATE-' ) && false === strpos( $private_json, '/private/path.png' ), 'private: previews, paths, artifacts and revised prompts are discarded' );
$codex_assert( ! isset( $private_success['context']['input_preview'] ) && ! isset( $private_success['context']['output_preview'] ), 'private: no preview keys are created' );

$private_error = $writer::build_private_entry(
	array(
		'status'        => 'error',
		'operation'     => 'codex:responses/workspace',
		'model'         => 'gpt-5.5',
		'user_id'       => 9,
		'request_id'    => 'not-a-uuid',
		'error_code'    => 'workspace_generation_failed',
		'error_message' => 'PRIVATE-UPSTREAM-MARKER child stderr /private/file',
	)
);
$private_error_json = (string) json_encode( $private_error );
$codex_assert( ( $private_error['status'] ?? null ) === 'error', 'private error: status' );
$codex_assert( 'The Codex Workspace request failed.' === ( $private_error['error_message'] ?? null ), 'private error: fixed safe message' );
$codex_assert( 'workspace_generation_failed' === ( $private_error['context']['error_code'] ?? null ), 'private error: fixed code retained' );
$codex_assert( 1 === preg_match( '/^[0-9a-f-]{36}$/', (string) ( $private_error['context']['request_id'] ?? '' ) ), 'private error: missing UUID is generated' );
$codex_assert( false === strpos( $private_error_json, 'PRIVATE-' ) && false === strpos( $private_error_json, '/private/file' ), 'private error: raw exception text is discarded' );

// --- build_private_entry(): image edit failure codes keep fixed messages ---
$codex_edit_codes = array(
	'invalid_reference'         => 'The Codex image reference was rejected.',
	'request_too_large'         => 'The Codex request exceeded the allowed size.',
	'session_revision_mismatch' => 'The Codex account binding changed.',
	'response_too_large'        => 'The Codex runtime returned an oversized response.',
	'image_edit_unavailable'    => 'Codex image editing is not available.',
	'image_edit_failed'         => 'The Codex image edit request failed.',
);
foreach ( $codex_edit_codes as $codex_code => $codex_message ) {
	$codex_edit_error = $writer::build_private_entry(
		array(
			'status'        => 'error',
			'request_kind'  => 'image',
			'operation'     => 'codex:responses/image/edit',
			'error_code'    => $codex_code,
			'error_message' => 'PRIVATE-EDIT-MARKER',
		)
	);
	$codex_assert( $codex_code === ( $codex_edit_error['context']['error_code'] ?? null ), "private error: {$codex_code} is an allowlisted code" );
	$codex_assert( $codex_message === ( $codex_edit_error['error_message'] ?? null ), "private error: {$codex_code} has a fixed message" );
	$codex_assert( false === strpos( (string) json_encode( $codex_edit_error ), 'PRIVATE-' ), "private error: {$codex_code} discards raw text" );
}

// --- record(): writes through an injected sink --------------------------
$captured = null;
$sink     = static function ( array $payload ) use ( &$captured ): void {
	$captured = $payload;
};
$result = $writer::record( array( 'status' => 'success', 'type' => 'text', 'operation' => 'codex:responses/text' ), $sink );

$codex_assert( true === $result, 'record: returns true when sink succeeds' );
$codex_assert( is_array( $captured ) && 'success' === ( $captured['status'] ?? null ), 'record: passes entry to sink' );

// --- record(): swallows sink failures -----------------------------------
$threw  = false;
$result = false;
try {
	$result = $writer::record(
		array( 'status' => 'error' ),
		static function ( array $payload ): void {
			throw new RuntimeException( 'boom' );
		}
	);
} catch ( \Throwable $e ) {
	$threw = true;
}

$codex_assert( false === $threw, 'record: never lets a sink exception escape' );
$codex_assert( false === $result, 'record: returns false when sink throws' );

$codex_assert(
	false === $writer::record( $entry, static function ( array $payload ): bool { return false; } ),
	'record: returns false when a sink rejects persistence without throwing'
);

// AI 1.4 deletes the old global option; the initialized manager remains active.
if ( $codex_modern_logging ) {
	$codex_assert( true === $writer::is_logging_enabled(), 'current: active shared manager enables logging without the retired global option' );
	$codex_assert( true === $writer::record( $entry ), 'current: success reaches the default sink' );
	$codex_assert( true === $writer::record( $err ), 'current: failure reaches the default sink' );
	$codex_assert( 2 === count( Codex_Log_Manager_Fixture::$entries ), 'current: default sink writes one entry for each outcome' );
	$codex_assert( $entry === ( Codex_Log_Manager_Fixture::$entries[0] ?? null ), 'current: default sink preserves success payload' );
	$codex_assert( $err === ( Codex_Log_Manager_Fixture::$entries[1] ?? null ), 'current: default sink preserves error payload' );
} else {
	$codex_assert( false === $writer::is_logging_enabled(), 'legacy: missing global option disables logging' );
	$codex_options['wpai_features_enabled'] = true;
	$codex_assert( true === $writer::is_logging_enabled(), 'legacy: both options enable logging' );
	$codex_assert( true === $writer::record( $entry ), 'legacy: default sink writes success' );
	$codex_options['wpai_feature_ai-request-logging_enabled'] = false;
	$codex_assert( false === $writer::is_logging_enabled(), 'legacy: individual option disables logging' );
	$codex_options['wpai_feature_ai-request-logging_enabled'] = true;
}

// Explicit writes must honor the AI plugin's context hook just like its HTTP transporter.
$context_calls = 0;
$codex_filters['wpai_request_log_context'] = static function ( array $context, array $decoded, array $log_data ) use ( &$context_calls, $codex_assert ): array {
	++$context_calls;
	$codex_assert( array() === $decoded, 'context: no fabricated raw provider response' );
	$codex_assert( 'codex' === $log_data['provider'], 'context: receives provider metadata' );
	$codex_assert( ! isset( $log_data['error_message'] ) && $context === $log_data['context']
		&& ! array_key_exists( 'input_preview', $context ) && ! array_key_exists( 'output_preview', $context ),
		'context: previews and raw errors are withheld from both hook arguments' );
	$context['consumer'] = 'active-request-token';
	return $context;
};
foreach ( array( $entry, $image, $err ) as $outcome ) {
	$before = count( Codex_Log_Manager_Fixture::$entries );
	$codex_assert( $writer::record( $outcome ), 'context: enriched outcome is accepted' );
	$stored = Codex_Log_Manager_Fixture::$entries[ $before ] ?? array();
	$codex_assert( $before + 1 === count( Codex_Log_Manager_Fixture::$entries ), 'context: exactly one write per outcome' );
	$codex_assert( 'active-request-token' === ( $stored['context']['consumer'] ?? null ), 'context: consumer correlation reaches storage' );
	unset( $stored['context']['consumer'] );
	$codex_assert( $outcome === $stored, 'context: existing request ID and safe metadata are preserved' );
}
$codex_assert( 3 === $context_calls, 'context: one enrichment per success, image and error' );
$codex_filters['wpai_request_log_context'] = static function () { return null; };
$codex_assert( $writer::record( $entry, $sink ) && $entry === $captured, 'context: malformed filter result preserves the original entry' );
$codex_filters['wpai_request_log_context'] = static function () { throw new RuntimeException( 'broken observer' ); };
$captured = null;
$codex_assert( false === $writer::record( $entry, $sink ) && null === $captured, 'context: observer failure never escapes or invokes the sink' );
unset( $codex_filters['wpai_request_log_context'] );

// Leave legacy options enabled so this also catches discarded storage failures.
$codex_options['wpai_features_enabled'] = true;
Codex_Log_Manager_Fixture::$fail = true;
$codex_assert( false === $writer::record( $entry ), 'default: persistence rejection returns false without throwing' );
Codex_Log_Manager_Fixture::$fail = false;
if ( $codex_modern_logging ) {
	Codex_Logging_Integration_Fixture::$manager = null;
	$codex_filters['wpai_request_log_context'] = static function () use ( &$context_calls ) { ++$context_calls; return array(); };
	$before_calls = $context_calls;
	$codex_assert( false === $writer::is_logging_enabled(), 'current: inactive shared manager overrides legacy enabled options' );
	$codex_assert( false === $writer::record( $entry ), 'current: inactive experiment skips the default sink' );
	$codex_assert( $before_calls === $context_calls, 'current: inactive experiment does not collect context' );
}

echo 0 === $codex_failures
	? "OK: {$codex_tests} assertions passed\n"
	: "{$codex_failures}/{$codex_tests} assertions FAILED\n";

exit( 0 === $codex_failures ? 0 : 1 );
