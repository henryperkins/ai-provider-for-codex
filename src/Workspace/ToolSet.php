<?php
/**
 * Reviewed Workspace tool surface and decision declarations.
 *
 * @package AIProviderForCodex
 */

declare( strict_types=1 );

namespace AIProviderForCodex\Workspace;

use WP_Error;

if ( ! defined( 'ABSPATH' ) ) {
	exit;
}

/**
 * Intersects the AI Workspace candidate surface with the reviewed Codex set.
 */
final class ToolSet {

	/**
	 * Reviewed built-in abilities that Codex may offer in Site scope.
	 *
	 * @var string[]
	 */
	private const REVIEWED = array(
		'ai/get-site-info',
		'ai/search-content',
		'ai/read-content-bodies',
		'ai/find-admin-screens',
		'ai/ask-user',
		'ai/propose-drafts',
		'ai/propose-post-changes',
		'ai/propose-site-identity',
		'ai/propose-template',
	);

	/**
	 * Returns the reviewed ability names.
	 *
	 * @return string[]
	 */
	public static function reviewed_names(): array {
		return self::REVIEWED;
	}

	/**
	 * Intersects candidate abilities with the reviewed set, preserving capability values.
	 *
	 * @param mixed $candidates Candidate map.
	 * @return array<string,mixed>
	 */
	public static function filter_candidates( $candidates ): array {
		if ( ! is_array( $candidates ) ) {
			return array();
		}

		$reviewed = array_fill_keys( self::REVIEWED, true );
		$filtered = array();

		foreach ( $candidates as $ability_name => $capability ) {
			if ( is_string( $ability_name ) && isset( $reviewed[ $ability_name ] ) ) {
				$filtered[ $ability_name ] = $capability;
			}
		}

		return $filtered;
	}

	/**
	 * Builds validated declarations for the runner's final ability names.
	 *
	 * @param array<int,mixed> $ability_names Ability names.
	 * @return array<string,array{ability:string,function:string,description:string,parameters:array<string,mixed>}>|WP_Error
	 */
	public static function declarations( array $ability_names ) {
		$reviewed     = array_fill_keys( self::REVIEWED, true );
		$declarations = array();

		foreach ( $ability_names as $ability_name ) {
			if ( ! is_string( $ability_name ) || ! isset( $reviewed[ $ability_name ] ) ) {
				continue;
			}

			$ability = function_exists( 'wp_get_ability' ) ? wp_get_ability( $ability_name ) : null;

			if ( ! $ability instanceof \WP_Ability ) {
				continue;
			}

			if ( ! class_exists( 'WP_AI_Client_Ability_Function_Resolver' ) ) {
				return new WP_Error(
					'workspace_tools_unavailable',
					__( 'The WordPress ability function resolver is not available.', 'scriptorium-ai-provider-for-codex' ),
					array( 'status' => 500 )
				);
			}

			$function_name = \WP_AI_Client_Ability_Function_Resolver::ability_name_to_function_name( $ability_name );
			$round_trip    = \WP_AI_Client_Ability_Function_Resolver::function_name_to_ability_name( $function_name );

			if ( '' === $function_name || $round_trip !== $ability_name || isset( $declarations[ $function_name ] ) ) {
				return new WP_Error(
					'workspace_tool_name_collision',
					__( 'The Workspace tool declarations contain an invalid or colliding name.', 'scriptorium-ai-provider-for-codex' ),
					array( 'status' => 500 )
				);
			}

			$input_schema = function_exists( 'wp_prepare_json_schema_for_client' )
				? wp_prepare_json_schema_for_client( $ability->get_input_schema() )
				: $ability->get_input_schema();

			if ( ! is_array( $input_schema ) ) {
				$input_schema = array();
			}

			$declarations[ $function_name ] = array(
				'ability'     => $ability_name,
				'function'    => $function_name,
				'description' => (string) $ability->get_description(),
				'parameters'  => $input_schema,
			);
		}

		return $declarations;
	}

	/**
	 * Returns the model-facing declaration summary for the system instruction.
	 *
	 * @param array<string,array<string,mixed>> $declarations Declarations keyed by function name.
	 * @return string
	 */
	public static function declaration_prompt( array $declarations ): string {
		$tools = array();

		foreach ( $declarations as $declaration ) {
			$tools[] = array(
				'name'        => (string) $declaration['function'],
				'description' => (string) $declaration['description'],
				'parameters'  => $declaration['parameters'],
			);
		}

		return (string) wp_json_encode( $tools );
	}
}
