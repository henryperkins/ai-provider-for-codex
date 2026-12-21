<?php
/**
 * Routes authorized AI Workspace turns to the Codex model client.
 *
 * @package AIProviderForCodex
 */

declare( strict_types=1 );

namespace AIProviderForCodex\Workspace;

use AIProviderForCodex\Provider\WorkflowCapabilities;
use AIProviderForCodex\Runtime\Settings;
use WP_Error;
use WP_REST_Request;
use WordPress\AI\Connector_Approval\Approvals_Store;
use WordPress\AI\Experiments\Connector_Approval\Connector_Approval as ConnectorApprovalExperiment;

if ( ! defined( 'ABSPATH' ) ) {
	exit;
}

/**
 * Compatibility adapter for the AI Workspace REST turn route on AI 1.6.0.
 */
final class Integration {

	private const MESSAGES_ROUTE = '/ai/v1/workspace/messages';

	private const CONNECTOR_ID = 'codex';

	private const AI_CONSUMER = 'ai/ai.php';

	/**
	 * Re-entry guard for nested dispatch attempts.
	 *
	 * @var bool
	 */
	private static $dispatching = false;

	/**
	 * Substitutes the authorized Codex model client after Core permission checks.
	 *
	 * The filter arguments are validated rather than trusted: another shape is declined.
	 *
	 * @param mixed $prior   Earlier dispatch result.
	 * @param mixed $request REST request.
	 * @param mixed $route   Matched route.
	 * @param mixed $handler Route handler.
	 * @return mixed
	 */
	public static function dispatch( $prior, $request, $route, $handler ) {
		if ( null !== $prior ) {
			return $prior;
		}

		if ( ! self::is_workspace_contract_available() ) {
			return $prior;
		}

		if (
			! $request instanceof WP_REST_Request
			|| 'POST' !== strtoupper( (string) $request->get_method() )
			|| self::MESSAGES_ROUTE !== (string) $route
			|| self::MESSAGES_ROUTE !== (string) $request->get_route()
			|| ! is_array( $handler )
		) {
			return $prior;
		}

		$callback   = $handler['callback'] ?? null;
		$permission = $handler['permission_callback'] ?? null;

		if ( ! is_array( $callback ) || ! is_array( $permission ) ) {
			return $prior;
		}

		$controller_class = 'WordPress\\AI\\Experiments\\AI_Workspace\\REST\\Turn_Controller';

		if (
			! isset( $callback[0], $callback[1], $permission[0], $permission[1] )
			|| ! is_object( $callback[0] )
			|| ! is_a( $callback[0], $controller_class )
			|| 'run_turn' !== (string) $callback[1]
			|| $permission[0] !== $callback[0]
			|| 'check_permission' !== (string) $permission[1]
		) {
			return $prior;
		}

		$user_id = get_current_user_id();

		if ( $user_id <= 0 ) {
			return $prior;
		}

		$scope = (string) $request->get_param( 'scope' );

		if ( ! in_array( $scope, array( Policy::SCOPE_SITE, Policy::SCOPE_GENERAL ), true ) ) {
			return $prior;
		}

		// MySQL permits recursive GET_LOCK on one connection. Never let a
		// nested turn bypass the guard and run the upstream controller.
		if ( self::$dispatching ) {
			return ConversationLock::busy();
		}

		$id = (string) $request->get_param( 'conversation_id' );
		if ( '' === $id ) {
			$id = (string) $request->get_param( 'new_conversation_id' );
		}
		$lock = new ConversationLock( $id );
		if ( ! $lock->acquire() ) {
			return ConversationLock::busy();
		}
		try {
			$result = self::dispatch_turn( $request, $user_id, $scope, $controller_class );
			if ( null === $result && '' !== $id ) {
				// Core still owns the callback on provider fallback.
				$lock->release_after_callback( $request );
				$lock = null;
			}
			return $result;
		} finally {
			if ( null !== $lock ) {
				$lock->release();
			}
		}
	}

