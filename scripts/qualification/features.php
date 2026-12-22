<?php
/**
 * Exercise the AI plugin's built-ins with the provider as the sole configured connector.
 * Fixture posts, comments, media, and settings exist only in the discarded site.
 */

use AIProviderForCodex\Runtime\Settings;
use WordPress\AI\Connector_Approval\Approvals_Store;
use WordPress\AI\Embeddings\Sync\Embedding_Client;
use WordPress\AI\Embeddings\Sync\Embedding_Client_Exception;
use WordPress\AI\Embeddings\Sync\Embedding_Target;
use WordPress\AI\Experiments\AI_Workspace\Conversation_Store;
use WordPress\AI\Experiments\AI_Workspace\Turn_Context;
use WordPress\AI\Experiments\Key_Encryption\Key_Encryption;
use WordPress\AI\Stats\Stats_Provider_Interface;
use WordPress\AiClient\AiClient;
use WordPress\AiClient\Messages\DTO\MessagePart;
use WordPress\AiClient\Messages\DTO\ModelMessage;
use WordPress\AiClient\Providers\AbstractProvider;
use WordPress\AiClient\Providers\ApiBasedImplementation\AbstractApiBasedModel;
use WordPress\AiClient\Providers\Contracts\ModelMetadataDirectoryInterface;
use WordPress\AiClient\Providers\Contracts\ProviderAvailabilityInterface;
use WordPress\AiClient\Providers\DTO\ProviderMetadata;
use WordPress\AiClient\Providers\Enums\ProviderTypeEnum;
use WordPress\AiClient\Providers\Models\Contracts\ModelInterface;
use WordPress\AiClient\Providers\Models\DTO\ModelMetadata;
use WordPress\AiClient\Providers\Models\TextGeneration\Contracts\TextGenerationModelInterface;
use WordPress\AiClient\Results\DTO\Candidate;
use WordPress\AiClient\Results\DTO\GenerativeAiResult;
use WordPress\AiClient\Results\DTO\TokenUsage;
use WordPress\AiClient\Results\Enums\FinishReasonEnum;

require __DIR__ . '/fixture.php';

$features = $GLOBALS['codex_fixture_registry']->get_all_features();
foreach ( $features as $id => $feature ) {
	if ( ! $feature->is_enabled() || ! did_action( 'wpai_features_initialized' ) ) {
		throw new RuntimeException( "Feature did not initialize: $id" );
	}
}
echo 'Enabled features: ' . implode( ', ', array_keys( $features ) ) . "\n";

delete_option( 'wpai_feature_title-generation_field_developer' );
// Set up this site's feature and browser fixtures explicitly. The preceding
// caller-attribution tests intentionally leave one of the two callers revoked.
$approvals = new Approvals_Store();
$approvals->set_approval( $ai, 'codex', true );
$approvals->set_approval( $mcp, 'codex', true );

class Codex_Fixture_Stats implements Stats_Provider_Interface {
	public function get_id(): string { return 'fixture'; }
	public function is_available(): bool { return true; }
	public function get_search_queries( array $args = [] ) {
		return [ [ 'term' => 'city trails', 'count' => 6 ], [ 'term' => 'visitor@example.test', 'count' => 3 ] ];
	}
}
add_filter( 'wpai_stats_providers', static function () { return [ Codex_Fixture_Stats::class ]; } );

