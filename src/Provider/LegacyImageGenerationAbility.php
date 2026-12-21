<?php
/**
 * Input validation adapter for the WordPress 7.0 Abilities API.
 *
 * @package AIProviderForCodex
 */

declare( strict_types=1 );

namespace AIProviderForCodex\Provider;

use WordPress\AI\Abilities\Image\Generate_Image;

if ( ! defined( 'ABSPATH' ) ) {
	exit;
}

/**
 * Preserves the native image ability and applies the reference guard on Core
 * versions before the wp_ability_validate_input hook was introduced.
 */
final class LegacyImageGenerationAbility extends Generate_Image {

	/**
	 * Validates the input before the inherited execute callback can drop a
	 * present but empty reference image.
	 *
	 * @param mixed $input Ability input.
	 * @return true|\WP_Error
	 */
	public function validate_input( $input = null ) {
		$result = ImageEditing::validate_ability_input( parent::validate_input( $input ), $input, ImageEditing::ABILITY );
		return is_wp_error( $result ) ? $result : true;
	}
}
