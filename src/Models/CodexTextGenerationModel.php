<?php
/**
 * Local-runtime-backed Codex text model.
 *
 * @package AIProviderForCodex
 */

declare( strict_types=1 );

namespace AIProviderForCodex\Models;

use AIProviderForCodex\Auth\ConnectionRepository;
use AIProviderForCodex\Auth\ConnectionService;
use AIProviderForCodex\Logging\RequestLogWriter;
use AIProviderForCodex\Provider\ModelCatalogState;
use AIProviderForCodex\Runtime\Client;
use AIProviderForCodex\Runtime\ResponseMapper;
use AIProviderForCodex\Runtime\RuntimeRequestException;
use AIProviderForCodex\Workspace\History;
use AIProviderForCodex\Workspace\Policy;
use AIProviderForCodex\Workspace\RequestAttempt;
use AIProviderForCodex\Workspace\Round;
use WP_Error;
use WordPress\AiClient\Messages\DTO\Message;
use WordPress\AiClient\Providers\ApiBasedImplementation\AbstractApiBasedModel;
use WordPress\AiClient\Providers\Http\DTO\RequestOptions;
use WordPress\AiClient\Providers\Models\TextGeneration\Contracts\TextGenerationModelInterface;
use WordPress\AiClient\Results\DTO\GenerativeAiResult;

if ( ! defined( 'ABSPATH' ) ) {
	exit;
}

/**
 * Sends text-generation requests to the local Codex runtime.
 */
final class CodexTextGenerationModel extends AbstractApiBasedModel implements TextGenerationModelInterface {

	use LocalRuntimeModelTrait;

	private const REASONING_EFFORTS = [ 'none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra' ];

	/**
	 * Bound Workspace turn for a per-call clone, or null for ordinary text.
	 *
	 * @var Round|null
	 */
	private $workspace_round = null;

	/** @var RequestAttempt|null Deferred only for the Workspace model client. */
	private $workspace_attempt;

	/**
	 * Whether this per-call clone uses the private Workspace contract.
	 *
	 * @var bool
	 */
	private $private_logging = false;

	/**
	 * Returns a per-call clone bound to one authorized Workspace round.
	 *
	 * @param Round               $round Authorized Workspace round.
	 * @param RequestAttempt|null $attempt Finalized by the calling model client.
	 * @return self
	 */
	public function for_workspace( Round $round, ?RequestAttempt $attempt = null ): self {
		$clone                    = clone $this;
		$clone->workspace_round   = $round;
		$clone->workspace_attempt = $attempt;
		$clone->private_logging   = true;

		return $clone;
	}

	/**
	 * Whether this model call uses the private Workspace logging contract.
	 *
	 * @return bool
	 */
	public function has_private_logging(): bool {
		return $this->private_logging;
	}