// Stands in for another connected provider. It answers without HTTP and records
// who asked. Registered late, so the checks before it see Codex alone.
class Codex_Fixture_Other_Provider extends AbstractProvider {
	public static array $askers = [];
	public static ModelMetadata $like;
	protected static function createProviderMetadata(): ProviderMetadata {
		return new ProviderMetadata( 'fixture-other', 'Other provider', ProviderTypeEnum::cloud() );
	}
	protected static function createProviderAvailability(): ProviderAvailabilityInterface {
		return new class() implements ProviderAvailabilityInterface {
			public function isConfigured(): bool { return true; }
		};
	}
	protected static function createModelMetadataDirectory(): ModelMetadataDirectoryInterface {
		return new class() implements ModelMetadataDirectoryInterface {
			public function listModelMetadata(): array { return [ $this->getModelMetadata( 'other-model' ) ]; }
			public function hasModelMetadata( string $id ): bool { return 'other-model' === $id; }
			public function getModelMetadata( string $id ): ModelMetadata {
				// The same abilities as the Codex text model, so only preference decides.
				$like = Codex_Fixture_Other_Provider::$like;
				return new ModelMetadata( $id, 'Other model', $like->getSupportedCapabilities(), $like->getSupportedOptions() );
			}
		};
	}
	protected static function createModel( ModelMetadata $model, ProviderMetadata $provider ): ModelInterface {
		return new class( $model, $provider ) extends AbstractApiBasedModel implements TextGenerationModelInterface {
			public function generateTextResult( array $prompt ): GenerativeAiResult {
				Codex_Fixture_Other_Provider::$askers[] = get_current_user_id();
				$reply = new ModelMessage( [ new MessagePart( '{"toxicity_score":0.2,"value_score":0.7,"sentiment":"neutral"}' ) ] );
				return new GenerativeAiResult( wp_generate_uuid4(), [ new Candidate( $reply, FinishReasonEnum::stop() ) ],
					new TokenUsage( 1, 1, 2 ), $this->providerMetadata(), $this->metadata() );
			}
		};
	}
}

// Codex always asks OpenAI for strict output. OpenAI then refuses a schema whose
// objects are not all closed, or whose properties are not all required.
$strict = static function ( array $schema ) use ( &$strict ): bool {
	if ( isset( $schema['properties'] ) && ( false !== ( $schema['additionalProperties'] ?? null )
		|| array_diff( array_keys( $schema['properties'] ), $schema['required'] ?? [] ) ) ) {
		return false;
	}
	foreach ( array_merge( $schema['properties'] ?? [], $schema['anyOf'] ?? [], array_filter( [ $schema['items'] ?? null ] ) ) as $part ) {
		if ( ! $strict( $part ) ) {
			return false;
		}
	}
	return true;
};
$schemas = [];

$content = str_repeat( 'In spring, volunteers repair the paths near the lake and plant native grasses. ', 6 );
$post    = wp_insert_post( [ 'post_title' => 'Trail report', 'post_content' => $content, 'post_status' => 'draft' ], true );
$from    = _wp_put_post_revision( $post );
wp_update_post( [ 'ID' => $post, 'post_content' => $content . 'The footbridge reopened on Tuesday.' ] );
$to      = _wp_put_post_revision( $post );
$initial = count( $rows() );
$answer  = [ 'toxicity_score' => 0.1, 'value_score' => 0.8, 'sentiment' => 'positive' ];
$comment = wp_insert_comment( [ 'user_id' => $actor, 'comment_post_ID' => $post, 'comment_content' => 'When does the path open?', 'comment_approved' => 1 ] );
$check( 1 === count( $requests ) && 'positive' === get_comment_meta( $comment, '_wpai_sentiment', true ),
	'Automatic comment moderation saves the returned sentiment.' );
