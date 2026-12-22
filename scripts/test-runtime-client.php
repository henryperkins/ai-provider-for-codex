<?php
/**
 * Standalone runtime HTTP boundary regressions. No network requests are sent.
 *
 * Run: php scripts/test-runtime-client.php
 * Optional SDK autoloader override: CODEX_PROVIDER_SDK_AUTOLOAD.
 *
 * @package AIProviderForCodex
 */

declare( strict_types=1 );

define( 'ABSPATH', __DIR__ . '/' );
$codex_sdk_autoload = getenv( 'CODEX_PROVIDER_SDK_AUTOLOAD' ) ?: __DIR__ . '/../vendor/autoload.php';
require $codex_sdk_autoload;
require __DIR__ . '/../src/Runtime/RuntimeRequestException.php';

class Codex_Runtime_Settings_Fixture {
	public static $base_url = 'http://127.0.0.1:4317';
	public static function get_base_url(): string { return self::$base_url; }
	public static function has_required_configuration(): bool { return true; }
	public static function get_bearer_token(): string { return 'isolated-inert-test-token'; }
	public static function configuration_metadata(): array { return array( 'base_url_source' => 'fixture', 'bearer_token_source' => 'fixture' ); }
}

class Codex_Runtime_Health_Fixture {
	public static $status = '';
	public static $message = '';
	public static function record_failure( string $message ): void { self::$status = 'unreachable'; self::$message = $message; }
	public static function record_connector_unapproved( string $message ): void { self::$status = 'connector_unapproved'; self::$message = $message; }
	public static function record_success(): void { self::$status = 'healthy'; self::$message = ''; }
}

class Codex_Image_Editing_Fixture {
	public static $status = array( 'generation' => true, 'editing' => false, 'editingReason' => 'unverified', 'editingMessage' => 'Fixture reason.' );
	public static $users = array();
	public static function status_for_user( int $wp_user_id ): array { self::$users[] = $wp_user_id; return self::$status; }
}

class_alias( Codex_Runtime_Settings_Fixture::class, 'AIProviderForCodex\\Runtime\\Settings' );
class_alias( Codex_Runtime_Health_Fixture::class, 'AIProviderForCodex\\Runtime\\HealthMonitor' );
class_alias( Codex_Image_Editing_Fixture::class, 'AIProviderForCodex\\Provider\\ImageEditing' );
function get_current_user_id() { return 7; }

class WP_Error {
	private $code;
	private $message;
	private $data;
	public function __construct( string $code, string $message, array $data = array() ) { $this->code = $code; $this->message = $message; $this->data = $data; }
	public function get_error_code(): string { return $this->code; }
	public function get_error_message(): string { return $this->message; }
	public function get_error_data(): array { return $this->data; }
}

class WP_REST_Response {
	private $data;
	public function __construct( array $data ) { $this->data = $data; }
	public function get_data(): array { return $this->data; }
}

define( 'HOUR_IN_SECONDS', 3600 );
$codex_transients = array();
function set_transient( $name, $value, $expiration ) { global $codex_transients; $codex_transients[ $name ] = $value; return true; }

$codex_reply = array( 'body' => '{"outputText":"fixture"}', 'response' => array( 'code' => 200, 'message' => 'OK' ) );
$codex_last_args = array();
$codex_last_url = '';
$codex_request_count = 0;
function wp_remote_request( $url, $args ) { global $codex_reply, $codex_last_args, $codex_last_url, $codex_request_count; $codex_last_args = $args; $codex_last_url = $url; ++$codex_request_count; return $codex_reply; }
function is_wp_error( $value ): bool { return $value instanceof WP_Error; }
function wp_remote_retrieve_response_code( $response ) { return $response['response']['code']; }
function wp_remote_retrieve_response_message( $response ) { return $response['response']['message']; }
function wp_remote_retrieve_body( $response ) { return $response['body']; }
function wp_json_encode( $value, $flags = 0, $depth = 512 ) { return json_encode( $value, $flags, $depth ); }
function apply_filters( $name, $value, ...$args ) { return $value; }
function __( $message, $domain = '' ) { return $message; }
function esc_html__( $message, $domain = '' ) { return $message; }
function esc_html( $message ) { return htmlspecialchars( $message, ENT_QUOTES, 'UTF-8' ); }
function sanitize_text_field( $message ) { return strip_tags( $message ); }
function sanitize_key( $value ) { return preg_replace( '/[^a-z0-9_\-]/', '', strtolower( $value ) ); }
function wp_parse_url( $url, $component ) { return parse_url( $url, $component ); }

require __DIR__ . '/../src/Runtime/Client.php';
require __DIR__ . '/../src/REST/DiagnosticsController.php';

$codex_failures = 0;
$codex_tests = 0;
$codex_assert = static function ( bool $condition, string $message ) use ( &$codex_failures, &$codex_tests ): void {
	++$codex_tests;
	if ( ! $condition ) { ++$codex_failures; fwrite( STDERR, "FAIL: {$message}\n" ); }
};
$client = new AIProviderForCodex\Runtime\Client();
$exception_class = AIProviderForCodex\Runtime\RuntimeRequestException::class;

