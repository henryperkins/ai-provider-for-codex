<?php
/**
 * Aborts an unstarted Workspace turn before AI 1.6 saves rejected input.
 *
 * @package AIProviderForCodex
 */

declare( strict_types=1 );

namespace AIProviderForCodex\Workspace;

if ( ! defined( 'ABSPATH' ) ) {
	exit;
}

final class InputTooLarge extends \RuntimeException {}
