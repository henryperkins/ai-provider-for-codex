<?php
/**
 * Local runtime-backed connection workflows.
 *
 * @package AIProviderForCodex
 */

declare( strict_types=1 );

namespace AIProviderForCodex\Auth;

use AIProviderForCodex\Provider\ModelCatalogState;
use AIProviderForCodex\Runtime\Client;
use AIProviderForCodex\Runtime\ResponseMapper;
use AIProviderForCodex\Runtime\RuntimeRequestException;
use AIProviderForCodex\Runtime\Settings;
use RuntimeException;

if ( ! defined( 'ABSPATH' ) ) {
	exit;
}

/**
 * Starts, polls, refreshes, and disconnects user links.
 */
final class ConnectionService {
	public const LINK_EPOCH_META = 'codex_provider_link_epoch';

	/**
	 * Local mutations must hold a per-user database lock across the final
	 * comparison and all writes. Network requests always run outside the lock.
	 * A nested mutation in the same PHP request is rejected instead of
	 * re-entering MySQL's connection-scoped advisory lock.
	 *
	 * @var array<string,true>
	 */
	private static $held_write_locks = array();

	/**
	 * Starts the local runtime connect flow for a user.
	 *
	 * @param int $wp_user_id User ID.
	 * @return array<string,mixed>
	 */
	public function start_connect( int $wp_user_id ): array {
		if ( ! Settings::has_required_configuration() ) {
			throw self::runtime_exception( esc_html__( 'The local Codex runtime settings are incomplete.', 'scriptorium-ai-provider-for-codex' ) );
		}

		$user = get_userdata( $wp_user_id );

		if ( ! $user ) {
			throw self::runtime_exception( esc_html__( 'The current user could not be loaded.', 'scriptorium-ai-provider-for-codex' ) );
		}

		$existing_connection = $this->reuse_stored_auth( $wp_user_id );

		if ( null !== $existing_connection ) {
			return $existing_connection;
		}

		$link_before = self::current_link( $wp_user_id );
		$client   = new Client();
		$response = $client->post(
			'/v1/login/start',
			[
				'wpUserId'    => $wp_user_id,
				'email'       => $user->user_email,
				'displayName' => $user->display_name,
			]
		);

		if ( empty( $response['authSessionId'] ) || empty( $response['verificationUrl'] ) || empty( $response['userCode'] ) ) {
			throw self::runtime_exception( esc_html__( 'The local Codex runtime returned an incomplete login response.', 'scriptorium-ai-provider-for-codex' ) );
		}

		self::with_write_lock( $wp_user_id, static function () use ( $wp_user_id, $link_before, $response ): void {
			self::assert_refresh_link( $wp_user_id, $link_before );
			self::advance_link_epoch( $wp_user_id );
			PendingConnectionRepository::upsert( $wp_user_id, $response );
		} );

		return $response;
	}

	/**
	 * Polls the local runtime status for a pending user login.
	 *
	 * @param int $wp_user_id User ID.
	 * @return array<string,mixed>
	 */
	public function poll_connect_status( int $wp_user_id ): array {
		$pending = PendingConnectionRepository::get_for_user( $wp_user_id );

		if ( ! $pending || empty( $pending['authSessionId'] ) ) {
			return [
				'status' => 'missing',
			];
		}

		if ( 'error' === sanitize_key( (string) ( $pending['status'] ?? 'pending' ) ) ) {
			return $pending;
		}

		$response = $this->runtime_connect_status( $wp_user_id, $pending );

		$status = sanitize_key( (string) ( $response['status'] ?? 'pending' ) );

		if ( 'pending' === $status ) {
			self::update_pending_if_current( $wp_user_id, (string) $pending['authSessionId'], $response );
			return $response;
		}

		if ( 'error' === $status ) {
			self::update_pending_if_current( $wp_user_id, (string) $pending['authSessionId'], $response );

			return PendingConnectionRepository::get_for_user( $wp_user_id ) ?? $response;
		}

		if ( 'missing' === $status ) {
			return $this->recover_missing_connect_session( $wp_user_id, $pending, $response );
		}

		if ( 'completed' !== $status ) {
			self::update_pending_if_current( $wp_user_id, (string) $pending['authSessionId'], null );
			return self::connect_error_response(
				esc_html__( 'The local Codex runtime returned an unexpected login status.', 'scriptorium-ai-provider-for-codex' )
			);
		}

		try {
			$connection_id = $this->connection_id_for_user( $wp_user_id );
			$snapshot      = $this->refresh_snapshot( $wp_user_id, $connection_id, (string) $pending['authSessionId'] );
		} catch ( RuntimeRequestException $exception ) {
			if ( $exception->is_auth_required() ) {
				return $this->build_missing_connect_response(
					(string) $pending['authSessionId'],
					$exception->getMessage()
				);
			}

			$this->persist_retryable_connect_state( $wp_user_id, $pending, $response, $exception->getMessage() );

			return self::connect_error_response( $exception->getMessage() );
		} catch ( RuntimeException $exception ) {
			$this->persist_retryable_connect_state( $wp_user_id, $pending, $response, $exception->getMessage() );

			return self::connect_error_response( $exception->getMessage() );
		}

		return [
			'status'     => 'connected',
			'connection' => ConnectionRepository::get_for_user( $wp_user_id ),
			'snapshot'   => $snapshot,
		];
	}

