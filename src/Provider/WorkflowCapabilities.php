<?php
/**
 * Per-user workflow capability resolution.
 *
 * @package AIProviderForCodex
 */

declare( strict_types=1 );

namespace AIProviderForCodex\Provider;

use AIProviderForCodex\Auth\ConnectionRepository;
use AIProviderForCodex\Auth\ConnectionSnapshotRepository;
use AIProviderForCodex\Auth\PendingConnectionRepository;
use AIProviderForCodex\Runtime\Settings;

if ( ! defined( 'ABSPATH' ) ) {
	exit;
}

/**
 * Reads verified, unexpired workflow facts from a user's own runtime snapshot.
 *
 * This class is passive: it never starts a runtime request and never falls
 * back to the admin fallback model list. Missing, stale, malformed or
 * mismatched evidence makes the affected workflow false.
 */
final class WorkflowCapabilities {

	// Earlier evidence did not verify a stable workspace identity or a direct,
	// tool-free model. It cannot authorize the revised workflow contract.
	public const VERSION = 2;

	public const MAX_VALIDITY_SECONDS = 7200;

	/**
	 * Returns normalized workflow facts for a user.
	 *
	 * @param int      $wp_user_id User ID.
	 * @param int|null $now Optional timestamp override for deterministic tests.
	 * @return array{
	 *     valid:bool,
	 *     version:int,
	 *     runtime:string,
	 *     sessionRevision:string,
	 *     validForSeconds:int,
	 *     cli:string,
	 *     text:array<string,array{workspace:bool,decisions:bool,hardMaxOutputTokens:bool}>,
	 *     imageEditing:bool,
	 *     imageModel:?string,
	 *     checkedAt:?int,
	 *     expiresAt:int
	 * }
	 */
	public static function for_user( int $wp_user_id, ?int $now = null ): array {
		$now = null === $now ? time() : $now;

		if ( $wp_user_id <= 0 ) {
			return self::empty_capabilities();
		}

		$connection = ConnectionRepository::get_for_user( $wp_user_id );

		if ( ! $connection || empty( $connection['connection_id'] ) ) {
			return self::empty_capabilities();
		}

		if ( 'linked' !== (string) ( $connection['status'] ?? 'linked' ) ) {
			return self::empty_capabilities();
		}

		if ( ConnectionRepository::is_expired( $connection ) ) {
			return self::empty_capabilities();
		}
		if ( null !== PendingConnectionRepository::get_for_user( $wp_user_id ) ) {
			return self::empty_capabilities();
		}

		$snapshot = ConnectionSnapshotRepository::get( (string) $connection['connection_id'] );

		if ( ! $snapshot || 'ready' !== (string) ( $snapshot['readiness_status'] ?? '' ) ) {
			return self::empty_capabilities();
		}

		$checked_at = self::parse_datetime( $snapshot['checked_at'] ?? null );

		if ( null === $checked_at || $checked_at > $now + 300 ) {
			return self::empty_capabilities();
		}

		$capabilities = is_array( $snapshot['capabilities'] ?? null ) ? $snapshot['capabilities'] : array();
		$raw          = $capabilities['workflows'] ?? null;

		if ( ! is_array( $raw ) ) {
			return self::empty_capabilities();
		}

		if ( self::VERSION !== ( $raw['version'] ?? null ) ) {
			return self::empty_capabilities();
		}

		$runtime  = is_string( $raw['runtime'] ?? null ) ? trim( $raw['runtime'] ) : '';
		$revision = is_string( $raw['sessionRevision'] ?? null ) ? trim( $raw['sessionRevision'] ) : '';
		$cli      = is_string( $raw['cli'] ?? null ) ? trim( $raw['cli'] ) : '';

		if ( 'codex' !== $runtime || 1 !== preg_match( '/^\d+\.\d+\.\d+$/', $cli ) || ! self::is_valid_revision( $revision ) ) {
			return self::empty_capabilities();
		}

		$valid_for = $raw['validForSeconds'] ?? null;

		if ( ! is_int( $valid_for ) || $valid_for <= 0 ) {
			return self::empty_capabilities();
		}

		$valid_for = min( $valid_for, self::MAX_VALIDITY_SECONDS );
		$expires   = $checked_at + $valid_for;

		if ( ! empty( $connection['session_expires_at'] ) ) {
			$session_expires = self::parse_datetime( $connection['session_expires_at'] );

			if ( null !== $session_expires ) {
				$expires = min( $expires, $session_expires );
			}
		}

		if ( $now >= $expires ) {
			return self::empty_capabilities();
		}

		$text = array();

		if ( is_array( $raw['text'] ?? null ) ) {
			foreach ( $raw['text'] as $model_id => $facts ) {
				if ( ! is_string( $model_id ) || '' === $model_id || ! is_array( $facts ) ) {
					continue;
				}

				$text[ $model_id ] = array(
					'workspace'             => true === ( $facts['workspace'] ?? null ),
					'decisions'             => true === ( $facts['decisions'] ?? null ),
					'hardMaxOutputTokens'   => true === ( $facts['hardMaxOutputTokens'] ?? null ),
				);
			}
		}

		$workspace_enabled = Settings::is_workspace_enabled();

		if ( ! $workspace_enabled ) {
			foreach ( $text as $model_id => $facts ) {
				$text[ $model_id ]['workspace']   = false;
				$text[ $model_id ]['decisions']   = false;
			}
		}

		$image_model    = is_string( $raw['imageModel'] ?? null ) ? trim( $raw['imageModel'] ) : '';
		$image_editing  = true === ( $raw['imageEditing'] ?? null )
			&& '' !== $image_model
			&& Settings::is_image_editing_enabled();

		return array(
			'valid'           => true,
			'version'         => self::VERSION,
			'runtime'         => $runtime,
			'sessionRevision' => $revision,
			'validForSeconds' => $valid_for,
			'cli'             => $cli,
			'text'            => $text,
			'imageEditing'    => $image_editing,
			'imageModel'      => $image_editing ? $image_model : null,
			'checkedAt'       => $checked_at,
			'expiresAt'       => $expires,
		);
	}

