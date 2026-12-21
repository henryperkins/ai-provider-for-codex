<?php
/**
 * Codex reference-image editing availability and WordPress AI integration.
 *
 * @package AIProviderForCodex
 */

declare( strict_types=1 );

namespace AIProviderForCodex\Provider;

use AIProviderForCodex\Models\CodexImageGenerationModel;
use AIProviderForCodex\Models\ImageReference;
use AIProviderForCodex\Models\ImageReferenceException;
use AIProviderForCodex\Runtime\Settings;
use WordPress\AiClient\AiClient;
use WP_Error;

if ( ! defined( 'ABSPATH' ) ) {
	exit;
}

/**
 * Decides whether the current user can refine images with Codex, and keeps
 * WordPress AI's image ability from silently turning an edit into generation.
 *
 * Every check is passive: stored snapshot evidence, site options and the
 * local PHP image libraries. Nothing here starts a runtime request.
 */
final class ImageEditing {

	/**
	 * WordPress AI's image generation and refinement ability.
	 */
	public const ABILITY = 'ai/image-generation';

	/**
	 * Fallback feature ID when the WordPress AI feature class is absent.
	 */
	private const FEATURE_ID = 'image-generation';

	/**
	 * WordPress AI image generation feature class.
	 */
	private const FEATURE_CLASS = 'WordPress\\AI\\Features\\Image_Generation\\Image_Generation';

	/**
	 * Maximum remembered reference checks per request.
	 */
	private const CHECK_CACHE_SIZE = 4;

	/**
	 * Reference checks for this request, keyed by a digest of the data URI.
	 *
	 * WordPress validates ability input before and after sanitization, so the
	 * same reference would otherwise be fully decoded several times.
	 *
	 * @var array<string,array{sha256:string,code:string,message:string}>
	 */
	private static $checks = array();

	/**
	 * Returns whether the user can refine an image with Codex, and why not.
	 *
	 * @param int $wp_user_id User ID.
	 * @return array{generation:bool,available:bool,reason:string,sessionRevision:string}
	 */
	public static function availability( int $wp_user_id ): array {
		$result = array(
			'generation'      => false,
			'available'       => false,
			'reason'          => 'not_logged_in',
			'sessionRevision' => '',
		);

		if ( $wp_user_id <= 0 ) {
			return $result;
		}

		$catalog              = ModelCatalogState::get_effective_catalog( $wp_user_id );
		$result['generation'] = in_array( ModelCatalogState::IMAGE_MODEL_ID, $catalog['image_model_ids'], true );

		if ( ! $result['generation'] ) {
			$result['reason'] = 'image_generation_unavailable';
			return $result;
		}

		if ( ! Settings::is_image_editing_enabled() ) {
			$result['reason'] = 'disabled';
			return $result;
		}

		$capabilities = WorkflowCapabilities::for_user( $wp_user_id );
		$revision     = $capabilities['sessionRevision'];

		if (
			! WorkflowCapabilities::is_valid( $capabilities )
			|| true !== $capabilities['imageEditing']
			|| ModelCatalogState::IMAGE_MODEL_ID !== ( $capabilities['imageModel'] ?? null )
			|| '' === $revision
		) {
			$result['reason'] = 'unverified';
			return $result;
		}

		if ( ! ImageReference::decoder_available() ) {
			$result['reason'] = 'decoder_unavailable';
			return $result;
		}

		$result['available']       = true;
		$result['reason']          = '';
		$result['sessionRevision'] = $revision;

		return $result;
	}

	/**
	 * Whether the user can refine an image with Codex.
	 *
	 * @param int $wp_user_id User ID.
	 * @return bool
	 */
	public static function is_available( int $wp_user_id ): bool {
		return self::availability( $wp_user_id )['available'];
	}

	/**
	 * Returns the passive image status shown on the Connectors and account screens.
	 *
	 * @param int $wp_user_id User ID.
	 * @return array{generation:bool,editing:bool,editingReason:string,editingMessage:string}
	 */
	public static function status_for_user( int $wp_user_id ): array {
		$availability = self::availability( $wp_user_id );

		return array(
			'generation'     => $availability['generation'],
			'editing'        => $availability['available'],
			'editingReason'  => $availability['reason'],
			'editingMessage' => self::reason_message( $availability['reason'] ),
		);
	}