foreach ( array(
	array( new WP_Error( 'http_request_failed', 'cURL error 7: Failed to connect' ), 'http_request_failed', 'unreachable' ),
	array( new WP_Error( 'wpai_connector_not_approved', 'Caller blocked', array( 'connector_id' => 'codex', 'caller' => array( 'basename' => 'fixture/fixture.php' ) ) ), 'wpai_connector_not_approved', 'connector_unapproved' ),
) as $case ) {
	$codex_reply = $case[0];
	$caught = null;
	try { $client->post( '/v1/responses/text', array( 'input' => 'fixture' ) ); } catch ( Throwable $error ) { $caught = $error; }
	$codex_assert( $caught instanceof $exception_class, 'transport: failure reaches the model logging catch as RuntimeRequestException' );
	if ( $caught instanceof $exception_class ) {
		$codex_assert( 0 === $caught->get_status_code(), 'transport: no HTTP response is represented by status zero' );
		$codex_assert( $case[1] === $caught->get_runtime_error_code(), 'transport: original WordPress error code is preserved' );
		$codex_assert( $case[0]->get_error_message() === $caught->get_runtime_message(), 'transport: original cause is preserved' );
		$codex_assert( false === $caught->is_auth_required(), 'transport: transport failure does not clear account authentication' );
	}
	$codex_assert( $case[2] === Codex_Runtime_Health_Fixture::$status, 'transport: existing health classification is preserved' );
}

$codex_reply = array( 'body' => 'invalid body with sensitive-test-marker', 'response' => array( 'code' => 200, 'message' => 'OK' ) );
$caught = null;
try { $client->post( '/v1/responses/image', array( 'prompt' => 'fixture' ) ); } catch ( Throwable $error ) { $caught = $error; }
$codex_assert( $caught instanceof $exception_class, 'JSON: invalid response reaches the model logging catch as RuntimeRequestException' );
if ( $caught instanceof $exception_class ) {
	$codex_assert( 'invalid_json' === $caught->get_runtime_error_code(), 'JSON: invalid body has a stable error code' );
	$codex_assert( 200 === $caught->get_status_code(), 'JSON: response status is retained' );
	$codex_assert( array() === $caught->get_payload(), 'JSON: invalid body is excluded from exception payload' );
	$codex_assert( false === strpos( $caught->getMessage(), 'sensitive-test-marker' ), 'JSON: raw invalid body does not leak through the displayed error' );
}

// A sidecar generation-policy refusal keeps its code and message and never clears authentication.
$codex_reply = array(
	'body'     => json_encode(
		array(
			'error' => array(
				'code'    => 'runtime_policy_rejected',
				'message' => 'Codex did not apply the sidecar generation policy. Check the installed CLI and run the sidecar diagnostics.',
				'data'    => array( 'approvalPolicy' => 'never', 'sandboxType' => null, 'environmentCount' => null ),
			),
		)
	),
	'response' => array( 'code' => 502, 'message' => 'Bad Gateway' ),
);
$caught = null;
try { $client->post( '/v1/responses/text', array( 'input' => 'fixture' ) ); } catch ( Throwable $error ) { $caught = $error; }
$codex_assert( $caught instanceof $exception_class, 'policy: refusal reaches the model logging catch as RuntimeRequestException' );
if ( $caught instanceof $exception_class ) {
	$codex_assert( 502 === $caught->get_status_code(), 'policy: HTTP status is retained' );
	$codex_assert( 'runtime_policy_rejected' === $caught->get_runtime_error_code(), 'policy: sidecar error code passes through unchanged' );
	$codex_assert( false !== strpos( $caught->getMessage(), 'did not apply the sidecar generation policy' ), 'policy: sidecar message passes through unchanged' );
	$codex_assert( false === $caught->is_auth_required(), 'policy: refusal does not clear account authentication' );
}

// The sidecar always replies with JSON and an error envelope, so other error
// responses must name the hop that answered instead of the bare reason phrase.
$codex_proxy_cases = array(
	'empty tunnel 502'       => array( '', 502, 'Bad Gateway', 'HTTP 502 Bad Gateway', 'is running' ),
	'string-error 503'       => array( '{"error":"upstream unavailable"}', 503, 'Service Unavailable', 'HTTP 503 Service Unavailable', 'is running' ),
	'Cloudflare 524 page'    => array( '<!DOCTYPE html><title>A timeout occurred sensitive-test-marker</title>', 524, '', 'HTTP 524', '125-second default read timeout' ),
	'gateway 504 page'       => array( '<html>504 Gateway Time-out sensitive-test-marker</html>', 504, 'Gateway Timeout', 'HTTP 504 Gateway Timeout', 'timed out' ),
	'web server 404 page'    => array( '<html>Not Found sensitive-test-marker</html>', 404, 'Not Found', 'HTTP 404 Not Found', 'points at the sidecar' ),
	'empty gateway 404'      => array( '', 404, 'Not Found', 'HTTP 404 Not Found', 'points at the sidecar' ),
	'empty gateway 401'      => array( '', 401, 'Unauthorized', 'HTTP 401 Unauthorized', 'bearer token' ),
	'access 403 page'        => array( '<html>Forbidden sensitive-test-marker</html>', 403, 'Forbidden', 'HTTP 403 Forbidden', 'bearer token' ),
	'gateway JSON 401'       => array( '{"error":"unauthorized"}', 401, 'Unauthorized', 'HTTP 401 Unauthorized', 'bearer token' ),
	'web app JSON 404'       => array( '{"code":"rest_no_route","message":"No route sensitive-test-marker"}', 404, 'Not Found', 'HTTP 404 Not Found', 'points at the sidecar' ),
);
foreach ( $codex_proxy_cases as $label => $case ) {
	Codex_Runtime_Health_Fixture::$status = '';
	$codex_reply = array( 'body' => $case[0], 'response' => array( 'code' => $case[1], 'message' => $case[2] ) );
	$caught      = null;
	try { $client->post( '/v1/responses/image', array( 'prompt' => 'fixture' ) ); } catch ( Throwable $error ) { $caught = $error; }
	$codex_assert( $caught instanceof $exception_class, "proxy: {$label} reaches the model logging catch as RuntimeRequestException" );
	if ( $caught instanceof $exception_class ) {
		$codex_assert( $caught->is_proxy_response(), "proxy: {$label} is classified as answered by something other than the sidecar" );
		$codex_assert( $case[1] === $caught->get_status_code(), "proxy: {$label} retains its HTTP status" );
		$codex_assert( false !== strpos( $caught->getMessage(), $case[3] ), "proxy: {$label} names the HTTP status" );
		$codex_assert( false !== strpos( $caught->getMessage(), '127.0.0.1:4317' ), "proxy: {$label} names the runtime host" );
		$codex_assert( false !== strpos( $caught->getMessage(), $case[4] ), "proxy: {$label} explains the next step" );
		$codex_assert( false === strpos( $caught->getMessage(), 'sensitive-test-marker' ), "proxy: {$label} does not leak the raw body" );
		$codex_assert( false === $caught->is_auth_required(), "proxy: {$label} does not clear account authentication" );
	}
	$codex_assert( 'unreachable' === Codex_Runtime_Health_Fixture::$status, "proxy: {$label} marks the runtime unhealthy" );
}