	/**
	 * Generates a text result through the local runtime API.
	 *
	 * @param array<int,Message> $prompt Prompt messages.
	 * @return GenerativeAiResult
	 */
	public function generateTextResult( array $prompt ): GenerativeAiResult {
		$wp_user_id = get_current_user_id();

		if ( $wp_user_id <= 0 ) {
			self::notify_preflight_rejection( 'text', 'authentication_required' );
			throw self::runtime_exception( esc_html__( 'Codex generation requires a logged-in WordPress user.', 'scriptorium-ai-provider-for-codex' ) );
		}

		$connection = ConnectionRepository::get_for_user( $wp_user_id );

		if ( ! $connection ) {
			self::notify_preflight_rejection( 'text', 'authentication_required' );
			throw self::runtime_exception( esc_html__( 'Connect a Codex account before requesting text generation.', 'scriptorium-ai-provider-for-codex' ) );
		}

		$model_id = $this->metadata()->getId();
		$config   = $this->getConfig();

		if ( null !== $this->workspace_round ) {
			return $this->generate_workspace_result( $prompt, $wp_user_id, $connection, $model_id, $config );
		}

		$catalog = ModelCatalogState::get_effective_catalog( $wp_user_id );

		if ( [] !== $catalog['text_model_ids'] && ! in_array( $model_id, $catalog['text_model_ids'], true ) ) {
			self::notify_preflight_rejection( 'text', 'model_unavailable' );
			throw self::runtime_exception(
				sprintf(
					/* translators: 1: requested model ID, 2: comma-separated available models */
					esc_html__(
						'The model "%1$s" is not available for your Codex account. Available models: %2$s.',
						'scriptorium-ai-provider-for-codex'
					),
					esc_html( $model_id ),
					esc_html( implode( ', ', ModelCatalogState::labels_from_catalog( $catalog ) ) )
				)
			);
		}

		$client     = new Client();

		$input_text = History::flatten( $prompt );
		$input_images = $this->extract_image_inputs( $prompt );
		$started_at = hrtime( true );

		try {
			$response = $client->post(
				'/v1/responses/text',
				array_filter(
					[
						'wpUserId'          => $wp_user_id,
						'requestId'         => wp_generate_uuid4(),
						'input'             => $input_text,
						'inputImages'       => $input_images,
						'systemInstruction' => $config->getSystemInstruction(),
						'model'             => $model_id,
						'modelPreferences'  => [ $model_id ],
						'reasoningEffort'   => $this->extract_reasoning_effort(),
						'responseFormat'    => $this->build_response_format(),
						'context'           => [
							'surface'    => 'wordpress-ai-client',
							'pluginSlug' => 'scriptorium-ai-provider-for-codex',
						],
					],
					static function ( $value ): bool {
						return null !== $value && '' !== $value && [] !== $value;
					}
				),
				$this->getRequestOptions()
			);
		} catch ( RuntimeRequestException $exception ) {
			RequestLogWriter::record(
				RequestLogWriter::build_entry(
					[
						'status'        => 'error',
						'model'         => $model_id,
						'duration_ms'   => self::elapsed_ms( $started_at ),
						'error_message' => $exception->getMessage(),
						'input_preview' => $input_text,
						'user_id'       => $wp_user_id,
					]
				)
			);

			if ( $exception->is_auth_required() ) {
				ConnectionService::invalidate_local_connection( $wp_user_id );
			}

			// phpcs:ignore WordPress.Security.EscapeOutput.ExceptionNotEscaped -- Exception messages are escaped at the render boundary.
			throw self::runtime_exception( $exception->getMessage() );
		}

		try {
			$result = ResponseMapper::to_generative_ai_result(
				$response,
				$this->providerMetadata(),
				$this->metadata(),
				'application/json' === $config->getOutputMimeType()
			);
		} catch ( \Throwable $exception ) {
			RequestLogWriter::record(
				RequestLogWriter::build_entry(
					[
						'status'        => 'error',
						'model'         => $model_id,
						'duration_ms'   => self::elapsed_ms( $started_at ),
						'error_message' => $exception->getMessage(),
						'input_preview' => $input_text,
						'user_id'       => $wp_user_id,
					]
				)
			);

			// phpcs:ignore WordPress.Security.EscapeOutput.ExceptionNotEscaped -- Exception messages are escaped at the render boundary.
			throw $exception;
		}

		RequestLogWriter::record(
			RequestLogWriter::build_entry(
				[
					'status'         => 'success',
					'model'          => $model_id,
					'duration_ms'    => self::elapsed_ms( $started_at ),
					'tokens_input'   => (int) ( $response['usage']['inputTokens'] ?? 0 ),
					// outputTokens already includes reasoning tokens (Codex mirrors the
					// OpenAI Responses convention where reasoningOutputTokens is a subset
					// of outputTokens), so do not add reasoningOutputTokens here.
					'tokens_output'  => (int) ( $response['usage']['outputTokens'] ?? 0 ),
					'request_id'     => (string) ( $response['requestId'] ?? '' ),
					'input_preview'  => $input_text,
					'output_preview' => $result->toText(),
					'user_id'        => $wp_user_id,
				]
			)
		);

		return $result;
	}

