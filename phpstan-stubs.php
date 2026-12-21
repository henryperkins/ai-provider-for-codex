<?php
/**
 * Static-analysis stubs for symbols provided at runtime that are not part of
 * this plugin's dependencies: WordPress core symbols not yet in
 * wordpress-stubs, and the WordPress AI plugin's Request Logging and
 * Workspace classes.
 *
 * @package AIProviderForCodex
 */

declare( strict_types=1 );

namespace {
	if ( ! class_exists( 'WP_Connector_Registry' ) ) {
		/**
		 * Connector registry stub for PHPStan.
		 */
		class WP_Connector_Registry {

			/**
			 * @param string $id Connector ID.
			 * @return bool
			 */
			public function is_registered( string $id ): bool {}

			/**
			 * @param string $id Connector ID.
			 * @return array<string,mixed>|null The unregistered connector data on success, null on failure.
			 */
			public function unregister( string $id ): ?array {}

			/**
			 * @param string              $id Connector ID.
			 * @param array<string,mixed> $args Connector metadata.
			 * @return array<string,mixed>|null The registered connector data on success, null on failure.
			 */
			public function register( string $id, array $args ): ?array {}
		}
	}

	if ( ! function_exists( 'wp_supports_ai' ) ) {
		/**
		 * @return bool
		 */
		function wp_supports_ai(): bool {}
	}

	if ( ! class_exists( 'WP_AI_Client_Prompt_Builder' ) ) {
		/**
		 * Core prompt builder (WordPress 7.0+). Snake-case calls are forwarded
		 * to the SDK builder; only the methods this plugin calls are listed.
		 *
		 * @method self using_model( \WordPress\AiClient\Providers\Models\Contracts\ModelInterface $model ) Sets the model to use for generation.
		 */
		class WP_AI_Client_Prompt_Builder {

			/**
			 * @param string       $name Method name.
			 * @param array<mixed> $arguments Method arguments.
			 * @return mixed
			 */
			public function __call( string $name, array $arguments ) {}
		}
	}
}

namespace WordPress\AI\Experiments\AI_Workspace {
	if ( ! interface_exists( 'WordPress\\AI\\Experiments\\AI_Workspace\\Model_Client_Interface' ) ) {
		/**
		 * Workspace model client contract (AI plugin 1.6+).
		 */
		interface Model_Client_Interface {

			/**
			 * @return bool True when text generation can run.
			 */
			public function supports_text_generation(): bool;

			/**
			 * @return bool True when the model can be offered tools.
			 */
			public function supports_function_calling(): bool;

			/**
			 * @param list<\WordPress\AiClient\Messages\DTO\Message> $messages The conversation so far.
			 * @param list<string>                                   $ability_names Abilities to declare as tools.
			 * @param string                                         $system_instruction The system instruction.
			 * @param callable|null                                  $on_text Receives text deltas as they stream.
			 * @return \WordPress\AiClient\Messages\DTO\Message|non-empty-list<\WordPress\AiClient\Messages\DTO\Message>|\WP_Error
			 */
			public function generate( array $messages, array $ability_names, string $system_instruction, ?callable $on_text = null );
		}
	}

	if ( ! class_exists( 'WordPress\\AI\\Experiments\\AI_Workspace\\Conversation_Store' ) ) {
		/**
		 * Workspace conversation store (AI plugin 1.6+).
		 */
		final class Conversation_Store {

			/**
			 * @param string $conversation_id The conversation ID.
			 * @param int    $user_id The requesting user ID.
			 * @return array<string,mixed>|null Null when missing or owned by someone else.
			 */
			public function get( string $conversation_id, int $user_id ): ?array {}

			public function save( array $conversation ): bool {}
		}
	}
}

namespace WordPress\AI\Abilities\Image {
	if ( ! class_exists( 'WordPress\\AI\\Abilities\\Image\\Generate_Image' ) ) {
		/** Native WordPress AI image generation ability. */
		class Generate_Image extends \WP_Ability {}
	}
}

namespace WordPress\AI\Experiments\AI_Workspace\REST {
	if ( ! class_exists( 'WordPress\\AI\\Experiments\\AI_Workspace\\REST\\Turn_Controller' ) ) {
		/**
		 * Workspace turn controller (AI plugin 1.6+). The tool selector is not
		 * referenced by this plugin, so it is left untyped here.
		 */
		final class Turn_Controller {

			/**
			 * @param \WordPress\AI\Experiments\AI_Workspace\Conversation_Store|null     $store The conversation store.
			 * @param object|null                                                        $selector The tool selector.
			 * @param \WordPress\AI\Experiments\AI_Workspace\Model_Client_Interface|null $client The model client.
			 */
			public function __construct(
				?\WordPress\AI\Experiments\AI_Workspace\Conversation_Store $store = null,
				$selector = null,
				?\WordPress\AI\Experiments\AI_Workspace\Model_Client_Interface $client = null
			) {}

			/**
			 * @return true|\WP_Error True when permitted.
			 */
			public function check_permission() {}

			/**
			 * @param \WP_REST_Request $request The REST request.
			 * @return \WP_REST_Response|\WP_Error The response.
			 */
			public function run_turn( \WP_REST_Request $request ) {}
		}
	}
}

namespace WordPress\AI\Logging {
	if ( ! class_exists( 'WordPress\\AI\\Logging\\Logging_Event_Listener' ) ) {
		class Logging_Event_Listener {
			public function handle_request_logged( string $log_id, array $data ): void {}
		}
	}

	if ( ! class_exists( 'WordPress\\AI\\Logging\\Logging_Integration' ) ) {
		/**
		 * Active shared logging manager exposed by AI plugin 1.3+.
		 */
		class Logging_Integration {

			/**
			 * @return AI_Request_Log_Manager|null Null when logging is inactive.
			 */
			public static function get_log_manager(): ?AI_Request_Log_Manager {}
		}
	}

	if ( ! class_exists( 'WordPress\\AI\\Logging\\AI_Request_Log_Manager' ) ) {
		/**
		 * AI plugin Request Logging manager stub for PHPStan.
		 *
		 * Provided at runtime by the WordPress AI plugin (slug `ai`) when its
		 * "AI Request Logging" experiment is active. Referenced only behind a
		 * class_exists() guard, so it is an optional, soft dependency.
		 */
		class AI_Request_Log_Manager {

			/**
			 * @param array<string,mixed> $data Log data.
			 * @return string|false The log ID on success, false on failure.
			 */
			public function log( array $data ) {}
		}
	}
}

namespace WordPress\AI {
	if ( ! function_exists( 'WordPress\\AI\\get_preferred_image_models' ) ) {
		/**
		 * Preferred provider/model pairs supplied by the optional WordPress AI plugin.
		 *
		 * @return array<int,array{string,string}>
		 */
		function get_preferred_image_models(): array {}
	}

	if ( ! function_exists( 'WordPress\\AI\\log_ai_request' ) ) {
		/**
		 * Public request-log helper provided by AI plugin 1.3+.
		 *
		 * @param array<string,mixed> $data Request log data.
		 * @return string|false Log identifier, or false when inactive or rejected.
		 */
		function log_ai_request( array $data ) {}
	}
}