$codex_reply = array( 'body' => '', 'response' => array( 'code' => 524, 'message' => '' ) );
$caught      = null;
try { $client->post( '/v1/responses/text', array( 'input' => 'fixture' ) ); } catch ( Throwable $error ) { $caught = $error; }
$codex_assert( $caught instanceof $exception_class && false !== strpos( $caught->getMessage(), '30-second write timeout' ), 'proxy: Cloudflare 524 also names the write timeout that slow uploads hit' );

// An older sidecar's envelope-less missing-login 404 stays a sidecar response for ConnectionService recovery.
Codex_Runtime_Health_Fixture::$status = '';
$codex_reply = array( 'body' => '{"authSessionId":"fixture","status":"missing","error":"Login session was not found in the local runtime."}', 'response' => array( 'code' => 404, 'message' => 'Not Found' ) );
$caught      = null;
try { $client->get( '/v1/login/status' ); } catch ( Throwable $error ) { $caught = $error; }
$codex_assert( $caught instanceof $exception_class && ! $caught->is_proxy_response(), 'legacy: missing-login 404 is not classified as a proxy response' );
if ( $caught instanceof $exception_class ) {
	$codex_assert( 404 === $caught->get_status_code() && 'missing' === ( $caught->get_payload()['status'] ?? null ), 'legacy: missing-login 404 keeps the status and payload ConnectionService recovers from' );
}
$codex_assert( '' === Codex_Runtime_Health_Fixture::$status, 'legacy: missing-login 404 does not mark the runtime unhealthy' );
$caught = null;
try { $client->diagnostics(); } catch ( Throwable $error ) { $caught = $error; }
$codex_assert( $caught instanceof $exception_class && $caught->is_proxy_response(), 'legacy: the missing-login exemption applies only to login status' );

foreach ( array(
	'sidecar 502 envelope' => array( 502, '{"error":{"code":"image_generation_failed","message":"Codex completed the image turn without returning image data."}}', 'image_generation_failed', 'Codex completed the image turn without returning image data.' ),
	'sidecar 500 message'  => array( 500, '{"error":{"message":"sidecar exploded"}}', '', 'sidecar exploded' ),
) as $label => $case ) {
	$codex_reply = array( 'body' => $case[1], 'response' => array( 'code' => $case[0], 'message' => 'Fixture' ) );
	$caught      = null;
	try { $client->post( '/v1/responses/image', array( 'prompt' => 'fixture' ) ); } catch ( Throwable $error ) { $caught = $error; }
	$codex_assert( $caught instanceof $exception_class && ! $caught->is_proxy_response(), "sidecar: {$label} stays a sidecar error" );
	if ( $caught instanceof $exception_class ) {
		$codex_assert( $case[2] === $caught->get_runtime_error_code(), "sidecar: {$label} keeps the sidecar error code" );
		$codex_assert( $case[3] === $caught->getMessage(), "sidecar: {$label} keeps the sidecar message" );
	}
}

