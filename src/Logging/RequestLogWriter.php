<?php
/**
 * Best-effort bridge that records Codex generations into the WordPress AI
 * plugin's "AI Request Logging" experiment.
 *
 * @package AIProviderForCodex
 */

declare( strict_types=1 );

namespace AIProviderForCodex\Logging;

use AIProviderForCodex\Models\CodexImageGenerationModel;
use AIProviderForCodex\Models\CodexTextGenerationModel;
use WordPress\AI\Logging\Logging_Event_Listener;
use WordPress\AiClient\Events\BeforeGenerateResultEvent;

if ( ! defined( 'ABSPATH' ) ) {
	exit;
}

/**
 * Maps a Codex generation outcome to the AI plugin's request-log shape and
 * writes it through that plugin's log manager when the experiment is active.
 *
 * The codex provider reaches its sidecar over its own loopback HTTP client and
 * therefore never passes through the SDK HTTP transporter that the experiment
 * decorates — so its requests are invisible to the Request Log. This bridge
 * re-adds codex calls (successes *and* failures) from the provider's own call
 * site. Writing is always best-effort: it never throws and never disturbs
 * generation.
 */
final class RequestLogWriter {

	/**
	 * Request-log "type" column value.
	 *
	 * The AI plugin only stores the values returned by its
	 * AI_Request_Log_Manager::get_types() (`ai_client`, `mcp_tool`, `ability` as
	 * of 1.3.0) and silently drops anything else, so every codex entry is
	 * recorded as an AI Client generation. Text versus image is carried in
	 * `context.request_kind`, which is where the AI plugin's own transporter and
	 * its Request Log UI keep it.
	 */
	private const TYPE = 'ai_client';

	/**
	 * Default `context.request_kind` value.
	 */
	private const REQUEST_KIND = 'text';

	/**
	 * Request-log "operation" column value.
	 */
	private const OPERATION = 'codex:responses/text';

	/**
	 * Request-log "provider" column value.
	 */
	private const PROVIDER = 'codex';

	/**
	 * Maximum characters stored for a request/response preview.
	 */
	private const PREVIEW_LIMIT = 2000;

	/**
	 * Fully-qualified AI-plugin log manager class.
	 */
	private const MANAGER_CLASS = 'WordPress\\AI\\Logging\\AI_Request_Log_Manager';

	/**
	 * AI plugin 1.3+ exposes its active shared manager through this integration.
	 */
	private const INTEGRATION_CLASS = 'WordPress\\AI\\Logging\\Logging_Integration';

	private const LOG_HELPER = 'WordPress\\AI\\log_ai_request';

	/**
	 * Builds an AI-plugin request-log payload from a generation outcome.
	 *
	 * Pure: performs no WordPress or AI-plugin calls, so it is unit-testable in
	 * isolation. Absent optional values are omitted rather than written as
	 * empty/zero so the Request Log stays clean.
	 *
	 * @param array{
	 *     status: string,
	 *     request_kind?: string,
	 *     operation?: string,
	 *     model?: string,
	 *     duration_ms?: int,
	 *     tokens_input?: int,
	 *     tokens_output?: int,
	 *     error_message?: string,
	 *     user_id?: int,
	 *     request_id?: string,
	 *     input_preview?: string,
	 *     output_preview?: string
	 * } $args Generation outcome.
	 * @return array<string,mixed> Payload accepted by AI_Request_Log_Manager::log().
	 */
	public static function build_entry( array $args ): array {
		$status       = $args['status'];
		$operation    = isset( $args['operation'] ) && '' !== (string) $args['operation'] ? (string) $args['operation'] : self::OPERATION;
		$request_kind = isset( $args['request_kind'] ) && '' !== (string) $args['request_kind'] ? (string) $args['request_kind'] : self::REQUEST_KIND;

		$context = array(
			'surface'      => 'wordpress-ai-client',
			'request_kind' => $request_kind,
		);

		if ( isset( $args['request_id'] ) && '' !== (string) $args['request_id'] ) {
			$context['request_id'] = (string) $args['request_id'];
		}

		if ( isset( $args['input_preview'] ) && '' !== (string) $args['input_preview'] ) {
			$context['input_preview'] = self::preview( (string) $args['input_preview'] );
		}

		if ( isset( $args['output_preview'] ) && '' !== (string) $args['output_preview'] ) {
			$context['output_preview'] = self::preview( (string) $args['output_preview'] );
		}

		$entry = array(
			'type'      => self::TYPE,
			'operation' => $operation,
			'provider'  => self::PROVIDER,
			'status'    => $status,
			'context'   => $context,
		);

		if ( isset( $args['model'] ) && '' !== (string) $args['model'] ) {
			$entry['model'] = (string) $args['model'];
		}

		if ( isset( $args['duration_ms'] ) ) {
			$entry['duration_ms'] = max( 0, (int) $args['duration_ms'] );
		}

		$tokens_input = (int) ( $args['tokens_input'] ?? 0 );
		if ( $tokens_input > 0 ) {
			$entry['tokens_input'] = $tokens_input;
		}

		$tokens_output = (int) ( $args['tokens_output'] ?? 0 );
		if ( $tokens_output > 0 ) {
			$entry['tokens_output'] = $tokens_output;
		}

		if ( 'error' === $status && isset( $args['error_message'] ) && '' !== (string) $args['error_message'] ) {
			$entry['error_message'] = (string) $args['error_message'];
		}

		$user_id = (int) ( $args['user_id'] ?? 0 );
		if ( $user_id > 0 ) {
			$entry['user_id'] = $user_id;
		}

		return $entry;
	}