	/**
	 * Runs under the conversation lock until the controller has saved its result.
	 *
	 * @return mixed Null delegates to the original WordPress callback.
	 */
	private static function dispatch_turn( WP_REST_Request $request, int $user_id, string $scope, string $controller_class ) {
		// The upstream controller changes the stored conversation scope even
		// when model selection or generation fails. Guard continuations before
		// any provider or capability decision can fall through to that route.
		// The conversation store does not record its original provider.
		$conversation_guard = self::conversation_scope_guard( $request, $user_id, $scope );
		if ( is_wp_error( $conversation_guard ) ) {
			return $conversation_guard;
		}

		$developer = self::developer_model_config();
		if ( '' !== $developer['provider'] && 'codex' !== $developer['provider'] ) {
			return null;
		}
		$capabilities = WorkflowCapabilities::for_user( $user_id );
		if ( '' === $developer['provider'] && ! WorkflowCapabilities::is_valid( $capabilities ) ) {
			return null;
		}

		foreach ( array( 'new_conversation_id', 'turn_id' ) as $uuid_param ) {
			$value = $request->get_param( $uuid_param );

			if ( null !== $value && '' !== $value && ( ! is_string( $value ) || ! wp_is_uuid( $value, 4 ) ) ) {
				return new WP_Error(
					'rest_invalid_param',
					__( 'Expected an empty string or a version 4 UUID.', 'scriptorium-ai-provider-for-codex' ),
					array( 'status' => 400 )
				);
			}
		}

		$approval_error = self::connector_approval_error();

		if ( is_wp_error( $approval_error ) ) {
			return $approval_error;
		}

		if ( ! Settings::has_required_configuration() ) {
			return new WP_Error(
				'workspace_runtime_unavailable',
				__( 'Configure the Codex runtime URL and bearer token in Settings > Codex Provider before using Workspace.', 'scriptorium-ai-provider-for-codex' ),
				array( 'status' => 400 )
			);
		}

		$round = Policy::resolve( $user_id, $scope );

		if ( is_wp_error( $round ) ) {
			return $round;
		}

		// Reject an oversized message before the runner can consume a pending
		// follow-up or create a chat. The full replay is checked by ModelClient.
		if ( ! $request->get_param( 'follow_up' ) && strlen( (string) $request->get_param( 'message' ) ) + strlen( 'USER: ' ) > History::MAX_INPUT_BYTES ) {
			return History::input_error();
		}

		$client = new ModelClient( $round );
		$review_filter = static function ( $candidates ) {
			return ToolSet::filter_candidates( $candidates );
		};

		self::$dispatching = true;
		add_filter( 'wpai_workspace_tool_candidates', $review_filter, PHP_INT_MAX, 1 );

		try {
			$controller = new $controller_class( null, null, $client );

			return $controller->run_turn( $request );
		} catch ( InputTooLarge $exception ) {
			// AI 1.6 clears this flag before the first round. Restore only that
			// flag, on the same conversation, if the turn never started.
			if ( ! empty( $conversation_guard['follow_up_owed'] ) ) {
				$store = new \WordPress\AI\Experiments\AI_Workspace\Conversation_Store();
				$saved = $store->get( $conversation_guard['id'], $user_id );
				if ( null !== $saved && $scope === $saved['scope'] && $saved['messages'] === $conversation_guard['messages']
					&& $saved['entries'] === $conversation_guard['entries'] && empty( $saved['follow_up_owed'] ) ) {
					$saved['follow_up_owed'] = true;
					$store->save( $saved );
				}
			}
			return History::input_error();
		} catch ( \Throwable $exception ) {
			return new WP_Error(
				'workspace_generation_failed',
				__( 'The Codex Workspace request failed.', 'scriptorium-ai-provider-for-codex' ),
				array( 'status' => 500 )
			);
		} finally {
			remove_filter( 'wpai_workspace_tool_candidates', $review_filter, PHP_INT_MAX );
			self::$dispatching = false;
		}
	}

	/**
	 * Scopes function-calling support to Codex while the Workspace screen prepares availability.
	 *
	 * @param string $hook_suffix Current admin page hook suffix.
	 * @return void
	 */
	public static function begin_admin_availability_scope( $hook_suffix = '' ): void {
		if ( 'toplevel_page_ai-workspace' !== (string) $hook_suffix ) {
			return;
		}

		add_filter( 'wpai_has_function_calling_support', array( self::class, 'filter_admin_function_calling_support' ), 10, 2 );
	}

	/**
	 * Removes the Workspace admin availability filter after the screen enqueues assets.
	 *
	 * @param string $hook_suffix Current admin page hook suffix.
	 * @return void
	 */
	public static function end_admin_availability_scope( $hook_suffix = '' ): void {
		unset( $hook_suffix );

		remove_filter( 'wpai_has_function_calling_support', array( self::class, 'filter_admin_function_calling_support' ), 10 );
	}

