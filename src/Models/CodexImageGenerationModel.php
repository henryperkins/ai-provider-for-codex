<?php
/**
 * Local-runtime-backed Codex image model.
 *
 * @package AIProviderForCodex
 */

declare( strict_types=1 );

namespace AIProviderForCodex\Models;

use AIProviderForCodex\Admin\ConnectorApprovalIntegration;
use AIProviderForCodex\Auth\ConnectionRepository;
use AIProviderForCodex\Auth\ConnectionService;
use AIProviderForCodex\Logging\RequestLogWriter;
use AIProviderForCodex\Provider\ImageEditing;
use AIProviderForCodex\Provider\ModelCatalogState;
use AIProviderForCodex\Provider\WorkflowCapabilities;
use AIProviderForCodex\Runtime\Client;
use AIProviderForCodex\Runtime\ResponseMapper;
use AIProviderForCodex\Runtime\RuntimeRequestException;
use WordPress\AiClient\Files\DTO\File;
use WordPress\AiClient\Messages\DTO\Message;
use WordPress\AiClient\Providers\ApiBasedImplementation\AbstractApiBasedModel;
use WordPress\AiClient\Providers\Models\ImageGeneration\Contracts\ImageGenerationModelInterface;
use WordPress\AiClient\Results\DTO\GenerativeAiResult;

if ( ! defined( 'ABSPATH' ) ) {
	exit;
}

/**
 * Sends image generation and verified image edit requests to the local Codex runtime.
 *
 * A text-only prompt generates a new image at the existing endpoint. A prompt
 * with one inline reference image in the current user message is an edit:
 * it needs verified editing for the user and never falls back to generation.
 */
final class CodexImageGenerationModel extends AbstractApiBasedModel implements ImageGenerationModelInterface {

	use LocalRuntimeModelTrait;

	/**
	 * Image edit contract version shared with the sidecar.
	 */
	private const EDIT_CONTRACT_VERSION = 1;

	/**
	 * Largest edit prompt or instruction the sidecar accepts, in UTF-8 bytes.
	 */
	private const MAX_EDIT_TEXT_BYTES = 65536;

	/**
	 * SHA-256 that the reference must match, or null for an unbound model.
	 *
	 * An empty string refuses every call.
	 *
	 * @var string|null
	 */
	private $expected_reference_sha256 = null;

	/** @var array{user:int,site:int,connection:string,row:int,revision:string}|null */
	private $expected_edit_binding = null;

	/** @var bool Whether WordPress AI's image ability bound this model. */
	private $bound_by_ability = false;

	/**
	 * Returns a per-call clone that edits only the reference with this SHA-256.
	 *
	 * The clone refuses a prompt whose reference is missing or different,
	 * before any runtime request. A malformed digest refuses every call.
	 *
	 * @param string $expected_sha256 Lowercase hex SHA-256 of the original reference bytes.
	 * @param bool   $bound_by_ability Whether the image ability selected this clone.
	 * @return self
	 */
	public function for_edit( string $expected_sha256, bool $bound_by_ability = false ): self {
		$clone                            = clone $this;
		$clone->expected_reference_sha256 = 1 === preg_match( '/^[0-9a-f]{64}$/', $expected_sha256 ) ? $expected_sha256 : '';
		$clone->bound_by_ability          = $bound_by_ability;
		$user                           = get_current_user_id();
		$connection                     = ConnectionRepository::get_for_user( $user );
		$clone->expected_edit_binding   = array(
			'user'       => $user,
			'site'       => function_exists( 'get_current_blog_id' ) ? (int) get_current_blog_id() : 1,
			'connection' => (string) ( $connection['connection_id'] ?? '' ),
			'row'        => (int) ( $connection['id'] ?? 0 ),
			'revision'   => ImageEditing::availability( $user )['sessionRevision'],
		);

		return $clone;
	}