	/**
	 * Explains an image editing availability reason.
	 *
	 * @param string $reason Reason from availability().
	 * @return string
	 */
	public static function reason_message( string $reason ): string {
		switch ( $reason ) {
			case '':
				return __( 'Codex can generate new images and refine a reference image for your account.', 'scriptorium-ai-provider-for-codex' );
			case 'not_logged_in':
				return __( 'Log in to WordPress to use Codex images.', 'scriptorium-ai-provider-for-codex' );
			case 'image_generation_unavailable':
				return __( 'Your linked Codex account does not report image generation, so Codex can neither generate nor refine images.', 'scriptorium-ai-provider-for-codex' );
			case 'disabled':
				return __( 'A site administrator turned off Codex image editing. Codex can still generate new images.', 'scriptorium-ai-provider-for-codex' );
			case 'decoder_unavailable':
				return __( 'This site has no PHP image library (GD or Imagick) that can check reference images, so Codex can generate new images but cannot refine them.', 'scriptorium-ai-provider-for-codex' );
			case 'unverified':
			default:
				return __( 'The Codex runtime has not verified an edit-only image operation for your account, so Codex can generate new images but cannot refine a reference image.', 'scriptorium-ai-provider-for-codex' );
		}
	}

	/**
	 * Rejects a present but unusable `reference` before WordPress AI drops it.
	 *
	 * WordPress AI treats an empty reference as omitted and would generate a
	 * new image instead, so `""`, `"0"` and non-string values are refused
	 * whenever Codex serves image generation. When the account can edit, any
	 * other reference must also be one valid inline raster image. Without
	 * verified editing the SDK refuses a Codex edit at model selection.
	 *
	 * Runs before and after WordPress sanitizes the input. A prior failure is
	 * returned unchanged.
	 *
	 * @param bool|WP_Error $is_valid Prior validation result.
	 * @param mixed         $input Ability input.
	 * @param mixed         $ability_name Ability name.
	 * @return bool|WP_Error
	 */
	public static function validate_ability_input( $is_valid, $input = null, $ability_name = '' ) {
		if (
			true !== $is_valid
			|| self::ABILITY !== $ability_name
			|| ! is_array( $input )
			|| ! array_key_exists( 'reference', $input )
			|| ! self::codex_selected()
		) {
			return $is_valid;
		}

		$reference = $input['reference'];

		if ( ! is_string( $reference ) || '' === $reference || '0' === $reference ) {
			return self::input_error( 'invalid_reference', __( 'The reference image is invalid.', 'scriptorium-ai-provider-for-codex' ) );
		}

		if ( ! self::is_available( get_current_user_id() ) ) {
			return $is_valid;
		}

		$check = self::check_data_uri( $reference );

		if ( '' !== $check['code'] ) {
			return self::input_error( $check['code'], $check['message'] );
		}

		return $is_valid;
	}

	/**
	 * The Abilities API before WordPress 7.1 lacks the input-validation filter.
	 * Use the native ability's supported class registration point on those
	 * releases, retaining its input/output schemas and execution callback.
	 *
	 * @param array<string,mixed> $args Ability registration arguments.
	 * @param string              $name Ability name.
	 * @return array<string,mixed>
	 */
	public static function guard_legacy_ability_registration( array $args, string $name ): array {
		if ( self::ABILITY === $name && ! self::has_native_ability_filters()
			&& 'WordPress\\AI\\Abilities\\Image\\Generate_Image' === ( $args['ability_class'] ?? null ) ) {
			$args['ability_class'] = LegacyImageGenerationAbility::class;
		}
		return $args;
	}

	/**
	 * Re-evaluates the image ability's own permission, including WordPress
	 * AI 1.6's feature-access permission backfill on Core 7.0.
	 *
	 * @param array{prompt:string,reference:string} $input Validated edit input.
	 * @return bool
	 */
	public static function ability_edit_authorized( array $input ): bool {
		try {
			$ability = function_exists( 'wp_get_ability' ) ? wp_get_ability( self::ABILITY ) : null;
			if ( ! $ability instanceof \WP_Ability ) {
				return false;
			}
			return true === $ability->check_permissions( $input );
		} catch ( \Throwable $exception ) {
			return false;
		}
	}

	/** @return bool Whether Core provides the Abilities API 7.1 filters. */
	private static function has_native_ability_filters(): bool {
		return version_compare( (string) get_bloginfo( 'version' ), '7.1-alpha', '>=' );
	}

