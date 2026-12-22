<?php
/**
 * Offline regressions for the provider's PHP AI Client contracts.
 *
 * Run: php scripts/test-sdk-contracts.php
 * Optional CODEX_SDK_TEST_ROOT selects an isolated SDK source tree; the default
 * is vendor/wordpress/php-ai-client. CODEX_SDK_TEST_VENDOR_AUTOLOAD may select a
 * dependency autoloader without replacing this checkout's SDK or provider code.
 * WordPress persistence and HTTP are inert fixtures; models, SDK DTOs, request
 * builders, Runtime Client, and ResponseMapper are the real implementations.
 *
 * @package AIProviderForCodex
 */

declare( strict_types=1 );

namespace AIProviderForCodex\Auth {

	final class ConnectionRepository {
		public static function get_for_user( int $user_id ): ?array {
			return [ 'id' => 1, 'connection_id' => 'fixture', 'status' => 'linked' ];
		}
		public static function is_expired( array $connection ): bool {
			return false;
		}
	}
	final class ConnectionService {
		public static function invalidate_local_connection( int $user_id, ?callable $still_current = null ): void {
			if ( null === $still_current || $still_current() ) {
				$GLOBALS['codex_sdk_invalidated'][] = $user_id;
			}
		}
	}
}

namespace AIProviderForCodex\Provider {

	// Verified workflow evidence is a fixture here; the real reader has its own
	// regression group in scripts/qualification/workflows.php.
	final class WorkflowCapabilities {
		public static $image_editing = false;
		public static $revision = 'opaque-fixture-revision';
		public static function for_user( int $user_id, ?int $now = null ): array {
			return [
				'valid'           => true,
				'sessionRevision' => self::$revision,
				'text'            => [],
				'imageEditing'    => self::$image_editing,
				'imageModel'      => self::$image_editing ? 'codex-image' : null,
			];
		}
		public static function is_valid( array $capabilities ): bool {
			return true === ( $capabilities['valid'] ?? false );
		}
		public static function image_editing_supported( int $user_id ): bool {
			return self::$image_editing;
		}
		public static function matches_image_edit( int $user_id, string $revision ): bool {
			return self::$image_editing && hash_equals( self::$revision, $revision );
		}
		public static function refresh_authorization_state( int $user_id ): void {}
		public static function matches_connection( int $user_id, string $connection_id, string $revision, int $row_id ): bool {
			return 1 === $row_id && 'fixture' === $connection_id && hash_equals( self::$revision, $revision );
		}
	}

	final class ModelCatalogState {
		public const IMAGE_MODEL_ID = 'codex-image';
		public static $image_available = true;
		public static function get_effective_catalog( ?int $user_id = null ): array {
			return [
				'models'          => [
					[ 'id' => 'gpt-6.1-sol', 'label' => 'Fixture Text', 'kind' => 'text' ],
					[ 'id' => 'codex-image', 'label' => 'Fixture Image', 'kind' => 'image' ],
				],
				'model_ids'       => [ 'gpt-6.1-sol', 'codex-image' ],
				'text_model_ids'  => [ 'gpt-6.1-sol' ],
				'image_model_ids' => self::$image_available ? [ 'codex-image' ] : [],
			];
		}
	}
}

namespace AIProviderForCodex\Runtime {

	final class Settings {
		public static $image_editing_enabled = true;
		public static function get_base_url(): string { return 'http://127.0.0.1:4317'; }
		public static function get_bearer_token(): string { return 'inert-fixture'; }
		public static function has_required_configuration(): bool { return true; }
		public static function is_image_editing_enabled(): bool { return self::$image_editing_enabled; }
		public static function is_workspace_enabled(): bool { return false; }
	}
	final class HealthMonitor {
		public static function is_available(): bool { return true; }
		public static function record_success(): void {}
		public static function record_failure( string $message ): void {}
		public static function record_connector_unapproved( string $message ): void {}
	}
}

namespace AIProviderForCodex\Logging {

	final class RequestLogWriter {
		public static function build_entry( array $entry ): array { return $entry; }
		public static function build_private_entry( array $entry ): array { return [ 'private' => true ] + $entry; }
		public static function record( array $entry ): bool {
			$GLOBALS['codex_sdk_logs'][] = $entry;
			return true;
		}
	}
}

namespace WordPress\AI {
	// Consumer fixtures mirror AI 1.4's public helpers; the hooks, provider, SDK
	// request options and image transport below exercise the production code.
	function get_preferred_image_models(): array {
		return (array) \apply_filters( 'wpai_preferred_image_models', [ [ 'google', 'fixture-image' ] ] );
	}
	function get_feature_developer_model_config( string $feature_id ): array {
		return $GLOBALS['codex_sdk_developer_config'][ $feature_id ] ?? [ 'provider' => '', 'model' => '' ];
	}
	function get_default_request_timeout( string $feature_id, int $timeout = 30 ): int {
		return (int) \apply_filters( 'wpai_default_request_timeout', $timeout, $feature_id );
	}
}

namespace {

	use AIProviderForCodex\Models\CodexImageGenerationModel;
	use AIProviderForCodex\Provider\CodexProvider;
	use AIProviderForCodex\Provider\WorkflowCapabilities;
	use WordPress\AiClient\AiClient;
	use WordPress\AiClient\Files\DTO\File;
	use WordPress\AiClient\Messages\DTO\MessagePart;
	use WordPress\AiClient\Messages\DTO\ModelMessage;
	use WordPress\AiClient\Messages\DTO\UserMessage;
	use WordPress\AiClient\Providers\Http\DTO\RequestOptions;
	use WordPress\AiClient\Providers\Models\DTO\ModelConfig;
	use WordPress\AiClient\Tools\DTO\FunctionResponse;

	// Valid 2x2 references (A, B) and edit output (C), shared with test-image-edit.php.
	const CODEX_PNG_A = 'iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAYAAABytg0kAAAAF0lEQVR4nAXBAQEAAACCIKb33EBMQlUOQdcIeSY7ddsAAAAASUVORK5CYII=';
	const CODEX_PNG_B = 'iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAYAAABytg0kAAAAGklEQVR4nGPgEpE7wdDw/z8jQ8P//wwMDAwAOBcGAvblkqEAAAAASUVORK5CYII=';
	const CODEX_PNG_C = 'iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAFklEQVR4nGPkUbJgYGBgYmBg2OP0CwAIeAJieHFEfQAAAABJRU5ErkJggg==';

	define( 'ABSPATH', __DIR__ . '/' );
	define( 'WP_PLUGIN_DIR', dirname( __DIR__, 2 ) );
	define( 'AIProviderForCodex\\PLUGIN_FILE', dirname( __DIR__ ) . '/scriptorium-ai-provider-for-codex.php' );
	define( 'AIProviderForCodex\\SLUG', 'scriptorium-ai-provider-for-codex' );