	/**
	 * Refreshes the stored runtime snapshot.
	 *
	 * @param int         $wp_user_id User ID.
	 * @param string|null $connection_id Optional connection ID override.
	 * @param string|null $complete_pending ID of a login to finish, or empty for stored-auth reuse.
	 * @return array<string,mixed>
	 */
	public function refresh_snapshot( int $wp_user_id, ?string $connection_id = null, ?string $complete_pending = null ): array {
		if ( ! Settings::has_required_configuration() ) {
			throw self::runtime_exception( esc_html__( 'The local Codex runtime settings are incomplete.', 'scriptorium-ai-provider-for-codex' ) );
		}

		$link_before   = self::current_link( $wp_user_id );
		$connection_id = $connection_id ?: $link_before['connection'];
		if ( null !== $complete_pending && '' !== $complete_pending && $complete_pending !== $link_before['pending'] ) {
			throw self::runtime_exception( esc_html__( 'The Codex login changed before this refresh. Try again.', 'scriptorium-ai-provider-for-codex' ) );
		}

		if ( '' === $connection_id ) {
			$connection_id = $this->connection_id_for_user( $wp_user_id );
		}

		$client      = new Client();
		try {
			$response = $client->get(
				'/v1/account/snapshot',
				[
					'wpUserId' => $wp_user_id,
				]
			);
		} catch ( RuntimeRequestException $exception ) {
			self::with_write_lock( $wp_user_id, static function () use ( $wp_user_id, $link_before, $exception ): void {
				self::assert_refresh_link( $wp_user_id, $link_before );
				if ( $exception->is_auth_required() ) {
					self::clear_local_state( $wp_user_id );
				}
			} );

			throw $exception;
		}

		self::with_write_lock( $wp_user_id, static function () use ( $wp_user_id, $connection_id, $link_before, $response, $complete_pending ): void {
			// Disconnect and other refresh writers use the same lock. The final
			// comparison and snapshot writes cannot interleave with their cleanup.
			self::assert_refresh_link( $wp_user_id, $link_before );
			self::advance_link_epoch( $wp_user_id );
			ResponseMapper::store_connection_snapshot( $wp_user_id, $connection_id, $response );
			if ( null !== $complete_pending ) {
				PendingConnectionRepository::delete_for_user( $wp_user_id );
			}
		} );

		return $response;
	}

	/**
	 * Disconnects the current user locally and from the sidecar runtime.
	 *
	 * @param int $wp_user_id User ID.
	 * @return void
	 */
	public function disconnect( int $wp_user_id ): void {
		if ( Settings::has_required_configuration() ) {
			try {
				$client = new Client();
				$client->post(
					'/v1/session/clear',
					[
						'wpUserId' => $wp_user_id,
					]
				);
			} catch ( RuntimeException $exception ) {
				// Local cleanup is still useful when the runtime cannot be reached.
			}
		}

		self::invalidate_local_connection( $wp_user_id );
	}

	/**
	 * Clears all local state for a user's Codex link.
	 *
	 * @param int           $wp_user_id User ID.
	 * @param callable|null $still_current Optional live guard for a private request's stale auth failure.
	 * @return void
	 */
	public static function invalidate_local_connection( int $wp_user_id, ?callable $still_current = null ): void {
		self::with_write_lock( $wp_user_id, static function () use ( $wp_user_id, $still_current ): void {
			if ( null === $still_current || $still_current() ) {
				self::clear_local_state( $wp_user_id );
			}
		} );
	}