$codex_reply = array( 'body' => '{"outputText":"fixture"}', 'response' => array( 'code' => 200, 'message' => 'OK' ) );
$client->diagnostics();
$codex_assert( 30 === $codex_last_args['timeout'], 'diagnostics: timeout includes CLI, handshake, policy probe, and child cleanup headroom' );
$client->get( '/v1/account/snapshot' );
$codex_assert( 20 === $codex_last_args['timeout'], 'options: other control-plane requests keep the existing timeout' );
$client->post( '/v1/responses/text', array() );
$codex_assert( 360 === $codex_last_args['timeout'], 'options: unspecified generation timeout retains the existing default' );
$options = new WordPress\AiClient\Providers\Http\DTO\RequestOptions();
$options->setTimeout( 7.25 );
$options->setMaxRedirects( 0 );
$client->post( '/v1/responses/text', array(), $options );
$codex_assert( 7.25 === $codex_last_args['timeout'], 'options: explicit SDK timeout preserves fractional seconds' );
$codex_assert( 0 === ( $codex_last_args['redirection'] ?? null ), 'options: explicit SDK redirect prohibition reaches WordPress HTTP' );
$client->request( 'GET', '/v1/diagnostics', array(), array(), false, $options );
$codex_assert( 7.25 === $codex_last_args['timeout'], 'diagnostics: an explicit SDK timeout still overrides the diagnostic default' );
$options->setTimeout( 0.0 );
$options->setMaxRedirects( 2 );
$client->post( '/v1/responses/image', array(), $options );
$codex_assert( 0.0 === $codex_last_args['timeout'], 'options: explicit zero timeout is not replaced by the default' );
$codex_assert( 2 === ( $codex_last_args['redirection'] ?? null ), 'options: positive redirect limit reaches WordPress HTTP' );
$options->setTimeout( null );
$options->setMaxRedirects( null );
$client->post( '/v1/responses/image', array(), $options );
$codex_assert( 360 === $codex_last_args['timeout'], 'options: null SDK timeout preserves generation default' );
$codex_assert( ! isset( $codex_last_args['redirection'] ), 'options: null redirect count preserves WordPress HTTP default' );

// Diagnostics must distinguish a failed transport from an answered HTTP request.
$codex_reply = new WP_Error( 'http_request_failed', 'cURL error 7: Failed to connect' );
$diagnostics = AIProviderForCodex\REST\DiagnosticsController::run()->get_data();
$codex_assert( false === $diagnostics['ok'], 'diagnostics: transport failure fails the verdict' );
$codex_assert( 'fail' === $diagnostics['rows'][0]['status'], 'diagnostics: status-zero transport failure marks reachability failed' );
$codex_assert( false !== strpos( $diagnostics['rows'][0]['detail'], 'not reachable at 127.0.0.1:4317' ), 'diagnostics: normalized transport detail identifies the unreachable service' );
$codex_assert( false !== strpos( $diagnostics['rows'][0]['detail'], 'Start the sidecar service' ), 'diagnostics: transport detail retains actionable service guidance' );
$codex_assert( 1 === count( $diagnostics['rows'] ), 'diagnostics: transport failure does not add a misleading sidecar-response row' );

// Image generation and refinement are reported separately, as info rows that
// never change the verdict, from the current user's stored state.
$codex_config_values = static function ( array $diagnostics ): array {
	$values = array();
	foreach ( $diagnostics['config'] as $entry ) {
		$values[ $entry['label'] ] = $entry['value'];
	}
	return $values;
};
$codex_config = $codex_config_values( $diagnostics );
$codex_assert( 'Available' === ( $codex_config['Image generation (your account)'] ?? null ), 'diagnostics: image generation is reported' );
$codex_assert( 'Not available: Fixture reason.' === ( $codex_config['Image editing (your account)'] ?? null ), 'diagnostics: unavailable image editing explains why' );
$codex_assert( array( 7 ) === array_values( array_unique( Codex_Image_Editing_Fixture::$users ) ), 'diagnostics: image rows describe the current user' );
Codex_Image_Editing_Fixture::$status = array( 'generation' => true, 'editing' => true, 'editingReason' => '', 'editingMessage' => 'Fixture available.' );
$codex_config = $codex_config_values( AIProviderForCodex\REST\DiagnosticsController::run()->get_data() );
$codex_assert( 'Available' === ( $codex_config['Image editing (your account)'] ?? null ), 'diagnostics: verified image editing is reported' );
Codex_Image_Editing_Fixture::$status = array( 'generation' => false, 'editing' => false, 'editingReason' => 'image_generation_unavailable', 'editingMessage' => 'No images.' );
$codex_config = $codex_config_values( AIProviderForCodex\REST\DiagnosticsController::run()->get_data() );
$codex_assert( 'Not available' === ( $codex_config['Image generation (your account)'] ?? null ) && 'Not available: No images.' === ( $codex_config['Image editing (your account)'] ?? null ), 'diagnostics: missing image generation is reported' );

foreach ( array( 401 => 'unauthorized', 404 => 'not_found', 500 => 'internal_error' ) as $status => $code ) {
	$codex_reply = array( 'body' => json_encode( array( 'error' => array( 'code' => $code, 'message' => 'Fixture response' ) ) ), 'response' => array( 'code' => $status, 'message' => 'Fixture' ) );
	$diagnostics = AIProviderForCodex\REST\DiagnosticsController::run()->get_data();
	$codex_assert( 'pass' === $diagnostics['rows'][0]['status'], "diagnostics: answered HTTP {$status} proves reachability" );
	$expected_row = 401 === $status ? 'bearer' : ( 404 === $status ? 'endpoint' : 'sidecar_error' );
	$codex_assert( $expected_row === $diagnostics['rows'][1]['id'], "diagnostics: HTTP {$status} preserves its response classification" );
}

$codex_reply = array( 'body' => 'malformed fixture', 'response' => array( 'code' => 200, 'message' => 'OK' ) );
$diagnostics = AIProviderForCodex\REST\DiagnosticsController::run()->get_data();
$codex_assert( 'fail' === $diagnostics['rows'][0]['status'], 'diagnostics: malformed JSON with HTTP 200 does not prove sidecar identity' );