	function __( string $text, string $domain = '' ): string { return $text; }
	function esc_html__( string $text, string $domain = '' ): string { return $text; }
	function esc_html( string $text ): string { return $text; }
	function admin_url( string $path = '' ): string { return 'https://example.invalid/wp-admin/' . $path; }
	function plugin_basename( string $path ): string { return 'scriptorium-ai-provider-for-codex/scriptorium-ai-provider-for-codex.php'; }
	function get_current_user_id(): int { return 123; }
	function get_bloginfo( string $show ): string { return $GLOBALS['codex_wp_version'] ?? '7.2'; }
	function current_user_can( string $capability ): bool { return true; }
	class WP_Ability {
		public function check_permissions( array $input ): bool { return current_user_can( 'upload_files' ); }
	}
	function wp_get_ability( string $name ): ?WP_Ability { return 'ai/image-generation' === $name ? new WP_Ability() : null; }
	function wp_generate_uuid4(): string { return '00000000-0000-4000-a000-000000000000'; }
	function wp_json_encode( $value, int $flags = 0, int $depth = 512 ) { return json_encode( $value, $flags, $depth ); }
	function add_filter( string $tag, $callback, int $priority = 10, int $accepted_args = 1 ): bool {
		$GLOBALS['codex_sdk_filters'][ $tag ][ $priority ][] = [ $callback, $accepted_args ];
		return true;
	}
	function add_action( string $tag, $callback, int $priority = 10, int $accepted_args = 1 ): bool { return true; }
	function remove_filter( string $tag, $callback, int $priority = 10 ): bool {
		foreach ( $GLOBALS['codex_sdk_filters'][ $tag ][ $priority ] ?? [] as $index => $entry ) {
			if ( $callback === $entry[0] ) { unset( $GLOBALS['codex_sdk_filters'][ $tag ][ $priority ][ $index ] ); }
		}
		return true;
	}
	function apply_filters( string $tag, $value, ...$args ) {
		$filters = $GLOBALS['codex_sdk_filters'][ $tag ] ?? [];
		ksort( $filters );
		foreach ( $filters as $callbacks ) {
			foreach ( $callbacks as $entry ) { $value = call_user_func_array( $entry[0], array_slice( [ $value, ...$args ], 0, $entry[1] ) ); }
		}
		return $value;
	}
	function sanitize_key( string $text ): string { return strtolower( (string) preg_replace( '/[^a-zA-Z0-9_\-]/', '', $text ) ); }
	function sanitize_text_field( string $text ): string { return $text; }
	function wp_parse_url( string $url, int $component = -1 ) { return parse_url( $url, $component ); }
	class WP_Error {
		private $code;
		private $message;
		private $data;
		public function __construct( $code = '', $message = '', $data = '' ) {
			$this->code    = $code;
			$this->message = $message;
			$this->data    = $data;
		}
		public function get_error_code() { return $this->code; }
		public function get_error_message() { return $this->message; }
		public function get_error_data() { return $this->data; }
	}
	function is_wp_error( $value ): bool { return $value instanceof WP_Error; }
	function wp_remote_retrieve_response_code( array $response ): int { return $response['response']['code']; }
	function wp_remote_retrieve_body( array $response ): string { return $response['body']; }
	function wp_remote_retrieve_response_message( array $response ): string { return $response['response']['message']; }

	$GLOBALS['codex_sdk_http_captures'] = [];
	$GLOBALS['codex_sdk_usage']         = [ 'inputTokens' => 20, 'outputTokens' => 10, 'reasoningOutputTokens' => 3 ];

	function wp_remote_request( string $url, array $args ): array {
		$body = json_decode( (string) ( $args['body'] ?? '' ), true );
		$GLOBALS['codex_sdk_http_captures'][] = [ 'url' => $url, 'args' => $args, 'body' => $body ];
		if ( '/v1/responses/image/edit' === substr( $url, -24 ) ) {
			$error = $GLOBALS['codex_sdk_edit_error'] ?? null;
			if ( is_array( $error ) ) {
				return [
					'response' => [ 'code' => $error[0], 'message' => 'Fixture' ],
					'body'     => json_encode( [ 'error' => [ 'code' => $error[1], 'message' => 'PRIVATE-SIDECAR-MARKER ' . $error[1] ] ] ),
				];
			}
			// The default carries private fields the mapper must drop.
			$payload = [
				'account'         => [ 'email' => 'PRIVATE-ACCOUNT@example.invalid' ],
				'artifacts'       => [ 'savedPath' => '/PRIVATE/generated_images/x.png' ],
				'authStored'      => true,
				'contractVersion' => 1,
				'finishReason'    => 'stop',
				'imageBase64'     => CODEX_PNG_C,
				'imageCount'      => 1,
				'mimeType'        => 'image/png',
				'model'           => 'codex-image',
				'operation'       => 'edit',
				'rateLimits'      => [ 'primary' => [ 'usedPercent' => 1 ] ],
				'requestId'       => $body['requestId'] ?? '',
				'revisedPrompt'   => 'PRIVATE-REVISED-PROMPT',
				'savedPath'       => '/PRIVATE/saved.png',
				'sourceSha256'    => $body['reference']['sha256'] ?? '',
				'usage'           => $GLOBALS['codex_sdk_usage'],
			];
			if ( isset( $GLOBALS['codex_sdk_edit_mutator'] ) ) {
				$payload = ( $GLOBALS['codex_sdk_edit_mutator'] )( $payload );
			}
			return [ 'response' => [ 'code' => 200, 'message' => 'OK' ], 'body' => json_encode( $payload, JSON_UNESCAPED_SLASHES ) ];
		}
		$payload = [ 'requestId' => 'fixture', 'usage' => $GLOBALS['codex_sdk_usage'], 'finishReason' => 'stop' ];
		if ( '/v1/responses/image' === substr( $url, -19 ) ) {
			$payload['imageBase64'] = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Y9Zl1kAAAAASUVORK5CYII=';
			$payload['mimeType']    = 'image/png';
		} else {
			$payload['outputText'] = $GLOBALS['codex_sdk_text_output'] ?? ( isset( $body['responseFormat'] ) ? '{"answer":"fixture"}' : 'fixture text' );
		}
		return [ 'response' => [ 'code' => 200, 'message' => 'OK' ], 'body' => json_encode( $payload ) ];
	}

	$codex_plugin_root = dirname( __DIR__ );
	$codex_vendor_autoload = getenv( 'CODEX_SDK_TEST_VENDOR_AUTOLOAD' ) ?: $codex_plugin_root . '/vendor/autoload.php';
	$codex_sdk_root = getenv( 'CODEX_SDK_TEST_ROOT' ) ?: dirname( $codex_vendor_autoload ) . '/wordpress/php-ai-client';
	if ( ! is_file( $codex_vendor_autoload ) || ! is_file( $codex_sdk_root . '/src/AiClient.php' ) ) {
		fwrite( STDERR, "Install development dependencies or select the SDK fixture with CODEX_SDK_TEST_ROOT and CODEX_SDK_TEST_VENDOR_AUTOLOAD.\n" );
		exit( 1 );
	}
	require $codex_vendor_autoload;
	// Prepend both namespaces so an external dependency autoloader cannot load an
	// older provider checkout or an unintended SDK version.
	spl_autoload_register(
		static function ( string $class ) use ( $codex_sdk_root, $codex_plugin_root ): void {
			foreach ( [ 'WordPress\\AiClient\\' => $codex_sdk_root . '/src/', 'AIProviderForCodex\\' => $codex_plugin_root . '/src/' ] as $prefix => $directory ) {
				if ( 0 === strpos( $class, $prefix ) ) {
					$file = $directory . str_replace( '\\', '/', substr( $class, strlen( $prefix ) ) ) . '.php';
					if ( is_file( $file ) ) { require $file; }
					return;
				}
			}
		},
		true,
		true
	);
	require_once $codex_sdk_root . '/src/polyfills.php';

