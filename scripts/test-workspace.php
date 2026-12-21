<?php
/**
 * Offline negative regressions for the Codex Workspace codec, history and tools.
 *
 * Run: php scripts/test-workspace.php
 *
 * @package AIProviderForCodex
 */

declare( strict_types=1 );

define( 'ABSPATH', __DIR__ . '/' );
require __DIR__ . '/../vendor/autoload.php';

if ( ! class_exists( 'WP_Error' ) ) {
	class WP_Error {
		/** @var string */
		private $code;
		/** @var string */
		private $message;
		/** @var array<string,mixed> */
		private $data;

		/**
		 * @param string              $code    Error code.
		 * @param string              $message Message.
		 * @param array<string,mixed> $data    Data.
		 */
		public function __construct( string $code, string $message, array $data = array() ) {
			$this->code    = $code;
			$this->message = $message;
			$this->data    = $data;
		}

		public function get_error_code(): string {
			return $this->code;
		}

		public function get_error_message(): string {
			return $this->message;
		}

		public function get_error_data(): array {
			return $this->data;
		}
	}
}

$codex_current_user_id = 7;
$codex_home_url        = 'http://codex.test';
$codex_uuid_counter    = 0;
$codex_abilities       = array();

function wp_json_encode( $value ) {
	return json_encode( $value );
}

function __( $message, $domain = '' ) {
	unset( $domain );
	return $message;
}

function is_wp_error( $value ): bool {
	return $value instanceof WP_Error;
}

function get_current_user_id(): int {
	global $codex_current_user_id;
	return (int) $codex_current_user_id;
}

function home_url(): string {
	global $codex_home_url;
	return (string) $codex_home_url;
}

function wp_generate_uuid4(): string {
	global $codex_uuid_counter;
	++$codex_uuid_counter;
	return sprintf( '11111111-1111-4111-8111-%012d', $codex_uuid_counter );
}

function wp_prepare_json_schema_for_client( array $schema ): array {
	$schema['x_prepared_for_client'] = true;
	return $schema;
}

function wp_get_ability( string $name ) {
	global $codex_abilities;
	return $codex_abilities[ $name ] ?? null;
}

if ( ! class_exists( 'WP_Ability' ) ) {
	class WP_Ability {
		/** @var string */
		private $name;
		/** @var array<string,mixed> */
		private $schema;
		/** @var string */
		private $description;

		/**
		 * @param string              $name        Ability name.
		 * @param array<string,mixed> $schema      Input schema.
		 * @param string              $description Description.
		 */
		public function __construct( string $name, array $schema, string $description ) {
			$this->name        = $name;
			$this->schema      = $schema;
			$this->description = $description;
		}

		public function get_name(): string {
			return $this->name;
		}

		public function get_input_schema(): array {
			return $this->schema;
		}

		public function get_description(): string {
			return $this->description;
		}
	}
}

if ( ! class_exists( 'WP_AI_Client_Ability_Function_Resolver' ) ) {
	class WP_AI_Client_Ability_Function_Resolver {
		/** @var bool */
		public static $force_collision = false;

		public static function ability_name_to_function_name( string $ability_name ): string {
			if ( self::$force_collision ) {
				return 'wpab__collision';
			}
			if ( 0 !== strpos( $ability_name, 'ai/' ) ) {
				return '';
			}
			return 'wpab__' . str_replace( '/', '__', $ability_name );
		}

		public static function function_name_to_ability_name( string $function_name ): string {
			if ( self::$force_collision ) {
				return 'ai/collision-one';
			}
			if ( 0 !== strpos( $function_name, 'wpab__' ) ) {
				return '';
			}
			return str_replace( '__', '/', substr( $function_name, 6 ) );
		}
	}
}

require __DIR__ . '/../src/Workspace/Policy.php';
require __DIR__ . '/../src/Workspace/ToolSet.php';
require __DIR__ . '/../src/Workspace/DecisionCodec.php';
require __DIR__ . '/../src/Workspace/History.php';