	/**
	 * Generates or edits an image through the local runtime API.
	 *
	 * @param array<int,Message> $prompt Prompt messages.
	 * @return GenerativeAiResult
	 */
	public function generateImageResult( array $prompt ): GenerativeAiResult {
		$wp_user_id = get_current_user_id();
		$site_id    = function_exists( 'get_current_blog_id' ) ? (int) get_current_blog_id() : 1;

		if ( $wp_user_id <= 0 ) {
			self::notify_preflight_rejection( 'image', 'authentication_required' );
			throw self::runtime_exception( esc_html__( 'Codex image generation requires a logged-in WordPress user.', 'scriptorium-ai-provider-for-codex' ) );
		}

		$connection = ConnectionRepository::get_for_user( $wp_user_id );

		if ( ! $connection || ConnectionRepository::is_expired( $connection ) ) {
			self::notify_preflight_rejection( 'image', 'authentication_required' );
			throw self::runtime_exception( esc_html__( 'Connect a Codex account before requesting image generation.', 'scriptorium-ai-provider-for-codex' ) );
		}

		$catalog  = ModelCatalogState::get_effective_catalog( $wp_user_id );
		$model_id = $this->metadata()->getId();

		if (
			ModelCatalogState::IMAGE_MODEL_ID !== $model_id
			|| ! in_array( $model_id, $catalog['image_model_ids'], true )
		) {
			self::notify_preflight_rejection( 'image', 'model_unavailable' );
			throw self::runtime_exception( esc_html__( 'Your linked Codex account does not currently report image generation support.', 'scriptorium-ai-provider-for-codex' ) );
		}

		$has_reference = self::prompt_has_file( $prompt );

		if ( null !== $this->expected_reference_sha256 && ! $has_reference ) {
			throw self::runtime_exception( esc_html__( 'The reference image was removed before the edit could start. Codex did not generate a new image.', 'scriptorium-ai-provider-for-codex' ) );
		}

		if ( ! $has_reference ) {
			return $this->generate_result( $this->parse_prompt( $prompt )['text'], $wp_user_id, $model_id );
		}

		// Recheck at generation time: the metadata that let the SDK choose this
		// model may predate a refresh, a site switch or lost evidence.
		$edit = ImageEditing::availability( $wp_user_id );

		if ( ! $edit['available'] ) {
			throw self::runtime_exception(
				sprintf(
					/* translators: %s: reason Codex cannot refine images for this account. */
					esc_html__( 'Codex image editing is not available. %s', 'scriptorium-ai-provider-for-codex' ),
					esc_html( ImageEditing::reason_message( $edit['reason'] ) )
				)
			);
		}

		$parsed    = $this->parse_prompt( $prompt );
		$reference = $parsed['reference'];

		if (
			null === $reference
			|| (
				null !== $this->expected_reference_sha256
				&& ! hash_equals( $this->expected_reference_sha256, $reference->sha256() )
			)
		) {
			throw self::runtime_exception( esc_html__( 'The reference image changed before the edit could start. Codex did not generate a new image.', 'scriptorium-ai-provider-for-codex' ) );
		}
		if ( null !== $this->expected_edit_binding && $this->expected_edit_binding !== array(
			'user'       => $wp_user_id,
			'site'       => $site_id,
			'connection' => (string) $connection['connection_id'],
			'row'        => (int) ( $connection['id'] ?? 0 ),
			'revision'   => $edit['sessionRevision'],
		) ) {
			throw self::runtime_exception( esc_html__( 'Your Codex image editing authorization changed. Refresh the connection and try again.', 'scriptorium-ai-provider-for-codex' ) );
		}

		return $this->generate_edit_result(
			$parsed['text'],
			$reference,
			$wp_user_id,
			$site_id,
			(string) $connection['connection_id'],
			(int) ( $connection['id'] ?? 0 ),
			$model_id,
			$edit['sessionRevision']
		);
	}