	$codex_checks   = 0;
	$codex_failures = 0;
	function codex_assert( bool $condition, string $message ): void {
		++$GLOBALS['codex_checks'];
		if ( ! $condition ) { throw new \RuntimeException( $message ); }
	}
	function codex_case( string $name, callable $test ): void {
		try {
			$test();
			echo "PASS: {$name}\n";
		} catch ( \Throwable $exception ) {
			++$GLOBALS['codex_failures'];
			fwrite( STDERR, "FAIL: {$name}: {$exception->getMessage()}\n" );
		}
	}
	function codex_capture(): array {
		return end( $GLOBALS['codex_sdk_http_captures'] );
	}
	function codex_rejects_before_http( callable $call, string $message_fragment ): void {
		$before = count( $GLOBALS['codex_sdk_http_captures'] );
		$error = null;
		try { $call(); } catch ( \RuntimeException $exception ) { $error = $exception; }
		codex_assert( null !== $error && false !== stripos( $error->getMessage(), $message_fragment ), 'expected explicit ' . $message_fragment . ' error' );
		codex_assert( $before === count( $GLOBALS['codex_sdk_http_captures'] ), 'invalid request reached HTTP' );
	}
	function codex_throws_before_http( callable $call, string $message_fragment ): void {
		$before = count( $GLOBALS['codex_sdk_http_captures'] );
		$error  = null;
		try { $call(); } catch ( \Throwable $exception ) { $error = $exception; }
		codex_assert( null !== $error, 'expected an error containing "' . $message_fragment . '"' );
		codex_assert( false !== stripos( $error->getMessage(), $message_fragment ), 'expected "' . $message_fragment . '" but got: ' . $error->getMessage() );
		codex_assert( $before === count( $GLOBALS['codex_sdk_http_captures'] ), 'a refused request reached HTTP' );
	}
	// Model metadata directories are cached per request; capability fixtures
	// change mid-process here, so start a fresh directory after each change.
	function codex_reset_catalog(): void {
		$property = new \ReflectionProperty( \WordPress\AiClient\Providers\AbstractProvider::class, 'modelMetadataDirectoryCache' );
		if ( PHP_VERSION_ID < 80100 ) {
			$property->setAccessible( true );
		}
		$property->setValue( null, [] );
	}
	function codex_set_editing( bool $verified, bool $site_enabled = true ): void {
		WorkflowCapabilities::$image_editing = $verified;
		\AIProviderForCodex\Runtime\Settings::$image_editing_enabled = $site_enabled;
		codex_reset_catalog();
	}
	function codex_image_input_groups(): array {
		$metadata = CodexProvider::modelMetadataDirectory()->getModelMetadata( 'codex-image' );
		foreach ( $metadata->getSupportedOptions() as $option ) {
			if ( 'inputModalities' !== $option->getName()->value ) {
				continue;
			}
			$groups = [];
			foreach ( (array) $option->getSupportedValues() as $group ) {
				$names = array_map( static function ( $modality ): string { return $modality->value; }, $group );
				sort( $names );
				$groups[] = implode( '+', $names );
			}
			sort( $groups );
			return $groups;
		}
		return [];
	}
	function codex_image_model(): CodexImageGenerationModel {
		$model = AiClient::defaultRegistry()->getProviderModel( 'codex', 'codex-image' );
		codex_assert( $model instanceof CodexImageGenerationModel, 'codex-image did not resolve to the Codex image model' );
		return $model;
	}
	function codex_edit_prompt( string $data_base64, string $text = 'Add a tree' ): array {
		return [ new UserMessage( [ new MessagePart( $text ), new MessagePart( new File( 'data:image/png;base64,' . $data_base64 ) ) ] ) ];
	}
	function codex_guard( $input, string $ability = 'ai/image-generation', $prior = true ) {
		return \apply_filters( 'wp_ability_validate_input', $prior, $input, $ability );
	}
	// The AI plugin's builder is a WordPress core wrapper; this records the bound model.
	class WP_AI_Client_Prompt_Builder {
		public $model = null;
		public function using_model( $model ) {
			$this->model = $model;
			return $this;
		}
	}
	$GLOBALS['codex_sha_a']     = hash( 'sha256', (string) base64_decode( CODEX_PNG_A ) );
	$GLOBALS['codex_sha_b']     = hash( 'sha256', (string) base64_decode( CODEX_PNG_B ) );
	$GLOBALS['codex_corrupt_c'] = ( static function (): string {
		$bytes = (string) base64_decode( CODEX_PNG_C );
		$index = strlen( $bytes ) - 13; // Last byte of the IDAT checksum.
		$bytes[ $index ] = chr( ord( $bytes[ $index ] ) ^ 1 );
		return base64_encode( $bytes );
	} )();

	echo 'ENVIRONMENT ' . json_encode( [ 'phpVersion' => PHP_VERSION, 'sdkVersion' => AiClient::VERSION, 'sdkSource' => ( new \ReflectionClass( AiClient::class ) )->getFileName(), 'providerSource' => ( new \ReflectionClass( \AIProviderForCodex\Models\CodexTextGenerationModel::class ) )->getFileName() ] ) . "\n";
	$registry = AiClient::defaultRegistry();
	$registry->setHttpTransporter( new class implements \WordPress\AiClient\Providers\Http\Contracts\HttpTransporterInterface {
		public function send( \WordPress\AiClient\Providers\Http\DTO\Request $request, ?RequestOptions $options = null ): \WordPress\AiClient\Providers\Http\DTO\Response {
			throw new \LogicException( 'A localhost provider must not use the SDK HTTP transporter in these offline tests.' );
		}
	} );
	$registry->registerProvider( CodexProvider::class );
	( new \AIProviderForCodex\Plugin() )->init();

	codex_case( 'WordPress AI default image budget reaches Codex image HTTP', static function (): void {
		$options = new RequestOptions();
		$options->setTimeout( \WordPress\AI\get_default_request_timeout( 'image-generation', 90 ) );
		AiClient::prompt( 'fixture' )
			->usingModelPreference( ...\WordPress\AI\get_preferred_image_models() )
			->usingRequestOptions( $options )
			->generateImageResult();
		codex_assert( 360.0 === codex_capture()['args']['timeout'], 'WordPress AI default image budget still cuts off Codex at 90 seconds' );
	} );
	codex_case( 'unavailable Codex images retain the consuming feature timeout', static function (): void {
		\AIProviderForCodex\Provider\ModelCatalogState::$image_available = false;
		try {
			codex_assert( 90 === \WordPress\AI\get_default_request_timeout( 'image-generation', 90 ), 'user without Codex images acquired an extended timeout' );
		} finally { \AIProviderForCodex\Provider\ModelCatalogState::$image_available = true; }
	} );
	codex_case( 'another preferred image provider retains the consuming feature timeout', static function (): void {
		$prefer_other = static function ( array $models ): array { array_unshift( $models, [ 'openai', 'fixture-image' ] ); return $models; };
		add_filter( 'wpai_preferred_image_models', $prefer_other, 20 );
		try {
			codex_assert( 90 === \WordPress\AI\get_default_request_timeout( 'image-generation', 90 ), 'another preferred image provider acquired a Codex timeout' );
		} finally { remove_filter( 'wpai_preferred_image_models', $prefer_other, 20 ); }
	} );
	codex_case( 'custom feature budgets and other feature defaults remain unchanged', static function (): void {
		foreach ( [ 0, 30, 120, 180, 600 ] as $timeout ) {
			codex_assert( $timeout === \WordPress\AI\get_default_request_timeout( 'image-generation', $timeout ), 'custom image budget changed' );
		}
		codex_assert( 90 === \WordPress\AI\get_default_request_timeout( 'summarization', 90 ), 'text feature default changed' );
	} );
	codex_case( 'site policy can override the WordPress AI image default', static function (): void {
		foreach ( [ 60, 90, 600 ] as $budget ) {
			$site_timeout = static function ( int $timeout, string $feature ) use ( $budget ): int { return 'image-generation' === $feature ? $budget : $timeout; };
			add_filter( 'wpai_default_request_timeout', $site_timeout, 20, 2 );
			try {
				codex_assert( $budget === \WordPress\AI\get_default_request_timeout( 'image-generation', 90 ), 'site image timeout policy was ignored' );
			} finally { remove_filter( 'wpai_default_request_timeout', $site_timeout, 20 ); }
		}
	} );