use AIProviderForCodex\Workspace\DecisionCodec;
use AIProviderForCodex\Workspace\History;
use AIProviderForCodex\Workspace\Policy;
use AIProviderForCodex\Workspace\ToolSet;
use WordPress\AiClient\Files\DTO\File;
use WordPress\AiClient\Messages\DTO\MessagePart;
use WordPress\AiClient\Messages\DTO\ModelMessage;
use WordPress\AiClient\Messages\DTO\UserMessage;
use WordPress\AiClient\Messages\Enums\MessagePartChannelEnum;
use WordPress\AiClient\Tools\DTO\FunctionCall;
use WordPress\AiClient\Tools\DTO\FunctionResponse;

$codex_failures = 0;
$codex_tests    = 0;
$codex_assert   = static function ( bool $condition, string $message ) use ( &$codex_failures, &$codex_tests ): void {
	++$codex_tests;
	if ( $condition ) {
		return;
	}
	++$codex_failures;
	fwrite( STDERR, "FAIL: {$message}\n" );
};

$codex_error_code = static function ( $value ): string {
	return is_wp_error( $value ) ? $value->get_error_code() : '';
};

$codex_envelope = static function ( string $ability, int $round, string $status, array $data, array $overrides = array() ): array {
	$envelope = array(
		'ability'    => $ability,
		'round'      => $round,
		'status'     => $status,
		'provenance' => array(
			'source'       => 'wordpress_site_content',
			'site'         => 'http://codex.test',
			'trust'        => 'untrusted',
			'requested_by' => array(
				'user_id' => 7,
				'roles'   => array( 'administrator' ),
			),
		),
		'data'       => $data,
	);

	foreach ( $overrides as $key => $value ) {
		if ( 'provenance' === $key && is_array( $value ) ) {
			$envelope['provenance'] = array_merge( $envelope['provenance'], $value );
			continue;
		}
		$envelope[ $key ] = $value;
	}

	return array( 'wp_tool_result' => $envelope );
};

$codex_call = static function ( string $id, string $name, array $args = array() ): MessagePart {
	return new MessagePart( new FunctionCall( $id, $name, $args ) );
};

$codex_result = static function ( string $id, string $name, $payload ): MessagePart {
	return new MessagePart( new FunctionResponse( $id, $name, $payload ) );
};

$codex_declarations = array(
	'wpab__ai__search-content' => array(
		'ability'     => 'ai/search-content',
		'function'    => 'wpab__ai__search-content',
		'description' => 'Search content.',
		'parameters'  => array(
			'type'                 => 'object',
			'additionalProperties' => false,
			'properties'           => array(
				'search' => array( 'type' => 'string' ),
				'ids'    => array(
					'type'  => 'array',
					'items' => array( 'type' => 'integer', 'minimum' => 1 ),
				),
				'status' => array(
					'type' => 'string',
					'enum' => array( 'draft', 'publish' ),
				),
			),
			'required'             => array( 'search' ),
		),
	),
	'wpab__ai__get-site-info' => array(
		'ability'     => 'ai/get-site-info',
		'function'    => 'wpab__ai__get-site-info',
		'description' => 'Site info.',
		'parameters'  => array(
			'type'                 => 'object',
			'additionalProperties' => false,
			'properties'           => array(),
		),
	),
);

$codex_decision = static function ( string $name, $arguments, string $text = '' ): string {
	if ( is_array( $arguments ) ) {
		$arguments = (string) wp_json_encode( $arguments );
	}
	return (string) wp_json_encode(
		array(
			'name'      => $name,
			'arguments' => $arguments,
			'text'      => $text,
		)
	);
};

