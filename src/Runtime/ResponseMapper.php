<?php
/**
 * Local runtime response normalization helpers.
 *
 * @package AIProviderForCodex
 */

declare( strict_types=1 );

namespace AIProviderForCodex\Runtime;

use AIProviderForCodex\Auth\ConnectionRepository;
use AIProviderForCodex\Auth\ConnectionSnapshotRepository;
use AIProviderForCodex\Models\ImageReference;
use RuntimeException;
use WordPress\AiClient\Files\DTO\File;
use WordPress\AiClient\Messages\DTO\MessagePart;
use WordPress\AiClient\Messages\DTO\ModelMessage;
use WordPress\AiClient\Providers\DTO\ProviderMetadata;
use WordPress\AiClient\Providers\Models\DTO\ModelMetadata;
use WordPress\AiClient\Results\DTO\Candidate;
use WordPress\AiClient\Results\DTO\GenerativeAiResult;
use WordPress\AiClient\Results\DTO\TokenUsage;
use WordPress\AiClient\Results\Enums\FinishReasonEnum;

if ( ! defined( 'ABSPATH' ) ) {
	exit;
}

/**
 * Maps runtime payloads into local storage and AI Client DTOs.
 */
final class ResponseMapper {

	/**
	 * Stores a runtime snapshot locally.
	 *
	 * @param int                 $wp_user_id User ID.
	 * @param string              $connection_id Local connection ID.
	 * @param array<string,mixed> $payload Runtime payload.
	 * @return void
	 */
	public static function store_connection_snapshot( int $wp_user_id, string $connection_id, array $payload ): void {
		$payload['connectionId'] = $connection_id;
		$payload['status']       = sanitize_text_field( (string) ( $payload['status'] ?? 'linked' ) );
		// An authoritative snapshot replaces capabilities wholesale. Legacy
		// partial updates must not preserve old workflow claims when a fresh
		// runtime snapshot omits the workflows object.
		$payload['capabilities'] = is_array( $payload['capabilities'] ?? null ) ? $payload['capabilities'] : array();

		ConnectionRepository::upsert( $wp_user_id, $payload );
		ConnectionSnapshotRepository::upsert( $connection_id, $payload, 'ready' );
	}

	/**
	 * Creates a GenerativeAiResult from a runtime text response.
	 *
	 * @param array<string,mixed> $payload Runtime payload.
	 * @param ProviderMetadata    $provider_metadata Provider metadata.
	 * @param ModelMetadata       $model_metadata Model metadata.
	 * @param bool                $require_json Whether text output must be valid JSON.
	 * @return GenerativeAiResult
	 */
	public static function to_generative_ai_result(
		array $payload,
		ProviderMetadata $provider_metadata,
		ModelMetadata $model_metadata,
		bool $require_json = false
	): GenerativeAiResult {
		$text = self::extract_output_text( $payload );

		if ( $require_json ) {
			json_decode( $text );

			if ( JSON_ERROR_NONE !== json_last_error() ) {
				throw self::runtime_exception( esc_html__( 'The local Codex runtime response did not include valid JSON output.', 'scriptorium-ai-provider-for-codex' ) );
			}
		}

		$usage_input      = (int) ( $payload['usage']['inputTokens'] ?? 0 );
		$usage_completion = (int) ( $payload['usage']['outputTokens'] ?? 0 );
		$usage_reasoning  = isset( $payload['usage']['reasoningOutputTokens'] ) ? (int) $payload['usage']['reasoningOutputTokens'] : null;
		$total_tokens     = $usage_input + $usage_completion;

		return new GenerativeAiResult(
			(string) ( $payload['requestId'] ?? wp_generate_uuid4() ),
			[
				new Candidate(
					new ModelMessage(
						[
							new MessagePart( $text ),
						]
					),
					self::finish_reason( $payload['finishReason'] ?? 'stop' )
				),
			],
			new TokenUsage( $usage_input, $usage_completion, $total_tokens, $usage_reasoning ),
			$provider_metadata,
			$model_metadata,
			[
				'account'    => $payload['account'] ?? [],
				'rateLimits' => $payload['rateLimits'] ?? [],
			]
		);
	}

