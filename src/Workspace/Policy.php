<?php
/**
 * Workspace permission, model and output-policy resolution.
 *
 * @package AIProviderForCodex
 */

declare( strict_types=1 );

namespace AIProviderForCodex\Workspace;

use AIProviderForCodex\Auth\ConnectionRepository;
use AIProviderForCodex\Provider\ModelCatalogState;
use AIProviderForCodex\Provider\WorkflowCapabilities;
use AIProviderForCodex\Runtime\Settings;
use WP_Error;

if ( ! defined( 'ABSPATH' ) ) {
	exit;
}

/**
 * Resolves one Workspace turn into a bound Round or an actionable error.
 */
final class Policy {

	public const SCOPE_SITE = 'site';

	public const SCOPE_GENERAL = 'general';

	/**
	 * Resolves the selected model, verified capability and output policy.
	 *
	 * @param int    $user_id User ID.
	 * @param string $scope Workspace scope.
	 * @return Round|WP_Error
	 */
	public static function resolve( int $user_id, string $scope ) {
		if ( $user_id <= 0 ) {
			return new WP_Error(
				'workspace_requires_user',
				__( 'Workspace requires a logged-in WordPress user.', 'scriptorium-ai-provider-for-codex' ),
				array( 'status' => 401 )
			);
		}

		if ( ! Settings::is_workspace_enabled() ) {
			return new WP_Error(
				'workspace_disabled',
				__( 'Codex Workspace is disabled in the site settings.', 'scriptorium-ai-provider-for-codex' ),
				array( 'status' => 403 )
			);
		}

		if ( ! in_array( $scope, array( self::SCOPE_SITE, self::SCOPE_GENERAL ), true ) ) {
			return new WP_Error(
				'workspace_invalid_scope',
				__( 'The requested Workspace scope is not supported.', 'scriptorium-ai-provider-for-codex' ),
				array( 'status' => 400 )
			);
		}

		$connection = ConnectionRepository::get_for_user( $user_id );

		if ( ! $connection || empty( $connection['connection_id'] ) || ConnectionRepository::is_expired( $connection ) ) {
			return new WP_Error(
				'workspace_model_unavailable',
				__( 'Connect a Codex account before using Workspace.', 'scriptorium-ai-provider-for-codex' ),
				array( 'status' => 400 )
			);
		}

		$catalog  = ModelCatalogState::get_user_snapshot_catalog( $user_id );
		$selected = self::selected_model_id( $user_id, $catalog );

		if ( is_wp_error( $selected ) ) {
			return $selected;
		}

		$model_id = $selected;

		$capabilities = WorkflowCapabilities::for_user( $user_id );

		if ( ! WorkflowCapabilities::is_valid( $capabilities ) || ! WorkflowCapabilities::model_supported( $capabilities, $model_id, $scope ) ) {
			return new WP_Error(
				'workspace_model_unavailable',
				__( 'The linked Codex account has not verified this Workspace model and scope.', 'scriptorium-ai-provider-for-codex' ),
				array( 'status' => 400 )
			);
		}

		$facts       = $capabilities['text'][ $model_id ] ?? array();
		$hard_max    = true === ( $facts['hardMaxOutputTokens'] ?? false );
		$site_filter = function_exists( 'has_filter' ) && false !== has_filter( 'wpai_workspace_max_output_tokens' );
		$requested   = Settings::get_workspace_output_policy();
		$required    = $site_filter
			|| Settings::WORKSPACE_OUTPUT_POLICY_MODEL_DEFAULT !== $requested
			|| $hard_max;
		$max_tokens  = self::workspace_max_output_tokens();

		if ( $required && ! $hard_max ) {
			return new WP_Error(
				'workspace_output_policy_unavailable',
				__( 'The linked Codex runtime cannot enforce the required Workspace output maximum. Use a runtime that enforces the limit, or explicitly opt in to the Codex model default in Settings > Codex Provider.', 'scriptorium-ai-provider-for-codex' ),
				array( 'status' => 400 )
			);
		}

		$output_policy = $required ? Settings::WORKSPACE_OUTPUT_POLICY_REQUIRED : Settings::WORKSPACE_OUTPUT_POLICY_MODEL_DEFAULT;

		return new Round(
			function_exists( 'get_current_blog_id' ) ? (int) get_current_blog_id() : 1,
			$user_id,
			(string) $connection['connection_id'],
			(int) $connection['id'],
			$model_id,
			$scope,
			$output_policy,
			$required ? $max_tokens : null,
			(string) $capabilities['sessionRevision'],
			self::timeout_ms()
		);
	}