$block   = [ 'post_id' => $post, 'block_type' => 'core/paragraph', 'block_content' => $content ];
$cases   = [
	'title-generation'                 => [ [ 'content' => $content ], 'Trail repairs' ],
	'excerpt-generation'               => [ [ 'content' => $content ], 'Volunteers repaired paths.' ],
	'slug-generation'                  => [ [ 'title' => 'Trail repairs', 'content' => $content ], [ 'slugs' => [ 'trail-repairs' ] ] ],
	'meta-description'                 => [ [ 'content' => $content ], 'See the trail report.' ],
	'block-container-label-generation' => [ [ 'post_id' => $post, 'content' => $content ], 'Trail report' ],
	'content-resizing'                 => [ [ 'content' => $content, 'action' => 'shorten' ], 'Shorter report' ],
	'content-translation'              => [ [ 'content' => $content, 'target_language' => 'fr-fr' ], 'Sentiers au printemps' ],
	'summarization'                    => [ [ 'content' => $content ], 'Community trail work' ],
	'editorial-notes'                  => [ $block + [ 'review_types' => [ 'grammar' ] ], [ 'suggestions' => [ [ 'review_type' => 'grammar', 'text' => 'Fix the tense.', 'priority' => 1 ] ] ] ],
	'editorial-updates'                => [ $block + [ 'notes' => [ 'Use past tense.' ] ], 'They repaired the paths.' ],
	'type-ahead'                       => [ [ 'block_content' => $content, 'manual_trigger' => true ], [ 'suggestion' => 'near the bridge', 'confidence' => 0.9 ] ],
	'comment-analysis'                 => [ [ 'comment_text' => 'I enjoyed this.', 'post_id' => $post ], [ 'toxicity_score' => 0.1, 'value_score' => 0.8, 'sentiment' => 'positive' ] ],
	'suggest-reply'                    => [ [ 'comment_id' => $comment ], 'It opens on Tuesday.' ],
	'content-classification'           => [ [ 'content' => $content, 'method' => 'llm', 'strategy' => 'allow_new', 'taxonomy' => 'post_tag' ], [ 'suggestions' => [ [ 'term' => 'Hiking', 'confidence' => 0.9 ] ] ] ],
	'content-gap-suggestions'          => [ [ 'limit' => 1 ], [ 'suggestions' => [ [ 'title' => 'Trail map', 'outline' => 'List each route.' ] ] ] ],
	'revision-change-summary'          => [ [ 'post_id' => $post, 'revision_id' => $to, 'from_revision_id' => $from ], [ 'summary' => 'Added bridge status.', 'changes' => [ 'Reopening' ] ] ],
	'command-palette-search'           => [ [ 'query' => 'open editor', 'commands' => [ [ 'name' => 'edit', 'label' => 'Open Editor' ] ] ], [ 'commands' => [ 'c0' ] ] ],
	'image-prompt-generation'          => [ [ 'content' => $content ], 'A lakeside path' ],
	'alt-text-generation'              => [ [ 'image_url' => "data:image/png;base64,$png" ], 'Small square' ],
	'image-generation'                 => [ [ 'prompt' => 'A small square' ], $png ],
];

$tested = [];
$invoke = static function ( string $name, $input, string $error = '' ) use ( &$tested ) {
	$tested[ "ai/$name" ] = true;
	$result = wp_get_ability( "ai/$name" )->execute( $input );
	$actual = is_wp_error( $result ) ? $result->get_error_code() : '';
	if ( $error !== $actual ) {
		throw new RuntimeException( "$name error '$actual', expected '$error'." );
	}
	return $result;
};

foreach ( $cases as $name => [ $input, $answer ] ) {
	$before = count( $requests );
	$result = $invoke( $name, $input );
	$body   = end( $requests );
	$image  = 'image-generation' === $name;
	if ( isset( $body['responseFormat']['schema'] ) ) {
		$schemas[ $name ] = $strict( $body['responseFormat']['schema'] );
	}

	// Compare the consumer's parsed response, including its field mapping and filtering.
	switch ( $name ) {
		case 'title-generation':
			$ok = $result['title'] === $answer;
			break;
		case 'meta-description':
			$ok = $result['description']['text'] === $answer;
			break;
		case 'image-generation':
			$ok = $result['image']['data'] === $png && 'codex' === $result['image']['provider_metadata']['id'];
			break;
		case 'alt-text-generation':
			$ok = $result['alt_text'] === $answer && "data:image/png;base64,$png" === $body['inputImages'][0]['url'];
			break;
		case 'editorial-notes':
			$ok = 'Fix the tense.' === $result['suggestions'][0]['text'];
			break;
		case 'revision-change-summary':
			$ok = $result['summary'] === $answer['summary'] && $result['from_revision_id'] === $from && $result['revision_id'] === $to;
			break;
		case 'type-ahead':
			$ok = $result['suggestion'] === $answer['suggestion'] && 0.9 === $result['confidence'];
			break;
		case 'comment-analysis':
			$ok = 'positive' === $result['sentiment'] && 0.1 === $result['toxicity_score'];
			break;
		case 'content-classification':
			$ok = 'Hiking' === $result['suggestions'][0]['term'] && $result['suggestions'][0]['is_new'];
			break;
		case 'content-gap-suggestions':
			$ok = $result === $answer && false !== strpos( $body['input'], 'city trails' )
				&& false === strpos( $body['input'], 'visitor@example.test' );
			break;
		case 'command-palette-search':
			$ok = [ 'edit' ] === $result['commands'];
			break;
		default:
			$ok = $result === $answer;
	}
	$check( $ok && $before + 1 === count( $requests ) && ( $image ? 'image' : 'text' ) === $body['_kind']
		&& ( $image || $body['model'] === $model ), "ai/$name returns the parsed fixture after one Codex request." );
}

