<?php
/**
 * Projects validated Workspace history for a Codex model round.
 *
 * @package AIProviderForCodex
 */

declare( strict_types=1 );

namespace AIProviderForCodex\Workspace;

use WP_Error;
use WordPress\AiClient\Messages\DTO\Message;
use WordPress\AiClient\Messages\DTO\MessagePart;
use WordPress\AiClient\Messages\DTO\ModelMessage;
use WordPress\AiClient\Messages\DTO\UserMessage;
use WordPress\AiClient\Tools\DTO\FunctionCall;
use WordPress\AiClient\Tools\DTO\FunctionResponse;

if ( ! defined( 'ABSPATH' ) ) {
	exit;
}

/**
 * Validates and projects SDK conversation messages for the selected scope.
 */
final class History {

	/**
	 * Maximum projected UTF-8 input bytes for one Workspace round.
	 */
	public const MAX_INPUT_BYTES = 1048576;

	/**
	 * Projects and validates messages for a Workspace scope.
	 *
	 * @param array<int,mixed> $messages SDK messages.
	 * @param string           $scope Workspace scope.
	 * @return array<int,Message>|WP_Error
	 */
	public static function project( array $messages, string $scope ) {
		if ( ! in_array( $scope, array( Policy::SCOPE_SITE, Policy::SCOPE_GENERAL ), true ) ) {
			return new WP_Error(
				'workspace_invalid_scope',
				__( 'The requested Workspace scope is not supported.', 'scriptorium-ai-provider-for-codex' ),
				array( 'status' => 400 )
			);
		}

		$projected     = array();
		$pending_calls = array();

		foreach ( $messages as $message ) {
			if ( ! $message instanceof Message ) {
				return self::history_error( 'workspace_invalid_history', __( 'The Workspace history is malformed.', 'scriptorium-ai-provider-for-codex' ) );
			}

			$role     = $message->getRole();
			$is_user  = $role->isUser();
			$is_model = $role->isModel();

			if ( ! $is_user && ! $is_model ) {
				return self::history_error( 'workspace_invalid_history', __( 'The Workspace history contains an unsupported role.', 'scriptorium-ai-provider-for-codex' ) );
			}

			$parts = array();

			foreach ( $message->getParts() as $part ) {
				if ( $part->getChannel()->isThought() ) {
					continue;
				}

				$type = $part->getType();

				if ( $type->isFunctionCall() ) {
					if ( Policy::SCOPE_GENERAL === $scope ) {
						return self::history_error( 'workspace_history_tools_not_allowed', __( 'General chat cannot include tool calls or tool results.', 'scriptorium-ai-provider-for-codex' ) );
					}

					$call = $part->getFunctionCall();

					if ( ! $call instanceof FunctionCall ) {
						return self::history_error( 'workspace_invalid_history', __( 'The Workspace history contains an invalid tool call.', 'scriptorium-ai-provider-for-codex' ) );
					}

					$call_id   = $call->getId();
					$call_name = $call->getName();

					if ( ! is_string( $call_id ) || '' === $call_id || ! is_string( $call_name ) || '' === $call_name || isset( $pending_calls[ $call_id ] ) ) {
						return self::history_error( 'workspace_invalid_history', __( 'The Workspace history contains an invalid tool call.', 'scriptorium-ai-provider-for-codex' ) );
					}

					if ( ! self::is_reviewed_function_name( $call_name ) ) {
						return self::history_error( 'workspace_unsupported_history', __( 'The Workspace history contains an unsupported tool name.', 'scriptorium-ai-provider-for-codex' ) );
					}

					$args_json = wp_json_encode( $call->getArgs() );

					if ( false === $args_json ) {
						return self::history_error( 'workspace_invalid_history', __( 'The Workspace history contains invalid tool arguments.', 'scriptorium-ai-provider-for-codex' ) );
					}

					$pending_calls[ $call_id ] = $call_name;
					$parts[] = new MessagePart( 'TOOL_CALL id=' . $call_id . ' name=' . $call_name . ' arguments=' . $args_json );
					continue;
				}

				if ( $type->isFunctionResponse() ) {
					if ( Policy::SCOPE_GENERAL === $scope ) {
						return self::history_error( 'workspace_history_tools_not_allowed', __( 'General chat cannot include tool calls or tool results.', 'scriptorium-ai-provider-for-codex' ) );
					}

					$response = $part->getFunctionResponse();

					if ( ! $response instanceof FunctionResponse ) {
						return self::history_error( 'workspace_invalid_history', __( 'The Workspace history contains an invalid tool result.', 'scriptorium-ai-provider-for-codex' ) );
					}

					$response_id   = $response->getId();
					$response_name = $response->getName();

					if (
						! is_string( $response_id )
						|| '' === $response_id
						|| ! is_string( $response_name )
						|| '' === $response_name
						|| ! isset( $pending_calls[ $response_id ] )
						|| $pending_calls[ $response_id ] !== $response_name
					) {
						return self::history_error( 'workspace_orphaned_history', __( 'The Workspace history contains an orphaned tool result.', 'scriptorium-ai-provider-for-codex' ) );
					}

					$envelope = self::project_tool_result( $response->getResponse(), $response_name );

					if ( is_wp_error( $envelope ) ) {
						return $envelope;
					}

					unset( $pending_calls[ $response_id ] );
					$encoded = wp_json_encode( $envelope );

					if ( false === $encoded ) {
						return self::history_error( 'workspace_invalid_history', __( 'The Workspace history contains an invalid tool result.', 'scriptorium-ai-provider-for-codex' ) );
					}

					$parts[] = new MessagePart( 'TOOL_RESULT id=' . $response_id . ' name=' . $response_name . ' envelope=' . $encoded );
					continue;
				}

				if ( ! $type->isText() ) {
					return self::history_error( 'workspace_unsupported_history', __( 'The Workspace history contains an unsupported input type.', 'scriptorium-ai-provider-for-codex' ) );
				}

				$text = $part->getText();

				if ( null === $text || '' === $text ) {
					continue;
				}

				$parts[] = new MessagePart( $text );
			}

			if ( array() === $parts ) {
				continue;
			}

			$projected[] = $is_model ? new ModelMessage( $parts ) : new UserMessage( $parts );
		}

		if ( array() !== $pending_calls ) {
			return self::history_error( 'workspace_orphaned_history', __( 'The Workspace history ends with an unanswered tool call.', 'scriptorium-ai-provider-for-codex' ) );
		}

		return strlen( self::flatten( $projected ) ) > self::MAX_INPUT_BYTES ? self::input_error() : $projected;
	}