	/**
	 * Generates one authorized Workspace round through the private endpoint.
	 *
	 * @param array<int,Message> $prompt Prompt messages.
	 * @param int                $wp_user_id Current user ID.
	 * @param array<string,mixed> $connection Current connection row.
	 * @param string             $model_id Selected model ID.
	 * @param mixed              $config SDK model config.
	 * @return GenerativeAiResult
	 */
	private function generate_workspace_result( array $prompt, int $wp_user_id, array $connection, string $model_id, $config ): GenerativeAiResult {
		$round = $this->workspace_round;

		if (
			null === $round
			|| $round->user_id() !== $wp_user_id
			|| $round->model_id() !== $model_id
			|| (string) ( $connection['connection_id'] ?? '' ) !== $round->connection_id()
			|| (int) ( $connection['id'] ?? 0 ) !== $round->connection_row_id()
			|| ! $round->is_current()
		) {
			throw self::runtime_exception( esc_html__( 'The Codex Workspace turn is no longer authorized. Start a new turn.', 'scriptorium-ai-provider-for-codex' ) );
		}

		$catalog = ModelCatalogState::get_effective_catalog( $wp_user_id );

		if ( empty( $catalog['text_model_ids'] ) || ! in_array( $model_id, $catalog['text_model_ids'], true ) ) {
			throw self::runtime_exception( esc_html__( 'The selected Codex Workspace model is no longer available. Start a new turn.', 'scriptorium-ai-provider-for-codex' ) );
		}

		$client     = new Client();
		$request_id = wp_generate_uuid4();
		$attempt    = $this->workspace_attempt ?? new RequestAttempt();
		$body       = array_filter(
			[
				'wpUserId'          => $wp_user_id,
				'requestId'         => $request_id,
				'input'             => History::flatten( $prompt ),
				'inputImages'       => $this->extract_image_inputs( $prompt ),
				'systemInstruction' => $config->getSystemInstruction(),
				'model'             => $model_id,
				'modelPreferences'  => [ $model_id ],
				'reasoningEffort'   => $this->extract_reasoning_effort(),
				'responseFormat'    => $this->build_response_format(),
				'context'           => [
					'surface'    => 'wordpress-ai-client',
					'pluginSlug' => 'scriptorium-ai-provider-for-codex',
				],
			],
			static function ( $value ): bool {
				return null !== $value && '' !== $value && [] !== $value;
			}
		);

		$body['contractVersion'] = 1;
		$body['sessionRevision'] = $round->session_revision();
		$body['scope']           = $round->scope();
		$body['outputPolicy']    = $round->output_policy();
		$body['timeoutMs']       = $round->timeout_ms();

		if ( null !== $round->max_output_tokens() ) {
			$body['maxOutputTokens'] = (int) $round->max_output_tokens();
		}

		// General chat has no tools: a decision schema or JSON mode can only come
		// from another caller, and the runtime would refuse it anyway.
		if ( Policy::SCOPE_GENERAL === $round->scope() && isset( $body['responseFormat'] ) ) {
			throw self::runtime_exception( esc_html__( 'General Workspace chat cannot request structured output.', 'scriptorium-ai-provider-for-codex' ) );
		}

		if ( ! $round->is_current() ) {
			throw self::runtime_exception( esc_html__( 'The Codex Workspace turn is no longer authorized. Start a new turn.', 'scriptorium-ai-provider-for-codex' ) );
		}

		// SDK listeners can change projected messages. Check the final wire
		// value too, before counting or sending any request.
		if ( strlen( $body['input'] ?? '' ) > History::MAX_INPUT_BYTES ) {
			$attempt->reject( History::input_error() );
		}

		$attempt->start( $request_id );
		try {
			try {
				$response = $client->post( '/v1/responses/workspace', $body, $this->workspace_request_options( $round ) );
			} catch ( RuntimeRequestException $exception ) {
				if ( $exception->is_auth_required() ) {
					ConnectionService::invalidate_local_connection( $wp_user_id, array( $round, 'binding_is_current' ) );
				}
				$attempt->reject( self::workspace_error( $exception ) );
			}

			self::assert_workspace_result_current( $round, $attempt );
			if ( isset( $response['outputText'] ) && is_string( $response['outputText'] ) && strlen( $response['outputText'] ) > 262144 ) {
				$attempt->reject( self::output_size_error() );
			}

			try {
				self::validate_workspace_response( $response, $request_id, $model_id, $round );
				$result = ResponseMapper::to_generative_ai_result(
					$response,
					$this->providerMetadata(),
					$this->metadata(),
					'application/json' === $config->getOutputMimeType()
				);
			} catch ( \Throwable $exception ) {
				$attempt->reject( new WP_Error(
					'workspace_generation_failed',
					__( 'The Codex Workspace response could not be read.', 'scriptorium-ai-provider-for-codex' ),
					array( 'status' => 502 )
				) );
			}

			$attempt->usage( is_array( $response['usage'] ?? null ) ? $response['usage'] : array() );
			self::assert_workspace_result_current( $round, $attempt );
		} finally {
			// Direct SDK calls end here. The adapter still has to validate
			// the final decision and the current tool and authorization state.
			if ( null === $this->workspace_attempt ) {
				$attempt->finish( $round, $result ?? null );
			}
		}

		if ( null === $this->workspace_attempt ) {
			self::assert_workspace_result_current( $round, $attempt );
		}
		return $result;
	}