	/**
	 * Whether the normalized capability array carries live evidence.
	 *
	 * @param array<string,mixed> $capabilities Normalized capabilities.
	 * @return bool
	 */
	public static function is_valid( array $capabilities ): bool {
		return true === ( $capabilities['valid'] ?? false );
	}

	/**
	 * Whether a model may serve a Workspace scope.
	 *
	 * @param array<string,mixed> $capabilities Normalized capabilities.
	 * @param string              $model_id Model ID.
	 * @param string              $scope Workspace scope (`general` or `site`).
	 * @return bool
	 */
	public static function model_supported( array $capabilities, string $model_id, string $scope ): bool {
		if ( ! self::is_valid( $capabilities ) || ! Settings::is_workspace_enabled() ) {
			return false;
		}

		$facts = $capabilities['text'][ $model_id ] ?? null;

		if ( ! is_array( $facts ) || true !== ( $facts['workspace'] ?? false ) ) {
			return false;
		}

		if ( 'site' === $scope ) {
			return true === ( $facts['decisions'] ?? false );
		}

		return 'general' === $scope;
	}

	/**
	 * Whether the user's linked snapshot grants a Workspace model/scope.
	 *
	 * @param int    $wp_user_id User ID.
	 * @param string $model_id Model ID.
	 * @param string $scope Workspace scope.
	 * @return bool
	 */
	public static function workspace_supported( int $wp_user_id, string $model_id, string $scope ): bool {
		return self::model_supported( self::for_user( $wp_user_id ), $model_id, $scope );
	}

	/**
	 * Whether the user's linked snapshot grants verified image editing.
	 *
	 * @param int $wp_user_id User ID.
	 * @return bool
	 */
	public static function image_editing_supported( int $wp_user_id ): bool {
		$capabilities = self::for_user( $wp_user_id );

		return self::is_valid( $capabilities )
			&& true === $capabilities['imageEditing']
			&& Settings::is_image_editing_enabled();
	}

	/**
	 * Rechecks the live connection, snapshot and revision for a pending call.
	 *
	 * @param int         $wp_user_id User ID.
	 * @param string      $revision Expected session revision.
	 * @param string|null $model_id Optional model ID to require.
	 * @param string|null $scope Optional Workspace scope to require.
	 * @return bool
	 */
	public static function matches( int $wp_user_id, string $revision, ?string $model_id = null, ?string $scope = null ): bool {
		if ( '' === $revision ) {
			return false;
		}

		$capabilities = self::for_user( $wp_user_id );

		if ( ! self::is_valid( $capabilities ) ) {
			return false;
		}

		if ( ! hash_equals( (string) $capabilities['sessionRevision'], $revision ) ) {
			return false;
		}

		if ( null !== $model_id && null !== $scope ) {
			return self::model_supported( $capabilities, $model_id, $scope );
		}

		if ( null !== $model_id ) {
			$facts = $capabilities['text'][ $model_id ] ?? null;

			return is_array( $facts ) && true === $facts['workspace'];
		}

		return true;
	}