	/**
	 * Creates a GenerativeAiResult from a runtime image response.
	 *
	 * @param array<string,mixed> $payload Runtime payload.
	 * @param ProviderMetadata    $provider_metadata Provider metadata.
	 * @param ModelMetadata       $model_metadata Model metadata.
	 * @return GenerativeAiResult
	 */
	public static function to_image_generative_ai_result(
		array $payload,
		ProviderMetadata $provider_metadata,
		ModelMetadata $model_metadata
	): GenerativeAiResult {
		$image_base64 = isset( $payload['imageBase64'] ) ? (string) $payload['imageBase64'] : '';
		$image_base64 = (string) preg_replace( '/\s+/', '', $image_base64 );

		if ( '' === $image_base64 ) {
			throw self::runtime_exception( esc_html__( 'The local Codex runtime response did not include image data.', 'scriptorium-ai-provider-for-codex' ) );
		}

		$mime_type = isset( $payload['mimeType'] ) && '' !== (string) $payload['mimeType'] ? (string) $payload['mimeType'] : 'image/png';

		if ( 'image/png' !== $mime_type ) {
			throw self::runtime_exception( esc_html__( 'The local Codex runtime returned an unsupported image MIME type.', 'scriptorium-ai-provider-for-codex' ) );
		}

		$additional_data = [
			'account'    => $payload['account'] ?? [],
			'rateLimits' => $payload['rateLimits'] ?? [],
		];

		if ( isset( $payload['revisedPrompt'] ) && '' !== (string) $payload['revisedPrompt'] ) {
			$additional_data['revisedPrompt'] = (string) $payload['revisedPrompt'];
		}

		if ( isset( $payload['artifacts'] ) && is_array( $payload['artifacts'] ) ) {
			$additional_data['artifacts'] = $payload['artifacts'];
		}

		if ( isset( $payload['runtimeModel'] ) && '' !== (string) $payload['runtimeModel'] ) {
			$additional_data['runtimeModel'] = (string) $payload['runtimeModel'];
		}

		return self::image_result(
			(string) ( $payload['requestId'] ?? wp_generate_uuid4() ),
			new File( $image_base64, $mime_type ),
			self::finish_reason( $payload['finishReason'] ?? 'stop' ),
			is_array( $payload['usage'] ?? null ) ? $payload['usage'] : [],
			$provider_metadata,
			$model_metadata,
			$additional_data
		);
	}

	/**
	 * Creates a GenerativeAiResult from a verified image edit response.
	 *
	 * The response must answer this exact request: contract version 1, the
	 * edit operation, the generated request ID, the SHA-256 of the submitted
	 * reference, one PNG image, the requested model and a normal finish. The
	 * image must be canonical base64 of one bounded, fully decodable PNG.
	 * Only allowlisted fields reach the result: account, rate limits, local
	 * artifacts, saved paths and revised prompts stay private.
	 *
	 * @param array<string,mixed>                       $payload Runtime payload.
	 * @param array{requestId:string,sourceSha256:string} $expected Request identity.
	 * @param ProviderMetadata                          $provider_metadata Provider metadata.
	 * @param ModelMetadata                             $model_metadata Model metadata.
	 * @return GenerativeAiResult
	 * @throws RuntimeException When the response does not match the request.
	 * @throws \InvalidArgumentException When the image is not one valid PNG.
	 */
	public static function to_edit_result(
		array $payload,
		array $expected,
		ProviderMetadata $provider_metadata,
		ModelMetadata $model_metadata
	): GenerativeAiResult {
		$request_id = $expected['requestId'];
		$source     = $expected['sourceSha256'];

		if (
			1 !== ( $payload['contractVersion'] ?? null )
			|| 'edit' !== ( $payload['operation'] ?? null )
			|| '' === $request_id
			|| ! is_string( $payload['requestId'] ?? null )
			|| ! hash_equals( $request_id, $payload['requestId'] )
			|| 1 !== preg_match( '/^[0-9a-f]{64}$/', $source )
			|| ! is_string( $payload['sourceSha256'] ?? null )
			|| ! hash_equals( $source, $payload['sourceSha256'] )
			|| 'image/png' !== ( $payload['mimeType'] ?? null )
			|| 1 !== ( $payload['imageCount'] ?? null )
			|| $model_metadata->getId() !== ( $payload['model'] ?? null )
			|| 'stop' !== ( $payload['finishReason'] ?? null )
		) {
			throw self::runtime_exception( esc_html__( 'The Codex image edit response did not match the request.', 'scriptorium-ai-provider-for-codex' ) );
		}

		$image_base64 = $payload['imageBase64'] ?? null;
		ImageReference::validate_output_png( $image_base64 );

		return self::image_result(
			$request_id,
			new File( 'data:image/png;base64,' . (string) $image_base64 ),
			FinishReasonEnum::stop(),
			is_array( $payload['usage'] ?? null ) ? $payload['usage'] : [],
			$provider_metadata,
			$model_metadata,
			[ 'operation' => 'edit' ]
		);
	}

