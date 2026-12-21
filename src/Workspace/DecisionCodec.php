<?php
/**
 * Strict typed decision schema and decoder for Site Workspace rounds.
 *
 * @package AIProviderForCodex
 */

declare( strict_types=1 );

namespace AIProviderForCodex\Workspace;

use WP_Error;
use WordPress\AiClient\Messages\DTO\MessagePart;
use WordPress\AiClient\Messages\DTO\ModelMessage;
use WordPress\AiClient\Tools\DTO\FunctionCall;

if ( ! defined( 'ABSPATH' ) ) {
	exit;
}

/**
 * Encodes the one-decision JSON contract used by Site rounds.
 */
final class DecisionCodec {

	public const MAX_ARGUMENTS_BYTES = 65536;

	public const MAX_DEPTH = 32;

	/**
	 * Builds the per-round decision schema.
	 *
	 * @param array<int,string> $names Declared function names.
	 * @return array<string,mixed>
	 */
	public static function schema( array $names ): array {
		$names = array_values(
			array_filter(
				array_map( 'strval', $names ),
				static function ( string $name ): bool {
					return '' !== $name;
				}
			)
		);

		return array(
			'type'                 => 'object',
			'additionalProperties' => false,
			'required'             => array( 'name', 'arguments', 'text' ),
			'properties'           => array(
				'name'      => array(
					'type' => 'string',
					// An empty name is the answer branch accepted by decode().
					'enum' => array_merge( array( '' ), $names ),
				),
				'arguments' => array(
					'type' => 'string',
				),
				'text'      => array(
					'type' => 'string',
				),
			),
		);
	}

	/**
	 * Decodes one strict decision into an SDK model message.
	 *
	 * @param string                                   $json         Raw model output.
	 * @param array<string,array<string,mixed>>        $declarations Declarations keyed by function name.
	 * @return ModelMessage|WP_Error
	 */
	public static function decode( string $json, array $declarations ) {
		$trimmed = trim( $json );

		if ( '' === $trimmed || '{' !== $trimmed[0] || '}' !== substr( $trimmed, -1 ) ) {
			return self::invalid();
		}

		$data = json_decode( $trimmed, true, self::MAX_DEPTH );

		if ( JSON_ERROR_NONE !== json_last_error() || ! is_array( $data ) || self::is_list( $data ) ) {
			return self::invalid();
		}

		$keys = array_keys( $data );
		sort( $keys );

		if ( array( 'arguments', 'name', 'text' ) !== $keys ) {
			return self::invalid();
		}

		if ( ! is_string( $data['name'] ) || ! is_string( $data['arguments'] ) || ! is_string( $data['text'] ) ) {
			return self::invalid();
		}

		if ( strlen( $data['arguments'] ) > self::MAX_ARGUMENTS_BYTES ) {
			return self::invalid();
		}

		$args_object = json_decode( $data['arguments'], false, self::MAX_DEPTH );

		if ( JSON_ERROR_NONE !== json_last_error() || ! $args_object instanceof \stdClass ) {
			return self::invalid();
		}

		$args = self::object_to_array( $args_object );
		$name = $data['name'];
		$text = $data['text'];

		if ( '' === $name ) {
			if ( array() !== $args || '' === trim( $text ) ) {
				return self::invalid();
			}

			return new ModelMessage( array( new MessagePart( $text ) ) );
		}

		if ( '' !== trim( $text ) || ! isset( $declarations[ $name ] ) ) {
			return self::invalid();
		}

		$declaration = $declarations[ $name ];
		$parameters  = isset( $declaration['parameters'] ) && is_array( $declaration['parameters'] )
			? $declaration['parameters']
			: array();

		if ( self::is_no_input_schema( $parameters ) && array() !== $args ) {
			return self::invalid();
		}

		$schema_error = self::validate_schema( $args_object, $parameters, '$' );

		if ( null !== $schema_error ) {
			return self::invalid();
		}

		return new ModelMessage(
			array(
				new MessagePart(
					new FunctionCall( wp_generate_uuid4(), $name, $args )
				),
			)
		);
	}

	/**
	 * Builds the fixed invalid decision error.
	 *
	 * @return WP_Error
	 */
	private static function invalid(): WP_Error {
		return new WP_Error(
			'workspace_invalid_decision',
			__( 'The Codex Workspace model returned an invalid decision.', 'scriptorium-ai-provider-for-codex' ),
			array( 'status' => 502 )
		);
	}