	/**
	 * Clears connection state with the user's write lock already held.
	 *
	 * @param int $wp_user_id User ID.
	 * @return void
	 */
	private static function clear_local_state( int $wp_user_id ): void {
		self::advance_link_epoch( $wp_user_id );
		$connection = ConnectionRepository::get_for_user( $wp_user_id );

		PendingConnectionRepository::delete_for_user( $wp_user_id );
		ModelCatalogState::delete_user_preferred_model( $wp_user_id );

		if ( $connection ) {
			ConnectionSnapshotRepository::delete( (string) $connection['connection_id'] );
		}

		ConnectionRepository::delete_for_user( $wp_user_id );
	}

	/**
	 * Stable lock name for this database and WordPress user, including across
	 * multisite installations sharing user metadata.
	 * MySQL and MariaDB permit names up to 64 characters.
	 *
	 * @param int $wp_user_id User ID.
	 * @return string
	 */
	private static function write_lock_name( int $wp_user_id ): string {
		global $wpdb;
		$database = defined( 'DB_NAME' ) ? (string) constant( 'DB_NAME' ) : '';
		return 'codex_wp_' . substr( hash( 'sha256', $database . '|' . $wpdb->usermeta . '|' . $wp_user_id ), 0, 54 );
	}

	/**
	 * Marks a committed or attempted local mutation, even when no link exists.
	 * A late refresh must notice an empty-to-empty disconnect as well.
	 *
	 * @param int $wp_user_id Bound user.
	 * @return void
	 */
	private static function advance_link_epoch( int $wp_user_id ): void {
		if ( false === update_user_meta( $wp_user_id, self::LINK_EPOCH_META, wp_generate_uuid4() ) ) {
			throw self::runtime_exception( esc_html__( 'The Codex connection state could not be updated. Try again.', 'scriptorium-ai-provider-for-codex' ) );
		}
	}

	/**
	 * Applies a login-status mutation only to the session that was polled.
	 *
	 * @param int                      $wp_user_id User ID.
	 * @param string                   $auth_session_id Expected pending login.
	 * @param array<string,mixed>|null $payload Updated login state, or null to clear.
	 * @return void
	 */
	private static function update_pending_if_current( int $wp_user_id, string $auth_session_id, ?array $payload ): void {
		self::with_write_lock( $wp_user_id, static function () use ( $wp_user_id, $auth_session_id, $payload ): void {
			$current = PendingConnectionRepository::get_current_for_user( $wp_user_id );
			if ( $auth_session_id !== ( $current['authSessionId'] ?? '' ) ) {
				return;
			}
			self::advance_link_epoch( $wp_user_id );
			if ( null === $payload ) {
				PendingConnectionRepository::delete_for_user( $wp_user_id );
			} else {
				$payload['authSessionId'] = $auth_session_id;
				PendingConnectionRepository::upsert( $wp_user_id, $payload );
			}
		} );
	}

	/**
	 * Runs a short connection persistence operation under the database's
	 * connection-scoped advisory lock. A closed DB connection releases it.
	 *
	 * @param int      $wp_user_id Bound user.
	 * @param callable $operation Local state mutation.
	 * @return void
	 */
	private static function with_write_lock( int $wp_user_id, callable $operation ): void {
		global $wpdb;
		$name = self::write_lock_name( $wp_user_id );
		if ( isset( self::$held_write_locks[ $name ] ) ) {
			throw self::runtime_exception( esc_html__( 'The Codex connection is being updated. Try again.', 'scriptorium-ai-provider-for-codex' ) );
		}
		// phpcs:ignore WordPress.DB.DirectDatabaseQuery.DirectQuery, WordPress.DB.DirectDatabaseQuery.NoCaching -- The database lock must be acquired by the current connection.
		$acquired = $wpdb->get_var( $wpdb->prepare( 'SELECT GET_LOCK(%s, %d)', $name, 5 ) );
		if ( '1' !== (string) $acquired ) {
			throw self::runtime_exception( esc_html__( 'The Codex connection is being updated. Try again.', 'scriptorium-ai-provider-for-codex' ) );
		}

		self::$held_write_locks[ $name ] = true;
		try {
			$operation();
		} finally {
			unset( self::$held_write_locks[ $name ] );
			// phpcs:ignore WordPress.DB.DirectDatabaseQuery.DirectQuery, WordPress.DB.DirectDatabaseQuery.NoCaching -- Release the advisory lock even when a state mutation throws.
			$wpdb->get_var( $wpdb->prepare( 'SELECT RELEASE_LOCK(%s)', $name ) );
		}
	}

