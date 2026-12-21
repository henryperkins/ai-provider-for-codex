<?php
/**
 * Seeds the installed candidate for the Workspace and image checks in browser.js.
 *
 * Run once by run.py's browser-setup step as the reviewer, after the workflow
 * groups and before the site URL changes. Simulated evidence only: browser.php
 * answers every runtime call, so the browser pass can never claim a real CLI.
 *
 * @package AIProviderForCodex
 */

use AIProviderForCodex\Auth\ConnectionRepository;
use AIProviderForCodex\Auth\ConnectionSnapshotRepository;
use AIProviderForCodex\Runtime\Settings;
use AIProviderForCodex\Workspace\Policy;

if ( ! defined( 'CODEX_DISPOSABLE_SITE' ) || ! CODEX_DISPOSABLE_SITE || ! defined( 'WP_CLI' ) || ! WP_CLI
	|| 'reviewer' !== wp_get_current_user()->user_login || ! defined( 'WP_HTTP_BLOCK_EXTERNAL' ) || ! WP_HTTP_BLOCK_EXTERNAL ) {
	throw new RuntimeException( 'Run through scripts/qualification/run.py on its disposable site.' );
}

$actor      = get_current_user_id();
$connection = ConnectionRepository::get_for_user( $actor );
$snapshot   = null !== $connection ? ConnectionSnapshotRepository::get( (string) $connection['connection_id'] ) : null;
if ( null === $snapshot || array( 'codex-consumer-fixture' ) !== array_column( $snapshot['models'], 'id' )
	|| true !== ( $snapshot['capabilities']['imageGeneration'] ?? null ) ) {
	throw new RuntimeException( 'The browser pass needs the consumer fixture link from features.php.' );
}

// The fixture model is qualified for Workspace and decisions. Editing stays
// withheld, exactly as on a stock CLI, so the refine path must refuse.
$capabilities              = $snapshot['capabilities'];
$capabilities['workflows'] = array(
	'version'         => 2,
	// The capability contract names the runtime. browser.js labels the evidence as simulated.
	'runtime'         => 'codex',
	'sessionRevision' => 'sr_browser_fixture',
	'validForSeconds' => 7200,
	'cli'             => '0.179.0',
	'text'            => array(
		'codex-consumer-fixture' => array( 'workspace' => true, 'decisions' => true, 'hardMaxOutputTokens' => false ),
	),
	'imageEditing'    => false,
	'imageModel'      => null,
);
ConnectionRepository::upsert( $actor, array( 'sessionExpiresAt' => gmdate( 'c', time() + 2 * HOUR_IN_SECONDS ) ) );
ConnectionSnapshotRepository::upsert( (string) $connection['connection_id'], array( 'capabilities' => $capabilities, 'checkedAt' => gmdate( 'c' ) ) );
// Stock runtimes cannot enforce the output maximum, so Workspace needs the explicit opt-in.
update_option( Settings::OPTION_WORKSPACE_ENABLED, '1' );
update_option( Settings::OPTION_WORKSPACE_OUTPUT_POLICY, Settings::WORKSPACE_OUTPUT_POLICY_MODEL_DEFAULT );

foreach ( array( 'general', 'site' ) as $scope ) {
	$round = Policy::resolve( $actor, $scope );
	if ( is_wp_error( $round ) || 'codex-consumer-fixture' !== $round->model_id() || 'model_default' !== $round->output_policy() ) {
		throw new RuntimeException( "Invalid browser Workspace fixture for $scope." );
	}
}

// Drafts to apply a proposal to, discard a proposal for and change before approval.
foreach ( array( 'Original title', 'Kept title', 'Stale title' ) as $title ) {
	$post = wp_insert_post(
		array(
			'post_title'   => $title,
			'post_content' => 'Browser proposal fixture.',
			'post_status'  => 'draft',
			'post_author'  => $actor,
		),
		true
	);
	if ( is_wp_error( $post ) ) {
		throw new RuntimeException( 'Could not create a browser proposal draft.' );
	}
}
echo "Browser fixtures seeded.\n";