	private static function assert_workspace_result_current( Round $round, RequestAttempt $attempt ): void {
		if ( null !== $attempt->error() || ! $round->is_current() ) {
			$attempt->reject( RequestAttempt::authorization_error() );
		}
	}

	private static function output_size_error(): WP_Error {
		return new WP_Error(
			'workspace_output_too_large',
			__( 'The Codex Workspace reply exceeded the 256 KiB byte limit.', 'scriptorium-ai-provider-for-codex' ),
			array( 'status' => 502 )
		);
	}

	/**
	 * Returns per-request options bounded by the Workspace round timeout.
	 *
	 * @param Round $round Bound Workspace round.
	 * @return RequestOptions
	 */
	private function workspace_request_options( Round $round ): RequestOptions {
		$options       = $this->getRequestOptions();
		$options       = null === $options ? new RequestOptions() : clone $options;
		$round_seconds = max( 1.0, $round->timeout_ms() / 1000 );
		$timeout       = $options->getTimeout();

		if ( null === $timeout || $timeout > $round_seconds ) {
			$options->setTimeout( $round_seconds );
		}

		return $options;
	}

	/**
	 * Validates the Workspace response contract before mapping it.
	 *
	 * @param array<string,mixed> $response Sidecar response.
	 * @param string              $request_id Generated request UUID.
	 * @param string              $model_id Requested model ID.
	 * @param Round               $round Bound round.
	 * @return void
	 */
	private static function validate_workspace_response( array $response, string $request_id, string $model_id, Round $round ): void {
		if ( 1 !== (int) ( $response['contractVersion'] ?? 0 ) ) {
			throw new \RuntimeException( 'Unexpected Workspace contract version.' );
		}

		if ( ! isset( $response['requestId'] ) || ! is_string( $response['requestId'] ) || ! hash_equals( $request_id, $response['requestId'] ) ) {
			throw new \RuntimeException( 'Workspace response request ID did not match.' );
		}

		if ( ! isset( $response['model'] ) || ! is_string( $response['model'] ) || $model_id !== $response['model'] ) {
			throw new \RuntimeException( 'Workspace response model did not match.' );
		}

		if ( ! isset( $response['scope'] ) || $round->scope() !== $response['scope'] ) {
			throw new \RuntimeException( 'Workspace response scope did not match.' );
		}

		if ( ! isset( $response['outputPolicy'] ) || $round->output_policy() !== $response['outputPolicy'] ) {
			throw new \RuntimeException( 'Workspace response output policy did not match.' );
		}

		if ( null !== $round->max_output_tokens() ) {
			if ( (int) ( $response['maxOutputTokens'] ?? 0 ) !== $round->max_output_tokens() ) {
				throw new \RuntimeException( 'Workspace response output maximum did not match.' );
			}
		} elseif ( isset( $response['maxOutputTokens'] ) ) {
			throw new \RuntimeException( 'Workspace response included an unexpected output maximum.' );
		}
	}