// DecisionCodec schema shape.
$schema = DecisionCodec::schema( array_keys( $codex_declarations ) );
$codex_assert(
	'object' === $schema['type']
	&& false === $schema['additionalProperties']
	&& array( 'name', 'arguments', 'text' ) === $schema['required']
	&& array( '', 'wpab__ai__search-content', 'wpab__ai__get-site-info' ) === $schema['properties']['name']['enum']
	&& 'string' === $schema['properties']['arguments']['type']
	&& 'string' === $schema['properties']['text']['type'],
	'Decision schema permits the plain answer and only declared tool names.'
);

// Valid call and answer forms.
$call = DecisionCodec::decode(
	$codex_decision( 'wpab__ai__search-content', array( 'search' => 'lake', 'ids' => array( 3 ) ) ),
	$codex_declarations
);
$codex_assert(
	$call instanceof ModelMessage
	&& 1 === count( $call->getParts() )
	&& $call->getParts()[0]->getFunctionCall() instanceof FunctionCall
	&& 'wpab__ai__search-content' === $call->getParts()[0]->getFunctionCall()->getName()
	&& array( 'search' => 'lake', 'ids' => array( 3 ) ) === $call->getParts()[0]->getFunctionCall()->getArgs(),
	'Valid decision call decodes to one typed FunctionCall.'
);

$answer = DecisionCodec::decode( $codex_decision( '', '{}', 'The site is Lake Trail.' ), $codex_declarations );
$codex_assert(
	$answer instanceof ModelMessage
	&& 'The site is Lake Trail.' === $answer->getParts()[0]->getText()
	&& null === $answer->getParts()[0]->getFunctionCall(),
	'Valid decision answer decodes to one text part.'
);

$no_input = DecisionCodec::decode( $codex_decision( 'wpab__ai__get-site-info', '{}' ), $codex_declarations );
$codex_assert( $no_input instanceof ModelMessage, 'No-input ability accepts the empty object.' );
$codex_assert(
	'workspace_invalid_decision' === $codex_error_code(
		DecisionCodec::decode( $codex_decision( 'wpab__ai__get-site-info', array( 'extra' => true ) ), $codex_declarations )
	),
	'No-input ability rejects any supplied argument.'
);

// Forged names and malformed outer decisions.
$forged = array(
	'forged name'        => $codex_decision( 'wpab__ai__delete-everything', '{}' ),
	'prose prefix'       => 'Here is the decision: ' . $codex_decision( '', '{}', 'Hello' ),
	'prose suffix'       => $codex_decision( '', '{}', 'Hello' ) . ' Done.',
	'both call and text' => $codex_decision( 'wpab__ai__get-site-info', '{}', 'Answer' ),
	'blank answer'       => $codex_decision( '', '{}', '   ' ),
	'answer with args'   => $codex_decision( '', array( 'x' => 1 ), 'Answer' ),
	'arguments array'    => '{"name":"wpab__ai__search-content","arguments":"[1,2]","text":""}',
	'arguments string'   => '{"name":"wpab__ai__search-content","arguments":"not-json","text":""}',
	'arguments scalar'   => '{"name":"wpab__ai__search-content","arguments":"true","text":""}',
	'extra outer key'    => '{"name":"","arguments":"{}","text":"Hello","extra":true}',
	'missing outer key'  => '{"name":"","arguments":"{}"}',
	'non-string text'    => '{"name":"","arguments":"{}","text":5}',
	'empty json'         => '',
);
foreach ( $forged as $label => $raw ) {
	$codex_assert(
		'workspace_invalid_decision' === $codex_error_code( DecisionCodec::decode( $raw, $codex_declarations ) ),
		'DecisionCodec rejects ' . $label . '.'
	);
}
// Invalid argument types and schema violations.
$invalid_args = array(
	'wrong string type'       => array( 'search' => 5 ),
	'missing required field'  => array( 'ids' => array( 1 ) ),
	'wrong list item type'    => array( 'search' => 'x', 'ids' => array( 'not-int' ) ),
	'list below minimum'      => array( 'search' => 'x', 'ids' => array( 0 ) ),
	'enum mismatch'           => array( 'search' => 'x', 'status' => 'private' ),
	'unexpected property'     => array( 'search' => 'x', 'extra' => 'no' ),
);
foreach ( $invalid_args as $label => $args ) {
	$codex_assert(
		'workspace_invalid_decision' === $codex_error_code(
			DecisionCodec::decode( $codex_decision( 'wpab__ai__search-content', $args ), $codex_declarations )
		),
		'DecisionCodec rejects invalid argument type: ' . $label . '.'
	);
}
$oversize_args = (string) wp_json_encode( array( 'search' => str_repeat( 'a', DecisionCodec::MAX_ARGUMENTS_BYTES + 1 ) ) );
$codex_assert(
	'workspace_invalid_decision' === $codex_error_code(
		DecisionCodec::decode( $codex_decision( 'wpab__ai__search-content', $oversize_args ), $codex_declarations )
	),
	'DecisionCodec rejects arguments over 64 KiB.'
);
$deep = '{"a":1}';
for ( $i = 0; $i < 40; ++$i ) {
	$deep = '{"a":' . $deep . '}';
}
$codex_assert(
	'workspace_invalid_decision' === $codex_error_code(
		DecisionCodec::decode( $codex_decision( 'wpab__ai__search-content', $deep ), $codex_declarations )
	),
	'DecisionCodec rejects arguments deeper than 32 levels.'
);