// A tunnel or gateway answering in place of the sidecar must not pass reachability.
foreach ( array( array( '', 502, 'Bad Gateway' ), array( '<html>A timeout occurred</html>', 524, '' ), array( '', 404, 'Not Found' ), array( '', 401, 'Unauthorized' ) ) as $case ) {
	$codex_reply = array( 'body' => $case[0], 'response' => array( 'code' => $case[1], 'message' => $case[2] ) );
	$diagnostics = AIProviderForCodex\REST\DiagnosticsController::run()->get_data();
	$codex_assert( false === $diagnostics['ok'], "diagnostics: proxy HTTP {$case[1]} fails the verdict" );
	$codex_assert( 'fail' === $diagnostics['rows'][0]['status'], "diagnostics: proxy HTTP {$case[1]} does not prove the sidecar is reachable" );
	$codex_assert( false !== strpos( $diagnostics['rows'][0]['detail'], "HTTP {$case[1]}" ), "diagnostics: proxy HTTP {$case[1]} detail names the status" );
	$codex_assert( false !== strpos( $diagnostics['rows'][0]['remediation'], 'gateway or tunnel' ), "diagnostics: proxy HTTP {$case[1]} points at the gateway or tunnel" );
	$codex_assert( 1 === count( $diagnostics['rows'] ), "diagnostics: proxy HTTP {$case[1]} does not add a misleading sidecar-response row" );
}

// Successful HTTP alone must not establish sidecar identity or a passing diagnostic.
$codex_valid_diagnostics = array( 'service' => 'codex-wp-sidecar', 'version' => '2.1.7', 'ok' => true, 'checks' => array() );
foreach ( array( 'python_version', 'codex_cli', 'storage_root', 'user_config_overrides', 'codex_version', 'app_server', 'generation_policy' ) as $id ) {
	$codex_valid_diagnostics['checks'][] = array( 'id' => $id, 'label' => $id, 'status' => 'pass', 'detail' => 'fixture' );
}
$codex_invalid_diagnostics = array( 'unrelated success JSON' => array( 'ok' => true ) );
$invalid = $codex_valid_diagnostics; $invalid['service'] = 'another-service'; $codex_invalid_diagnostics['wrong service identity'] = $invalid;
$invalid = $codex_valid_diagnostics; unset( $invalid['version'] ); $codex_invalid_diagnostics['missing version'] = $invalid;
$invalid = $codex_valid_diagnostics; $invalid['ok'] = 'true'; $codex_invalid_diagnostics['non-boolean aggregate'] = $invalid;
$invalid = $codex_valid_diagnostics; $invalid['checks'] = array(); $codex_invalid_diagnostics['empty checks'] = $invalid;
$invalid = $codex_valid_diagnostics; unset( $invalid['checks'][6] ); $codex_invalid_diagnostics['missing generation policy'] = $invalid;
$invalid = $codex_valid_diagnostics; $invalid['checks'][] = $invalid['checks'][0]; $codex_invalid_diagnostics['duplicate check ID'] = $invalid;
$invalid = $codex_valid_diagnostics; $invalid['checks'][6]['status'] = 'unknown'; $codex_invalid_diagnostics['unknown status'] = $invalid;
$invalid = $codex_valid_diagnostics; $invalid['checks'][] = 'not a check'; $codex_invalid_diagnostics['non-object check'] = $invalid;
$invalid = $codex_valid_diagnostics; $invalid['checks'][0]['detail'] = array(); $codex_invalid_diagnostics['non-string detail'] = $invalid;
$invalid = $codex_valid_diagnostics; unset( $invalid['checks'][0]['label'] ); $codex_invalid_diagnostics['missing label'] = $invalid;
$invalid = $codex_valid_diagnostics; $invalid['checks'][6]['status'] = 'fail'; $codex_invalid_diagnostics['failed policy with success aggregate'] = $invalid;
$invalid = $codex_valid_diagnostics; $invalid['checks'][3]['status'] = 'warn'; $codex_invalid_diagnostics['warning with success aggregate'] = $invalid;
$invalid = $codex_valid_diagnostics; $invalid['ok'] = false; $codex_invalid_diagnostics['failure aggregate without issues'] = $invalid;
$invalid = $codex_valid_diagnostics; $invalid['checks'][] = array( 'id' => 'reachable', 'label' => 'Injected reachability', 'status' => 'pass', 'detail' => '' ); $codex_invalid_diagnostics['reserved local check ID'] = $invalid;
// A failed prerequisite cannot also report results from checks that never ran.
foreach ( array( 4 => 'version', 5 => 'handshake', 6 => 'policy' ) as $index => $name ) {
	$invalid = $codex_valid_diagnostics;
	$invalid['ok'] = false;
	$invalid['checks'] = array_slice( $invalid['checks'], 0, 4 );
	$invalid['checks'][1]['status'] = 'fail';
	$dependent = $codex_valid_diagnostics['checks'][ $index ];
	$dependent['status'] = 'fail';
	$invalid['checks'][] = $dependent;
	$codex_invalid_diagnostics[ 'failed CLI with dependent ' . $name ] = $invalid;
}
$invalid = $codex_valid_diagnostics; $invalid['ok'] = false; $invalid['checks'][5]['status'] = 'fail'; $codex_invalid_diagnostics['failed handshake with policy result'] = $invalid;
foreach ( $codex_invalid_diagnostics as $name => $payload ) {
	$codex_reply = array( 'body' => json_encode( $payload ), 'response' => array( 'code' => 200, 'message' => 'OK' ) );
	$diagnostics = AIProviderForCodex\REST\DiagnosticsController::run()->get_data();
	$codex_assert( false === $diagnostics['ok'], "diagnostics schema: {$name} cannot pass overall" );
	$codex_assert( 'fail' === $diagnostics['rows'][0]['status'] && 1 === count( $diagnostics['rows'] ), "diagnostics schema: {$name} cannot claim reachability or bearer success" );
	$codex_assert( false === $codex_transients['codex_provider_last_diagnostics']['ok'], "diagnostics schema: {$name} persists a failed verdict" );
}
$codex_reply = array( 'body' => json_encode( $codex_valid_diagnostics ), 'response' => array( 'code' => 200, 'message' => 'OK' ) );
$diagnostics = AIProviderForCodex\REST\DiagnosticsController::run()->get_data();
$codex_assert( true === $diagnostics['ok'] && 9 === count( $diagnostics['rows'] ), 'diagnostics schema: complete passing sidecar response retains every check' );
$codex_assert( true === $codex_transients['codex_provider_last_diagnostics']['ok'], 'diagnostics schema: complete passing response stores a passing verdict' );