	codex_case( 'plain text retains generation timeout without JSON constraints', static function (): void {
		$result = AiClient::prompt( 'fixture' )->usingProvider( 'codex' )->generateTextResult();
		$sent = codex_capture();
		codex_assert( 'fixture text' === $result->toText(), 'plain output changed' );
		codex_assert( ! isset( $sent['body']['responseFormat'] ), 'plain text acquired JSON constraints' );
		codex_assert( 360 === $sent['args']['timeout'], 'default generation timeout changed' );
	} );
	codex_case( 'JSON without a schema reaches the valid-JSON runtime mode', static function (): void {
		$prompt = AiClient::prompt( 'fixture' )->usingProvider( 'codex' )->asJsonResponse();
		codex_assert( $prompt->isSupportedForTextGeneration(), 'valid-JSON mode is absent from model metadata' );
		$result = $prompt->generateTextResult();
		codex_assert( [ 'type' => 'json_object' ] === ( codex_capture()['body']['responseFormat'] ?? null ), 'schema-less JSON mode was dropped' );
		codex_assert( '{"answer":"fixture"}' === $result->toText(), 'valid JSON response was not mapped' );
	} );
	codex_case( 'empty JSON schema uses valid-JSON mode rather than invalid schema', static function (): void {
		AiClient::prompt( 'fixture' )->usingProvider( 'codex' )->asJsonResponse( [] )->generateTextResult();
		codex_assert( [ 'type' => 'json_object' ] === ( codex_capture()['body']['responseFormat'] ?? null ), 'empty schema was dropped or sent as an invalid schema' );
	} );
	foreach ( [ '[]', '"fixture"', '42', 'false', 'null' ] as $json_text ) {
		codex_case( 'schema-less JSON accepts valid value ' . $json_text, static function () use ( $json_text ): void {
			$GLOBALS['codex_sdk_text_output'] = $json_text;
			try {
				$result = AiClient::prompt( 'fixture' )->usingProvider( 'codex' )->asJsonResponse()->generateTextResult();
				codex_assert( $json_text === $result->toText(), 'valid JSON value changed' );
			} finally { unset( $GLOBALS['codex_sdk_text_output'] ); }
		} );
	}
	codex_case( 'JSON request rejects plaintext returned by the runtime', static function (): void {
		$GLOBALS['codex_sdk_text_output'] = 'invalid JSON fixture';
		$error = null;
		try {
			AiClient::prompt( 'fixture' )->usingProvider( 'codex' )->asJsonResponse()->generateTextResult();
		} catch ( \RuntimeException $exception ) {
			$error = $exception;
		} finally { unset( $GLOBALS['codex_sdk_text_output'] ); }
		codex_assert( null !== $error && false !== stripos( $error->getMessage(), 'valid JSON' ), 'plaintext was accepted as a JSON result' );
	} );
	codex_case( 'explicit JSON schema reaches the runtime unchanged', static function (): void {
		$schema = [ 'type' => 'object', 'properties' => [ 'answer' => [ 'type' => 'string' ] ], 'required' => [ 'answer' ], 'additionalProperties' => false ];
		$result = AiClient::prompt( 'fixture' )->usingProvider( 'codex' )->asJsonResponse( $schema )->generateTextResult();
		codex_assert( [ 'type' => 'json_schema', 'schema' => $schema ] === codex_capture()['body']['responseFormat'], 'JSON schema was changed or lost' );
		codex_assert( '{"answer":"fixture"}' === $result->toText(), 'schema-constrained response was not returned' );
	} );
	// Codex asks OpenAI for strict output, which refuses any object that does not
	// say it is closed. WordPress AI 1.6.0 sends this shape for content gaps.
	codex_case( 'JSON schema objects left open by the caller are closed', static function (): void {
		$item   = [ 'type' => 'object', 'properties' => [ 'title' => [ 'type' => 'string' ], 'outline' => [ 'type' => 'string' ] ], 'required' => [ 'title', 'outline' ] ];
		$schema = [ 'type' => 'object', 'properties' => [ 'suggestions' => [ 'type' => 'array', 'items' => $item ] ], 'required' => [ 'suggestions' ] ];
		$closed = $schema + [ 'additionalProperties' => false ];
		$closed['properties']['suggestions']['items'] = $item + [ 'additionalProperties' => false ];
		AiClient::prompt( 'fixture' )->usingProvider( 'codex' )->asJsonResponse( $schema )->generateTextResult();
		codex_assert( $closed === codex_capture()['body']['responseFormat']['schema'], 'an open object reached the runtime, or something else changed' );
	} );
	codex_case( 'nested JSON schema objects are closed wherever they appear', static function (): void {
		$build = static function ( array $object ): array {
			return [
				'type'                 => 'object',
				'properties'           => [
					'list'       => [ 'type' => 'array', 'items' => $object ],
					'choice'     => [ 'anyOf' => [ $object, [ 'type' => 'null' ] ] ],
					// Properties may share a keyword's name.
					'properties' => $object,
					'items'      => [ 'type' => 'string' ],
				],
				'required'             => [ 'list', 'choice', 'properties', 'items' ],
				'additionalProperties' => false,
				'$defs'                => [ 'named' => $object ],
				'definitions'          => [ 'older' => $object ],
			];
		};
		$open = [ 'type' => 'object', 'properties' => [ 'a' => [ 'type' => 'string' ] ], 'required' => [ 'a' ] ];
		AiClient::prompt( 'fixture' )->usingProvider( 'codex' )->asJsonResponse( $build( $open ) )->generateTextResult();
		codex_assert( $build( $open + [ 'additionalProperties' => false ] ) === codex_capture()['body']['responseFormat']['schema'], 'a nested object was missed or something else changed' );
	} );
	codex_case( 'closing JSON schema objects keeps the choices the caller made', static function (): void {
		$schema = [
			'type'                 => 'object',
			'properties'           => [
				'any'   => [ 'type' => 'object' ],
				'extra' => [ 'type' => 'object', 'properties' => [ 'a' => [ 'type' => 'string' ] ], 'additionalProperties' => true ],
			],
			'additionalProperties' => [ 'type' => 'string' ],
		];
		AiClient::prompt( 'fixture' )->usingProvider( 'codex' )->asJsonResponse( $schema )->generateTextResult();
		codex_assert( $schema === codex_capture()['body']['responseFormat']['schema'], 'an explicit choice or a free-form object was changed' );
	} );
	foreach ( [ 'max', 'ultra' ] as $effort ) {
		codex_case( 'advertised ' . $effort . ' reasoning effort reaches runtime', static function () use ( $effort ): void {
			$config = new ModelConfig();
			$config->setCustomOptions( [ 'reasoningEffort' => $effort ] );
			AiClient::prompt( 'fixture' )->usingProvider( 'codex' )->usingModelConfig( $config )->generateTextResult();
			codex_assert( $effort === ( codex_capture()['body']['reasoningEffort'] ?? null ), 'advertised effort was silently dropped' );
		} );
	}
	codex_case( 'malformed reasoning effort is explicitly rejected before HTTP', static function (): void {
		$config = new ModelConfig();
		$config->setCustomOptions( [ 'reasoningEffort' => 'high!' ] );
		codex_rejects_before_http( static function () use ( $config ): void { AiClient::prompt( 'fixture' )->usingProvider( 'codex' )->usingModelConfig( $config )->generateTextResult(); }, 'reasoning effort' );
	} );
	foreach ( [ 'text', 'image' ] as $kind ) {
		codex_case( $kind . ' preserves a directly supplied 90-second SDK budget', static function () use ( $kind ): void {
			$options = new RequestOptions();
			$options->setTimeout( 90 );
			$prompt = AiClient::prompt( 'fixture' )->usingProvider( 'codex' )->usingRequestOptions( $options );
			if ( 'image' === $kind ) { $prompt->generateImageResult(); } else { $prompt->generateTextResult(); }
			codex_assert( 90.0 === codex_capture()['args']['timeout'], 'explicit caller budget was extended' );
		} );
		codex_case( $kind . ' preserves SDK timeout precision and zero redirects', static function () use ( $kind ): void {
			$options = new RequestOptions();
			$options->setTimeout( 4.5 );
			$options->setMaxRedirects( 0 );
			$prompt = AiClient::prompt( 'fixture' )->usingProvider( 'codex' )->usingRequestOptions( $options );
			if ( 'image' === $kind ) { $prompt->generateImageResult(); } else { $prompt->generateTextResult(); }
			codex_assert( 4.5 === codex_capture()['args']['timeout'], 'SDK timeout was ignored or rounded' );
			codex_assert( 0 === ( codex_capture()['args']['redirection'] ?? null ), 'SDK zero redirect limit was ignored' );
		} );
		codex_case( $kind . ' preserves explicit zero timeout and positive redirect count', static function () use ( $kind ): void {
			$options = new RequestOptions();
			$options->setTimeout( 0.0 );
			$options->setMaxRedirects( 2 );
			$prompt = AiClient::prompt( 'fixture' )->usingProvider( 'codex' )->usingRequestOptions( $options );
			if ( 'image' === $kind ) { $prompt->generateImageResult(); } else { $prompt->generateTextResult(); }
			codex_assert( 0.0 === codex_capture()['args']['timeout'], 'explicit zero timeout was replaced' );
			codex_assert( 2 === ( codex_capture()['args']['redirection'] ?? null ), 'redirect limit changed' );
		} );
		codex_case( $kind . ' unset SDK options retain provider defaults', static function () use ( $kind ): void {
			$prompt = AiClient::prompt( 'fixture' )->usingProvider( 'codex' )->usingRequestOptions( new RequestOptions() );
			if ( 'image' === $kind ) { $prompt->generateImageResult(); } else { $prompt->generateTextResult(); }
			codex_assert( 360 === codex_capture()['args']['timeout'], 'unset SDK timeout lost provider default' );
			codex_assert( ! isset( codex_capture()['args']['redirection'] ), 'unset SDK redirects changed WordPress default' );
		} );
		codex_case( $kind . ' reasoning tokens are detail without double-counted totals', static function () use ( $kind ): void {
			$GLOBALS['codex_sdk_usage'] = [ 'inputTokens' => 20, 'outputTokens' => 10, 'reasoningOutputTokens' => 3 ];
			$prompt = AiClient::prompt( 'fixture' )->usingProvider( 'codex' );
			$result = 'image' === $kind ? $prompt->generateImageResult() : $prompt->generateTextResult();
			$usage = $result->getTokenUsage();
			codex_assert( 3 === $usage->getThoughtTokens(), 'reasoning detail was discarded' );
			codex_assert( 20 === $usage->getPromptTokens() && 10 === $usage->getCompletionTokens() && 30 === $usage->getTotalTokens(), 'reasoning detail changed inclusive output/total counts' );
		} );
		codex_case( $kind . ' absent reasoning usage remains unknown', static function () use ( $kind ): void {
			$GLOBALS['codex_sdk_usage'] = [ 'inputTokens' => 20, 'outputTokens' => 10 ];
			$prompt = AiClient::prompt( 'fixture' )->usingProvider( 'codex' );
			$result = 'image' === $kind ? $prompt->generateImageResult() : $prompt->generateTextResult();
			codex_assert( null === $result->getTokenUsage()->getThoughtTokens(), 'absent reasoning detail became a fabricated count' );
		} );
		codex_case( $kind . ' explicit zero reasoning usage is retained', static function () use ( $kind ): void {
			$GLOBALS['codex_sdk_usage'] = [ 'inputTokens' => 20, 'outputTokens' => 10, 'reasoningOutputTokens' => 0 ];
			$prompt = AiClient::prompt( 'fixture' )->usingProvider( 'codex' );
			$result = 'image' === $kind ? $prompt->generateImageResult() : $prompt->generateTextResult();
			codex_assert( 0 === $result->getTokenUsage()->getThoughtTokens(), 'explicit zero reasoning detail was discarded' );
		} );
	}

