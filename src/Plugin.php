<?php
/**
 * Main plugin wiring.
 *
 * @package AIProviderForCodex
 */

declare( strict_types=1 );

namespace AIProviderForCodex;

use AIProviderForCodex\Auth\ConnectionRefreshScheduler;
use AIProviderForCodex\Auth\ConnectionRepository;
use AIProviderForCodex\Admin\ConnectorApprovalIntegration;
use AIProviderForCodex\Admin\ConnectorsIntegration;
use AIProviderForCodex\Admin\SiteSettings;
use AIProviderForCodex\Admin\UserConnectionPage;
use AIProviderForCodex\Database\Installer;
use AIProviderForCodex\Logging\RequestLogWriter;
use AIProviderForCodex\Provider\ImageEditing;
use AIProviderForCodex\Provider\ModelCatalogState;
use AIProviderForCodex\REST\ConnectController;
use AIProviderForCodex\REST\DiagnosticsController;
use AIProviderForCodex\REST\StatusController;
use AIProviderForCodex\Workspace\Integration;

if ( ! defined( 'ABSPATH' ) ) {
	exit;
}

/**
 * Coordinates hook registration.
 */
final class Plugin {

	private const AI_IMAGE_GENERATION_TIMEOUT = 360;

	/**
	 * Registers hooks.
	 *
	 * @return void
	 */
	public function init(): void {
		add_action( 'init', __NAMESPACE__ . '\\register_provider', 5 );
		add_action( 'init', [ Installer::class, 'maybe_upgrade' ], 1 );
		add_action( 'init', [ ConnectorApprovalIntegration::class, 'maybe_self_approve' ], 2 );
		ConnectionRefreshScheduler::register_hooks();

		add_action( 'admin_menu', [ SiteSettings::class, 'register_page' ] );
		add_action( 'admin_menu', [ UserConnectionPage::class, 'register_page' ] );
		add_action( 'admin_init', [ SiteSettings::class, 'register_settings' ] );
		add_action( 'admin_init', [ UserConnectionPage::class, 'maybe_handle_actions' ] );
		add_action( 'admin_enqueue_scripts', [ ConnectorsIntegration::class, 'enqueue_connectors_assets' ] );
		add_action( 'admin_enqueue_scripts', [ ConnectorsIntegration::class, 'maybe_override_ai_image_generation_support' ], 20 );
		add_action( 'enqueue_block_editor_assets', [ ConnectorsIntegration::class, 'maybe_override_ai_image_generation_support' ], 20 );
		add_filter( 'script_module_data_scriptorium-ai-provider-for-codex/connectors', [ ConnectorsIntegration::class, 'script_module_data' ] );
		add_filter( 'script_module_data_scriptorium-ai-provider-for-codex/user-connection', [ UserConnectionPage::class, 'script_module_data' ] );
		add_filter( 'script_module_data_scriptorium-ai-provider-for-codex/diagnostics', [ SiteSettings::class, 'script_module_data' ] );
		add_action( 'options-connectors_init', [ ConnectorsIntegration::class, 'enqueue_connectors_boot_module' ] );
		add_action( 'options-connectors-wp-admin_init', [ ConnectorsIntegration::class, 'enqueue_connectors_boot_module' ] );
		add_action( 'wp_connectors_init', [ ConnectorsIntegration::class, 'register_connector_metadata' ] );
		add_filter( 'wpai_has_ai_credentials', [ ConnectorsIntegration::class, 'filter_ai_plugin_has_credentials' ], 10, 2 );
		add_filter( 'wpai_pre_has_valid_credentials_check', [ ConnectorsIntegration::class, 'filter_ai_plugin_has_valid_credentials' ] );
		add_filter( 'wpai_is_codex_connector_configured', [ ConnectorsIntegration::class, 'filter_ai_plugin_is_codex_connector_configured' ] );
		add_filter( 'wpai_has_image_generation_support', [ ConnectorsIntegration::class, 'filter_ai_plugin_has_image_generation_support' ], 10, 2 );
		add_filter( 'wpai_preferred_text_models', [ $this, 'filter_preferred_text_models' ] );
		add_filter( 'wpai_preferred_image_models', [ $this, 'filter_preferred_image_models' ] );
		add_filter( 'wpai_preferred_vision_models', [ $this, 'filter_preferred_vision_models' ] );
		add_filter( 'wpai_default_request_timeout', [ $this, 'filter_ai_plugin_default_request_timeout' ], 10, 2 );
		add_filter( 'wp_ability_validate_input', [ ImageEditing::class, 'validate_ability_input' ], 10, 3 );
		add_filter( 'wp_register_ability_args', [ ImageEditing::class, 'guard_legacy_ability_registration' ], PHP_INT_MAX, 2 );
		add_filter( 'wpai_image_generation_prompt_builder', [ ImageEditing::class, 'bind_prompt_builder' ], PHP_INT_MAX, 3 );
		add_action( 'wp_ai_client_before_generate_result', [ RequestLogWriter::class, 'claim_generation' ], 11 );
		add_filter( 'rest_dispatch_request', [ Integration::class, 'dispatch' ], 10, 4 );
		add_action( 'admin_enqueue_scripts', [ Integration::class, 'begin_admin_availability_scope' ], 9 );
		add_action( 'admin_enqueue_scripts', [ Integration::class, 'end_admin_availability_scope' ], 11 );

		add_action( 'rest_api_init', [ ConnectController::class, 'register_routes' ] );
		add_action( 'rest_api_init', [ StatusController::class, 'register_routes' ] );
		add_action( 'rest_api_init', [ DiagnosticsController::class, 'register_routes' ] );

		add_filter(
			'plugin_action_links_' . plugin_basename( PLUGIN_FILE ),
			[ ConnectorsIntegration::class, 'plugin_action_links' ]
		);
		add_action( 'admin_notices', [ ConnectorsIntegration::class, 'maybe_render_setup_notice' ] );
		add_action( 'admin_notices', [ ConnectorsIntegration::class, 'maybe_render_unlinked_notice' ] );
		add_action( 'admin_enqueue_scripts', [ ConnectorsIntegration::class, 'maybe_enqueue_dismiss_script' ] );
		add_action( 'wp_ajax_codex_provider_dismiss_notice', [ ConnectorsIntegration::class, 'ajax_dismiss_notice' ] );
	}