	/**
	 * Flattens a prompt to the runtime text input field.
	 *
	 * @param array<int,Message> $prompt Prompt messages.
	 * @return string
	 */
	public static function flatten( array $prompt ): string {
		$lines = [];

		foreach ( $prompt as $message ) {
			$parts = [];

			foreach ( $message->getParts() as $part ) {
				if ( null !== $part->getText() ) {
					$parts[] = $part->getText();
				}
			}

			if ( [] === $parts ) {
				continue;
			}

			$lines[] = strtoupper( $message->getRole()->value ) . ': ' . implode( "\n", $parts );
		}

		return implode( "\n\n", $lines );
	}

	public static function input_error(): WP_Error {
		return new WP_Error(
			'workspace_input_too_large',
			__( 'The Workspace input exceeds the 1 MiB byte limit.', 'scriptorium-ai-provider-for-codex' ),
			array( 'status' => 413 )
		);
	}

	/**
	 * Validates and minimizes a tool-result envelope for replay.
	 *
	 * @param mixed  $payload Tool response payload.
	 * @param string $name    Function paired with this response.
	 * @return array<string,mixed>|WP_Error
	 */
	private static function project_tool_result( $payload, string $name ) {
		if ( ! is_array( $payload ) || ! isset( $payload['wp_tool_result'] ) || ! is_array( $payload['wp_tool_result'] ) ) {
			return self::history_error( 'workspace_invalid_history', __( 'The Workspace history contains an invalid tool result envelope.', 'scriptorium-ai-provider-for-codex' ) );
		}

		$envelope = $payload['wp_tool_result'];
		$ability  = isset( $envelope['ability'] ) && is_string( $envelope['ability'] ) ? $envelope['ability'] : '';
		$round    = isset( $envelope['round'] ) && is_int( $envelope['round'] ) ? $envelope['round'] : 0;
		$status   = isset( $envelope['status'] ) && is_string( $envelope['status'] ) ? $envelope['status'] : '';

		if ( '' === $ability || ! class_exists( 'WP_AI_Client_Ability_Function_Resolver' )
			|| \WP_AI_Client_Ability_Function_Resolver::function_name_to_ability_name( $name ) !== $ability
			|| $round < 1 || ! in_array( $status, array( 'success', 'error', 'denied' ), true ) ) {
			return self::history_error( 'workspace_invalid_history', __( 'The Workspace history contains an invalid tool result envelope.', 'scriptorium-ai-provider-for-codex' ) );
		}

		if ( 'success' !== $status ) {
			$error_code = '';

			if ( isset( $envelope['data'] ) && is_array( $envelope['data'] ) && isset( $envelope['data']['code'] ) && is_scalar( $envelope['data']['code'] ) ) {
				$error_code = (string) $envelope['data']['code'];
			}

			return array(
				'ability'    => $ability,
				'round'      => $round,
				'status'     => $status,
				'error_code' => $error_code,
			);
		}

		$provenance = isset( $envelope['provenance'] ) && is_array( $envelope['provenance'] ) ? $envelope['provenance'] : array();
		$requested  = isset( $provenance['requested_by'] ) && is_array( $provenance['requested_by'] ) ? $provenance['requested_by'] : array();
		$site       = isset( $provenance['site'] ) && is_string( $provenance['site'] ) ? $provenance['site'] : '';
		$user_id    = $requested['user_id'] ?? null;
		$current    = function_exists( 'get_current_user_id' ) ? (int) get_current_user_id() : 0;
		$home       = function_exists( 'home_url' ) ? (string) home_url() : '';

		if (
			'wordpress_site_content' !== ( $provenance['source'] ?? '' )
			|| 'untrusted' !== ( $provenance['trust'] ?? '' )
			|| '' === $home || $site !== $home
			|| $current <= 0 || $user_id !== $current
			|| array_key_exists( 'data', $envelope ) === array_key_exists( 'retrieval', $envelope )
		) {
			return self::history_error( 'workspace_stale_history', __( 'The Workspace history contains stale or cross-user tool data.', 'scriptorium-ai-provider-for-codex' ) );
		}

		$result = array(
			'ability'    => $ability,
			'round'      => $round,
			'status'     => $status,
			'provenance' => array(
				'source'       => 'wordpress_site_content',
				'site'         => $site,
				'trust'        => 'untrusted',
				'requested_by' => array( 'user_id' => $user_id ),
			),
		);

		if ( array_key_exists( 'data', $envelope ) ) {
			$result['data'] = self::sanitize_data( $envelope['data'] );
			return $result;
		}

		$summary = self::retrieval_summary( $ability, $envelope['retrieval'] );
		if ( null === $summary ) {
			return self::history_error( 'workspace_invalid_history', __( 'The Workspace retrieval summary is invalid.', 'scriptorium-ai-provider-for-codex' ) );
		}
		$result['retrieval'] = $summary;
		return $result;
	}