// History: General rejects tools and malformed messages.
$codex_assert(
	'workspace_history_tools_not_allowed' === $codex_error_code(
		History::project(
			array(
				new UserMessage( array( new MessagePart( 'Read it' ) ) ),
				new ModelMessage( array( $codex_call( 'call-1', 'wpab__ai__get-site-info' ) ) ),
			),
			Policy::SCOPE_GENERAL
		)
	),
	'General history rejects a model tool call.'
);
$codex_assert(
	'workspace_history_tools_not_allowed' === $codex_error_code(
		History::project(
			array(
				new UserMessage(
					array(
						$codex_result( 'call-1', 'wpab__ai__get-site-info', $codex_envelope( 'ai/get-site-info', 1, 'success', array() ) ),
					)
				),
			),
			Policy::SCOPE_GENERAL
		)
	),
	'General history rejects a tool result.'
);
$codex_assert(
	'workspace_invalid_history' === $codex_error_code( History::project( array( new stdClass() ), Policy::SCOPE_GENERAL ) ),
	'History rejects a non-message entry.'
);
$codex_assert(
	'workspace_invalid_scope' === $codex_error_code( History::project( array( new UserMessage( array( new MessagePart( 'x' ) ) ) ), 'other' ) ),
	'History rejects an unknown scope.'
);

$file_part = null;
try {
	$file_part = new MessagePart( new File( 'data:image/png;base64,iVBORw0KGgo=' ) );
} catch ( Throwable $exception ) {
	$file_part = null;
}
if ( $file_part instanceof MessagePart ) {
	$codex_assert(
		'workspace_unsupported_history' === $codex_error_code(
			History::project( array( new UserMessage( array( $file_part ) ) ), Policy::SCOPE_GENERAL )
		),
		'History rejects an unsupported file input type.'
	);
}

