<?php
/**
 * Inert integration tests for the actual AI 1.6 and MCP 0.7.x consumers.
 * The runner creates a fresh site and throws its database away after readback.
 */

use AIProviderForCodex\Auth\ConnectionRepository;
use AIProviderForCodex\Auth\ConnectionService;
use AIProviderForCodex\Auth\ConnectionSnapshotRepository;
use AIProviderForCodex\Runtime\HealthMonitor;
use WordPress\AI\Connector_Approval\Approvals_Store;
use WordPress\AiClient\AiClient;
use WordPress\AiClient\Messages\DTO\MessagePart;
use WordPress\AiClient\Messages\DTO\UserMessage;
use WP\MCP\Core\McpAdapter;
use WP\MCP\Transport\Infrastructure\McpWireOrchestrator;

require __DIR__ . '/fixture.php';
if ( 'bridge-readback' === $args[0] ) {
	$check( hash( 'sha256', wp_json_encode( $rows() ) ) === file_get_contents( '/tmp/bridge-digest' ),
		'Fresh WP-CLI process confirmed the real sidecar request rows.' );
	return;
}
$record = '/tmp/codex-log-digest';
if ( 'readback' === $args[0] ) {
	$stored = $rows();
	$check( 7 === count( array_filter( $stored, static function ( $row ) {
		return get_current_user_id() === (int) $row['user_id'];
	} ) ) && hash( 'sha256', wp_json_encode( $stored ) ) === file_get_contents( $record ),
		'Fresh WP-CLI process read back the same 7 Codex rows for the reviewer and the unchanged earlier rows.' );
	return;
}

update_option( 'wpai_feature_title-generation_field_developer', [ 'provider' => 'codex', 'model' => $model ] );
$store = new Approvals_Store();
$store->set_approval( $ai, 'codex', false );
$store->set_approval( $mcp, 'codex', false );

$ability = wp_get_ability( 'ai/title-generation' );
$input   = [ 'content' => 'Inert qualification content for the Codex connector.' ];
$direct  = static function () use ( $ability, $input ) {
	return $ability->execute( $input );
};
$server  = McpAdapter::instance()->get_server( 'mcp-adapter-default-server' );
$wire    = new McpWireOrchestrator( $server->create_transport_context() );
$via_mcp = static function ( string $revision ) use ( $wire, $input ): array {
	$params = [
		'name'      => 'mcp-adapter-execute-ability',
		'arguments' => [ 'ability_name' => 'ai/title-generation', 'parameters' => $input ],
	];
	$session = null;
	if ( '2025-11-25' === $revision ) {
		$initialize = [
			'protocolVersion' => $revision,
			'clientInfo'      => [ 'name' => 'fixture', 'version' => '1' ],
			'capabilities'    => (object) [],
		];
		$message = [ 'jsonrpc' => '2.0', 'id' => 1, 'method' => 'initialize', 'params' => $initialize ];
		$session = $wire->process( $wire->decode( wp_json_encode( $message ) ), 'stdio' )['initializeParams'];
	} else {
		$params['_meta'] = [
			'io.modelcontextprotocol/protocolVersion'    => $revision,
			'io.modelcontextprotocol/clientCapabilities' => (object) [],
		];
	}
	$message = [ 'jsonrpc' => '2.0', 'id' => 2, 'method' => 'tools/call', 'params' => $params ];
	$reply   = $wire->process( $wire->decode( wp_json_encode( $message ) ), 'stdio', [], $session );
	$data    = json_decode( wp_json_encode( $reply['response'] ), true );
	if ( ! $reply['context'] || $revision !== $reply['context']->revision() || 2 !== ( $data['id'] ?? null ) || ! isset( $data['result'] ) ) {
		throw new RuntimeException( 'Unexpected MCP reply: ' . wp_json_encode( $data ) );
	}
	return $data['result'];
};