	/**
	 * Whether a schema declares an object with no input properties.
	 *
	 * @param array<string,mixed> $schema Input schema.
	 * @return bool
	 */
	private static function is_no_input_schema( array $schema ): bool {
		if ( array() === $schema ) {
			return true;
		}

		return ! isset( $schema['properties'] ) || ! is_array( $schema['properties'] ) || array() === $schema['properties'];
	}

	/**
	 * Converts decoded JSON objects to associative arrays recursively.
	 *
	 * @param mixed $value Decoded value.
	 * @return mixed
	 */
	private static function object_to_array( $value ) {
		if ( $value instanceof \stdClass ) {
			$result = array();

			foreach ( get_object_vars( $value ) as $key => $child ) {
				$result[ $key ] = self::object_to_array( $child );
			}

			return $result;
		}

		if ( is_array( $value ) ) {
			return array_map( array( self::class, 'object_to_array' ), $value );
		}

		return $value;
	}

	/**
	 * Validates a decoded value against a local JSON Schema subset.
	 *
	 * @param mixed               $value  Decoded value (objects remain stdClass).
	 * @param array<string,mixed> $schema Schema.
	 * @param string              $path   JSON path for diagnostics.
	 * @return string|null Error message, or null when valid.
	 */
	private static function validate_schema( $value, array $schema, string $path ): ?string {
		if ( array() === $schema ) {
			return null;
		}

		if ( isset( $schema['type'] ) ) {
			$types = is_array( $schema['type'] ) ? $schema['type'] : array( $schema['type'] );
			$valid = false;

			foreach ( $types as $type ) {
				if ( is_string( $type ) && self::matches_type( $value, $type ) ) {
					$valid = true;
					break;
				}
			}

			if ( ! $valid ) {
				return $path . ' has the wrong type.';
			}
		}

		if ( isset( $schema['enum'] ) && is_array( $schema['enum'] ) ) {
			$matched = false;

			foreach ( $schema['enum'] as $candidate ) {
				if ( self::values_equal( $value, $candidate ) ) {
					$matched = true;
					break;
				}
			}

			if ( ! $matched ) {
				return $path . ' is not an allowed value.';
			}
		}

		if ( array_key_exists( 'const', $schema ) && ! self::values_equal( $value, $schema['const'] ) ) {
			return $path . ' does not match the required value.';
		}

		if ( is_string( $value ) ) {
			$length = function_exists( 'mb_strlen' ) ? mb_strlen( $value ) : strlen( $value );

			if ( isset( $schema['minLength'] ) && $length < (int) $schema['minLength'] ) {
				return $path . ' is too short.';
			}

			if ( isset( $schema['maxLength'] ) && $length > (int) $schema['maxLength'] ) {
				return $path . ' is too long.';
			}

			if ( isset( $schema['pattern'] ) && is_string( $schema['pattern'] ) && '' !== $schema['pattern'] ) {
				$pattern = '#' . str_replace( '#', '\\#', $schema['pattern'] ) . '#u';

				if ( false === @preg_match( $pattern, $value ) ) {
					return $path . ' could not be validated.';
				}

				if ( 0 === preg_match( $pattern, $value ) ) {
					return $path . ' does not match the required pattern.';
				}
			}
		}

		if ( is_int( $value ) || is_float( $value ) ) {
			if ( isset( $schema['minimum'] ) && $value < $schema['minimum'] ) {
				return $path . ' is below the minimum.';
			}

			if ( isset( $schema['maximum'] ) && $value > $schema['maximum'] ) {
				return $path . ' is above the maximum.';
			}

			if ( isset( $schema['exclusiveMinimum'] ) && $value <= $schema['exclusiveMinimum'] ) {
				return $path . ' is not above the exclusive minimum.';
			}

			if ( isset( $schema['exclusiveMaximum'] ) && $value >= $schema['exclusiveMaximum'] ) {
				return $path . ' is not below the exclusive maximum.';
			}
		}

		if ( $value instanceof \stdClass ) {
			$properties = get_object_vars( $value );

			if ( isset( $schema['required'] ) && is_array( $schema['required'] ) ) {
				foreach ( $schema['required'] as $required ) {
					if ( is_string( $required ) && ! array_key_exists( $required, $properties ) ) {
						return $path . ' is missing ' . $required . '.';
					}
				}
			}

			if ( isset( $schema['minProperties'] ) && count( $properties ) < (int) $schema['minProperties'] ) {
				return $path . ' has too few properties.';
			}

			if ( isset( $schema['maxProperties'] ) && count( $properties ) > (int) $schema['maxProperties'] ) {
				return $path . ' has too many properties.';
			}

			$defined = isset( $schema['properties'] ) && is_array( $schema['properties'] ) ? $schema['properties'] : array();

			foreach ( $properties as $key => $child ) {
				if ( isset( $defined[ $key ] ) && is_array( $defined[ $key ] ) ) {
					$error = self::validate_schema( $child, $defined[ $key ], $path . '.' . $key );

					if ( null !== $error ) {
						return $error;
					}
					continue;
				}

				if ( array_key_exists( 'additionalProperties', $schema ) ) {
					if ( false === $schema['additionalProperties'] ) {
						return $path . ' has an unexpected property ' . $key . '.';
					}

					if ( is_array( $schema['additionalProperties'] ) ) {
						$error = self::validate_schema( $child, $schema['additionalProperties'], $path . '.' . $key );

						if ( null !== $error ) {
							return $error;
						}
					}
				}
			}
		}

		if ( is_array( $value ) && self::is_list( $value ) ) {
			if ( isset( $schema['minItems'] ) && count( $value ) < (int) $schema['minItems'] ) {
				return $path . ' has too few items.';
			}

			if ( isset( $schema['maxItems'] ) && count( $value ) > (int) $schema['maxItems'] ) {
				return $path . ' has too many items.';
			}

			if ( isset( $schema['items'] ) && is_array( $schema['items'] ) ) {
				foreach ( $value as $index => $child ) {
					$error = self::validate_schema( $child, $schema['items'], $path . '[' . $index . ']' );

					if ( null !== $error ) {
						return $error;
					}
				}
			}

			if ( ! empty( $schema['uniqueItems'] ) ) {
				$encoded = array_map( array( self::class, 'canonical_json' ), $value );

				if ( count( $encoded ) !== count( array_unique( $encoded ) ) ) {
					return $path . ' has duplicate items.';
				}
			}
		}

		foreach ( array( 'allOf', 'anyOf', 'oneOf' ) as $combinator ) {
			if ( ! isset( $schema[ $combinator ] ) || ! is_array( $schema[ $combinator ] ) ) {
				continue;
			}

			$matches = 0;

			foreach ( $schema[ $combinator ] as $branch ) {
				if ( is_array( $branch ) && null === self::validate_schema( $value, $branch, $path ) ) {
					++$matches;
				}
			}

			if ( 'allOf' === $combinator && $matches !== count( $schema[ $combinator ] ) ) {
				return $path . ' failed an allOf constraint.';
			}

			if ( 'anyOf' === $combinator && 0 === $matches ) {
				return $path . ' failed an anyOf constraint.';
			}

			if ( 'oneOf' === $combinator && 1 !== $matches ) {
				return $path . ' failed a oneOf constraint.';
			}
		}

		return null;
	}