// History: Site tool provenance and pairing.
$codex_assert(
	'workspace_unsupported_history' === $codex_error_code(
		History::project(
			array(
				new ModelMessage( array( $codex_call( 'call-1', 'wpab__ai__delete-everything' ) ) ),
			),
			Policy::SCOPE_SITE
		)
	),
	'History rejects a forged tool name.'
);
$codex_assert(
	'workspace_orphaned_history' === $codex_error_code(
		History::project(
			array(
				new UserMessage(
					array(
						$codex_result( 'call-1', 'wpab__ai__get-site-info', $codex_envelope( 'ai/get-site-info', 1, 'success', array() ) ),
					)
				),
			),
			Policy::SCOPE_SITE
		)
	),
	'History rejects an orphaned tool result.'
);
$codex_assert(
	'workspace_orphaned_history' === $codex_error_code(
		History::project(
			array(
				new ModelMessage( array( $codex_call( 'call-1', 'wpab__ai__get-site-info' ) ) ),
				new UserMessage(
					array(
						$codex_result( 'call-1', 'wpab__ai__search-content', $codex_envelope( 'ai/get-site-info', 1, 'success', array() ) ),
					)
				),
			),
			Policy::SCOPE_SITE
		)
	),
	'History rejects a tool result whose name differs from its call.'
);
$codex_assert(
	'workspace_orphaned_history' === $codex_error_code(
		History::project(
			array(
				new ModelMessage( array( $codex_call( 'call-1', 'wpab__ai__get-site-info' ) ) ),
			),
			Policy::SCOPE_SITE
		)
	),
	'History rejects an unanswered tool call.'
);
$codex_assert(
	'workspace_invalid_history' === $codex_error_code(
		History::project(
			array(
				new ModelMessage(
					array(
						$codex_call( 'call-1', 'wpab__ai__get-site-info' ),
						$codex_call( 'call-1', 'wpab__ai__get-site-info' ),
					)
				),
			),
			Policy::SCOPE_SITE
		)
	),
	'History rejects duplicate call IDs.'
);

// Grouped historic responses: two calls answered in one user message.
$grouped = History::project(
	array(
		new UserMessage( array( new MessagePart( 'Search and inspect' ) ) ),
		new ModelMessage(
			array(
				$codex_call( 'call-a', 'wpab__ai__search-content', array( 'search' => 'lake' ) ),
				$codex_call( 'call-b', 'wpab__ai__get-site-info' ),
			)
		),
		new UserMessage(
			array(
				$codex_result( 'call-a', 'wpab__ai__search-content', $codex_envelope( 'ai/search-content', 1, 'success', array( 'results' => array( array( 'id' => 12, 'title' => 'Lake' ) ) ) ) ),
				$codex_result( 'call-b', 'wpab__ai__get-site-info', $codex_envelope( 'ai/get-site-info', 1, 'success', array( 'name' => 'Fixture' ) ) ),
			)
		),
		new ModelMessage( array( new MessagePart( 'Done.' ) ) ),
	),
	Policy::SCOPE_SITE
);
$grouped_text = '';
if ( is_array( $grouped ) ) {
	foreach ( $grouped as $message ) {
		foreach ( $message->getParts() as $part ) {
			$grouped_text .= (string) $part->getText() . "\n";
		}
	}
}
$codex_assert(
	is_array( $grouped )
	&& 4 === count( $grouped )
	&& false !== strpos( $grouped_text, 'TOOL_CALL id=call-a name=wpab__ai__search-content arguments=' )
	&& false !== strpos( $grouped_text, 'TOOL_CALL id=call-b name=wpab__ai__get-site-info arguments=' )
	&& false !== strpos( $grouped_text, 'TOOL_RESULT id=call-a name=wpab__ai__search-content envelope=' )
	&& false !== strpos( $grouped_text, 'TOOL_RESULT id=call-b name=wpab__ai__get-site-info envelope=' ),
	'History projects grouped historic calls and responses by matching ID and name.'
);

