<?php
/**
 * Private outcome of one Workspace transport attempt.
 *
 * @package AIProviderForCodex
 */

declare( strict_types=1 );

namespace AIProviderForCodex\Workspace;

use AIProviderForCodex\Logging\RequestLogWriter;
use RuntimeException;
use WP_Error;

if ( ! defined( 'ABSPATH' ) ) {
	exit;
}

/**
 * Shared by the per-call model clone and ModelClient. The SDK wraps provider
 * exceptions, so retain only a fixed public error and content-free metadata.
 */
final class RequestAttempt {
	/** @var string */
	private $request_id = '';

	/** @var int|float */
	private $started_at;

	/** @var WP_Error|null */
	private $error;

	/** @var int */
	private $input_tokens = 0;

	/** @var int */
	private $output_tokens = 0;

	public function start( string $request_id ): void {
		$this->request_id = $request_id;
		$this->started_at = hrtime( true );
	}

	/** @param array<string,mixed> $usage Verified runtime usage. */
	public function usage( array $usage ): void {
		$this->input_tokens  = (int) ( $usage['inputTokens'] ?? 0 );
		$this->output_tokens = (int) ( $usage['outputTokens'] ?? 0 );
	}

	public static function authorization_error(): WP_Error {
		return new WP_Error(
			'workspace_unavailable',
			__( 'The Codex Workspace turn is no longer authorized. Start a new turn.', 'scriptorium-ai-provider-for-codex' ),
			array( 'status' => 409 )
		);
	}

	/**
	 * Retain the typed refusal when the SDK wraps the exception.
	 *
	 * @return never
	 * @throws RuntimeException Always, with a fixed provider message.
	 */
	public function reject( WP_Error $error ) {
		$this->error = $error;
		throw new RuntimeException( esc_html( $error->get_error_message() ) );
	}

	public function error(): ?WP_Error {
		return $this->error;
	}

	/**
	 * Called at the outermost validation boundary, even when the SDK throws.
	 * A prompt veto or other preflight refusal made no transport attempt.
	 *
	 * @param Round       $round Bound actor and model.
	 * @param object|null $result Accepted SDK result, Workspace message, error or null on exception.
	 */
	public function finish( Round $round, $result ): void {
		if ( '' === $this->request_id ) {
			return;
		}
		$id               = $this->request_id;
		$this->request_id = '';
		$error            = $this->error ?? ( is_wp_error( $result ) ? $result : null );
		$code             = null === $error ? '' : $error->get_error_code();
		if ( ( null === $result || null !== $error ) && '' === $code ) {
			$code = 'workspace_generation_failed';
		}
		if ( 'wpai_connector_not_approved' === $code ) {
			$code = 'connector_not_approved';
		}
		RequestLogWriter::record(
			RequestLogWriter::build_private_entry(
				array(
					'status'        => '' === $code ? 'success' : 'error',
					'request_kind'  => 'text',
					'operation'     => 'codex:responses/workspace',
					'model'         => $round->model_id(),
					'duration_ms'   => (int) round( ( hrtime( true ) - $this->started_at ) / 1e6 ),
					'tokens_input'  => $this->input_tokens,
					'tokens_output' => $this->output_tokens,
					'user_id'       => $round->user_id(),
					'request_id'    => $id,
					'error_code'    => $code,
				)
			),
			null,
			function () use ( $round ): ?string {
				if ( $round->is_current() ) {
					return null;
				}
				$this->error = self::authorization_error();
				return 'workspace_unavailable';
			}
		);
	}
}