	/**
	 * Keep the sidecar's structured reason across the SDK boundary. A
	 * gateway or shared-bearer rejection never implies a lost user login.
	 */
	private static function workspace_error( RuntimeRequestException $exception ): WP_Error {
		$code   = $exception->get_runtime_error_code();
		$status = $exception->get_status_code();
		if ( 'request_too_large' === $code ) {
			if ( 413 === $status ) {
				return History::input_error();
			}
			if ( 502 === $status ) {
				return self::output_size_error();
			}
		}

		if ( Client::CONNECTOR_APPROVAL_ERROR_CODE === $code ) {
			$code = 'connector_not_approved';
		} elseif ( 'session_revision_mismatch' === $code ) {
			$code = 'workspace_unavailable';
		}

		$errors = array(
			'auth_required'           => array( 409, __( 'The local Codex runtime no longer has a stored ChatGPT or Codex login for your WordPress account. Reconnect your account to refresh billing and model access.', 'scriptorium-ai-provider-for-codex' ) ),
			'unauthorized'            => array( 502, __( 'The sidecar rejected the shared bearer token. Ask an administrator to verify the runtime settings.', 'scriptorium-ai-provider-for-codex' ) ),
			'forbidden'               => array( 502, __( 'The sidecar refused access. Ask an administrator to check the local runtime connection.', 'scriptorium-ai-provider-for-codex' ) ),
			'invalid_json_output'     => array( 502, __( 'Codex returned invalid structured output for Workspace.', 'scriptorium-ai-provider-for-codex' ) ),
			'response_too_large'      => array( 502, __( 'The runtime response exceeded the transport size limit.', 'scriptorium-ai-provider-for-codex' ) ),
			'runtime_policy_rejected' => array( 502, __( 'Codex could not confirm the required runtime policy. Ask an administrator to run diagnostics.', 'scriptorium-ai-provider-for-codex' ) ),
			'request_timeout'         => array( 504, __( 'The Codex Workspace request timed out.', 'scriptorium-ai-provider-for-codex' ) ),
			'invalid_request'         => array( 400, __( 'The Codex Workspace request was rejected.', 'scriptorium-ai-provider-for-codex' ) ),
			'workspace_unavailable'   => array( 409, __( 'Codex Workspace is not available for this account or model. Refresh the connection or choose an available model.', 'scriptorium-ai-provider-for-codex' ) ),
			'connector_not_approved'  => array( 403, __( 'WordPress AI Connector Approval blocked the Codex Workspace request. Approve the caller for the Codex connector or deactivate the Connector Approval experiment.', 'scriptorium-ai-provider-for-codex' ) ),
			'runtime_unavailable'     => array( 503, __( 'The local Codex runtime is not reachable.', 'scriptorium-ai-provider-for-codex' ) ),
			'workspace_generation_failed' => array( 502, __( 'The Codex Workspace request failed.', 'scriptorium-ai-provider-for-codex' ) ),
		);
		if ( ! isset( $errors[ $code ] ) ) {
			$fallback = array( 0 => 'runtime_unavailable', 400 => 'invalid_request', 409 => 'workspace_unavailable', 504 => 'request_timeout' );
			$code = $fallback[ $status ] ?? 'workspace_generation_failed';
		}
		return new WP_Error( $code, $errors[ $code ][1], array( 'status' => $errors[ $code ][0] ) );
	}

	/**
	 * Extracts image file parts for the sidecar text input contract.
	 *
	 * @param array<int,Message> $prompt Prompt messages.
	 * @return list<array{url:string}>
	 */
	private function extract_image_inputs( array $prompt ): array {
		$images = [];

		foreach ( $prompt as $message ) {
			foreach ( $message->getParts() as $part ) {
				$file = $part->getFile();

				if ( null === $file ) {
					continue;
				}

				if ( ! $file->isImage() ) {
					throw self::runtime_exception(
						sprintf(
							/* translators: %s: MIME type. */
							esc_html__( 'Codex text generation only supports image file inputs, not "%s".', 'scriptorium-ai-provider-for-codex' ),
							esc_html( $file->getMimeType() )
						)
					);
				}

				$url = $file->isRemote() ? $file->getUrl() : $file->getDataUri();

				if ( ! is_string( $url ) || '' === $url ) {
					throw self::runtime_exception( esc_html__( 'Codex text generation could not read the image input.', 'scriptorium-ai-provider-for-codex' ) );
				}

				$images[] = [ 'url' => $url ];
			}
		}

		return $images;
	}