	/**
	 * Generates a new image from text at the existing endpoint.
	 *
	 * @param string $input_text Prompt text.
	 * @param int    $wp_user_id Current user ID.
	 * @param string $model_id Model ID.
	 * @return GenerativeAiResult
	 */
	private function generate_result( string $input_text, int $wp_user_id, string $model_id ): GenerativeAiResult {
		$client     = new Client();
		$config     = $this->getConfig();
		$started_at = hrtime( true );
		$body       = [
			'wpUserId'          => $wp_user_id,
			'requestId'         => wp_generate_uuid4(),
			'prompt'            => $input_text,
			'systemInstruction' => $config->getSystemInstruction(),
			'context'           => [
				'surface'    => 'wordpress-ai-client',
				'pluginSlug' => 'scriptorium-ai-provider-for-codex',
			],
		];

		if ( null === $body['systemInstruction'] || '' === $body['systemInstruction'] ) {
			unset( $body['systemInstruction'] );
		}

		try {
			$response = $client->post(
				'/v1/responses/image',
				$body,
				$this->getRequestOptions()
			);
		} catch ( RuntimeRequestException $exception ) {
			RequestLogWriter::record(
				RequestLogWriter::build_entry(
					[
						'status'        => 'error',
						'request_kind'  => 'image',
						'operation'     => 'codex:responses/image',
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
			$result = ResponseMapper::to_image_generative_ai_result(
				$response,
				$this->providerMetadata(),
				$this->metadata()
			);
		} catch ( \RuntimeException | \InvalidArgumentException $exception ) {
			RequestLogWriter::record(
				RequestLogWriter::build_entry(
					[
						'status'        => 'error',
						'request_kind'  => 'image',
						'operation'     => 'codex:responses/image',
						'model'         => $model_id,
						'duration_ms'   => self::elapsed_ms( $started_at ),
						'error_message' => $exception->getMessage(),
						'input_preview' => $input_text,
						'user_id'       => $wp_user_id,
					]
				)
			);

			// phpcs:ignore WordPress.Security.EscapeOutput.ExceptionNotEscaped -- Exception messages are escaped at the render boundary.
			throw self::runtime_exception( $exception->getMessage() );
		}

		RequestLogWriter::record(
			RequestLogWriter::build_entry(
				[
					'status'         => 'success',
					'request_kind'   => 'image',
					'operation'      => 'codex:responses/image',
					'model'          => $model_id,
					'duration_ms'    => self::elapsed_ms( $started_at ),
					'tokens_input'   => (int) ( $response['usage']['inputTokens'] ?? 0 ),
					'tokens_output'  => (int) ( $response['usage']['outputTokens'] ?? 0 ),
					'request_id'     => (string) ( $response['requestId'] ?? '' ),
					'input_preview'  => $input_text,
					'output_preview' => self::image_output_preview( $response ),
					'user_id'        => $wp_user_id,
				]
			)
		);

		return $result;
	}

	/**
	 * Edits one verified reference image through the private edit endpoint.
	 *
	 * The Request Log receives fixed metadata only: no prompt, image, path or
	 * runtime text. Every failure is final; an edit never becomes generation.
	 *
	 * @param string         $input_text Edit instruction.
	 * @param ImageReference $reference Validated reference.
	 * @param int            $wp_user_id Current user ID.
	 * @param int            $site_id Bound site ID.
	 * @param string         $connection_id Bound local connection ID.
	 * @param int            $connection_row_id Bound local connection row's primary key.
	 * @param string         $model_id Model ID.
	 * @param string         $session_revision Verified session revision.
	 * @return GenerativeAiResult
	 */
	private function generate_edit_result( string $input_text, ImageReference $reference, int $wp_user_id, int $site_id, string $connection_id, int $connection_row_id, string $model_id, string $session_revision ): GenerativeAiResult {
		$config = $this->getConfig();
		$body   = [
			'contractVersion' => self::EDIT_CONTRACT_VERSION,
			'requestId'       => wp_generate_uuid4(),
			'wpUserId'        => $wp_user_id,
			'sessionRevision' => $session_revision,
			'prompt'          => $input_text,
			'reference'       => $reference->to_payload(),
		];
		$system = $config->getSystemInstruction();

		if ( is_string( $system ) && '' !== trim( $system ) ) {
			if ( strlen( $system ) > self::MAX_EDIT_TEXT_BYTES ) {
				throw self::runtime_exception( esc_html__( 'The image edit prompt is too long.', 'scriptorium-ai-provider-for-codex' ) );
			}

			$body['systemInstruction'] = $system;
		}

		$request_id = $body['requestId'];
		$started_at = hrtime( true );
		$ability_input = array(
			'prompt'    => $input_text,
			'reference' => 'data:' . $body['reference']['mimeType'] . ';base64,' . $body['reference']['dataBase64'],
		);
		$authorization_error = esc_html__( 'Your Codex image editing authorization changed. Refresh the connection and try again.', 'scriptorium-ai-provider-for-codex' );

		if ( ! $this->is_edit_authorized( $wp_user_id, $site_id, $connection_id, $connection_row_id, $session_revision, $ability_input ) ) {
			// phpcs:ignore WordPress.Security.EscapeOutput.ExceptionNotEscaped -- Fixed escaped message above.
			throw self::runtime_exception( $authorization_error );
		}

		try {
			$response = ( new Client() )->post(
				'/v1/responses/image/edit',
				$body,
				$this->getRequestOptions()
			);
		} catch ( RuntimeRequestException $exception ) {
			$reason = self::edit_error_reason( $exception );

			self::record_edit( 'error', $model_id, $started_at, $wp_user_id, $request_id, self::edit_log_code( $reason ) );

			if ( $exception->is_auth_required() ) {
				ConnectionService::invalidate_local_connection( $wp_user_id, function () use ( $wp_user_id, $site_id, $connection_id, $connection_row_id, $session_revision ): bool {
					return $this->edit_binding_is_current( $wp_user_id, $site_id, $connection_id, $connection_row_id, $session_revision );
				} );
			}

			// phpcs:ignore WordPress.Security.EscapeOutput.ExceptionNotEscaped -- Fixed safe messages are escaped at the render boundary.
			throw self::runtime_exception( self::edit_error_message( $reason, $exception ) );
		}

		try {
			$result = ResponseMapper::to_edit_result(
				$response,
				[
					'requestId'    => $request_id,
					'sourceSha256' => $reference->sha256(),
				],
				$this->providerMetadata(),
				$this->metadata()
			);
		} catch ( \Throwable $exception ) {
			self::record_edit( 'error', $model_id, $started_at, $wp_user_id, $request_id, 'image_edit_failed' );

			throw self::runtime_exception( esc_html__( 'The Codex image edit result could not be verified. No image was returned.', 'scriptorium-ai-provider-for-codex' ) );
		}

		if ( ! $this->is_edit_authorized( $wp_user_id, $site_id, $connection_id, $connection_row_id, $session_revision, $ability_input ) ) {
			self::record_edit( 'error', $model_id, $started_at, $wp_user_id, $request_id, 'session_revision_mismatch' );
			// phpcs:ignore WordPress.Security.EscapeOutput.ExceptionNotEscaped -- Fixed escaped message above.
			throw self::runtime_exception( $authorization_error );
		}

		self::record_edit(
			'success',
			$model_id,
			$started_at,
			$wp_user_id,
			$request_id,
			'',
			is_array( $response['usage'] ?? null ) ? $response['usage'] : []
		);

		if ( ! $this->is_edit_authorized( $wp_user_id, $site_id, $connection_id, $connection_row_id, $session_revision, $ability_input ) ) {
			// phpcs:ignore WordPress.Security.EscapeOutput.ExceptionNotEscaped -- Fixed escaped message above.
			throw self::runtime_exception( $authorization_error );
		}

		return $result;
	}

	/**
	 * Re-evaluates edit availability, connector approval and the permission
	 * to use the WordPress AI image ability, when it selected the model.
	 *
	 * @param int    $wp_user_id Bound user ID.
	 * @param int    $site_id Bound site ID.
	 * @param string $connection_id Bound local connection ID.
	 * @param int    $connection_row_id Bound local connection row's primary key.
	 * @param string $session_revision Bound account revision.
	 * @param array{prompt:string,reference:string} $ability_input Validated edit input.
	 * @phpstan-impure
	 * @return bool
	 */
	private function is_edit_authorized( int $wp_user_id, int $site_id, string $connection_id, int $connection_row_id, string $session_revision, array $ability_input ): bool {
		if ( ! $this->edit_binding_is_current( $wp_user_id, $site_id, $connection_id, $connection_row_id, $session_revision )
			|| ! ImageEditing::is_available( $wp_user_id )
			|| ! ConnectorApprovalIntegration::current_consumer_is_approved() ) {
			return false;
		}
		return ! $this->bound_by_ability || ImageEditing::ability_edit_authorized( $ability_input );
	}

	/**
	 * Checks that the actor and link still own this edit, including when an
	 * auth-required failure arrives after a different account was connected.
	 *
	 * @param int    $wp_user_id Bound user ID.
	 * @param int    $site_id Bound site ID.
	 * @param string $connection_id Bound local connection ID.
	 * @param int    $connection_row_id Bound local connection row's primary key.
	 * @param string $session_revision Bound account revision.
	 * @phpstan-impure
	 * @return bool
	 */
	private function edit_binding_is_current( int $wp_user_id, int $site_id, string $connection_id, int $connection_row_id, string $session_revision ): bool {
		$current_site = function_exists( 'get_current_blog_id' ) ? (int) get_current_blog_id() : 1;
		if ( $current_site !== $site_id || get_current_user_id() !== $wp_user_id ) {
			return false;
		}

		WorkflowCapabilities::refresh_authorization_state( $wp_user_id );
		return WorkflowCapabilities::matches_connection( $wp_user_id, $connection_id, $session_revision, $connection_row_id );
	}

	/**
	 * Splits a prompt into text and at most one current reference image.
	 *
	 * Text from every message stays context, as for generation. A reference
	 * must be the only file, sit in the final user message and come with an
	 * instruction in that message. Tool parts are refused.
	 *
	 * @param array<int,Message> $prompt Prompt messages.
	 * @return array{text:string,reference:ImageReference|null}
	 */
	private function parse_prompt( array $prompt ): array {
		$messages     = array_values( $prompt );
		$last         = count( $messages ) - 1;
		$lines        = [];
		$file         = null;
		$current_text = false;

		foreach ( $messages as $index => $message ) {
			$parts = [];

			foreach ( $message->getParts() as $part ) {
				if ( null !== $part->getFunctionCall() || null !== $part->getFunctionResponse() ) {
					throw self::runtime_exception( esc_html__( 'Tool-call message parts are not supported for Codex image generation.', 'scriptorium-ai-provider-for-codex' ) );
				}

				$part_file = $part->getFile();

				if ( null !== $part_file ) {
					if ( $index !== $last || ! $message->getRole()->isUser() ) {
						throw self::runtime_exception( esc_html__( 'Only the current user message can include a reference image.', 'scriptorium-ai-provider-for-codex' ) );
					}

					if ( null !== $file ) {
						throw self::runtime_exception( esc_html__( 'Codex can edit one reference image at a time.', 'scriptorium-ai-provider-for-codex' ) );
					}

					$file = $part_file;
					continue;
				}

				if ( null !== $part->getText() ) {
					$parts[] = $part->getText();
				}
			}

			if ( [] === $parts ) {
				continue;
			}

			$joined = implode( "\n", $parts );

			if ( $index === $last && '' !== trim( $joined ) ) {
				$current_text = true;
			}

			$lines[] = $joined;
		}

		$input_text = trim( implode( "\n\n", $lines ) );

		if ( null === $file ) {
			if ( '' === $input_text ) {
				throw self::runtime_exception( esc_html__( 'Codex image generation requires a text prompt.', 'scriptorium-ai-provider-for-codex' ) );
			}

			return [
				'text'      => $input_text,
				'reference' => null,
			];
		}

		if ( ! $current_text ) {
			throw self::runtime_exception( esc_html__( 'Describe the change to make to the reference image.', 'scriptorium-ai-provider-for-codex' ) );
		}

		if ( strlen( $input_text ) > self::MAX_EDIT_TEXT_BYTES ) {
			throw self::runtime_exception( esc_html__( 'The image edit prompt is too long.', 'scriptorium-ai-provider-for-codex' ) );
		}

		return [
			'text'      => $input_text,
			'reference' => self::reference_from_file( $file ),
		];
	}

	/**
	 * Validates one inline reference file.
	 *
	 * @param File $file Prompt file.
	 * @return ImageReference
	 */
	private static function reference_from_file( File $file ): ImageReference {
		try {
			return ImageReference::from_file( $file );
		} catch ( ImageReferenceException $exception ) {
			// phpcs:ignore WordPress.Security.EscapeOutput.ExceptionNotEscaped -- Fixed safe messages without image data, escaped at the render boundary.
			throw self::runtime_exception( $exception->getMessage() );
		}
	}

	/**
	 * Whether any prompt part carries a file.
	 *
	 * @param array<int,Message> $prompt Prompt messages.
	 * @return bool
	 */
	private static function prompt_has_file( array $prompt ): bool {
		foreach ( $prompt as $message ) {
			foreach ( $message->getParts() as $part ) {
				if ( null !== $part->getFile() ) {
					return true;
				}
			}
		}

		return false;
	}

	/**
	 * Records a content-free edit log entry.
	 *
	 * @param string              $status success or error.
	 * @param string              $model_id Model ID.
	 * @param float|int           $started_at hrtime( true ) marker.
	 * @param int                 $wp_user_id User ID.
	 * @param string              $request_id Generated request UUID.
	 * @param string              $error_code Allowlisted error code.
	 * @param array<string,mixed> $usage Runtime token usage.
	 * @return void
	 */
	private static function record_edit( string $status, string $model_id, $started_at, int $wp_user_id, string $request_id, string $error_code = '', array $usage = [] ): void {
		$entry = [
			'status'       => $status,
			'request_kind' => 'image',
			'operation'    => 'codex:responses/image/edit',
			'model'        => $model_id,
			'duration_ms'  => self::elapsed_ms( $started_at ),
			'user_id'      => $wp_user_id,
			'request_id'   => $request_id,
		];

		if ( 'error' === $status ) {
			$entry['error_code'] = $error_code;
		} else {
			$entry['tokens_input']  = (int) ( $usage['inputTokens'] ?? 0 );
			$entry['tokens_output'] = (int) ( $usage['outputTokens'] ?? 0 );
		}

		RequestLogWriter::record( RequestLogWriter::build_private_entry( $entry ) );
	}

	/**
	 * Maps an edit runtime failure to a fixed reason.
	 *
	 * @param RuntimeRequestException $exception Runtime failure.
	 * @return string
	 */
	private static function edit_error_reason( RuntimeRequestException $exception ): string {
		$code   = sanitize_key( $exception->get_runtime_error_code() );
		$status = $exception->get_status_code();
		$known  = [
			'auth_required',
			'request_timeout',
			'invalid_reference',
			'request_too_large',
			'image_edit_unavailable',
			'session_revision_mismatch',
			'image_edit_failed',
			'response_too_large',
		];

		if ( Client::CONNECTOR_APPROVAL_ERROR_CODE === $code ) {
			return 'connector_not_approved';
		}

		if ( in_array( $code, $known, true ) ) {
			return $code;
		}

		if ( 0 === $status && 'invalid_request' === $code ) {
			// The Client refused to send: its messages are fixed preflight text.
			return 'runtime_preflight';
		}

		if ( 'invalid_request' === $code ) {
			return 'invalid_request';
		}

		if ( 404 === $status && 'not_found' === $code ) {
			return 'runtime_outdated';
		}

		if ( $exception->is_proxy_response() ) {
			return in_array( $status, [ 504, 524 ], true ) ? 'request_timeout' : 'runtime_unavailable';
		}

		if ( 0 === $status ) {
			$cause = strtolower( $exception->get_runtime_message() . ' ' . $exception->getMessage() );

			return false !== strpos( $cause, 'timed out' ) || false !== strpos( $cause, 'curl error 28' )
				? 'request_timeout'
				: 'runtime_unavailable';
		}

		if ( 504 === $status ) {
			return 'request_timeout';
		}

		if ( 413 === $status ) {
			return 'request_too_large';
		}

		if ( 409 === $status ) {
			return 'image_edit_unavailable';
		}

		if ( 400 === $status ) {
			return 'invalid_request';
		}

		if ( 401 === $status || 403 === $status ) {
			return 'runtime_unauthorized';
		}

		return 'image_edit_failed';
	}

	/**
	 * Maps an edit failure reason to an allowlisted Request Log code.
	 *
	 * @param string $reason Failure reason.
	 * @return string
	 */
	private static function edit_log_code( string $reason ): string {
		switch ( $reason ) {
			case 'runtime_outdated':
				return 'image_edit_unavailable';
			case 'runtime_unauthorized':
				return 'runtime_unavailable';
			case 'runtime_preflight':
				return 'invalid_request';
			default:
				return $reason;
		}
	}

	/**
	 * Returns a fixed, content-free edit failure message.
	 *
	 * @param string                  $reason Failure reason.
	 * @param RuntimeRequestException $exception Runtime failure.
	 * @return string
	 */
	private static function edit_error_message( string $reason, RuntimeRequestException $exception ): string {
		switch ( $reason ) {
			case 'auth_required':
				return esc_html__( 'The local Codex runtime no longer has a stored ChatGPT or Codex login for your WordPress account. Reconnect your account to refresh billing and model access.', 'scriptorium-ai-provider-for-codex' );
			case 'request_timeout':
				return esc_html__( 'The Codex image edit timed out. No image was returned.', 'scriptorium-ai-provider-for-codex' );
			case 'invalid_reference':
				return esc_html__( 'The local Codex runtime rejected the reference image.', 'scriptorium-ai-provider-for-codex' );
			case 'request_too_large':
				return esc_html__( 'The reference image is too large for Codex image editing.', 'scriptorium-ai-provider-for-codex' );
			case 'image_edit_unavailable':
				return esc_html__( 'Codex image editing is not available for your linked account. Refresh the Codex connection, or use another image provider to refine images.', 'scriptorium-ai-provider-for-codex' );
			case 'runtime_outdated':
				return esc_html__( 'The local Codex runtime does not support image editing. Update the Codex sidecar.', 'scriptorium-ai-provider-for-codex' );
			case 'session_revision_mismatch':
				return esc_html__( 'Your Codex account changed after its capabilities were checked. Refresh the connection and try again.', 'scriptorium-ai-provider-for-codex' );
			case 'connector_not_approved':
				return esc_html__( 'WordPress AI Connector Approval blocked the Codex image edit request. Approve the caller for the Codex connector or deactivate the Connector Approval experiment.', 'scriptorium-ai-provider-for-codex' );
			case 'runtime_preflight':
				return $exception->getMessage();
			case 'runtime_unavailable':
				return esc_html__( 'The local Codex runtime is not reachable.', 'scriptorium-ai-provider-for-codex' );
			case 'runtime_unauthorized':
				return esc_html__( 'The local Codex runtime refused the WordPress request. Check that the runtime bearer token in the Codex Provider settings matches the sidecar.', 'scriptorium-ai-provider-for-codex' );
			case 'response_too_large':
				return esc_html__( 'The local Codex runtime returned an oversized response.', 'scriptorium-ai-provider-for-codex' );
			case 'invalid_request':
				return esc_html__( 'The Codex image edit request was rejected.', 'scriptorium-ai-provider-for-codex' );
			default:
				return esc_html__( 'The Codex image edit did not complete. No image was returned.', 'scriptorium-ai-provider-for-codex' );
		}
	}

	/**
	 * Builds a safe request-log preview without image data or local paths.
	 *
	 * @param array<string,mixed> $response Runtime response.
	 * @return string
	 */
	private static function image_output_preview( array $response ): string {
		$mime_type = isset( $response['mimeType'] ) && '' !== (string) $response['mimeType']
			? (string) $response['mimeType']
			: 'image/png';
		$preview   = sprintf(
			/* translators: %s: image MIME type */
			__( 'Generated %s image.', 'scriptorium-ai-provider-for-codex' ),
			$mime_type
		);

		if ( isset( $response['revisedPrompt'] ) && '' !== (string) $response['revisedPrompt'] ) {
			$preview .= ' ' . sprintf(
				/* translators: %s: revised image prompt */
				__( 'Revised prompt: %s', 'scriptorium-ai-provider-for-codex' ),
				(string) $response['revisedPrompt']
			);
		}

		return $preview;
	}

}