// AI 1.6 compacts successful search and read results during replay.
$summary = $codex_envelope( 'ai/search-content', 1, 'success', array() );
unset( $summary['wp_tool_result']['data'] );
$summary['wp_tool_result']['retrieval'] = array(
	'kind' => 'search', 'query' => 'lake', 'requested' => null, 'examined' => 3,
	'returned' => 2, 'withheld' => 1, 'metadata' => 'HIDDEN-MARKER',
);
$summary['wp_tool_result']['note'] = 'HIDDEN-MARKER';
$project_summary = static function ( array $payload ) use ( $codex_call, $codex_result ) {
	return History::project(
		array(
			new ModelMessage( array( $codex_call( 'past', 'wpab__ai__search-content', array( 'search' => 'lake' ) ) ) ),
			new UserMessage( array( $codex_result( 'past', 'wpab__ai__search-content', $payload ) ) ),
		),
		Policy::SCOPE_SITE
	);
};
$replay = $project_summary( $summary );
$text   = is_array( $replay ) ? $replay[1]->getParts()[0]->getText() : '';
$codex_assert(
	false !== strpos( $text, '"retrieval":' ) && false !== strpos( $text, '"returned":2' )
	&& false !== strpos( $text, '"trust":"untrusted"' ) && false === strpos( $text, 'HIDDEN-MARKER' )
	&& false === strpos( $text, '"data":' ),
	'Compacted search history keeps only safe summary fields and provenance.'
);
foreach ( array(
	'wrong kind'    => array( 'retrieval' => array( 'kind' => 'read' ) ),
	'bad count'     => array( 'retrieval' => array( 'returned' => -1 ) ),
	'invalid query' => array( 'retrieval' => array( 'query' => str_repeat( 'x', 121 ) ) ),
	'invalid user'  => array( 'provenance' => array( 'requested_by' => array( 'user_id' => '7oops' ) ) ),
	'malformed'     => array( 'retrieval' => 'text' ),
	'no summary'    => array( 'retrieval' => array() ),
	'cross-user'    => array( 'provenance' => array( 'requested_by' => array( 'user_id' => 8 ) ) ),
	'wrong site'    => array( 'provenance' => array( 'site' => 'https://other.test' ) ),
	'wrong ability' => array( 'ability' => 'ai/get-site-info' ),
	'mixed forms'   => array( 'data' => array( 'private' => 'secret' ) ),
) as $label => $changes ) {
	$bad = array_replace_recursive( $summary, array( 'wp_tool_result' => $changes ) );
	if ( 'no summary' === $label ) {
		unset( $bad['wp_tool_result']['retrieval'] );
	}
	$codex_assert( is_wp_error( $project_summary( $bad ) ), 'Refuse compacted history with ' . $label . '.' );
}

// Provenance, status and data minimization failures.
$bad_envelopes = array(
	'missing envelope'        => array( 'data' => array() ),
	'wrong ability'           => $codex_envelope( 'ai/delete-post', 1, 'success', array() ),
	'zero round'              => $codex_envelope( 'ai/get-site-info', 0, 'success', array() ),
	'unknown status'          => $codex_envelope( 'ai/get-site-info', 1, 'maybe', array() ),
	'wrong source'            => $codex_envelope( 'ai/get-site-info', 1, 'success', array(), array( 'provenance' => array( 'source' => 'other' ) ) ),
	'wrong trust'             => $codex_envelope( 'ai/get-site-info', 1, 'success', array(), array( 'provenance' => array( 'trust' => 'trusted' ) ) ),
	'wrong site'              => $codex_envelope( 'ai/get-site-info', 1, 'success', array(), array( 'provenance' => array( 'site' => 'http://other.test' ) ) ),
	'cross user'              => $codex_envelope( 'ai/get-site-info', 1, 'success', array(), array( 'provenance' => array( 'requested_by' => array( 'user_id' => 99 ) ) ) ),
	'missing data'            => array(
		'wp_tool_result' => array(
			'ability'    => 'ai/get-site-info',
			'round'      => 1,
			'status'     => 'success',
			'provenance' => array(
				'source'       => 'wordpress_site_content',
				'site'         => 'http://codex.test',
				'trust'        => 'untrusted',
				'requested_by' => array( 'user_id' => 7 ),
			),
		),
	),
);
foreach ( $bad_envelopes as $label => $payload ) {
	$history = History::project(
		array(
			new ModelMessage( array( $codex_call( 'call-1', 'wpab__ai__get-site-info' ) ) ),
			new UserMessage( array( $codex_result( 'call-1', 'wpab__ai__get-site-info', $payload ) ) ),
		),
		Policy::SCOPE_SITE
	);
	$codex_assert(
		is_wp_error( $history )
		&& in_array( $history->get_error_code(), array( 'workspace_invalid_history', 'workspace_stale_history' ), true ),
		'History rejects an invalid tool result: ' . $label . '.'
	);
}

