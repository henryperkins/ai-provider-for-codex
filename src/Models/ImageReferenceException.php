<?php
/**
 * Safe, machine-readable image reference failure.
 *
 * @package AIProviderForCodex
 */

declare( strict_types=1 );

namespace AIProviderForCodex\Models;

if ( ! defined( 'ABSPATH' ) ) {
	exit;
}

/**
 * Carries one of the fixed image edit error codes and a message without image data.
 */
final class ImageReferenceException extends \InvalidArgumentException {

	/**
	 * Fixed error code: invalid_reference, request_too_large or image_edit_unavailable.
	 *
	 * @var string
	 */
	private $error_code;

	/**
	 * Creates the exception.
	 *
	 * @param string $error_code Fixed error code.
	 * @param string $message Safe message without image data or paths.
	 */
	public function __construct( string $error_code, string $message ) {
		parent::__construct( $message );
		$this->error_code = $error_code;
	}

	/**
	 * Returns the fixed error code.
	 *
	 * @return string
	 */
	public function get_error_code(): string {
		return $this->error_code;
	}
}