	/**
	 * Rechecks the live binding for a verified image edit call.
	 *
	 * @param int    $wp_user_id User ID.
	 * @param string $revision Expected session revision.
	 * @return bool
	 */
	public static function matches_image_edit( int $wp_user_id, string $revision ): bool {
		if ( '' === $revision ) {
			return false;
		}

		$capabilities = self::for_user( $wp_user_id );

		return self::is_valid( $capabilities )
			&& true === $capabilities['imageEditing']
			&& hash_equals( (string) $capabilities['sessionRevision'], $revision );
	}

	/**
	 * Refreshes the WordPress caches used by a private workflow's live access
	 * checks. Another HTTP request may have changed a preference, role,
	 * approval or site setting while this request waited for the runtime.
	 * Passive capability reads do not need this cache refresh.
	 *
	 * @param int $wp_user_id Bound WordPress user.
	 * @return void
	 */
	public static function refresh_authorization_state( int $wp_user_id ): void {
		wp_cache_delete( $wp_user_id, 'user_meta' );
		wp_cache_delete( 'alloptions', 'options' );
		wp_cache_delete( 'notoptions', 'options' );
		foreach ( array_merge( Settings::option_names(), array(
			'wpai_features_enabled',
			'wpai_feature_ai-workspace_enabled',
			'wpai_feature_ai-workspace_access_control_enabled',
			'wpai_feature_ai-workspace_roles',
			'wpai_feature_ai-workspace_users',
			'wpai_feature_ai-workspace_field_developer',
			'wpai_feature_image-generation_field_developer',
			'wpai_feature_image-generation_enabled',
			'wpai_feature_image-generation_access_control_enabled',
			'wpai_feature_image-generation_roles',
			'wpai_feature_image-generation_users',
			'wpai_feature_connector-approval_enabled',
			'wpai_connector_approvals',
			'wpai_workspace_tool_exclusions',
			'wpai_workspace_tool_policy_disabled',
		) ) as $option ) {
			wp_cache_delete( $option, 'options' );
		}
		if ( get_current_user_id() === $wp_user_id ) {
			// Refresh the already-instantiated current user's roles and caps.
			wp_cache_delete( wp_roles()->role_key, 'options' );
			wp_roles()->for_site();
			wp_get_current_user()->for_site();
		}
	}

	/**
	 * Tests whether the same connection and revision still own an in-flight
	 * request. This also guards auth-required cleanup against stale failures.
	 *
	 * @param int    $wp_user_id Bound user.
	 * @param string $connection_id Bound local connection ID.
	 * @param string $revision Bound account revision.
	 * @param int    $row_id Bound local connection row's primary key.
	 * @return bool
	 */
	public static function matches_connection( int $wp_user_id, string $connection_id, string $revision, int $row_id ): bool {
		$connection = ConnectionRepository::get_for_user( $wp_user_id );
		return null !== $connection && $connection_id === (string) ( $connection['connection_id'] ?? '' )
			&& $row_id > 0 && $row_id === (int) ( $connection['id'] ?? 0 )
			&& self::matches( $wp_user_id, $revision );
	}

	/**
	 * Returns an empty normalized capability payload.
	 *
	 * @return array<string,mixed>
	 */
	private static function empty_capabilities(): array {
		return array(
			'valid'           => false,
			'version'         => 0,
			'runtime'         => '',
			'sessionRevision' => '',
			'validForSeconds' => 0,
			'cli'             => '',
			'text'            => array(),
			'imageEditing'    => false,
			'imageModel'      => null,
			'checkedAt'       => null,
			'expiresAt'       => 0,
		);
	}

	/**
	 * Validates the opaque, nonsecret revision shape.
	 *
	 * @param string $revision Revision value.
	 * @return bool
	 */
	private static function is_valid_revision( string $revision ): bool {
		return 1 === preg_match( '/^[A-Za-z0-9._~-]{8,256}$/', $revision );
	}

	/**
	 * Parses a stored UTC MySQL datetime or ISO8601 timestamp.
	 *
	 * @param mixed $value Raw value.
	 * @return int|null
	 */
	private static function parse_datetime( $value ): ?int {
		if ( ! is_string( $value ) || '' === trim( $value ) ) {
			return null;
		}

		$value = trim( $value );

		if ( 1 === preg_match( '/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/', $value ) ) {
			$value .= ' UTC';
		}

		$timestamp = strtotime( $value );

		return false === $timestamp ? null : $timestamp;
	}
}