	/**
	 * Checks the state that was observed before a refresh's HTTP request.
	 *
	 * @param int                                                       $wp_user_id User ID.
	 * @param array{row:int,connection:string,revision:string,pending:string,epoch:string} $before Previous link.
	 * @return void
	 */
	private static function assert_refresh_link( int $wp_user_id, array $before ): void {
		if ( $before !== self::current_link( $wp_user_id ) ) {
			throw self::runtime_exception( esc_html__( 'The Codex connection changed during this refresh, so its result was discarded.', 'scriptorium-ai-provider-for-codex' ) );
		}
	}

	/**
	 * Returns the pending runtime login session for a user.
	 *
	 * @param int $wp_user_id User ID.
	 * @return array<string,mixed>|null
	 */
	public function get_pending_connect( int $wp_user_id ): ?array {
		return PendingConnectionRepository::get_for_user( $wp_user_id );
	}

	/**
	 * Returns or creates a stable local connection ID for a user.
	 *
	 * @param int $wp_user_id User ID.
	 * @return string
	 */
	private function connection_id_for_user( int $wp_user_id ): string {
		$connection = ConnectionRepository::get_for_user( $wp_user_id );

		if ( $connection && ! empty( $connection['connection_id'] ) ) {
			return (string) $connection['connection_id'];
		}

		return 'conn_local_' . $wp_user_id;
	}

	/**
	 * Reuses a valid stored sidecar auth file before requesting a new device code.
	 *
	 * @param int $wp_user_id User ID.
	 * @return array<string,mixed>|null
	 */
	private function reuse_stored_auth( int $wp_user_id ): ?array {
		try {
			$snapshot = $this->refresh_snapshot( $wp_user_id, $this->connection_id_for_user( $wp_user_id ), '' );
		} catch ( RuntimeRequestException $exception ) {
			if ( $exception->is_auth_required() ) {
				return null;
			}

			throw $exception;
		}

		return [
			'status'     => 'connected',
			'connection' => ConnectionRepository::get_for_user( $wp_user_id ),
			'snapshot'   => $snapshot,
		];
	}