	/**
	 * Claims Workspace availability only for an eligible, decisions-capable Codex model.
	 *
	 * @param mixed $has_support Whether function calling support was already detected.
	 * @param mixed $connectors  Registered connectors from WordPress core.
	 * @return bool
	 */
	public static function filter_admin_function_calling_support( $has_support, $connectors = array() ): bool {
		unset( $connectors );

		if ( true === (bool) $has_support ) {
			return true;
		}

		if ( ! self::is_workspace_contract_available() ) {
			return false;
		}

		$workspace_class = 'WordPress\\AI\\Experiments\\AI_Workspace\\AI_Workspace';

		if (
			class_exists( $workspace_class )
			&& is_callable( array( $workspace_class, 'user_can_use' ) )
			&& ! call_user_func( array( $workspace_class, 'user_can_use' ) )
		) {
			return false;
		}

		$feature_enabled = (bool) apply_filters(
			'wpai_feature_ai-workspace_enabled',
			(bool) get_option( 'wpai_feature_ai-workspace_enabled', false )
		);

		if ( ! $feature_enabled ) {
			return false;
		}

		$user_id = get_current_user_id();

		if ( $user_id <= 0 || ! Settings::has_required_configuration() ) {
			return false;
		}

		if ( is_wp_error( self::connector_approval_error() ) ) {
			return false;
		}

		$developer = self::developer_model_config();

		if ( '' !== $developer['provider'] && 'codex' !== $developer['provider'] ) {
			return false;
		}

		$capabilities = WorkflowCapabilities::for_user( $user_id );

		if ( ! WorkflowCapabilities::is_valid( $capabilities ) ) {
			return false;
		}

		$model_id = Policy::selected_model_for_user( $user_id );

		if ( '' === $model_id ) {
			return false;
		}

		return WorkflowCapabilities::model_supported( $capabilities, $model_id, Policy::SCOPE_SITE );
	}

	/**
	 * Checks continuation ownership and scope before any inference or state change.
	 *
	 * @param WP_REST_Request $request REST request.
	 * @param int             $user_id Current user ID.
	 * @param string          $scope   Requested scope.
	 * @return array<string,mixed>|WP_Error Original conversation or an empty array for a new chat.
	 */
	private static function conversation_scope_guard( WP_REST_Request $request, int $user_id, string $scope ) {
		$conversation_id = (string) $request->get_param( 'conversation_id' );

		if ( '' === $conversation_id ) {
			return array();
		}

		$store        = new \WordPress\AI\Experiments\AI_Workspace\Conversation_Store();
		$conversation = $store->get( $conversation_id, $user_id );

		if ( null === $conversation ) {
			return new WP_Error(
				'workspace_conversation_not_found',
				__( 'That conversation was not found.', 'scriptorium-ai-provider-for-codex' ),
				array( 'status' => 404 )
			);
		}

		$stored_scope = isset( $conversation['scope'] ) && is_string( $conversation['scope'] )
			? $conversation['scope']
			: '';

		if ( ! in_array( $stored_scope, array( Policy::SCOPE_SITE, Policy::SCOPE_GENERAL ), true ) ) {
			return self::scope_error( $scope );
		}

		if ( $stored_scope !== $scope ) {
			return self::scope_error( $scope );
		}
		if ( Policy::SCOPE_GENERAL === $scope ) {
			// Older controller calls could save a Site conversation under the
			// wrong scope. Refuse any detectable Site-only history before even
			// the upstream fallback can replay it.
			if ( ! empty( $conversation['follow_up_owed'] ) ) {
				return self::scope_error( $scope );
			}
			foreach ( (array) ( $conversation['entries'] ?? array() ) as $entry ) {
				if ( ! empty( $entry['tool_calls'] ) || ! empty( $entry['follow_up'] ) ) {
					return self::scope_error( $scope );
				}
			}
			foreach ( (array) ( $conversation['messages'] ?? array() ) as $message ) {
				foreach ( (array) ( $message['parts'] ?? array() ) as $part ) {
					if ( isset( $part['functionCall'] ) || isset( $part['functionResponse'] ) ) {
						return self::scope_error( $scope );
					}
				}
			}
		}

		return $conversation;
	}

	/**
	 * Builds the 409 error for an ambiguous or cross-scope continuation.
	 *
	 * @param string $scope Requested scope.
	 * @return WP_Error
	 */
	private static function scope_error( string $scope ): WP_Error {
		if ( Policy::SCOPE_GENERAL === $scope ) {
			return new WP_Error(
				'workspace_scope_mismatch',
				__( 'Site results cannot be carried into General chat. Start a new General conversation.', 'scriptorium-ai-provider-for-codex' ),
				array( 'status' => 409 )
			);
		}

		return new WP_Error(
			'workspace_scope_mismatch',
			__( 'This conversation belongs to another Workspace scope. Start a new conversation.', 'scriptorium-ai-provider-for-codex' ),
			array( 'status' => 409 )
		);
	}

