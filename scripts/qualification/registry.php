<?php
/** Capture the existing feature registry in the disposable CLI site. */
if ( defined( 'CODEX_DISPOSABLE_SITE' ) && CODEX_DISPOSABLE_SITE && defined( 'WP_CLI' ) && WP_CLI ) {
	add_action(
		'wpai_register_features',
		static function ( $registry ) {
			$GLOBALS['codex_fixture_registry'] = $registry;
		},
		PHP_INT_MAX
	);
}