	/**
	 * Identifies the stored link a refresh starts from or ends on.
	 *
	 * The connection row is read directly and the pending login without this
	 * request's metadata cache, so a concurrent disconnect is visible.
	 *
	 * @param int $wp_user_id User ID.
	 * @return array{row:int,connection:string,revision:string,pending:string,epoch:string}
	 */
	private static function current_link( int $wp_user_id ): array {
		$connection = ConnectionRepository::get_for_user( $wp_user_id );
		$pending    = PendingConnectionRepository::get_current_for_user( $wp_user_id );
		$connection_id = (string) ( $connection['connection_id'] ?? '' );
		$snapshot      = '' === $connection_id ? null : ConnectionSnapshotRepository::get( $connection_id );
		$revision      = $snapshot['capabilities']['workflows']['sessionRevision'] ?? '';

		return [
			'row'        => (int) ( $connection['id'] ?? 0 ),
			'connection' => $connection_id,
			'revision'   => is_string( $revision ) ? $revision : '',
			'pending'    => (string) ( $pending['authSessionId'] ?? '' ),
			'epoch'      => (string) get_user_meta( $wp_user_id, self::LINK_EPOCH_META, true ),
		];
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

	/**
	 * Attempts to recover after the sidecar lost an in-memory login session.
	 *
	 * @param int                 $wp_user_id User ID.
	 * @param array<string,mixed> $response Sidecar status response.
	 * @return array<string,mixed>
	 */
	private function recover_missing_connect_session( int $wp_user_id, array $pending, array $response ): array {
		try {
			$snapshot = $this->refresh_snapshot( $wp_user_id, $this->connection_id_for_user( $wp_user_id ), (string) $pending['authSessionId'] );
		} catch ( RuntimeRequestException $exception ) {
			if ( $exception->is_auth_required() ) {
				return $this->build_missing_connect_response(
					(string) ( $response['authSessionId'] ?? $pending['authSessionId'] ),
					$exception->getMessage()
				);
			}

			$this->persist_retryable_connect_state( $wp_user_id, $pending, $response, $exception->getMessage() );

			return self::connect_error_response( $exception->getMessage() );
		} catch ( RuntimeException $exception ) {
			$this->persist_retryable_connect_state( $wp_user_id, $pending, $response, $exception->getMessage() );

			return self::connect_error_response( $exception->getMessage() );
		}

		return [
			'status'     => 'connected',
			'connection' => ConnectionRepository::get_for_user( $wp_user_id ),
			'snapshot'   => $snapshot,
		];
	}

	/**
	 * Reads runtime connect status while tolerating the legacy missing-session contract.
	 *
	 * @param int                     $wp_user_id User ID.
	 * @param array<string,mixed>     $pending Pending auth session row.
	 * @return array<string,mixed>
	 */
	private function runtime_connect_status( int $wp_user_id, array $pending ): array {
		$client = new Client();

		try {
			return $client->get(
				'/v1/login/status',
				[
					'wpUserId'      => $wp_user_id,
					'authSessionId' => (string) $pending['authSessionId'],
				]
			);
		} catch ( RuntimeRequestException $exception ) {
			if ( $this->is_legacy_missing_connect_response( $exception, (string) $pending['authSessionId'] ) ) {
				return $this->normalize_legacy_missing_connect_response( $exception, $pending );
			}

			throw $exception;
		}
	}

	/**
	 * Returns whether an exception matches the older 404 missing-session contract.
	 *
	 * @param RuntimeRequestException $exception Runtime exception.
	 * @param string                  $auth_session_id Expected auth session ID.
	 * @return bool
	 */
	private function is_legacy_missing_connect_response( RuntimeRequestException $exception, string $auth_session_id ): bool {
		if ( 404 !== $exception->get_status_code() ) {
			return false;
		}

		$payload        = $exception->get_payload();
		$status         = sanitize_key( (string) ( $payload['status'] ?? '' ) );
		$response_auth  = sanitize_text_field( (string) ( $payload['authSessionId'] ?? '' ) );

		if ( 'missing' !== $status ) {
			return false;
		}

		return '' === $response_auth || $response_auth === $auth_session_id;
	}

	/**
	 * Converts the older 404 missing-session payload into the current normalized shape.
	 *
	 * @param RuntimeRequestException $exception Runtime exception.
	 * @param array<string,mixed>     $pending Pending auth session row.
	 * @return array<string,mixed>
	 */
	private function normalize_legacy_missing_connect_response( RuntimeRequestException $exception, array $pending ): array {
		$payload = $exception->get_payload();

		return [
			'authSessionId'   => sanitize_text_field( (string) ( $payload['authSessionId'] ?? $pending['authSessionId'] ) ),
			'status'          => 'missing',
			'authStored'      => ! empty( $payload['authStored'] ),
			'verificationUrl' => null,
			'userCode'        => null,
			'error'           => sanitize_text_field(
				(string) ( $payload['error'] ?? __( 'Login session was not found in the local runtime.', 'scriptorium-ai-provider-for-codex' ) )
			),
		];
	}

	/**
	 * Stores a retryable post-login sync state for the current user.
	 *
	 * @param int                 $wp_user_id User ID.
	 * @param array<string,mixed> $pending Existing pending auth session row.
	 * @param array<string,mixed> $response Latest runtime response.
	 * @param string              $message Error message.
	 * @return void
	 */
	private function persist_retryable_connect_state( int $wp_user_id, array $pending, array $response, string $message ): void {
		// The same login must still be pending. A disconnect or another tab may
		// have removed or replaced it while the snapshot was in flight.
		self::update_pending_if_current(
			$wp_user_id,
			(string) $pending['authSessionId'],
			[
				'authSessionId'   => ! empty( $response['authSessionId'] ) ? (string) $response['authSessionId'] : (string) $pending['authSessionId'],
				'status'          => 'completed',
				'verificationUrl' => ! empty( $response['verificationUrl'] ) ? (string) $response['verificationUrl'] : (string) ( $pending['verificationUrl'] ?? '' ),
				'userCode'        => ! empty( $response['userCode'] ) ? (string) $response['userCode'] : (string) ( $pending['userCode'] ?? '' ),
				'error'           => $message,
			]
		);
	}

	/**
	 * Returns a normalized missing-session response.
	 *
	 * @param string $auth_session_id Pending auth session ID.
	 * @param string $message Message to surface to the user.
	 * @return array<string,mixed>
	 */
	private function build_missing_connect_response( string $auth_session_id, string $message ): array {
		return [
			'authSessionId'   => $auth_session_id,
			'status'          => 'missing',
			'verificationUrl' => null,
			'userCode'        => null,
			'error'           => $message,
		];
	}

	/**
	 * Returns a normalized connect-flow error response.
	 *
	 * @param string $message Error message.
	 * @return array<string,mixed>
	 */
	private static function connect_error_response( string $message ): array {
		return [
			'status' => 'error',
			'error'  => $message,
		];
	}
}