	/**
	 * Returns an actionable error when Connector Approval blocks the AI consumer.
	 *
	 * @return WP_Error|null
	 */
	public static function connector_approval_error(): ?WP_Error {
		if (
			! class_exists( ConnectorApprovalExperiment::class )
			|| ! class_exists( Approvals_Store::class )
		) {
			return null;
		}

		try {
			$enabled = ( new ConnectorApprovalExperiment() )->is_enabled();
		} catch ( \Throwable $exception ) {
			return null;
		}

		if ( ! $enabled ) {
			return null;
		}

		$caller_ok = self::ai_consumer_identified();

		if ( $caller_ok && ( new Approvals_Store() )->is_approved( self::AI_CONSUMER, self::CONNECTOR_ID ) ) {
			return null;
		}

		return new WP_Error(
			'wpai_connector_not_approved',
			__( 'The Codex connector is not approved for use by the AI Workspace. Approve "ai/ai.php" under Tools > Connector Approvals or deactivate the Connector Approval experiment.', 'scriptorium-ai-provider-for-codex' ),
			array( 'status' => 403 )
		);
	}

	/**
	 * Rechecks feature availability and the current user's Workspace permission
	 * before inference and before a reply can become a stored answer or tool call.
	 *
	 * @return bool
	 */
	public static function can_use_workspace(): bool {
		$workspace_class = 'WordPress\\AI\\Experiments\\AI_Workspace\\AI_Workspace';
		return self::is_workspace_contract_available()
			&& class_exists( $workspace_class )
			&& is_callable( array( $workspace_class, 'check_rest_permission' ) )
			&& (bool) apply_filters( 'wpai_feature_ai-workspace_enabled', (bool) get_option( 'wpai_feature_ai-workspace_enabled', false ) )
			&& true === call_user_func( array( $workspace_class, 'check_rest_permission' ) );
	}

	/**
	 * Verifies the AI consumer resolves to ai/ai.php through the approval guard's identifier.
	 *
	 * @return bool
	 */
	private static function ai_consumer_identified(): bool {
		$identifier_class = 'WordPress\\AI\\Connector_Approval\\Caller_Identifier';

		if ( ! class_exists( $identifier_class ) ) {
			return false;
		}

		try {
			$file = ( new \ReflectionClass( 'WordPress\\AI\\Experiments\\AI_Workspace\\REST\\Turn_Controller' ) )->getFileName();
		} catch ( \Throwable $exception ) {
			return false;
		}

		if ( false === $file ) {
			return false;
		}

		try {
			$identifier = new $identifier_class();
			$caller     = $identifier->classify_file( $file );
		} catch ( \Throwable $exception ) {
			return false;
		}

		return is_array( $caller ) && self::AI_CONSUMER === (string) ( $caller['basename'] ?? '' );
	}

	/**
	 * Returns whether the AI Workspace classes and contract are available.
	 *
	 * @return bool
	 */
	private static function is_workspace_contract_available(): bool {
		return class_exists( 'WordPress\\AI\\Experiments\\AI_Workspace\\REST\\Turn_Controller' )
			&& class_exists( 'WordPress\\AI\\Experiments\\AI_Workspace\\Conversation_Store' )
			&& interface_exists( 'WordPress\\AI\\Experiments\\AI_Workspace\\Model_Client_Interface' );
	}

	/**
	 * Reads the explicit developer provider/model config for AI Workspace.
	 *
	 * @return array{provider:string,model:string}
	 */
	private static function developer_model_config(): array {
		if (
			! function_exists( 'WordPress\\AI\\get_feature_developer_model_config' )
			|| ! class_exists( 'WordPress\\AI\\Experiments\\AI_Workspace\\AI_Workspace' )
		) {
			return array( 'provider' => '', 'model' => '' );
		}

		$feature_class = 'WordPress\\AI\\Experiments\\AI_Workspace\\AI_Workspace';
		$config        = \WordPress\AI\get_feature_developer_model_config( $feature_class::get_id() );

		return array(
			'provider' => is_array( $config ) ? trim( (string) ( $config['provider'] ?? '' ) ) : '',
			'model'    => is_array( $config ) ? trim( (string) ( $config['model'] ?? '' ) ) : '',
		);
	}
}