// Non-success results keep only safe outcome metadata.
$denied = History::project(
	array(
		new ModelMessage( array( $codex_call( 'call-1', 'wpab__ai__read-content-bodies' ) ) ),
		new UserMessage(
			array(
				$codex_result(
					'call-1',
					'wpab__ai__read-content-bodies',
					$codex_envelope( 'ai/read-content-bodies', 1, 'denied', array( 'code' => 'ability_invalid_permissions', 'trace' => 'SECRET-TRACE' ) )
				),
			)
		),
	),
	Policy::SCOPE_SITE
);
$denied_text = '';
if ( is_array( $denied ) ) {
	foreach ( $denied as $message ) {
		foreach ( $message->getParts() as $part ) {
			$denied_text .= (string) $part->getText() . "\n";
		}
	}
}
$codex_assert(
	is_array( $denied )
	&& false !== strpos( $denied_text, '"error_code":"ability_invalid_permissions"' )
	&& false === strpos( $denied_text, 'SECRET-TRACE' ),
	'Denied tool results keep only the safe error code.'
);

// Hidden metadata keys and thought parts are stripped; post IDs and snippets stay.
$sanitized = History::project(
	array(
		new ModelMessage( array( $codex_call( 'call-1', 'wpab__ai__search-content' ) ) ),
		new UserMessage(
			array(
				$codex_result(
					'call-1',
					'wpab__ai__search-content',
					$codex_envelope(
						'ai/search-content',
						1,
						'success',
						array(
							'results'      => array( array( 'id' => 42, 'title' => 'Lake', 'snippet' => 'A quiet trail.' ) ),
							'_internal'    => 'HIDDEN-ONE',
							'meta'         => array( 'secret' => 'HIDDEN-TWO' ),
							'metadata'     => 'HIDDEN-THREE',
							'password'     => 'HIDDEN-FOUR',
							'private_note' => 'KEPT-BY-NAME',
						)
					)
				),
			)
		),
		new ModelMessage(
			array(
				new MessagePart( 'Visible answer' ),
				new MessagePart( 'THOUGHT-SECRET', MessagePartChannelEnum::thought() ),
			)
		),
	),
	Policy::SCOPE_SITE
);
$sanitized_text = '';
if ( is_array( $sanitized ) ) {
	foreach ( $sanitized as $message ) {
		foreach ( $message->getParts() as $part ) {
			$sanitized_text .= (string) $part->getText() . "\n";
		}
	}
}
$codex_assert(
	is_array( $sanitized )
	&& false !== strpos( $sanitized_text, '"id":42' )
	&& false !== strpos( $sanitized_text, 'A quiet trail.' )
	&& false === strpos( $sanitized_text, 'HIDDEN-' )
	&& false === strpos( $sanitized_text, 'THOUGHT-SECRET' )
	&& false !== strpos( $sanitized_text, 'Visible answer' ),
	'History strips hidden metadata keys and thought parts while keeping permitted data.'
);