	/**
	 * Whether a value matches a JSON Schema type name.
	 *
	 * @param mixed  $value Value.
	 * @param string $type  Type name.
	 * @return bool
	 */
	private static function matches_type( $value, string $type ): bool {
		switch ( $type ) {
			case 'object':
				return $value instanceof \stdClass;
			case 'array':
				return is_array( $value ) && self::is_list( $value );
			case 'string':
				return is_string( $value );
			case 'integer':
				return is_int( $value );
			case 'number':
				return is_int( $value ) || is_float( $value );
			case 'boolean':
				return is_bool( $value );
			case 'null':
				return null === $value;
			default:
				return false;
		}
	}

	/**
	 * Compares decoded JSON values.
	 *
	 * @param mixed $left  First value.
	 * @param mixed $right Second value.
	 * @return bool
	 */
	private static function values_equal( $left, $right ): bool {
		if ( is_scalar( $left ) || null === $left || is_scalar( $right ) || null === $right ) {
			return $left === $right;
		}

		return self::canonical_json( $left ) === self::canonical_json( $right );
	}

	/**
	 * Returns canonical JSON for a decoded value.
	 *
	 * @param mixed $value Value.
	 * @return string
	 */
	private static function canonical_json( $value ): string {
		return (string) wp_json_encode( $value );
	}

	/**
	 * Whether an array is a list.
	 *
	 * @param array<mixed> $value Array.
	 * @return bool
	 */
	private static function is_list( array $value ): bool {
		if ( array() === $value ) {
			return true;
		}

		return array_keys( $value ) === range( 0, count( $value ) - 1 );
	}
}
