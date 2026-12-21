<?php
/**
 * Model metadata directory.
 *
 * @package AIProviderForCodex
 */

declare( strict_types=1 );

namespace AIProviderForCodex\Provider;

use WordPress\AiClient\Common\Exception\InvalidArgumentException;
use WordPress\AiClient\Files\Enums\FileTypeEnum;
use WordPress\AiClient\Providers\Contracts\ModelMetadataDirectoryInterface;
use WordPress\AiClient\Providers\Models\DTO\ModelMetadata;
use WordPress\AiClient\Providers\Models\DTO\SupportedOption;
use WordPress\AiClient\Providers\Models\Enums\CapabilityEnum;
use WordPress\AiClient\Providers\Models\Enums\OptionEnum;
use WordPress\AiClient\Messages\Enums\ModalityEnum;

if ( ! defined( 'ABSPATH' ) ) {
	exit;
}

/**
 * Provides the current request's effective model list.
 */
final class ModelCatalog implements ModelMetadataDirectoryInterface {

	/**
	 * Cached catalog payloads keyed by user ID for the current request.
	 *
	 * @var array<int,array<string,mixed>>
	 */
	private $catalogs = array();

	/**
	 * Returns model metadata for all configured models.
	 *
	 * @return array<int,ModelMetadata>
	 */
	public function listModelMetadata(): array {
		$catalog  = $this->get_catalog();
		$metadata = array();

		foreach ( $catalog['models'] as $model ) {
			$metadata[] = $this->create_metadata( $model, true === $catalog['codex_image_edit'] );
		}

		return $metadata;
	}

	/**
	 * Whether a model exists in the current request's effective model set.
	 *
	 * @param string $model_id Model ID.
	 * @return bool
	 */
	public function hasModelMetadata( string $model_id ): bool {
		return in_array( $model_id, $this->get_catalog()['model_ids'], true );
	}

	/**
	 * Returns model metadata by ID.
	 *
	 * @param string $model_id Model ID.
	 * @return ModelMetadata
	 */
	public function getModelMetadata( string $model_id ): ModelMetadata {
		$model = $this->get_model_entry( $model_id );

		if ( ! is_array( $model ) ) {
			throw self::invalid_argument_exception(
				sprintf( 'Unknown Codex model "%s".', esc_html( $model_id ) )
			);
		}

		return $this->create_metadata( $model, true === $this->get_catalog()['codex_image_edit'] );
	}

	/**
	 * Builds a metadata object for a model.
	 *
	 * The image model accepts a text and image prompt only when the user can
	 * refine images with Codex; plain text prompts are always accepted.
	 *
	 * @param array{id:string,label:string,kind?:string} $model Model entry.
	 * @param bool                                       $image_edit Whether verified image editing is available.
	 * @return ModelMetadata
	 */
	private function create_metadata( array $model, bool $image_edit = false ): ModelMetadata {
		if ( 'image' === (string) ( $model['kind'] ?? 'text' ) ) {
			$input_groups = [ [ ModalityEnum::text() ] ];

			if ( $image_edit && ModelCatalogState::IMAGE_MODEL_ID === $model['id'] ) {
				$input_groups[] = [ ModalityEnum::text(), ModalityEnum::image() ];
			}

			return new ModelMetadata(
				$model['id'],
				$model['label'],
				[
					CapabilityEnum::imageGeneration(),
					CapabilityEnum::chatHistory(),
				],
				[
					new SupportedOption( OptionEnum::inputModalities(), $input_groups ),
					new SupportedOption( OptionEnum::outputModalities(), [ [ ModalityEnum::image() ] ] ),
					new SupportedOption( OptionEnum::outputFileType(), [ FileTypeEnum::inline() ] ),
					new SupportedOption( OptionEnum::systemInstruction() ),
					new SupportedOption( OptionEnum::customOptions() ),
				]
			);
		}

		return new ModelMetadata(
			$model['id'],
			$model['label'],
			[
				CapabilityEnum::textGeneration(),
				CapabilityEnum::chatHistory(),
			],
			[
				new SupportedOption(
					OptionEnum::inputModalities(),
					[
						[ ModalityEnum::text() ],
						[ ModalityEnum::text(), ModalityEnum::image() ],
					]
				),
				new SupportedOption( OptionEnum::outputModalities(), [ [ ModalityEnum::text() ] ] ),
				new SupportedOption( OptionEnum::systemInstruction() ),
				new SupportedOption( OptionEnum::outputMimeType(), [ 'text/plain', 'application/json' ] ),
				new SupportedOption( OptionEnum::outputSchema() ),
				new SupportedOption( OptionEnum::customOptions() ),
			]
		);
	}

	/**
	 * Returns the current request's catalog payload.
	 *
	 * @return array<string,mixed>
	 */
	private function get_catalog(): array {
		$user_id = get_current_user_id();

		if ( ! isset( $this->catalogs[ $user_id ] ) ) {
			$catalog = ModelCatalogState::get_effective_catalog( $user_id );
			// Cached for the request like the model list; the image model
			// rechecks editing availability at generation time.
			$catalog['codex_image_edit'] = ImageEditing::is_available( $user_id );
			$this->catalogs[ $user_id ]  = $catalog;
		}

		return $this->catalogs[ $user_id ];
	}

	/**
	 * Returns the model entry for a given ID.
	 *
	 * @param string $model_id Model ID.
	 * @return array{id:string,label:string,kind?:string}|null
	 */
	private function get_model_entry( string $model_id ): ?array {
		foreach ( $this->get_catalog()['models'] as $model ) {
			if ( is_array( $model ) && isset( $model['id'] ) && $model_id === $model['id'] ) {
				return $model;
			}
		}

		return null;
	}

	/**
	 * Creates an invalid-argument exception without tripping output sniffs.
	 *
	 * @param string $message Plain-text exception message.
	 * @return InvalidArgumentException
	 */
	private static function invalid_argument_exception( string $message ): InvalidArgumentException {
		// phpcs:ignore WordPress.Security.EscapeOutput.ExceptionNotEscaped -- Exception messages are escaped at the render boundary.
		return new InvalidArgumentException( $message );
	}
}