// verify.php can create its own rows before this actor exists. Verify the
// complete table delta, including writes accidentally attributed to other IDs.
$baseline = $rows();
$count = count( $baseline );
if ( 'bridge' === $args[0] ) {
	$snapshot = ( new ConnectionService() )->refresh_snapshot( $actor );
	$check( true === $snapshot['capabilities']['imageGeneration'] && in_array( $model, array_column( $snapshot['models'], 'id' ), true ),
		'Installed sidecar returned the expected model and image capability for the synthetic account.' );
	$store->set_approval( $ai, 'codex', true );
	$result = $direct();
	$check( ! is_wp_error( $result ) && 'PROBE_TEXT_OK' === ( $result['title'] ?? null ), 'AI title via the real sidecar and CLI.' );
	$store->set_approval( $ai, 'codex', false );
	$store->set_approval( $mcp, 'codex', true );
	$reply = $via_mcp( '2026-07-28' );
	$check( empty( $reply['isError'] ) && 'PROBE_TEXT_OK' === ( $reply['structuredContent']['data']['title'] ?? null ),
		'MCP title via the real sidecar and CLI with only the adapter approved.' );
	$store->set_approval( $mcp, 'codex', false );
	$store->set_approval( $ai, 'codex', true );
	$result = wp_get_ability( 'ai/image-generation' )->execute( [ 'prompt' => 'One square.' ] );
	$check( ! is_wp_error( $result ) && $png === ( $result['image']['data'] ?? null )
		&& 'codex' === $result['image']['provider_metadata']['id'], 'AI received the exact PNG through the native Codex image tool.' );
	$stored = $rows();
	$check( count( $stored ) === $count + 3, 'Exactly three generations logged.' );
	$ids = [];
	foreach ( array_slice( $stored, $count ) as $index => $row ) {
		$kind = $index < 2 ? 'text' : 'image';
		$ctx  = json_decode( $row['context'], true );
		$check( $actor === (int) $row['user_id'] && 'success' === $row['status'] && 'ai_client' === $row['type']
			&& ( 'image' === $kind ? 'codex-image' : $model ) === $row['model'] && "codex:responses/$kind" === $row['operation']
			&& wp_is_uuid( $ctx['request_id'] ) && false === strpos( wp_json_encode( $row ), substr( $png, 0, 32 ) ),
			"Recorded the correct $kind request ID, user, operation and model without image bytes." );
		$ids[] = $ctx['request_id'];
	}
	file_put_contents( '/tmp/bridge-ids', wp_json_encode( $ids ) );
	file_put_contents( '/tmp/bridge-digest', hash( 'sha256', wp_json_encode( $stored ) ) );
	return;
}
$check( ! in_array( $actor, array_map( 'intval', array_column( $baseline, 'user_id' ) ), true ) && 1 < $actor,
	"Reviewer starts with no Codex rows. Other fixtures have $count." );
$next  = static function ( string $status, int $calls, string $kind = 'text' ) use ( $rows, $check, $actor, $model, &$count, &$requests ): array {
	$all = $rows();
	$check( ++$count === count( $all ) && $calls === count( $requests ), "One $status row, $calls total intercepted requests." );
	$row = end( $all );
	$ctx = json_decode( $row['context'], true );
	$check( 'ai_client' === $row['type'] && 'wordpress-ai-client' === $ctx['surface']
		&& "codex:responses/$kind" === $row['operation'] && $status === $row['status'] && wp_is_uuid( $row['log_id'] )
		&& $actor === (int) $row['user_id'] && $kind === $ctx['request_kind']
		&& ( 'image' === $kind ? 'codex-image' : $model ) === $row['model'], 'Correct actor, model, kind, operation and status.' );
	if ( 'success' === $status ) {
		$body = end( $requests );
		$check( $actor === $body['wpUserId'] && ( 'image' === $kind || $model === $body['model'] )
			&& wp_is_uuid( $body['requestId'] ) && $body['requestId'] === $ctx['request_id']
			&& 3 === (int) $row['tokens_input'] && 5 === (int) $row['tokens_output'] && 8 === (int) $row['tokens_total'],
			'Request ID, actor, model and usage match the intercepted request and response.' );
	}
	return $row;
};

update_option( 'wpai_feature_title-generation_access_control_enabled', true );
update_option( 'wpai_feature_title-generation_roles', [ 'editor' ] );
$permission = $ability->check_permissions( $input );
$check( is_wp_error( $permission ) && 'wpai_feature_access_denied' === $permission->get_error_code(),
	'AI feature access rejects the excluded role.' );
// WP_Ability::execute() can wrap the actual permission failure.
$denied = $direct();
$mcp_denied = $via_mcp( '2026-07-28' );
$check( is_wp_error( $denied ) && true === $mcp_denied['isError']
	&& ! $requests && ! $blocked && $count === count( $rows() ), 'AI role denial precedes direct and MCP HTTP and generation logging.' );