	/**
	 * AI 1.6 replaces older search/read bodies with counts. Never replay its
	 * localized note or extra fields as instructions or as retrieved content.
	 *
	 * @param string $ability Reviewed ability name.
	 * @param mixed  $summary Stored retrieval summary.
	 * @return array<string,mixed>|null
	 */
	private static function retrieval_summary( string $ability, $summary ): ?array {
		$kinds = array( 'ai/search-content' => 'search', 'ai/read-content-bodies' => 'read' );
		if ( ! isset( $kinds[ $ability ] ) || ! is_array( $summary ) || $kinds[ $ability ] !== ( $summary['kind'] ?? null ) ) {
			return null;
		}

		// AI 1.6 flattens the query and adds an ellipsis after 120 characters.
		$query = $summary['query'] ?? null;
		if ( ! is_string( $query ) || 1 !== preg_match( '/^.{0,120}…?$/uD', $query ) ) {
			return null;
		}

		$clean = array( 'kind' => $summary['kind'], 'query' => $query );
		foreach ( array( 'requested', 'examined', 'returned', 'withheld' ) as $key ) {
			if ( ! array_key_exists( $key, $summary ) ) {
				return null;
			}
			$value = $summary[ $key ];
			if ( null !== $value && ( ! is_int( $value ) || $value < 0 ) ) {
				return null;
			}
			$clean[ $key ] = $value;
		}

		if ( null === $clean['returned'] ) {
			return null;
		}
		if ( 'read' === $clean['kind'] ) {
			if ( '' !== $query || null === $clean['requested'] || $clean['requested'] < $clean['returned']
				|| null !== $clean['examined'] || null !== $clean['withheld'] ) {
				return null;
			}
		} elseif ( null !== $clean['requested'] ) {
			return null;
		}
		return $clean;
	}

	/**
	 * Removes hidden metadata-like keys from stored site data.
	 *
	 * @param mixed $value Data value.
	 * @return mixed
	 */
	private static function sanitize_data( $value ) {
		if ( ! is_array( $value ) ) {
			return $value;
		}

		$clean = array();

		foreach ( $value as $key => $child ) {
			if ( is_string( $key ) ) {
				$lower = strtolower( $key );

				if (
					0 === strpos( $key, '_' )
					|| in_array( $lower, array( 'meta', 'metadata', 'hidden', 'suppressed', 'private', 'password', 'token', 'nonce' ), true )
				) {
					continue;
				}
			}

			$clean[ $key ] = self::sanitize_data( $child );
		}

		return $clean;
	}

	/**
	 * Whether a function name maps to a reviewed ability.
	 *
	 * @param string $function_name Function name.
	 * @return bool
	 */
	private static function is_reviewed_function_name( string $function_name ): bool {
		if ( ! class_exists( 'WP_AI_Client_Ability_Function_Resolver' ) ) {
			return false;
		}

		$ability = \WP_AI_Client_Ability_Function_Resolver::function_name_to_ability_name( $function_name );

		return in_array( $ability, ToolSet::reviewed_names(), true );
	}

	/**
	 * Builds a safe history error.
	 *
	 * @param string $code    Error code.
	 * @param string $message Error message.
	 * @return WP_Error
	 */
	private static function history_error( string $code, string $message ): WP_Error {
		return new WP_Error( $code, $message, array( 'status' => 400 ) );
	}
}