	/**
	 * Builds a content-free request-log payload for private model calls.
	 *
	 * Only fixed metadata is accepted: operation, kind, user, model, duration,
	 * usage, status, a generated request UUID and a fixed error code. Prompt,
	 * response, tool, image, path and raw error text are never accepted.
	 *
	 * @param array{
	 *     status: string,
	 *     request_kind?: string,
	 *     operation?: string,
	 *     model?: string,
	 *     duration_ms?: int,
	 *     tokens_input?: int,
	 *     tokens_output?: int,
	 *     user_id?: int,
	 *     request_id?: string,
	 *     error_code?: string
	 * } $metadata Private call metadata.
	 * @return array<string,mixed>
	 */
	public static function build_private_entry( array $metadata ): array {
		$status       = 'success' === $metadata['status'] ? 'success' : 'error';
		$request_kind = isset( $metadata['request_kind'] ) && '' !== (string) $metadata['request_kind']
			? strtolower( (string) preg_replace( '/[^a-z0-9_\-]/i', '', (string) $metadata['request_kind'] ) )
			: self::REQUEST_KIND;
		$operation    = isset( $metadata['operation'] ) && '' !== (string) $metadata['operation']
			? (string) $metadata['operation']
			: self::OPERATION;
		$request_id   = isset( $metadata['request_id'] ) && self::is_uuid( (string) $metadata['request_id'] )
			? (string) $metadata['request_id']
			: self::generate_uuid();
		$context      = array(
			'surface'      => 'wordpress-ai-client',
			'request_kind' => '' !== $request_kind ? $request_kind : self::REQUEST_KIND,
			'request_id'   => $request_id,
			'sensitive'    => true,
		);

		$entry = array(
			'type'      => self::TYPE,
			'operation' => $operation,
			'provider'  => self::PROVIDER,
			'status'    => $status,
			'context'   => $context,
		);

		if ( isset( $metadata['model'] ) && '' !== (string) $metadata['model'] ) {
			$entry['model'] = (string) $metadata['model'];
		}

		if ( isset( $metadata['duration_ms'] ) ) {
			$entry['duration_ms'] = max( 0, (int) $metadata['duration_ms'] );
		}

		$tokens_input = (int) ( $metadata['tokens_input'] ?? 0 );
		if ( $tokens_input > 0 ) {
			$entry['tokens_input'] = $tokens_input;
		}

		$tokens_output = (int) ( $metadata['tokens_output'] ?? 0 );
		if ( $tokens_output > 0 ) {
			$entry['tokens_output'] = $tokens_output;
		}

		$user_id = (int) ( $metadata['user_id'] ?? 0 );
		if ( $user_id > 0 ) {
			$entry['user_id'] = $user_id;
		}

		if ( 'error' === $status ) {
			$error_code               = self::safe_error_code( (string) ( $metadata['error_code'] ?? '' ) );
			$entry['error_message']   = self::safe_error_message( $error_code );
			$entry['context']['error_code'] = $error_code;
		}

		return $entry;
	}

	/**
	 * AI 1.6 starts tracking each generation at priority 10. Mark only our own
	 * frame as provider-managed, using its registered listener's public method.
	 * Otherwise its after-event inserts a fallback success before Workspace
	 * validation or even when the provider's sink was deliberately disabled.
	 * Never emit a fictitious wpai_request_logged event to other observers.
	 *
	 * @param mixed $event WordPress AI Client generation event.
	 */
	public static function claim_generation( $event ): void {
		global $wp_filter;
		if ( ! $event instanceof BeforeGenerateResultEvent ) {
			return;
		}
		$model = $event->getModel();
		if ( ! $model instanceof CodexTextGenerationModel && ! $model instanceof CodexImageGenerationModel ) {
			return;
		}

		foreach ( $wp_filter['wpai_request_logged']->callbacks ?? array() as $callbacks ) {
			foreach ( $callbacks as $callback ) {
				$handler = $callback['function'] ?? null;
				if ( is_array( $handler ) && 'handle_request_logged' === ( $handler[1] ?? null )
					&& $handler[0] instanceof Logging_Event_Listener ) {
					$handler[0]->handle_request_logged( '', array( 'provider' => self::PROVIDER ) );
				}
			}
		}
	}