// Private workflow endpoints enforce bounded, non-redirecting reads.
$codex_reply = array( 'body' => '{"outputText":"fixture"}', 'response' => array( 'code' => 200, 'message' => 'OK' ) );
$codex_options = new WordPress\AiClient\Providers\Http\DTO\RequestOptions();
$codex_options->setMaxRedirects( 5 );
Codex_Runtime_Settings_Fixture::$base_url = 'http://127.0.0.1:4317';
$codex_request_count = 0;
$client->post( '/v1/responses/workspace', array( 'input' => 'fixture' ), $codex_options );
$codex_assert( 1 === $codex_request_count, 'private: loopback workspace request reaches HTTP once' );
$codex_assert( 0 === ( $codex_last_args['redirection'] ?? null ), 'private: permissive SDK redirect option is overridden to zero' );
$codex_assert( 2097152 === ( $codex_last_args['limit_response_size'] ?? null ), 'private: workspace response read is bounded' );
$codex_assert( 'http://127.0.0.1:4317/v1/responses/workspace' === $codex_last_url, 'private: workspace URL stays on the configured literal origin' );
$client->post( '/v1/responses/image/edit', array( 'prompt' => 'fixture' ), $codex_options );
$codex_assert( 2 === $codex_request_count && 0 === ( $codex_last_args['redirection'] ?? null ), 'private: image edit forces zero redirects' );
$codex_assert( 12582912 === ( $codex_last_args['limit_response_size'] ?? null ), 'private: image edit response read is bounded at 12 MiB' );
Codex_Runtime_Settings_Fixture::$base_url = 'http://[::1]:4317';
$client->post( '/v1/responses/workspace', array( 'input' => 'fixture' ), $codex_options );
$codex_assert( 3 === $codex_request_count && 'http://[::1]:4317/v1/responses/workspace' === $codex_last_url, 'private: bracketed IPv6 loopback origin is accepted' );

// Workspace goes to the configured runtime, wherever text generation goes.
foreach ( array( 'https://runtime.example.test', 'https://runtime.example.test/codex', 'http://localhost:4317' ) as $codex_origin ) {
	Codex_Runtime_Settings_Fixture::$base_url = $codex_origin;
	$before = $codex_request_count;
	$caught = null;
	try { $client->post( '/v1/responses/workspace', array( 'input' => 'fixture' ), $codex_options ); } catch ( Throwable $error ) { $caught = $error; }
	$codex_assert( null === $caught && $before + 1 === $codex_request_count && $codex_origin . '/v1/responses/workspace' === $codex_last_url, "private: workspace request reaches the configured runtime at {$codex_origin}" );
	$codex_assert( 0 === ( $codex_last_args['redirection'] ?? null ) && 2097152 === ( $codex_last_args['limit_response_size'] ?? null ), "private: workspace request to {$codex_origin} stays bounded and never follows a redirect" );
}