update_option( 'wpai_feature_title-generation_roles', [ 'administrator' ] );

$denied = $direct();
$check( is_wp_error( $denied ) && [ $ai ] === $blocked && isset( $store->get_pending()[ $store->pending_key( $ai, 'codex' ) ] ),
	'WordPress AI requires approval for ai/ai.php.' );
$check( false !== strpos( $next( 'error', 0 )['error_message'], $ai ), 'AI approval failure names its caller.' );
$store->set_approval( $ai, 'codex', true );
$result = $direct();
$check( ! is_wp_error( $result ) && 'Synthetic title' === ( $result['title'] ?? null ), 'Approved AI title generation succeeds.' );
$success = $next( 'success', 1 );
$check( 'Synthetic title' === $success['response_preview'], 'The enabled preview was persisted.' );

$denied = $via_mcp( '2026-07-28' );
$check( true === $denied['isError'] && false !== strpos( $denied['content'][0]['text'], $mcp )
	&& [ $ai, $mcp ] === $blocked && isset( $store->get_pending()[ $store->pending_key( $mcp, 'codex' ) ] ),
	'AI approval alone does not authorize MCP Adapter.' );
$check( false !== strpos( $next( 'error', 1 )['error_message'], $mcp ), 'MCP approval failure names its caller.' );
$store->set_approval( $mcp, 'codex', true );
$store->set_approval( $ai, 'codex', false );
add_filter( 'wpai_request_log_include_content', '__return_false' );
foreach ( [ '2025-11-25', '2026-07-28' ] as $index => $revision ) {
	$reply = $via_mcp( $revision );
	$check( empty( $reply['isError'] ) && true === $reply['structuredContent']['success']
		&& 'Synthetic title' === $reply['structuredContent']['data']['title'], "MCP $revision title generation succeeds with only MCP approved." );
	$row = $next( 'success', 2 + $index );
	$check( null === $row['request_preview'] && null === $row['response_preview'] && false === strpos( $row['context'], '_preview' ),
		'Content opt-out excludes previews from context and columns.' );
}
remove_filter( 'wpai_request_log_include_content', '__return_false' );

$failure = true;
$reply   = $via_mcp( '2026-07-28' );
$check( true === $reply['isError'] && false !== strpos( $reply['content'][0]['text'], 'not reachable' )
	&& false !== strpos( $next( 'error', 4 )['error_message'], 'not reachable' ),
	'MCP transport failure retains its cause and creates one error row.' );
$failure = false;
HealthMonitor::record_success();

$registry = AiClient::defaultRegistry();
$image    = $registry->getProviderModel( 'codex', 'codex-image' );
$text     = $registry->getProviderModel( 'codex', $model );
$prompt   = [ new UserMessage( [ new MessagePart( 'Fixture image.' ) ] ) ];
$image->generateImageResult( $prompt );
$row = $next( 'success', 5, 'image' );
$check( false === strpos( wp_json_encode( $row ), substr( $png, 0, 32 ) ) && false === strpos( wp_json_encode( $row ), 'private.png' ),
	'Image rows omit payloads and artifact paths.' );

ConnectionSnapshotRepository::upsert( $connection, [ 'capabilities' => [ 'imageGeneration' => false ] ] );
$reject = static function ( callable $call, string $reason ) use ( $check, $rows, &$requests, $count ): void {
	try {
		$call();
	} catch ( RuntimeException $error ) {
		$check( false !== strpos( $error->getMessage(), $reason ) && 5 === count( $requests ) && $count === count( $rows() ),
			"Preflight rejection ($reason) added no request or log." );
		return;
	}
	throw new RuntimeException( 'Expected preflight rejection.' );
};
$reject( static function () use ( $image, $prompt ) { $image->generateImageResult( $prompt ); }, 'image generation support' );
ConnectionRepository::delete_for_user( $actor );
$reject( static function () use ( $text, $prompt ) { $text->generateTextResult( $prompt ); }, 'Connect a Codex account' );
$stored = $rows();
$new = array_slice( $stored, count( $baseline ) );
$check( $baseline === array_slice( $stored, 0, count( $baseline ) ) && 7 === count( $new )
	&& 7 === count( array_unique( array_column( $new, 'log_id' ) ) ), 'Seven unique Codex rows and unchanged prior rows.' );
file_put_contents( $record, hash( 'sha256', wp_json_encode( $stored ) ) );