	/**
	 * Builds a one-image result.
	 *
	 * @param string              $request_id Request ID.
	 * @param File                $file Image file.
	 * @param FinishReasonEnum    $finish_reason Finish reason.
	 * @param array<string,mixed> $usage Runtime token usage.
	 * @param ProviderMetadata    $provider_metadata Provider metadata.
	 * @param ModelMetadata       $model_metadata Model metadata.
	 * @param array<string,mixed> $additional_data Result additional data.
	 * @return GenerativeAiResult
	 */
	private static function image_result(
		string $request_id,
		File $file,
		FinishReasonEnum $finish_reason,
		array $usage,
		ProviderMetadata $provider_metadata,
		ModelMetadata $model_metadata,
		array $additional_data
	): GenerativeAiResult {
		$usage_input      = (int) ( $usage['inputTokens'] ?? 0 );
		$usage_completion = (int) ( $usage['outputTokens'] ?? 0 );
		$usage_reasoning  = isset( $usage['reasoningOutputTokens'] ) ? (int) $usage['reasoningOutputTokens'] : null;

		return new GenerativeAiResult(
			$request_id,
			[
				new Candidate(
					new ModelMessage(
						[
							new MessagePart( $file ),
						]
					),
					$finish_reason
				),
			],
			new TokenUsage( $usage_input, $usage_completion, $usage_input + $usage_completion, $usage_reasoning ),
			$provider_metadata,
			$model_metadata,
			$additional_data
		);
	}

	/**
	 * Extracts text content from a runtime payload.
	 *
	 * @param array<string,mixed> $payload Runtime payload.
	 * @return string
	 */
	private static function extract_output_text( array $payload ): string {
		if ( isset( $payload['outputText'] ) && '' !== (string) $payload['outputText'] ) {
			return (string) $payload['outputText'];
		}

		if ( isset( $payload['structuredOutput'] ) ) {
			$json = wp_json_encode( $payload['structuredOutput'] );

			if ( false !== $json ) {
				return $json;
			}
		}

		throw self::runtime_exception( esc_html__( 'The local Codex runtime response did not include text output.', 'scriptorium-ai-provider-for-codex' ) );
	}

	/**
	 * Normalizes runtime finish reasons.
	 *
	 * @param string $value Raw finish reason.
	 * @return FinishReasonEnum
	 */
	private static function finish_reason( string $value ): FinishReasonEnum {
		switch ( $value ) {
			case 'length':
				return FinishReasonEnum::length();
			case 'content_filter':
				return FinishReasonEnum::contentFilter();
			case 'tool_calls':
				return FinishReasonEnum::toolCalls();
			case 'error':
				return FinishReasonEnum::error();
			case 'stop':
			default:
				return FinishReasonEnum::stop();
		}
	}

	/**
	 * Creates a runtime exception without tripping output sniffs.
	 *
	 * @param string $message Plain-text exception message.
	 * @return RuntimeException
	 */
	private static function runtime_exception( string $message ): RuntimeException {
		// phpcs:ignore WordPress.Security.EscapeOutput.ExceptionNotEscaped -- Exception messages are escaped at the render boundary.
		return new RuntimeException( $message );
	}
}