	/**
	 * Records a log entry on a best-effort basis.
	 *
	 * Never throws and never disturbs generation: any failure to write is
	 * swallowed. An explicit false from the sink reports a rejected write;
	 * existing void sinks remain supported.
	 *
	 * @param array<string,mixed> $entry Payload from build_entry().
	 * @param callable|null       $sink  Optional writer, resolved when null.
	 * @param callable|null       $private_check Final private authorization check returning a safe error code or null.
	 * @return bool True when the sink accepts the entry, false when skipped or failed.
	 */
	public static function record( array $entry, ?callable $sink = null, ?callable $private_check = null ): bool {
		try {
			if ( null === $sink ) {
				$sink = self::resolve_sink();
			}

			if ( null === $sink ) {
				return false;
			}

			// Explicit log writes bypass the AI plugin's HTTP response extractor.
			// Honor its context hook so consumers can correlate the persisted row.
			// The manager applies content preferences only at storage time.
			// Keep previews and upstream errors out of both hook arguments.
			$metadata = $entry;
			unset( $metadata['context']['input_preview'], $metadata['context']['output_preview'], $metadata['error_message'] );
			// phpcs:ignore WordPress.NamingConventions.PrefixAllGlobals.NonPrefixedHooknameFound -- Consumes WordPress AI's public request-log context hook.
			$context = apply_filters( 'wpai_request_log_context', $metadata['context'] ?? array(), array(), $metadata );
			if ( is_array( $context ) && ( array() !== $context || isset( $entry['context'] ) ) ) {
				unset( $context['input_preview'], $context['output_preview'] );
				$entry['context'] = ( $entry['context'] ?? array() ) + $context;
			}

			// A context or sink filter may have revoked permission. Check as
			// close as possible to persistence, before sending any success.
			if ( null !== $private_check && 'success' === $entry['status'] ) {
				$code = $private_check();
				if ( null !== $code ) {
					$entry['status']                = 'error';
					$entry['context']['error_code'] = self::safe_error_code( $code );
					$entry['error_message']         = self::safe_error_message( $entry['context']['error_code'] );
				}
			}

			return false !== $sink( $entry );
		} catch ( \Throwable $e ) {
			return false;
		}
	}

	/**
	 * Whether the AI plugin's Request Logging experiment is present and enabled.
	 *
	 * Uses the AI plugin's active shared manager on 1.3+, which also honors its
	 * feature filters. Older versions retain their global and individual gates.
	 *
	 * @return bool
	 */
	public static function is_logging_enabled(): bool {
		if ( class_exists( self::INTEGRATION_CLASS ) && in_array( 'get_log_manager', get_class_methods( self::INTEGRATION_CLASS ), true ) ) {
			$integration_class = self::INTEGRATION_CLASS;
			$manager_class     = self::MANAGER_CLASS;

			return $integration_class::get_log_manager() instanceof $manager_class;
		}

		if ( ! class_exists( self::MANAGER_CLASS ) ) {
			return false;
		}

		if ( ! (bool) get_option( 'wpai_features_enabled', false ) ) {
			return false;
		}

		return (bool) get_option( 'wpai_feature_ai-request-logging_enabled', false );
	}

	/**
	 * Resolves the sink that performs the actual write, or null when logging is
	 * unavailable.
	 *
	 * @return callable|null
	 */
	private static function resolve_sink(): ?callable {
		$default = self::is_logging_enabled() ? self::default_sink() : null;

		/**
		 * Filters the sink used to record Codex request-log entries.
		 *
		 * Return a callable to redirect or observe Codex log writes, or null to
		 * disable them. An explicit false reports failure; void sinks are accepted.
		 *
		 * @param callable|null $default Default sink (AI-plugin log manager), or null when unavailable.
		 */
		$sink = apply_filters( 'codex_provider_request_log_sink', $default );

		return is_callable( $sink ) ? $sink : null;
	}

	/**
	 * Default sink: writes through the AI plugin's log manager.
	 *
	 * @return callable
	 */
	private static function default_sink(): callable {
		return static function ( array $entry ) {
			if ( function_exists( self::LOG_HELPER ) ) {
				return call_user_func( self::LOG_HELPER, $entry );
			}

			$manager_class = self::MANAGER_CLASS;
			if ( class_exists( self::INTEGRATION_CLASS ) && in_array( 'get_log_manager', get_class_methods( self::INTEGRATION_CLASS ), true ) ) {
				$integration_class = self::INTEGRATION_CLASS;
				$manager           = $integration_class::get_log_manager();
				if ( ! $manager instanceof $manager_class ) {
					return false;
				}
			} else {
				$manager = new $manager_class();
			}

			return $manager->log( $entry );
		};
	}

