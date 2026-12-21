<?php
/**
 * Shared helpers for local-runtime-backed models.
 *
 * @package AIProviderForCodex
 */

declare( strict_types=1 );

namespace AIProviderForCodex\Models;

use RuntimeException;

if ( ! defined( 'ABSPATH' ) ) {
	exit;
}

/**
 * Small shared helpers for local runtime model implementations.
 */
trait LocalRuntimeModelTrait {

	/**
	 * Returns elapsed whole milliseconds since an hrtime( true ) marker.
	 *
	 * @param float|int $started_at Start marker captured from hrtime( true ).
	 * @return int
	 */
	private static function elapsed_ms( $started_at ): int {
		return (int) round( ( hrtime( true ) - $started_at ) / 1e6 );
	}

	/**
	 * Let local observers count preflight refusals separately from generation
	 * attempts. No account, model, prompt or exception is sent to the hook.
	 */
	private static function notify_preflight_rejection( string $kind, string $reason ): void {
		try {
			/**
			 * Fires when model authorization or catalog validation fails before generation.
			 *
			 * @param string $kind   Text or image.
			 * @param string $reason authentication_required or model_unavailable.
			 */
			do_action( 'codex_provider_preflight_rejected', $kind, $reason );
		} catch ( \Throwable $exception ) {
			// A diagnostic observer must never replace the original refusal.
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