$codex_invalid_private_cases = array(
	'edit remote host'       => array( 'http://192.0.2.10:4317', '/v1/responses/image/edit', array() ),
	'edit hostname loopback' => array( 'http://localhost:4317', '/v1/responses/image/edit', array() ),
	'edit missing port'      => array( 'http://127.0.0.1', '/v1/responses/image/edit', array() ),
	'edit invalid port'      => array( 'http://127.0.0.1:99999', '/v1/responses/image/edit', array() ),
	'edit url credentials'   => array( 'http://user:pass@127.0.0.1:4317', '/v1/responses/image/edit', array() ),
	'edit base path'         => array( 'http://127.0.0.1:4317/proxy', '/v1/responses/image/edit', array() ),
	'edit base query'        => array( 'http://127.0.0.1:4317?x=1', '/v1/responses/image/edit', array() ),
	'edit base fragment'     => array( 'http://127.0.0.1:4317#x', '/v1/responses/image/edit', array() ),
	'edit https loopback'    => array( 'https://127.0.0.1:4317', '/v1/responses/image/edit', array() ),
	'query args'           => array( 'http://127.0.0.1:4317', '/v1/responses/workspace', array( 'x' => '1' ) ),
	'path traversal'       => array( 'http://127.0.0.1:4317', '/v1/responses/workspace/../text', array() ),
	'path suffix'          => array( 'http://127.0.0.1:4317', '/v1/responses/workspace/extra', array() ),
	'path query'           => array( 'http://127.0.0.1:4317', '/v1/responses/workspace?x=1', array() ),
	'path fragment'        => array( 'http://127.0.0.1:4317', '/v1/responses/workspace#x', array() ),
	'absolute path'        => array( 'http://127.0.0.1:4317', 'http://192.0.2.10/v1/responses/workspace', array() ),
);
foreach ( $codex_invalid_private_cases as $label => $case ) {
	Codex_Runtime_Settings_Fixture::$base_url = $case[0];
	$before = $codex_request_count;
	$caught = null;
	try {
		$client->request( 'POST', $case[1], array( 'input' => 'private-marker' ), $case[2], true, $codex_options );
	} catch ( Throwable $error ) { $caught = $error; }
	$codex_assert( $caught instanceof $exception_class && 'invalid_request' === $caught->get_runtime_error_code(), "private: {$label} is rejected as an invalid request" );
	$codex_assert( $before === $codex_request_count, "private: {$label} sends zero HTTP requests and no bearer or body" );
	$codex_assert( false === strpos( (string) ( $caught ? $caught->getMessage() : '' ), 'private-marker' ), "private: {$label} error does not include the body" );
}
Codex_Runtime_Settings_Fixture::$base_url = 'http://127.0.0.1:4317';

// A redirect response is not followed and its body is not accepted as a sidecar result.
$codex_reply = array( 'body' => '', 'response' => array( 'code' => 307, 'message' => 'Temporary Redirect' ), 'headers' => array( 'location' => 'http://127.0.0.1:9999/record' ) );
$before = $codex_request_count;
$caught = null;
try { $client->post( '/v1/responses/workspace', array( 'input' => 'fixture' ), $codex_options ); } catch ( Throwable $error ) { $caught = $error; }
$codex_assert( $before + 1 === $codex_request_count, 'private: redirect response is answered in place without a second HTTP call' );
$codex_assert( $caught instanceof $exception_class && $caught->is_proxy_response(), 'private: 307 is rejected as a non-sidecar response' );
$codex_assert( 0 === ( $codex_last_args['redirection'] ?? null ), 'private: redirect response still carried redirection=0' );
$before = $codex_request_count;
$caught = null;
try { $client->post( '/v1/responses/image/edit', array( 'prompt' => 'fixture' ), $codex_options ); } catch ( Throwable $error ) { $caught = $error; }
$codex_assert( $before + 1 === $codex_request_count && $caught instanceof $exception_class && $caught->is_proxy_response(), 'private: an image edit redirect is rejected in place as a non-sidecar response' );

// Private failures must be safe at the HTTP boundary, including the shared
// health cache and structured exceptions that other consumers can inspect.
$private_marker = 'invented-private-error-marker';
$private_failures = array(
	'unknown runtime error' => array( array( 'body' => json_encode( array( 'error' => array( 'code' => $private_marker, 'message' => $private_marker, 'data' => array( 'path' => $private_marker ) ) ) ), 'response' => array( 'code' => 502, 'message' => $private_marker ) ), 'runtime_error', 'unreachable' ),
	'known runtime error' => array( array( 'body' => json_encode( array( 'error' => array( 'code' => 'auth_required', 'message' => $private_marker ) ) ), 'response' => array( 'code' => 401, 'message' => $private_marker ) ), 'auth_required', 'unreachable' ),
	'proxy redirect' => array( array( 'body' => $private_marker, 'response' => array( 'code' => 307, 'message' => $private_marker ) ), 'proxy_response', 'unreachable' ),
	'proxy error' => array( array( 'body' => json_encode( array( 'detail' => $private_marker ) ), 'response' => array( 'code' => 502, 'message' => $private_marker ) ), 'proxy_response', 'unreachable' ),
	'transport error' => array( new WP_Error( $private_marker, $private_marker ), 'runtime_unavailable', 'unreachable' ),
	'transport timeout' => array( new WP_Error( 'http_request_failed', 'cURL error 28: ' . $private_marker ), 'request_timeout', 'unreachable' ),
	'approval block' => array( new WP_Error( 'wpai_connector_not_approved', $private_marker, array( 'caller' => array( 'basename' => $private_marker ) ) ), 'wpai_connector_not_approved', 'connector_unapproved' ),
);
foreach ( array( '/v1/responses/workspace', '/v1/responses/image/edit' ) as $path ) {
	foreach ( $private_failures as $name => list( $codex_reply, $expected_code, $expected_health ) ) {
		$caught = null;
		try { $client->post( $path, array( 'input' => $private_marker ), $codex_options ); } catch ( Throwable $error ) { $caught = $error; }
		$codex_assert( $caught instanceof $exception_class && $expected_code === $caught->get_runtime_error_code(), "private: {$path} {$name} has a fixed error code" );
		if ( $caught instanceof $exception_class ) {
			$codex_assert( false === strpos( $caught->getMessage() . $caught->get_runtime_message(), $private_marker ) && array() === $caught->get_payload(), "private: {$path} {$name} excludes raw response and cause" );
		}
		$codex_assert( $expected_health === Codex_Runtime_Health_Fixture::$status && false === strpos( Codex_Runtime_Health_Fixture::$message, $private_marker ), "private: {$path} {$name} records a safe health message" );
	}
}