$refused = array_keys( $schemas, false, true );
$check( isset( $schemas['content-gap-suggestions'] ) && ! $refused, 'OpenAI strict output accepts the ' . count( $schemas ) . ' schemas sent by '
	. implode( ', ', array_keys( $schemas ) ) . '. Refused: ' . ( implode( ', ', $refused ) ?: 'none' ) . '.' );

$before = count( $requests );
$image  = $invoke( 'image-import', [
	'data' => $png, 'mime_type' => 'image/png', 'filename' => 'trail', 'title' => 'Trail', 'ai_generated' => true, 'post_id' => $post,
] )['image']['id'];
$monitor = json_decode( get_post_meta( $image, '_wpai_monitor_record', true ), true );
$check( $image === $monitor['source']['attachment_id'] && 'image/png' === $monitor['source']['mime']
	&& file_get_contents( get_attached_file( $image ) ) === base64_decode( $png, true ), 'Imported PNG bytes and C2PA monitor record match.' );

$term = (int) get_option( 'default_category' );
wp_set_post_categories( $post, [ $term ] );
$terms = $invoke( 'get-post-terms', [ 'post_id' => $post, 'taxonomy' => 'category' ] );
$check( $term === (int) $terms[0]['term_id'], 'ai/get-post-terms reads the assigned category.' );
$lookup = wp_get_ability( 'core-experimental/terms-query' )->execute( [ 'id' => $term, 'taxonomy' => 'category' ] );
$check( ! is_wp_error( $lookup ) && $term === $lookup['id'], 'Custom Abilities exposes the WordPress terms query.' );

$hits = $invoke( 'search-content', [ 'search' => 'Trail report', 'status' => [ 'draft' ] ] );
$info = $invoke( 'get-site-info', null );
$nav  = $invoke( 'find-admin-screens', [ 'query' => 'Posts' ] );
$check( in_array( $post, array_column( $hits['results'], 'id' ), true ) && 'Fixture' === $info['name']
	&& in_array( admin_url( 'edit.php' ), array_column( $nav['screens'], 'url' ), true ), 'Workspace search, site information and admin screen discovery.' );

