<?php
/**
 * Bound Workspace turn request facts.
 *
 * @package AIProviderForCodex
 */

declare( strict_types=1 );

namespace AIProviderForCodex\Workspace;

use AIProviderForCodex\Provider\WorkflowCapabilities;
use AIProviderForCodex\Runtime\Settings;

if ( ! defined( 'ABSPATH' ) ) {
	exit;
}

/**
 * Immutable request binding for one authorized Workspace turn.
 */
final class Round {

	/** @var int */
	private $site_id;

	/** @var int */
	private $user_id;

	/** @var string */
	private $connection_id;

	/** @var int */
	private $connection_row_id;

	/** @var string */
	private $model_id;

	/** @var string */
	private $scope;

	/** @var string */
	private $output_policy;

	/** @var int|null */
	private $max_output_tokens;

	/** @var string */
	private $session_revision;

	/** @var int */
	private $timeout_ms;

	/**
	 * Constructor.
	 *
	 * @param int      $site_id Site ID.
	 * @param int      $user_id User ID.
	 * @param string   $connection_id Local connection ID.
	 * @param int      $connection_row_id Local connection row's primary key.
	 * @param string   $model_id Model ID.
	 * @param string   $scope Workspace scope.
	 * @param string   $output_policy `required` or `model_default`.
	 * @param int|null $max_output_tokens Positive maximum for required, null for model default.
	 * @param string   $session_revision Verified session revision.
	 * @param int      $timeout_ms Bounded round timeout in milliseconds.
	 */
	public function __construct(
		int $site_id,
		int $user_id,
		string $connection_id,
		int $connection_row_id,
		string $model_id,
		string $scope,
		string $output_policy,
		?int $max_output_tokens,
		string $session_revision,
		int $timeout_ms
	) {
		$this->site_id          = $site_id;
		$this->user_id          = $user_id;
		$this->connection_id    = $connection_id;
		$this->connection_row_id = $connection_row_id;
		$this->model_id         = $model_id;
		$this->scope            = $scope;
		$this->output_policy    = $output_policy;
		$this->max_output_tokens = $max_output_tokens;
		$this->session_revision = $session_revision;
		$this->timeout_ms       = $timeout_ms;
	}

	public function site_id(): int {
		return $this->site_id;
	}

	public function user_id(): int {
		return $this->user_id;
	}

	public function connection_id(): string {
		return $this->connection_id;
	}

	public function connection_row_id(): int {
		return $this->connection_row_id;
	}

	public function model_id(): string {
		return $this->model_id;
	}

	public function scope(): string {
		return $this->scope;
	}

	public function output_policy(): string {
		return $this->output_policy;
	}

	public function max_output_tokens(): ?int {
		return $this->max_output_tokens;
	}

	public function session_revision(): string {
		return $this->session_revision;
	}

	public function timeout_ms(): int {
		return $this->timeout_ms;
	}

	/**
	 * Rechecks the bound site, user, connection, model, policy and revision.
	 *
	 * @phpstan-impure The live WordPress authorization can change during inference.
	 * @return bool
	 */
	public function is_current(): bool {
		if ( ! $this->is_bound_actor() ) {
			return false;
		}

		WorkflowCapabilities::refresh_authorization_state( $this->user_id );
		$current = Policy::resolve( $this->user_id, $this->scope );

		return $current instanceof self
			&& $this->site_id === $current->site_id()
			&& $this->connection_id === $current->connection_id()
			&& $this->connection_row_id === $current->connection_row_id()
			&& hash_equals( $this->session_revision, $current->session_revision() )
			&& $this->model_id === $current->model_id()
			&& $this->output_policy === $current->output_policy()
			&& $this->max_output_tokens === $current->max_output_tokens()
			&& $this->timeout_ms === $current->timeout_ms()
			&& Settings::has_required_configuration()
			&& Integration::can_use_workspace()
			&& null === Integration::connector_approval_error();
	}

	/**
	 * Checks the link independently of output policy changes before invalidating
	 * a connection in response to an auth-required failure.
	 *
	 * @phpstan-impure
	 * @return bool
	 */
	public function binding_is_current(): bool {
		if ( ! $this->is_bound_actor() ) {
			return false;
		}
		WorkflowCapabilities::refresh_authorization_state( $this->user_id );
		return WorkflowCapabilities::matches_connection( $this->user_id, $this->connection_id, $this->session_revision, $this->connection_row_id );
	}

	private function is_bound_actor(): bool {
		$current_site = function_exists( 'get_current_blog_id' ) ? (int) get_current_blog_id() : 1;
		return $current_site === $this->site_id && function_exists( 'get_current_user_id' ) && get_current_user_id() === $this->user_id;
	}
}