	/**
	 * Returns a fixed, content-free error message for a private log entry.
	 *
	 * @param string $error_code Safe error code.
	 * @return string
	 */
	private static function safe_error_message( string $error_code ): string {
		switch ( $error_code ) {
			case 'auth_required':
				return 'Codex authentication is required.';
			case 'request_timeout':
				return 'The Codex request timed out.';
			case 'invalid_request':
				return 'The Codex request was rejected.';
			case 'image_edit_unavailable':
				return 'Codex image editing is not available.';
			case 'workspace_unavailable':
				return 'Codex Workspace is not available.';
			case 'image_edit_failed':
				return 'The Codex image edit request failed.';
			case 'workspace_generation_failed':
				return 'The Codex Workspace request failed.';
			case 'workspace_invalid_decision':
				return 'The Codex Workspace decision was invalid.';
			case 'workspace_tool_drift':
				return 'The available Site tools changed.';
			case 'workspace_input_too_large':
				return 'The Codex Workspace input exceeded the allowed size.';
			case 'workspace_output_too_large':
				return 'The Codex Workspace reply exceeded the allowed size.';
			case 'unauthorized':
				return 'The sidecar rejected its shared bearer token.';
			case 'forbidden':
				return 'The sidecar refused local access.';
			case 'invalid_json_output':
				return 'The Codex Workspace response was not valid JSON.';
			case 'runtime_policy_rejected':
				return 'Codex did not confirm the required runtime policy.';
			case 'invalid_reference':
				return 'The Codex image reference was rejected.';
			case 'request_too_large':
				return 'The Codex request exceeded the allowed size.';
			case 'session_revision_mismatch':
				return 'The Codex account binding changed.';
			case 'response_too_large':
				return 'The Codex runtime returned an oversized response.';
			default:
				return 'The Codex request failed.';
		}
	}

	/**
	 * Normalizes a private error code to a fixed allowlisted value.
	 *
	 * @param string $error_code Raw code.
	 * @return string
	 */
	private static function safe_error_code( string $error_code ): string {
		$allowed = array(
			'auth_required',
			'request_timeout',
			'invalid_request',
			'image_edit_unavailable',
			'workspace_unavailable',
			'image_edit_failed',
			'workspace_generation_failed',
			'workspace_invalid_decision',
			'workspace_tool_drift',
			'workspace_input_too_large',
			'workspace_output_too_large',
			'unauthorized',
			'forbidden',
			'invalid_json_output',
			'runtime_policy_rejected',
			'connector_not_approved',
			'runtime_unavailable',
			'invalid_reference',
			'request_too_large',
			'session_revision_mismatch',
			'response_too_large',
		);
		$normalized = strtolower( (string) preg_replace( '/[^a-z0-9_\-]/i', '', $error_code ) );

		return in_array( $normalized, $allowed, true ) ? $normalized : 'request_failed';
	}

	/**
	 * Checks a UUID-shaped request identifier.
	 *
	 * @param string $value Candidate ID.
	 * @return bool
	 */
	private static function is_uuid( string $value ): bool {
		return 1 === preg_match( '/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i', $value );
	}

	/**
	 * Generates a request UUID without requiring WordPress in standalone tests.
	 *
	 * @return string
	 */
	private static function generate_uuid(): string {
		if ( function_exists( 'wp_generate_uuid4' ) ) {
			return (string) wp_generate_uuid4();
		}

		$bytes    = random_bytes( 16 );
		$bytes[6] = chr( ( ord( $bytes[6] ) & 0x0f ) | 0x40 );
		$bytes[8] = chr( ( ord( $bytes[8] ) & 0x3f ) | 0x80 );
		$hex      = bin2hex( $bytes );

		return substr( $hex, 0, 8 ) . '-' . substr( $hex, 8, 4 ) . '-' . substr( $hex, 12, 4 ) . '-' . substr( $hex, 16, 4 ) . '-' . substr( $hex, 20, 12 );
	}

	/**
	 * Truncates a preview string to the storage limit.
	 *
	 * @param string $value Raw text.
	 * @return string
	 */
	private static function preview( string $value ): string {
		if ( function_exists( 'mb_substr' ) ) {
			return mb_substr( $value, 0, self::PREVIEW_LIMIT );
		}

		return substr( $value, 0, self::PREVIEW_LIMIT );
	}
}