	/**
	 * Binds a WordPress AI refinement to a per-call Codex model clone.
	 *
	 * The clone accepts only the reference whose SHA-256 matches the one the
	 * ability received, so a removed or replaced file is refused before any
	 * runtime request. Bind even without verified editing: a builder filter
	 * removing the reference must not make an unavailable edit eligible for
	 * ordinary generation. An invalid reference binds an empty digest.
	 *
	 * @param mixed       $builder Prompt builder.
	 * @param mixed       $prompt Assembled prompt (unused).
	 * @param string|null $reference_image Reference image data URI, or null.
	 * @return mixed
	 */
	public static function bind_prompt_builder( $builder, $prompt = '', $reference_image = null ) {
		unset( $prompt );

		if (
			! $builder instanceof \WP_AI_Client_Prompt_Builder
			|| ! is_string( $reference_image )
			|| '' === $reference_image
			|| ! self::codex_selected()
		) {
			return $builder;
		}

		try {
			$model = AiClient::defaultRegistry()->getProviderModel( 'codex', ModelCatalogState::IMAGE_MODEL_ID );
		} catch ( \Throwable $exception ) {
			return $builder;
		}

		if ( ! $model instanceof CodexImageGenerationModel ) {
			return $builder;
		}

		$builder->using_model( $model->for_edit( self::check_data_uri( $reference_image )['sha256'], true ) );

		return $builder;
	}

	/**
	 * Whether WordPress AI's image feature would send its request to Codex.
	 *
	 * @return bool
	 */
	private static function codex_selected(): bool {
		$developer = self::developer_model_config();

		if ( '' !== $developer['provider'] ) {
			return 'codex' === $developer['provider']
				&& ( '' === $developer['model'] || ModelCatalogState::IMAGE_MODEL_ID === $developer['model'] );
		}

		if ( ! function_exists( 'WordPress\\AI\\get_preferred_image_models' ) ) {
			return false;
		}

		$models = \WordPress\AI\get_preferred_image_models();

		// Comparing the whole pair also rejects a malformed filtered entry.
		return array( 'codex', ModelCatalogState::IMAGE_MODEL_ID ) === reset( $models );
	}

	/**
	 * Reads the developer provider and model saved for WordPress AI's image feature.
	 *
	 * @return array{provider:string,model:string}
	 */
	private static function developer_model_config(): array {
		if ( ! function_exists( 'WordPress\\AI\\get_feature_developer_model_config' ) ) {
			return array(
				'provider' => '',
				'model'    => '',
			);
		}

		$feature_id = class_exists( self::FEATURE_CLASS ) && is_callable( array( self::FEATURE_CLASS, 'get_id' ) )
			? (string) call_user_func( array( self::FEATURE_CLASS, 'get_id' ) )
			: self::FEATURE_ID;
		$config     = \WordPress\AI\get_feature_developer_model_config( $feature_id );

		return array(
			'provider' => is_array( $config ) ? trim( (string) ( $config['provider'] ?? '' ) ) : '',
			'model'    => is_array( $config ) ? trim( (string) ( $config['model'] ?? '' ) ) : '',
		);
	}

	/**
	 * Validates a reference data URI once per request.
	 *
	 * @param string $data_uri Reference data URI.
	 * @return array{sha256:string,code:string,message:string}
	 */
	private static function check_data_uri( string $data_uri ): array {
		$key = hash( 'sha256', $data_uri );

		if ( isset( self::$checks[ $key ] ) ) {
			return self::$checks[ $key ];
		}

		try {
			$check = array(
				'sha256'  => ImageReference::from_data_uri( $data_uri )->sha256(),
				'code'    => '',
				'message' => '',
			);
		} catch ( ImageReferenceException $exception ) {
			$check = array(
				'sha256'  => '',
				'code'    => $exception->get_error_code(),
				'message' => $exception->getMessage(),
			);
		}

		if ( count( self::$checks ) >= self::CHECK_CACHE_SIZE ) {
			array_shift( self::$checks );
		}

		self::$checks[ $key ] = $check;

		return $check;
	}

	/**
	 * Creates an ability input error with an HTTP status.
	 *
	 * @param string $code Fixed error code.
	 * @param string $message Safe message without image data.
	 * @return WP_Error
	 */
	private static function input_error( string $code, string $message ): WP_Error {
		return new WP_Error(
			$code,
			$message,
			array( 'status' => 'request_too_large' === $code ? 413 : 400 )
		);
	}
}