$interactive = [
	'ask-user'              => [ 'question' => 'Which?', 'choices' => [ 'North', 'South' ] ],
	'propose-drafts'        => [ 'items' => [ [ 'title' => 'Pending draft', 'content' => 'Draft content' ] ] ],
	'propose-post-changes'  => [ 'items' => [ [ 'post_id' => $post, 'field' => 'title', 'value' => 'Pending change' ] ] ],
	'propose-site-identity' => [ 'items' => [ [ 'option' => 'blogname', 'value' => 'Pending name' ] ] ],
	'propose-template'      => [ 'slug' => 'page', 'title' => 'Updated page', 'content' => '<!-- wp:post-content /-->' ],
];
$store = new Conversation_Store();
$drafts = wp_count_posts()->draft;
$templates = wp_count_posts( 'wp_template' )->publish;
foreach ( $interactive as $name => $input ) {
	$invoke( $name, $input, 'workspace_context_required' );
	// Test the actual proposal lifecycle directly, without inventing Codex tool calls.
	$conversation = $store->create( $actor, 'site' );
	$store->save( $conversation );
	Turn_Context::enter( $conversation['id'], $actor );
	try {
		if ( 'propose-post-changes' === $name ) {
			$read = $invoke( 'read-content-bodies', [ 'ids' => [ $post ], 'raw' => true ] );
			$check( get_post_field( 'post_content', $post, 'raw' ) === $read['posts'][0]['content_raw'], 'Workspace reads the exact stored post.' );
		}
		$result = $invoke( $name, $input );
		$check( 'ask-user' === $name ? $result['choices'] === $input['choices']
			: ( wp_is_uuid( $result['proposal_id'] ) && true === $result['confirmation_required'] && 1 === $result['item_count'] ),
			"ai/$name requires a Workspace turn and leaves the decision to the person." );
	} finally {
		Turn_Context::leave();
	}
}
$check( $templates === wp_count_posts( 'wp_template' )->publish && $drafts === wp_count_posts()->draft
	&& 'Fixture' === get_option( 'blogname' ) && 'Trail report' === get_the_title( $post ), 'No proposal was applied.' );

$rest = static function ( string $path, array $params = [], int $status = 200 ) {
	$request = new WP_REST_Request( 'workspace/messages' === $path ? 'POST' : 'GET', "/ai/v1/$path" );
	foreach ( $params as $key => $value ) {
		$request->set_param( $key, $value );
	}
	$reply = rest_do_request( $request );
	if ( $status !== $reply->get_status() ) {
		throw new RuntimeException( "$path expected $status, got " . $reply->get_status() );
	}
	return $reply->get_data();
};
foreach ( [ 'text_generation' => $model, 'vision' => $model, 'image_generation' => 'codex-image',
	'embedding_generation' => null, 'text_to_speech_conversion' => null ] as $capability => $expected ) {
	$catalog = $rest( 'providers', [ 'capability' => $capability ] );
	$check( null === $expected ? [] === $catalog
		: ( [ 'codex' ] === array_column( $catalog, 'id' ) && [ $expected ] === array_column( $catalog[0]['models'], 'id' ) ),
		"AI model picker for $capability matches " . ( $expected ?? 'no eligible model' ) . '.' );
}
$speech = $invoke( 'speech-generation', [ 'text' => 'Read the report.' ], 'unsupported_model' );
$edit = $invoke( 'image-generation', [ 'prompt' => 'Add a tree', 'reference' => "data:image/png;base64,$png" ], 'unsupported_model' );
$vectors = $invoke( 'content-classification', [
	'method' => 'embeddings', 'embedding_model' => [ 'provider' => 'codex', 'model' => $model ], 'taxonomy' => 'category', 'content' => $content,
], 'ai_embeddings_not_ready' );
// An empty taxonomy index alone says nothing about the model. Exercise the
// actual sync client with a nonempty input independently of stored vectors.
$embedding = 'builder_unavailable';
if ( WordPress\AI\supports_embedding_generation() ) {
	try {
		( new Embedding_Client() )->embed( new Embedding_Target( 'codex', $model ), [ 'Local trail conditions' ] );
		throw new RuntimeException( 'The text model unexpectedly returned an embedding.' );
	} catch ( Embedding_Client_Exception $error ) {
		$cause = $error->getPrevious();
		$check( Embedding_Client_Exception::PROVIDER === $error->get_error_class()
			&& $cause instanceof WordPress\AiClient\Common\Exception\InvalidArgumentException
			&& false !== strpos( $cause->getMessage(), 'does not support embedding generation' ),
			'The embedding client rejects the Codex text model independently of term vectors.' );
		$embedding = 'model_lacks_embedding_generation';
	}
}
$check( version_compare( get_bloginfo( 'version' ), '7.2', '<' ) || 'model_lacks_embedding_generation' === $embedding,
	'WordPress 7.2 exercised the embedding client.' );
$check( $before === count( $requests ), 'Local abilities, speech, image refinement and missing embedding vectors cause no Codex generation.' );