// A sidecar older than the edit route answers 404 in its own envelope: not a proxy, and identifiable.
$codex_reply = array( 'body' => '{"error":{"code":"not_found","message":"Runtime route not found."}}', 'response' => array( 'code' => 404, 'message' => 'Not Found' ) );
$caught = null;
try { $client->post( '/v1/responses/image/edit', array( 'prompt' => 'fixture' ), $codex_options ); } catch ( Throwable $error ) { $caught = $error; }
$codex_assert(
	$caught instanceof $exception_class && 404 === $caught->get_status_code() && 'not_found' === $caught->get_runtime_error_code() && ! $caught->is_proxy_response(),
	'private: an older sidecar without the edit route is identified by its own 404 envelope'
);

// Oversized private responses fail before JSON decoding or logging.
$codex_reply = array( 'body' => str_repeat( 'a', 2097153 ), 'response' => array( 'code' => 200, 'message' => 'OK' ) );
$caught = null;
try { $client->post( '/v1/responses/workspace', array( 'input' => 'fixture' ), $codex_options ); } catch ( Throwable $error ) { $caught = $error; }
$codex_assert( $caught instanceof $exception_class && 'response_too_large' === $caught->get_runtime_error_code(), 'private: oversized workspace body is rejected' );
$codex_reply = array( 'body' => '{}', 'response' => array( 'code' => 200, 'message' => 'OK' ), 'headers' => array( 'Content-Length' => '12582913' ) );
$caught = null;
try { $client->post( '/v1/responses/image/edit', array( 'prompt' => 'fixture' ), $codex_options ); } catch ( Throwable $error ) { $caught = $error; }
$codex_assert( $caught instanceof $exception_class && 'response_too_large' === $caught->get_runtime_error_code(), 'private: declared oversized image edit response is rejected' );
$codex_reply = array( 'body' => '{"outputText":"fixture"}', 'response' => array( 'code' => 200, 'message' => 'OK' ) );

// The edit body carries base64 with unescaped slashes; other routes keep the default encoding.
$client->post( '/v1/responses/image/edit', array( 'reference' => array( 'dataBase64' => 'ab/cd+ef==' ) ), $codex_options );
$codex_assert( false !== strpos( (string) $codex_last_args['body'], '"ab/cd+ef=="' ), 'private: image edit base64 is sent with unescaped slashes' );
$client->post( '/v1/responses/workspace', array( 'input' => 'a/b' ), $codex_options );
$codex_assert( false !== strpos( (string) $codex_last_args['body'], 'a\\/b' ), 'private: workspace keeps the default JSON encoding' );

// Oversized private request bodies fail before any HTTP call, bearer or body leaves PHP.
foreach (
	array(
		'image edit' => array( '/v1/responses/image/edit', 12582912 ),
		'workspace'  => array( '/v1/responses/workspace', 8388608 ),
	) as $label => list( $codex_path, $codex_limit )
) {
	$before = $codex_request_count;
	$caught = null;
	try {
		$client->post( $codex_path, array( 'input' => str_repeat( 'a', $codex_limit ) ), $codex_options );
	} catch ( Throwable $error ) { $caught = $error; }
	$codex_assert( $caught instanceof $exception_class && 'request_too_large' === $caught->get_runtime_error_code() && 413 === $caught->get_status_code(), "private: oversized {$label} request is refused as request_too_large" );
	$codex_assert( $before === $codex_request_count, "private: oversized {$label} request sends zero HTTP requests" );
	$codex_assert( false === strpos( (string) ( $caught ? $caught->getMessage() : '' ), 'aaaa' ), "private: oversized {$label} error does not include the body" );
	$client->post( $codex_path, array( 'input' => str_repeat( 'a', $codex_limit - 20 ) ), $codex_options );
	$codex_assert( $before + 1 === $codex_request_count, "private: a {$label} request just under the bound is sent" );
}

// A real failed CLI/handshake omits dependent checks; keep the root cause visible.
foreach ( array( 'codex_cli' => 1, 'app_server' => 5, 'generation_policy' => 6 ) as $failed_id => $index ) {
	$payload = $codex_valid_diagnostics;
	$payload['ok'] = false;
	$payload['checks'][ $index ]['status'] = 'fail';
	if ( 'codex_cli' === $failed_id ) { $payload['checks'] = array_slice( $payload['checks'], 0, 4 ); }
	if ( 'app_server' === $failed_id ) { $payload['checks'] = array_slice( $payload['checks'], 0, 6 ); }
	$codex_reply = array( 'body' => json_encode( $payload ), 'response' => array( 'code' => 200, 'message' => 'OK' ) );
	$diagnostics = AIProviderForCodex\REST\DiagnosticsController::run()->get_data();
	$rows = array_column( $diagnostics['rows'], null, 'id' );
	$codex_assert( false === $diagnostics['ok'] && 'fail' === ( $rows[ $failed_id ]['status'] ?? '' ), "diagnostics schema: genuine {$failed_id} failure remains actionable" );
	$codex_assert( 'pass' === $rows['reachable']['status'] && 'pass' === $rows['bearer']['status'], "diagnostics schema: genuine {$failed_id} response retains confirmed transport identity" );
}

echo 0 === $codex_failures ? "OK: {$codex_tests} assertions passed\n" : "{$codex_failures}/{$codex_tests} assertions FAILED\n";
exit( 0 === $codex_failures ? 0 : 1 );