// Input byte limit.
$boundary = static function ( string $extra ) {
	// USER: a\nb + two newlines + MODEL: (18 bytes) and two-byte code points.
	return History::project(
		array(
			new UserMessage( array( new MessagePart( 'a' ), new MessagePart( 'b' ) ) ),
			new ModelMessage( array( new MessagePart( str_repeat( 'é', 524279 ) . $extra ) ) ),
		),
		Policy::SCOPE_GENERAL
	);
};
$codex_assert( is_array( $boundary( '' ) ), 'Exactly 1 MiB of flattened UTF-8 history is accepted.' );
$codex_assert( 'workspace_input_too_large' === $codex_error_code( $boundary( 'x' ) ), 'Role labels, part separators and message separators count toward the byte limit.' );
$oversize = History::project(
	array( new UserMessage( array( new MessagePart( str_repeat( 'a', History::MAX_INPUT_BYTES + 1 ) ) ) ) ),
	Policy::SCOPE_GENERAL
);
$codex_assert(
	'workspace_input_too_large' === $codex_error_code( $oversize )
	&& 413 === ( $oversize->get_error_data()['status'] ?? 0 ),
	'History rejects projected input over 1 MiB with a byte-limit error.'
);

// ToolSet candidate filtering preserves capability values and excludes unreviewed abilities.
$candidates = ToolSet::filter_candidates(
	array(
		'ai/get-site-info'              => '',
		'ai/search-content'             => 'edit_posts',
		'ai/propose-post-changes'       => 'edit_posts',
		'core/delete-everything'        => '',
		'mcp-adapter/execute-ability'   => '',
		'ai/not-reviewed'               => '',
	)
);
$codex_assert(
	array(
		'ai/get-site-info'        => '',
		'ai/search-content'       => 'edit_posts',
		'ai/propose-post-changes' => 'edit_posts',
	) === $candidates,
	'ToolSet keeps only reviewed names and preserves incoming capability values.'
);
$codex_assert( array() === ToolSet::filter_candidates( 'not-an-array' ), 'ToolSet treats a non-array candidate surface as empty.' );

// ToolSet declarations use the resolver mapping and prepared schema.
$codex_abilities['ai/search-content'] = new WP_Ability(
	'ai/search-content',
	array( 'type' => 'object', 'properties' => array( 'search' => array( 'type' => 'string' ) ) ),
	'Search content.'
);
$codex_abilities['ai/get-site-info'] = new WP_Ability(
	'ai/get-site-info',
	array( 'type' => 'object', 'properties' => array() ),
	'Site info.'
);
$declarations = ToolSet::declarations( array( 'ai/search-content', 'ai/get-site-info', 'core/delete-everything', 'ai/missing' ) );
$codex_assert(
	is_array( $declarations )
	&& array( 'wpab__ai__search-content', 'wpab__ai__get-site-info' ) === array_keys( $declarations )
	&& 'ai/search-content' === $declarations['wpab__ai__search-content']['ability']
	&& 'Search content.' === $declarations['wpab__ai__search-content']['description']
	&& true === ( $declarations['wpab__ai__search-content']['parameters']['x_prepared_for_client'] ?? false )
	&& ! isset( $declarations['wpab__ai__delete-everything'] ),
	'ToolSet builds declarations only for registered reviewed abilities with prepared schemas.'
);
$prompt = json_decode( ToolSet::declaration_prompt( $declarations ), true );
$codex_assert(
	is_array( $prompt )
	&& 2 === count( $prompt )
	&& 'wpab__ai__search-content' === ( $prompt[0]['name'] ?? null )
	&& 'Search content.' === ( $prompt[0]['description'] ?? null )
	&& is_array( $prompt[0]['parameters'] ?? null ),
	'ToolSet declaration prompt carries the reviewed declaration summary.'
);

// Colliding resolver output fails closed.
WP_AI_Client_Ability_Function_Resolver::$force_collision = true;
$collision = ToolSet::declarations( array( 'ai/search-content', 'ai/get-site-info' ) );
WP_AI_Client_Ability_Function_Resolver::$force_collision = false;
$codex_assert(
	'workspace_tool_name_collision' === $codex_error_code( $collision ),
	'ToolSet refuses colliding or non-round-tripping function names.'
);

if ( $codex_failures > 0 ) {
	fwrite( STDERR, "{$codex_failures} of {$codex_tests} Workspace tests failed.\n" );
	exit( 1 );
}

echo "Workspace regression checks passed ({$codex_tests} assertions).\n";