$approved = $rest( 'connector-approvals' )['approvals'];
$check( true === $rest( 'mcp/settings' )['adapter_active'] && true === $approved[ $ai ]['codex'] && true === $approved[ $mcp ]['codex'],
	'MCP Adapter and AI connector approvals are visible in the settings API.' );
$check( 'rest_forbidden' === $rest( 'abilities', [], 403 )['code'], 'Abilities Explorer requires browser authentication.' );
$check( 'text/markdown' === apply_filters( 'feed_content_type', 'text/plain', 'markdown' ), 'Markdown feed type registered.' );
$web = $features['webmcp'];
$check( false !== has_action( 'admin_enqueue_scripts', [ $web, 'enqueue_assets' ] ) && in_array( 'post-new.php', $web->get_screens(), true ),
	'WebMCP editor hook registered.' );
$bridge = Key_Encryption::get_bridge();
$keys   = $bridge->get_connector_setting_names();
$check( isset( $keys['openai'] ) && ! isset( $keys['codex'] ) && ! in_array( Settings::OPTION_RUNTIME_BEARER, $keys, true )
	&& 'inert-consumer-fixture' === get_option( Settings::OPTION_RUNTIME_BEARER ), 'Key Encryption leaves the sidecar bearer outside the API-key store.' );

// Test the actual Workspace REST results and isolate the option that blocks general chat.
$answer = 'Trail weather';
$prompt = static function () {
	return wp_ai_client_prompt( 'Write a short response' )->using_system_instruction( 'Give the weather' );
};
$check( $answer === $prompt()->generate_text(), 'Plain text works without a maximum-token option.' );
$limited = $prompt()->using_max_tokens( 16384 )->generate_text();
$check( is_wp_error( $limited ) && 'prompt_invalid_argument' === $limited->get_error_code(), 'A per-turn token cap has no eligible Codex model.' );
$with_tools = $prompt()->using_abilities( 'ai/get-site-info' )->generate_text();
$check( is_wp_error( $with_tools ) && 'prompt_invalid_argument' === $with_tools->get_error_code(),
	'A WordPress ability declaration alone has no eligible Codex model.' );
$general = $rest( 'workspace/messages', [ 'scope' => 'general', 'message' => 'Write a short response' ], 400 );
$site    = $rest( 'workspace/messages', [ 'scope' => 'site', 'message' => 'Read the post' ] );
$check( 'prompt_invalid_argument' === $general['code'] && 'model_unavailable' === $site['status']
	&& 'no_function_calling' === $site['reason'] && 0 === $site['rounds'] && $before + 1 === count( $requests ),
	'Workspace general and site chat remain unavailable with only Codex connected.' );

// Most people who comment have no Codex account. Codex refuses them, so it must
// leave their comments to another provider without a request or a log row.
$registry = AiClient::defaultRegistry();
Codex_Fixture_Other_Provider::$like = $registry->getProviderModel( 'codex', $model )->metadata();
$registry->registerProvider( Codex_Fixture_Other_Provider::class );
add_filter( 'wpai_preferred_text_models', static function ( array $models ): array {
	return array_merge( $models, [ [ 'fixture-other', 'other-model' ] ] );
} );
$moderate = static function ( int $user ) use ( $post ): string {
	wp_set_current_user( $user );
	$id = wp_insert_comment( [ 'user_id' => $user, 'comment_post_ID' => $post, 'comment_content' => 'A lovely walk.', 'comment_approved' => 1 ] );
	return (string) get_comment_meta( $id, '_wpai_analysis_status', true ) . ' ' . get_comment_meta( $id, '_wpai_sentiment', true );
};
$commenter = wp_insert_user( [ 'user_login' => 'commenter', 'user_pass' => wp_generate_password(), 'role' => 'subscriber' ] );
$before    = count( $requests );
$answer    = [ 'toxicity_score' => 0.1, 'value_score' => 0.8, 'sentiment' => 'positive' ];
try {
	$outcomes = [ 'signed out' => $moderate( 0 ), 'no Codex account' => $moderate( $commenter ) ];
	$check( [ 'complete neutral' ] === array_values( array_unique( $outcomes ) ) && [ 0, $commenter ] === Codex_Fixture_Other_Provider::$askers
		&& $before === count( $requests ), 'Another provider checks comments from visitors and unlinked users: ' . wp_json_encode( $outcomes ) );
	$check( 'complete positive' === $moderate( $actor ) && $before + 1 === count( $requests ) && 2 === count( Codex_Fixture_Other_Provider::$askers ),
		'Codex still checks comments from the linked user.' );
} finally {
	wp_set_current_user( $actor );
}