	// --- I3: reference image edits --------------------------------------------
	codex_case( 'codex-image accepts a reference only with verified editing', static function (): void {
		try {
			codex_set_editing( false );
			codex_assert( [ 'text' ] === codex_image_input_groups(), 'unverified editing advertised a reference input' );
			codex_set_editing( true, false );
			codex_assert( [ 'text' ] === codex_image_input_groups(), 'the site image editing switch kept the reference input' );
			codex_set_editing( true );
			codex_assert( [ 'image+text', 'text' ] === codex_image_input_groups(), 'verified editing did not add the text and image input group' );
			$options = [];
			foreach ( CodexProvider::modelMetadataDirectory()->getModelMetadata( 'codex-image' )->getSupportedOptions() as $option ) {
				$options[ $option->getName()->value ] = $option->getSupportedValues();
			}
			codex_assert( 1 === count( $options['outputModalities'] ) && [ 'image' ] === array_map( static function ( $m ): string { return $m->value; }, $options['outputModalities'][0] ), 'image-only output changed' );
			codex_assert( [ 'inline' ] === array_map( static function ( $t ): string { return $t->value; }, $options['outputFileType'] ), 'inline image output changed' );
		} finally { codex_set_editing( false ); }
	} );
	codex_case( 'WordPress 7.0 registers the native image validation adapter only for the audited ability class', static function (): void {
		$GLOBALS['codex_wp_version'] = '7.0.7';
		$native = [ 'ability_class' => 'WordPress\\AI\\Abilities\\Image\\Generate_Image', 'label' => 'Fixture image' ];
		try {
			$args = \apply_filters( 'wp_register_ability_args', $native, 'ai/image-generation' );
			codex_assert( 'AIProviderForCodex\\Provider\\LegacyImageGenerationAbility' === $args['ability_class'] && $native['label'] === $args['label'], 'legacy native validation class was not installed' );
			codex_assert( $native === \apply_filters( 'wp_register_ability_args', $native, 'ai/other' ), 'another legacy ability was modified' );
			$other = [ 'ability_class' => 'FixtureImageAbility' ];
			codex_assert( $other === \apply_filters( 'wp_register_ability_args', $other, 'ai/image-generation' ), 'a different image ability class was modified' );
			$GLOBALS['codex_wp_version'] = '7.2';
			codex_assert( $native === \apply_filters( 'wp_register_ability_args', $native, 'ai/image-generation' ), 'modern Core did not retain the native class' );
		} finally {
			unset( $GLOBALS['codex_wp_version'] );
		}
	} );
	codex_case( 'unverified editing refuses a reference before HTTP', static function (): void {
		try {
			codex_set_editing( false );
			$prompt = AiClient::prompt( 'Add a tree' )->withFile( new File( 'data:image/png;base64,' . CODEX_PNG_A ) )->usingProvider( 'codex' );
			codex_assert( ! $prompt->isSupportedForImageGeneration(), 'an unverified account claimed reference edits' );
			codex_assert( $prompt->isSupportedForTextGeneration(), 'a vision text model stopped accepting images for text' );
			codex_throws_before_http( static function () use ( $prompt ): void { $prompt->generateImageResult(); }, 'No models found' );
			codex_throws_before_http( static function (): void { codex_image_model()->generateImageResult( codex_edit_prompt( CODEX_PNG_A ) ); }, 'image editing is not available' );
			codex_set_editing( true, false );
			codex_throws_before_http( static function (): void { codex_image_model()->generateImageResult( codex_edit_prompt( CODEX_PNG_A ) ); }, 'image editing is not available' );
		} finally { codex_set_editing( false ); }
	} );
	codex_case( 'text-only image prompts keep the generation endpoint', static function (): void {
		try {
			codex_set_editing( true );
			AiClient::prompt( 'A small square' )->usingProvider( 'codex' )->generateImageResult();
			$sent = codex_capture();
			codex_assert( '/v1/responses/image' === substr( $sent['url'], -19 ), 'text-only generation changed endpoint' );
			codex_assert( ! isset( $sent['body']['reference'] ) && ! isset( $sent['body']['contractVersion'] ) && isset( $sent['body']['context'] ), 'text-only generation acquired edit fields' );
		} finally { codex_set_editing( false ); }
	} );
	codex_case( 'verified inline edit sends exactly the version 1 contract', static function (): void {
		try {
			codex_set_editing( true );
			$GLOBALS['codex_sdk_logs'] = [];
			$result = AiClient::prompt( 'Add a tree' )
				->withFile( new File( 'data:image/png;base64,' . CODEX_PNG_A ) )
				->usingSystemInstruction( 'Keep the palette.' )
				->usingModelPreference( ...\WordPress\AI\get_preferred_image_models() )
				->generateImageResult();
			$sent = codex_capture();
			$body = $sent['body'];
			$keys = array_keys( $body );
			sort( $keys );
			codex_assert( '/v1/responses/image/edit' === substr( $sent['url'], -24 ), 'a reference edit used the wrong endpoint' );
			codex_assert( [ 'contractVersion', 'prompt', 'reference', 'requestId', 'sessionRevision', 'systemInstruction', 'wpUserId' ] === $keys, 'edit body fields changed: ' . implode( ',', $keys ) );
			codex_assert( 1 === $body['contractVersion'] && 123 === $body['wpUserId'] && 'opaque-fixture-revision' === $body['sessionRevision'], 'edit binding fields changed' );
			codex_assert( 'Add a tree' === $body['prompt'] && 'Keep the palette.' === $body['systemInstruction'], 'edit prompt or guidelines changed' );
			codex_assert( [ 'mimeType' => 'image/png', 'dataBase64' => CODEX_PNG_A, 'sha256' => $GLOBALS['codex_sha_a'] ] === $body['reference'], 'reference envelope changed' );
			codex_assert( false === strpos( (string) $sent['args']['body'], '\\/' ), 'edit body escaped slashes' );
			codex_assert( 0 === $sent['args']['redirection'] && 12582912 === $sent['args']['limit_response_size'] && 360 === $sent['args']['timeout'], 'edit transport protections changed' );
			$file = $result->toImageFile();
			codex_assert( CODEX_PNG_C === $file->getBase64Data() && 'image/png' === $file->getMimeType(), 'edit output was not returned' );
			codex_assert( [ 'operation' => 'edit' ] === $result->getAdditionalData(), 'edit result kept private data' );
			codex_assert( 20 === $result->getTokenUsage()->getPromptTokens() && 10 === $result->getTokenUsage()->getCompletionTokens(), 'edit usage was dropped' );
			$logs = $GLOBALS['codex_sdk_logs'];
			codex_assert( 1 === count( $logs ) && true === ( $logs[0]['private'] ?? false ), 'edit success was not logged through the private entry' );
			codex_assert( 'codex:responses/image/edit' === ( $logs[0]['operation'] ?? null ) && 'success' === ( $logs[0]['status'] ?? null ) && 'image' === ( $logs[0]['request_kind'] ?? null ), 'edit log metadata changed' );
			codex_assert( $body['requestId'] === ( $logs[0]['request_id'] ?? null ), 'edit log is not correlated with the request' );
			$log_json = (string) json_encode( $logs );
			codex_assert( false === strpos( $log_json, 'Add a tree' ) && false === strpos( $log_json, substr( CODEX_PNG_A, 24, 24 ) ) && false === strpos( $log_json, 'PRIVATE' ), 'edit log carried prompt, image or private data' );
		} finally { codex_set_editing( false ); }
	} );
	$codex_contract_breaks = [
		'a swapped source digest'   => static function ( array $p ): array { $p['sourceSha256'] = $GLOBALS['codex_sha_b']; return $p; },
		'another request ID'        => static function ( array $p ): array { $p['requestId'] = '11111111-2222-4333-8444-555555555555'; return $p; },
		'a generation operation'    => static function ( array $p ): array { $p['operation'] = 'generate'; return $p; },
		'a missing operation'       => static function ( array $p ): array { unset( $p['operation'] ); return $p; },
		'contract version 2'        => static function ( array $p ): array { $p['contractVersion'] = 2; return $p; },
		'a string contract version' => static function ( array $p ): array { $p['contractVersion'] = '1'; return $p; },
		'two images'                => static function ( array $p ): array { $p['imageCount'] = 2; return $p; },
		'a JPEG output'             => static function ( array $p ): array { $p['mimeType'] = 'image/jpeg'; return $p; },
		'a length finish'           => static function ( array $p ): array { $p['finishReason'] = 'length'; return $p; },
		'another model'             => static function ( array $p ): array { $p['model'] = 'codex-other'; return $p; },
		'a missing image'           => static function ( array $p ): array { unset( $p['imageBase64'] ); return $p; },
		'whitespace in the image'   => static function ( array $p ): array { $p['imageBase64'] = substr( CODEX_PNG_C, 0, 12 ) . "\n" . substr( CODEX_PNG_C, 12 ); return $p; },
		'a corrupt image'           => static function ( array $p ): array { $p['imageBase64'] = $GLOBALS['codex_corrupt_c']; return $p; },
	];
	foreach ( $codex_contract_breaks as $codex_name => $codex_mutator ) {
		codex_case( 'edit response rejects ' . $codex_name . ' without fallback', static function () use ( $codex_mutator ): void {
			$error = null;
			try {
				codex_set_editing( true );
				$GLOBALS['codex_sdk_edit_mutator'] = $codex_mutator;
				$GLOBALS['codex_sdk_logs']         = [];
				$before = count( $GLOBALS['codex_sdk_http_captures'] );
				try {
					codex_image_model()->generateImageResult( codex_edit_prompt( CODEX_PNG_A ) );
				} catch ( \RuntimeException $exception ) {
					$error = $exception;
				}
			} finally {
				unset( $GLOBALS['codex_sdk_edit_mutator'] );
				codex_set_editing( false );
			}
			codex_assert( null !== $error && false !== stripos( $error->getMessage(), 'could not be verified' ), 'a broken edit response was accepted' );
			codex_assert( $before + 1 === count( $GLOBALS['codex_sdk_http_captures'] ) && '/v1/responses/image/edit' === substr( codex_capture()['url'], -24 ), 'a failed edit made another request' );
			codex_assert( 'image_edit_failed' === ( $GLOBALS['codex_sdk_logs'][0]['error_code'] ?? null ) && true === ( $GLOBALS['codex_sdk_logs'][0]['private'] ?? false ), 'the broken response was not logged as a failed edit' );
		} );
	}
	$codex_runtime_failures = [
		'an unavailable capability' => [ [ 409, 'image_edit_unavailable' ], 'image editing is not available', 'image_edit_unavailable' ],
		'an old sidecar'            => [ [ 404, 'not_found' ], 'update the codex sidecar', 'image_edit_unavailable' ],
		'a changed account'         => [ [ 409, 'session_revision_mismatch' ], 'refresh the connection', 'session_revision_mismatch' ],
		'a rejected reference'      => [ [ 400, 'invalid_reference' ], 'reference image', 'invalid_reference' ],
		'an oversized reference'    => [ [ 413, 'request_too_large' ], 'too large', 'request_too_large' ],
		'a deadline'                => [ [ 504, 'request_timeout' ], 'timed out', 'request_timeout' ],
		'missing proof'             => [ [ 502, 'image_edit_failed' ], 'did not complete', 'image_edit_failed' ],
		'a lost login'              => [ [ 409, 'auth_required' ], 'reconnect', 'auth_required' ],
	];
	foreach ( $codex_runtime_failures as $codex_name => list( $codex_error, $codex_fragment, $codex_log_code ) ) {
		codex_case( 'edit failure from ' . $codex_name . ' has a fixed message and no fallback', static function () use ( $codex_error, $codex_fragment, $codex_log_code ): void {
			$error = null;
			try {
				codex_set_editing( true );
				$GLOBALS['codex_sdk_edit_error'] = $codex_error;
				$GLOBALS['codex_sdk_logs']       = [];
				$GLOBALS['codex_sdk_invalidated'] = [];
				$before = count( $GLOBALS['codex_sdk_http_captures'] );
				try {
					codex_image_model()->generateImageResult( codex_edit_prompt( CODEX_PNG_A ) );
				} catch ( \RuntimeException $exception ) {
					$error = $exception;
				}
			} finally {
				unset( $GLOBALS['codex_sdk_edit_error'] );
				codex_set_editing( false );
			}
			codex_assert( null !== $error && false !== stripos( $error->getMessage(), $codex_fragment ), 'unexpected message: ' . ( null === $error ? 'none' : $error->getMessage() ) );
			codex_assert( false === strpos( $error->getMessage(), 'PRIVATE' ), 'raw sidecar text reached the user message' );
			codex_assert( $before + 1 === count( $GLOBALS['codex_sdk_http_captures'] ), 'a failed edit made another request' );
			codex_assert( $codex_log_code === ( $GLOBALS['codex_sdk_logs'][0]['error_code'] ?? null ), 'failure log code changed' );
			codex_assert( ( 'auth_required' === $codex_log_code ? [ 123 ] : [] ) === $GLOBALS['codex_sdk_invalidated'], 'auth_required invalidation changed' );
		} );
	}
	codex_case( 'image prompts allow exactly one current reference', static function (): void {
		try {
			codex_set_editing( true );
			$model  = codex_image_model();
			$file_a = new File( 'data:image/png;base64,' . CODEX_PNG_A );
			$file_b = new File( 'data:image/png;base64,' . CODEX_PNG_B );
			$cases  = [
				'one reference image'          => [ new UserMessage( [ new MessagePart( 'Add a tree' ), new MessagePart( $file_a ), new MessagePart( $file_b ) ] ) ],
				'current user message'         => [ new UserMessage( [ new MessagePart( 'Paint a lake' ), new MessagePart( $file_a ) ] ), new ModelMessage( [ new MessagePart( 'Done' ) ] ), new UserMessage( [ new MessagePart( 'Add a tree' ) ] ) ],
				'Describe the change'          => [ new UserMessage( [ new MessagePart( $file_a ) ] ) ],
				'Tool-call'                    => [ new UserMessage( [ new MessagePart( 'Add a tree' ), new MessagePart( $file_a ), new MessagePart( new FunctionResponse( 'call_1', 'fixture', [ 'ok' => true ] ) ) ] ) ],
				'never fetched'                => [ new UserMessage( [ new MessagePart( 'Add a tree' ), new MessagePart( new File( 'https://example.invalid/a.png', 'image/png' ) ) ] ) ],
				'reference image is invalid'   => [ new UserMessage( [ new MessagePart( 'Add a tree' ), new MessagePart( new File( 'data:image/png;base64,' . $GLOBALS['codex_corrupt_c'] ) ) ] ) ],
				'PNG, JPEG or WebP'            => [ new UserMessage( [ new MessagePart( 'Add a tree' ), new MessagePart( new File( 'data:text/plain;base64,' . base64_encode( 'plain text' ) ) ) ] ) ],
			];
			$cases['Describe the change '] = [ new UserMessage( [ new MessagePart( 'Paint a lake' ) ] ), new ModelMessage( [ new MessagePart( 'Done' ) ] ), new UserMessage( [ new MessagePart( $file_a ) ] ) ];
			foreach ( $cases as $fragment => $prompt ) {
				codex_throws_before_http( static function () use ( $model, $prompt ): void { $model->generateImageResult( $prompt ); }, trim( $fragment ) );
			}
			codex_throws_before_http( static function (): void { codex_image_model()->generateImageResult( codex_edit_prompt( CODEX_PNG_A, str_repeat( 'a', 65537 ) ) ); }, 'too long' );
			// History text stays context for an edit in the current message.
			$model->generateImageResult( [ new UserMessage( [ new MessagePart( 'Paint a lake' ) ] ), new ModelMessage( [ new MessagePart( 'Done' ) ] ), new UserMessage( [ new MessagePart( 'Add a tree' ), new MessagePart( $file_a ) ] ) ] );
			codex_assert( "Paint a lake\n\nDone\n\nAdd a tree" === codex_capture()['body']['prompt'], 'edit prompt lost its context' );
		} finally { codex_set_editing( false ); }
	} );
	codex_case( 'a bound edit rejects a missing or replaced reference before HTTP', static function (): void {
		try {
			codex_set_editing( true );
			$model = codex_image_model();
			$bound = $model->for_edit( $GLOBALS['codex_sha_a'] );
			codex_assert( $bound !== $model, 'for_edit did not return a per-call clone' );
			codex_throws_before_http( static function () use ( $bound ): void { $bound->generateImageResult( codex_edit_prompt( CODEX_PNG_B ) ); }, 'reference image changed' );
			codex_throws_before_http( static function () use ( $bound ): void { $bound->generateImageResult( [ new UserMessage( [ new MessagePart( 'Add a tree' ) ] ) ] ); }, 'reference image was removed' );
			codex_throws_before_http( static function () use ( $model ): void { $model->for_edit( '' )->generateImageResult( codex_edit_prompt( CODEX_PNG_A ) ); }, 'reference image changed' );
			codex_throws_before_http( static function () use ( $model ): void { $model->for_edit( 'not-a-digest' )->generateImageResult( codex_edit_prompt( CODEX_PNG_A ) ); }, 'reference image changed' );
			$bound->generateImageResult( codex_edit_prompt( CODEX_PNG_A ) );
			codex_assert( '/v1/responses/image/edit' === substr( codex_capture()['url'], -24 ), 'the bound reference was not edited' );
			$model->generateImageResult( [ new UserMessage( [ new MessagePart( 'A small square' ) ] ) ] );
			codex_assert( '/v1/responses/image' === substr( codex_capture()['url'], -19 ), 'the binding leaked into the shared model' );
		} finally { codex_set_editing( false ); }
	} );
	codex_case( 'ability input guard rejects present but invalid references for Codex', static function (): void {
		$dropped  = [ '', '0', null, 0, false, [] ];
		$malformed = [ 'https://example.invalid/a.png', 'data:image/gif;base64,R0lGODlhAQABAAAAACw=', 'data:image/png;base64,' . $GLOBALS['codex_corrupt_c'], 'data:image/png;base64,' . CODEX_PNG_A . "\n" ];
		$rejects  = static function ( $reference, string $code = 'invalid_reference', int $status = 400 ): bool {
			$result = codex_guard( [ 'prompt' => 'x', 'reference' => $reference ] );
			return $result instanceof \WP_Error && $code === $result->get_error_code() && [ 'status' => $status ] === $result->get_error_data();
		};
		try {
			codex_set_editing( false );
			codex_assert( true === codex_guard( [ 'prompt' => 'x' ] ), 'an omitted reference changed' );
			// WordPress AI would treat these as omitted and generate with Codex.
			foreach ( $dropped as $index => $reference ) {
				codex_assert( $rejects( $reference ), 'a dropped reference reached generation at index ' . $index );
			}
			// Without verified editing the SDK refuses or routes these elsewhere.
			foreach ( $malformed as $index => $reference ) {
				codex_assert( true === codex_guard( [ 'prompt' => 'x', 'reference' => $reference ] ), 'an unverified account validated a reference it cannot edit at index ' . $index );
			}
			codex_set_editing( true );
			foreach ( array_merge( $dropped, $malformed ) as $index => $reference ) {
				codex_assert( $rejects( $reference ), 'an invalid reference was accepted for a verified edit at index ' . $index );
			}
			codex_assert( $rejects( 'data:image/png;base64,' . str_repeat( 'A', 11184816 ), 'request_too_large', 413 ), 'an oversized reference was not rejected as too large' );
			codex_assert( true === codex_guard( [ 'prompt' => 'x', 'reference' => 'data:image/png;base64,' . CODEX_PNG_A ] ), 'a valid reference was rejected' );
			$prior = new \WP_Error( 'prior', 'Prior failure' );
			codex_assert( $prior === codex_guard( [ 'reference' => '' ], 'ai/image-generation', $prior ), 'a prior failure was replaced' );
			codex_assert( false === codex_guard( [ 'reference' => '' ], 'ai/image-generation', false ), 'a prior false was replaced' );
			codex_assert( true === codex_guard( [ 'reference' => '' ], 'ai/other' ), 'another ability changed' );
			codex_assert( true === codex_guard( 'not an object' ), 'a non-object input changed' );
			$prefer_other = static function ( array $models ): array { array_unshift( $models, [ 'openai', 'fixture-image' ] ); return $models; };
			add_filter( 'wpai_preferred_image_models', $prefer_other, 20 );
			try {
				codex_assert( true === codex_guard( [ 'reference' => '' ] ), 'the guard ran for another preferred provider' );
				$GLOBALS['codex_sdk_developer_config']['image-generation'] = [ 'provider' => 'codex', 'model' => 'codex-image' ];
				codex_assert( codex_guard( [ 'reference' => '' ] ) instanceof \WP_Error, 'the guard skipped a developer-selected Codex model' );
				$GLOBALS['codex_sdk_developer_config']['image-generation'] = [ 'provider' => 'openai', 'model' => 'fixture-image' ];
				remove_filter( 'wpai_preferred_image_models', $prefer_other, 20 );
				codex_assert( true === codex_guard( [ 'reference' => '' ] ), 'the guard ran for another developer-selected provider' );
			} finally {
				remove_filter( 'wpai_preferred_image_models', $prefer_other, 20 );
				unset( $GLOBALS['codex_sdk_developer_config'] );
			}
		} finally { codex_set_editing( false ); }
	} );
	codex_case( 'ability builder filter binds the original reference digest', static function (): void {
		$valid = 'data:image/png;base64,' . CODEX_PNG_A;
		try {
			codex_set_editing( false );
			$builder = \apply_filters( 'wpai_image_generation_prompt_builder', new WP_AI_Client_Prompt_Builder(), 'Add a tree', $valid );
			codex_assert( $builder->model instanceof CodexImageGenerationModel, 'unverified reference was left unbound' );
			$unverified = $builder->model;
			codex_throws_before_http( static function () use ( $unverified ): void { $unverified->generateImageResult( [ new UserMessage( [ new MessagePart( 'Add a tree' ) ] ) ] ); }, 'reference image was removed' );
			codex_set_editing( true );
			$builder = \apply_filters( 'wpai_image_generation_prompt_builder', new WP_AI_Client_Prompt_Builder(), 'A small square', null );
			codex_assert( null === $builder->model, 'text-only generation was bound to an edit' );
			$builder = \apply_filters( 'wpai_image_generation_prompt_builder', new WP_AI_Client_Prompt_Builder(), 'Add a tree', $valid );
			codex_assert( $builder->model instanceof CodexImageGenerationModel, 'a verified edit was not bound to codex-image' );
			$bound = $builder->model;
			codex_throws_before_http( static function () use ( $bound ): void { $bound->generateImageResult( codex_edit_prompt( CODEX_PNG_B ) ); }, 'reference image changed' );
			codex_throws_before_http( static function () use ( $bound ): void { $bound->generateImageResult( [ new UserMessage( [ new MessagePart( 'Add a tree' ) ] ) ] ); }, 'reference image was removed' );
			$bound->generateImageResult( codex_edit_prompt( CODEX_PNG_A ) );
			codex_assert( '/v1/responses/image/edit' === substr( codex_capture()['url'], -24 ), 'the bound edit did not reach the edit endpoint' );
			$invalid = \apply_filters( 'wpai_image_generation_prompt_builder', new WP_AI_Client_Prompt_Builder(), 'Add a tree', 'data:image/png;base64,' . $GLOBALS['codex_corrupt_c'] );
			codex_assert( $invalid->model instanceof CodexImageGenerationModel, 'an invalid reference left the builder unbound' );
			$invalid_model = $invalid->model;
			codex_throws_before_http( static function () use ( $invalid_model ): void { $invalid_model->generateImageResult( codex_edit_prompt( CODEX_PNG_A ) ); }, 'reference image changed' );
			$prefer_other = static function ( array $models ): array { array_unshift( $models, [ 'openai', 'fixture-image' ] ); return $models; };
			add_filter( 'wpai_preferred_image_models', $prefer_other, 20 );
			try {
				$other = \apply_filters( 'wpai_image_generation_prompt_builder', new WP_AI_Client_Prompt_Builder(), 'Add a tree', $valid );
				codex_assert( null === $other->model, 'another selected provider was replaced by Codex' );
			} finally { remove_filter( 'wpai_preferred_image_models', $prefer_other, 20 ); }
			codex_assert( 'not a builder' === \apply_filters( 'wpai_image_generation_prompt_builder', 'not a builder', 'Add a tree', $valid ), 'a non-builder value changed' );
		} finally { codex_set_editing( false ); }
	} );
	codex_case( 'image status distinguishes generation from editing', static function (): void {
		try {
			codex_set_editing( false );
			$status = \AIProviderForCodex\Provider\ImageEditing::status_for_user( 123 );
			codex_assert( true === $status['generation'] && false === $status['editing'] && 'unverified' === $status['editingReason'] && '' !== $status['editingMessage'], 'unverified editing status changed' );
			codex_set_editing( true, false );
			codex_assert( 'disabled' === \AIProviderForCodex\Provider\ImageEditing::status_for_user( 123 )['editingReason'], 'the site switch was not reported' );
			codex_set_editing( true );
			$status = \AIProviderForCodex\Provider\ImageEditing::status_for_user( 123 );
			codex_assert( true === $status['generation'] && true === $status['editing'] && '' === $status['editingReason'], 'verified editing was not reported' );
			\AIProviderForCodex\Provider\ModelCatalogState::$image_available = false;
			$status = \AIProviderForCodex\Provider\ImageEditing::status_for_user( 123 );
			codex_assert( false === $status['generation'] && false === $status['editing'] && 'image_generation_unavailable' === $status['editingReason'], 'editing was reported without generation' );
		} finally {
			\AIProviderForCodex\Provider\ModelCatalogState::$image_available = true;
			codex_set_editing( false );
		}
	} );

	echo "TOTAL {$codex_checks} assertions; {$codex_failures} failing cases\n";
	exit( $codex_failures ? 1 : 0 );
}
