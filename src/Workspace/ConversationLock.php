<?php
/**
 * Serializes Workspace turns using the conversation's site and shared post slug.
 *
 * @package AIProviderForCodex
 */

declare( strict_types=1 );

namespace AIProviderForCodex\Workspace;

use WP_Error;
use WP_REST_Request;

if ( ! defined( 'ABSPATH' ) ) {
	exit;
}

/**
 * A named lock covers both reads and the final save, including failure paths.
 * There is no transaction or table lock while the model runs. Different
 * conversations, polling and cancellation do not wait behind this turn.
 */
final class ConversationLock {
	/** @var array<string,bool> */
	private static $held = array();

	/** @var string */
	private $name;

	public function __construct( string $id ) {
		global $wpdb;
		// An ID assigned inside the controller isn't shared until the first save.
		$this->name = '' === $id ? '' : hash( 'sha256', 'codex-workspace:' . $wpdb->prefix . ':' . strtolower( $id ) );
	}

	public static function busy(): WP_Error {
		return new WP_Error(
			'workspace_conversation_busy',
			__( 'This Workspace conversation is busy. Wait for the current turn to finish and try again.', 'scriptorium-ai-provider-for-codex' ),
			array( 'status' => 409 )
		);
	}

	public function acquire(): bool {
		global $wpdb;
		if ( '' === $this->name ) {
			return true;
		}
		// phpcs:ignore WordPress.DB.DirectDatabaseQuery.DirectQuery, WordPress.DB.DirectDatabaseQuery.NoCaching -- Only the active database session can own this lock.
		if ( isset( self::$held[ $this->name ] ) || '1' !== (string) $wpdb->get_var( $wpdb->prepare( 'SELECT GET_LOCK(%s, 0)', $this->name ) ) ) {
			return false;
		}
		self::$held[ $this->name ] = true;
		return true;
	}

	public function release(): void {
		global $wpdb;
		if ( '' !== $this->name && isset( self::$held[ $this->name ] ) ) {
			unset( self::$held[ $this->name ] );
			// phpcs:ignore WordPress.DB.DirectDatabaseQuery.DirectQuery, WordPress.DB.DirectDatabaseQuery.NoCaching -- Connection-scoped advisory lock.
			$wpdb->get_var( $wpdb->prepare( 'SELECT RELEASE_LOCK(%s)', $this->name ) );
		}
	}

	/**
	 * When Core runs the original controller, nested REST callbacks must not
	 * release the outer request's lock.
	 */
	public function release_after_callback( WP_REST_Request $request ): void {
		$release = function ( $response, $handler, $current ) use ( $request, &$release ) {
			if ( $request === $current ) {
				remove_filter( 'rest_request_after_callbacks', $release );
				$this->release();
			}
			return $response;
		};
		add_filter( 'rest_request_after_callbacks', $release, 10, 3 );
	}
}