$stored = array_slice( $rows(), $initial );
$check( count( $stored ) === count( $requests ), 'One Codex log per request across all features.' );
foreach ( $stored as $i => $row ) {
	$context = json_decode( $row['context'], true );
	if ( 'ai_client' !== $row['type'] || 'success' !== $row['status'] || $actor !== (int) $row['user_id']
		|| $requests[ $i ]['requestId'] !== $context['request_id'] || $requests[ $i ]['_kind'] !== $context['request_kind']
		|| false !== strpos( wp_json_encode( $row ), substr( $png, 0, 32 ) ) ) {
		throw new RuntimeException( "Incorrect attribution or inline image in log $i." );
	}
}
$summary = $rest( 'logs/summary' );
$check( $summary['by_type']['agent'] >= 4 && $summary['by_type']['ai_client'] >= count( $stored )
	&& $summary['by_provider']['codex'] >= count( $stored ), 'Request Log REST summary separates agent events and Codex AI Client rows.' );

// Round-trip a non-credential only after all provider selection has finished.
global $wpdb;
$key = $keys['openai'];
$check( $bridge->is_secrets_api_usable() && ! get_option( $key ), 'The disposable keyring is usable and the test option empty.' );
$sentinel = 'not-a-key-' . wp_generate_uuid4();
try {
	update_option( $key, $sentinel );
	$raw = $wpdb->get_var( $wpdb->prepare( 'SELECT option_value FROM %i WHERE option_name = %s', $wpdb->options, $key ) );
	$check( ! $wpdb->last_error && empty( $raw ) && $sentinel === get_option( $key ), 'Key Encryption round-trips a fixture without a plaintext connector option.' );
} finally {
	update_option( $key, '' );
	delete_option( $key );
}

$registered = [];
$covered = [
	'abilities-explorer', 'c2pa-monitor', 'custom-abilities', 'ai-request-logging', 'connector-approval',
	'key-encryption', 'content-gap-suggestions', 'mcp-adapter', 'markdown-feeds', 'webmcp',
];
foreach ( wp_get_abilities() as $ability ) {
	if ( 0 === strpos( $ability->get_name(), 'ai/' ) ) {
		$registered[] = $ability->get_name();
		$covered[] = $ability->get_meta()['wpai_feature'] ?? '';
	}
}
$check( 29 === count( $features ) && ! array_diff( array_keys( $features ), $covered )
	&& 32 === count( $tested ) && 32 === count( $registered ) && ! array_diff( $registered, array_keys( $tested ) ),
	'All 29 AI features enabled and all 32 registered ai/* abilities exercised.' );
echo 'FEATURES ' . wp_json_encode( [
	'enabled' => array_keys( $features ),
	'abilities' => array_keys( $tested ),
	'generation_cases' => array_keys( $cases ),
	'requests' => count( $requests ),
	'codex_rows' => count( $stored ),
	'embedding_client' => $embedding,
	'unsupported' => [
		'workspace_general' => $general['code'],
		'workspace_site' => $site['reason'],
		'speech' => $speech->get_error_code(),
		'reference_image' => $edit->get_error_code(),
		'embedding_classification' => $vectors->get_error_code(),
	],
] ) . "\n";
// This fixture link carries no workflow evidence, so this all-features result is the unqualified default.
echo "LIMITATIONS: Without verified workflow evidence, the Codex provider cannot serve Workspace chat in either scope or image editing. It cannot serve speech or embeddings.\n";