	/**
	 * Maps JSON output settings to the runtime contract.
	 *
	 * @return array<string,mixed>|null
	 */
	private function build_response_format(): ?array {
		$config = $this->getConfig();

		if ( 'application/json' !== $config->getOutputMimeType() ) {
			return null;
		}

		$schema = $config->getOutputSchema();

		if ( ! $schema ) {
			return [ 'type' => 'json_object' ];
		}

		return [
			'type'   => 'json_schema',
			'schema' => self::close_schema_objects( $schema ),
		];
	}

	/**
	 * Closes the schema objects that do not say whether they allow other properties.
	 *
	 * Codex always asks OpenAI for strict output, which refuses such a schema.
	 * An answer that fits the closed schema also fits the original. An explicit
	 * choice and an object that lists no properties stay as the caller wrote them.
	 *
	 * @param array<string,mixed> $schema JSON schema.
	 * @return array<string,mixed>
	 */
	private static function close_schema_objects( array $schema ): array {
		if (
			! empty( $schema['properties'] )
			&& is_array( $schema['properties'] )
			&& ! array_key_exists( 'additionalProperties', $schema )
		) {
			$schema['additionalProperties'] = false;
		}

		if ( isset( $schema['items'] ) && is_array( $schema['items'] ) ) {
			$schema['items'] = self::close_schema_objects( $schema['items'] );
		}

		foreach ( [ 'properties', 'anyOf', '$defs', 'definitions' ] as $key ) {
			if ( ! isset( $schema[ $key ] ) || ! is_array( $schema[ $key ] ) ) {
				continue;
			}

			foreach ( $schema[ $key ] as $name => $part ) {
				if ( is_array( $part ) ) {
					$schema[ $key ][ $name ] = self::close_schema_objects( $part );
				}
			}
		}

		return $schema;
	}

	/**
	 * Extracts a reasoning effort from AI Client config when present.
	 *
	 * @return string|null
	 */
	private function extract_reasoning_effort(): ?string {
		$config         = $this->getConfig();
		$custom_options = $config->getCustomOptions();

		foreach ( [ 'reasoningEffort', 'reasoning_effort', 'reasoning' ] as $key ) {
			if ( ! isset( $custom_options[ $key ] ) ) {
				continue;
			}

			$reasoning_effort = self::normalize_reasoning_effort( $custom_options[ $key ] );

			if ( null !== $reasoning_effort ) {
				return $reasoning_effort;
			}
		}

		foreach ( [ 'getReasoningEffort', 'getReasoning' ] as $method ) {
			if ( ! is_callable( [ $config, $method ] ) ) {
				continue;
			}

			$reasoning_effort = self::normalize_reasoning_effort( call_user_func( [ $config, $method ] ) );

			if ( null !== $reasoning_effort ) {
				return $reasoning_effort;
			}
		}

		return null;
	}

	/**
	 * Normalizes supported runtime reasoning effort values.
	 *
	 * @param mixed $value Raw reasoning value.
	 * @return string|null
	 */
	private static function normalize_reasoning_effort( $value ): ?string {
		if ( is_array( $value ) ) {
			return isset( $value['effort'] )
				? self::normalize_reasoning_effort( $value['effort'] )
				: null;
		}

		if ( is_object( $value ) ) {
			if ( is_callable( [ $value, 'getEffort' ] ) ) {
				return self::normalize_reasoning_effort( call_user_func( [ $value, 'getEffort' ] ) );
			}

			$properties = get_object_vars( $value );

			return isset( $properties['effort'] )
				? self::normalize_reasoning_effort( $properties['effort'] )
				: null;
		}

		if ( null === $value ) {
			return null;
		}

		if ( is_string( $value ) ) {
			$value = strtolower( trim( $value ) );

			if ( in_array( $value, self::REASONING_EFFORTS, true ) ) {
				return $value;
			}
		}

		throw self::runtime_exception( esc_html__( 'The requested Codex reasoning effort is not supported.', 'scriptorium-ai-provider-for-codex' ) );
	}

}