	/**
	 * Prepends a linked user's Codex text model to WordPress/ai's preferred list.
	 *
	 * @param array<int,array{string,string}> $models Preferred provider/model pairs.
	 * @return array<int,array{string,string}>
	 */
	public function filter_preferred_text_models( array $models ): array {
		return self::prefer_text_model( $models );
	}

	/**
	 * Prepends the Codex image model to WordPress/ai's preferred list when available.
	 *
	 * @param array<int,array{string,string}> $models Preferred provider/model pairs.
	 * @return array<int,array{string,string}>
	 */
	public function filter_preferred_image_models( array $models ): array {
		$catalog = ModelCatalogState::get_effective_catalog();

		if ( in_array( ModelCatalogState::IMAGE_MODEL_ID, $catalog['image_model_ids'], true ) ) {
			array_unshift( $models, [ 'codex', ModelCatalogState::IMAGE_MODEL_ID ] );
		}

		return $models;
	}

	/**
	 * Gives WordPress AI's default Codex image request time to finish a turn.
	 *
	 * Nondefault feature budgets and explicit SDK request options stay unchanged.
	 *
	 * @param int    $timeout Current feature timeout in seconds.
	 * @param string $feature_id WordPress AI feature ID.
	 * @return int
	 */
	public function filter_ai_plugin_default_request_timeout( int $timeout, string $feature_id ): int {
		if (
			'image-generation' !== $feature_id
			|| 90 !== $timeout
			|| ! function_exists( 'WordPress\\AI\\get_preferred_image_models' )
		) {
			return $timeout;
		}

		$models = \WordPress\AI\get_preferred_image_models();

		if ( [ 'codex', ModelCatalogState::IMAGE_MODEL_ID ] !== ( $models[0] ?? null ) ) {
			return $timeout;
		}

		return self::AI_IMAGE_GENERATION_TIMEOUT;
	}

	/**
	 * Prepends a linked user's Codex text model to WordPress/ai's preferred vision list.
	 *
	 * @param array<int,array{string,string}> $models Preferred provider/model pairs.
	 * @return array<int,array{string,string}>
	 */
	public function filter_preferred_vision_models( array $models ): array {
		return self::prefer_text_model( $models );
	}

	/**
	 * Puts the selected Codex text model first for a user with a linked account.
	 *
	 * Codex refuses everyone else, including visitors who leave a comment. The
	 * first available preference answers, so offering Codex to them would stop
	 * the site's other providers from answering.
	 *
	 * @param array<int,array{string,string}> $models Preferred provider/model pairs.
	 * @return array<int,array{string,string}>
	 */
	private static function prefer_text_model( array $models ): array {
		$wp_user_id = get_current_user_id();

		if ( $wp_user_id <= 0 || null === ConnectionRepository::get_for_user( $wp_user_id ) ) {
			return $models;
		}

		$model_id = ModelCatalogState::get_effective_catalog( $wp_user_id )['selected_text_model'];

		if ( '' !== $model_id ) {
			array_unshift( $models, [ 'codex', $model_id ] );
		}

		return $models;
	}
}