	/**
	 * Describes the effective Workspace output policy for a user.
	 *
	 * @param int $user_id User ID.
	 * @return array{show:bool,available:bool,policy:string,message:string}
	 */
	public static function describe_output_policy( int $user_id ): array {
		$empty = array(
			'show'      => false,
			'available' => false,
			'policy'    => 'unavailable',
			'message'   => '',
		);

		if ( $user_id <= 0 || ! Settings::is_workspace_enabled() ) {
			return $empty;
		}

		$capabilities = WorkflowCapabilities::for_user( $user_id );
		$catalog      = ModelCatalogState::get_user_snapshot_catalog( $user_id );
		$selected     = self::selected_model_id( $user_id, $catalog );

		if ( is_wp_error( $selected ) || ! WorkflowCapabilities::is_valid( $capabilities ) ) {
			return $empty;
		}

		$facts = $capabilities['text'][ $selected ] ?? null;

		if ( ! is_array( $facts ) || true !== $facts['workspace'] ) {
			return $empty;
		}

		$hard_max    = true === $facts['hardMaxOutputTokens'];
		$site_filter = function_exists( 'has_filter' ) && false !== has_filter( 'wpai_workspace_max_output_tokens' );
		$requested   = Settings::get_workspace_output_policy();
		$required    = $site_filter
			|| Settings::WORKSPACE_OUTPUT_POLICY_MODEL_DEFAULT !== $requested
			|| $hard_max;

		if ( $required && ! $hard_max ) {
			return array(
				'show'      => true,
				'available' => false,
				'policy'    => 'unavailable',
				'message'   => __( 'Codex Workspace is unavailable because the linked Codex runtime cannot enforce the required output maximum. An administrator can explicitly opt in to the Codex model default in Settings > Codex Provider.', 'scriptorium-ai-provider-for-codex' ),
			);
		}

		if ( $required ) {
			return array(
				'show'      => true,
				'available' => true,
				'policy'    => Settings::WORKSPACE_OUTPUT_POLICY_REQUIRED,
				'message'   => sprintf(
					/* translators: %s: maximum output tokens per Workspace model round. */
					__( 'Codex Workspace output policy: required maximum of %s tokens per model round.', 'scriptorium-ai-provider-for-codex' ),
					number_format_i18n( self::workspace_max_output_tokens() )
				),
			);
		}

		return array(
			'show'      => true,
			'available' => true,
			'policy'    => Settings::WORKSPACE_OUTPUT_POLICY_MODEL_DEFAULT,
			'message'   => __( 'Codex Workspace output policy: Use the Codex model default for Workspace. The 16,384-token maximum will not be enforced.', 'scriptorium-ai-provider-for-codex' ),
		);
	}

	/**
	 * Returns the explicit or selected text model ID for a user.
	 *
	 * @param int $user_id User ID.
	 * @return string Selected model ID, or an empty string when unavailable.
	 */
	public static function selected_model_for_user( int $user_id ): string {
		if ( $user_id <= 0 ) {
			return '';
		}

		$catalog  = ModelCatalogState::get_user_snapshot_catalog( $user_id );
		$selected = self::selected_model_id( $user_id, $catalog );

		return is_wp_error( $selected ) ? '' : (string) $selected;
	}

	/**
	 * Resolves the explicit or selected text model for a user.
	 *
	 * @param int                 $user_id User ID.
	 * @param array<string,mixed> $catalog Snapshot catalog.
	 * @return string|WP_Error
	 */
	private static function selected_model_id( int $user_id, array $catalog ) {
		$model_id = '';

		if ( function_exists( 'WordPress\\AI\\get_feature_developer_model_config' ) && class_exists( 'WordPress\\AI\\Experiments\\AI_Workspace\\AI_Workspace' ) ) {
			$feature_class = 'WordPress\\AI\\Experiments\\AI_Workspace\\AI_Workspace';
			$config        = \WordPress\AI\get_feature_developer_model_config( $feature_class::get_id() );
			$provider      = is_array( $config ) ? trim( (string) ( $config['provider'] ?? '' ) ) : '';
			$configured    = is_array( $config ) ? trim( (string) ( $config['model'] ?? '' ) ) : '';

			if ( '' !== $provider || '' !== $configured ) {
				if ( 'codex' !== $provider || '' === $configured ) {
					return new WP_Error(
						'workspace_model_unavailable',
						__( 'The explicitly selected Workspace model is not served by the Codex provider.', 'scriptorium-ai-provider-for-codex' ),
						array( 'status' => 400 )
					);
				}

				$model_id = $configured;
			}
		}

		if ( '' === $model_id ) {
			$model_id = (string) ( $catalog['selected_text_model'] ?? '' );
		}

		if (
			'' === $model_id
			|| empty( $catalog['text_model_ids'] )
			|| ! in_array( $model_id, $catalog['text_model_ids'], true )
		) {
			return new WP_Error(
				'workspace_model_unavailable',
				__( 'The selected Codex Workspace model is not available for your linked account.', 'scriptorium-ai-provider-for-codex' ),
				array( 'status' => 400 )
			);
		}

		return $model_id;
	}

	/**
	 * Returns the effective Workspace output maximum from the AI plugin.
	 *
	 * @return int
	 */
	public static function workspace_max_output_tokens(): int {
		$class = 'WordPress\\AI\\Experiments\\AI_Workspace\\Prompt_Model_Client';

		if ( class_exists( $class ) && is_callable( array( $class, 'max_output_tokens' ) ) ) {
			$value = (int) call_user_func( array( $class, 'max_output_tokens' ) );

			return $value > 0 ? $value : 16384;
		}

		return 16384;
	}

	/**
	 * Returns the bounded round timeout in milliseconds.
	 *
	 * @return int
	 */
	private static function timeout_ms(): int {
		$class    = 'WordPress\\AI\\Experiments\\AI_Workspace\\Prompt_Model_Client';
		$timeout  = 120.0;

		if ( class_exists( $class ) && is_callable( array( $class, 'request_timeout' ) ) ) {
			$value = call_user_func( array( $class, 'request_timeout' ), $timeout );

			if ( is_numeric( $value ) ) {
				$timeout = (float) $value;
			}
		}

		$timeout = min( 300.0, max( 1.0, $timeout ) );

		return (int) round( $timeout * 1000 );
	}
}
