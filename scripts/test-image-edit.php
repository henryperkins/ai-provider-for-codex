<?php
/**
 * Offline image reference corpus, shared with sidecar/scripts/test-image-edit.py.
 *
 * Run: php scripts/test-image-edit.php
 * Needs the PHP GD or Imagick extension; no network, WordPress or sidecar.
 *
 * @package AIProviderForCodex
 */

declare( strict_types=1 );

define( 'ABSPATH', __DIR__ . '/' );
require __DIR__ . '/../vendor/autoload.php';

ini_set( 'memory_limit', '512M' ); // phpcs:ignore WordPress.PHP.IniSet.memory_limit_Disallowed -- Test harness.

function __( $message, $domain = '' ) {
	unset( $domain );
	return $message;
}

function esc_html__( $message, $domain = '' ) {
	unset( $domain );
	return htmlspecialchars( (string) $message, ENT_QUOTES, 'UTF-8' );
}

require __DIR__ . '/../src/Models/ImageReferenceException.php';
require __DIR__ . '/../src/Models/ImageReference.php';

use AIProviderForCodex\Models\ImageReference;
use AIProviderForCodex\Models\ImageReferenceException;
use WordPress\AiClient\Files\DTO\File;

const PNG_A     = 'iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAYAAABytg0kAAAAF0lEQVR4nAXBAQEAAACCIKb33EBMQlUOQdcIeSY7ddsAAAAASUVORK5CYII=';
const PNG_B     = 'iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAYAAABytg0kAAAAGklEQVR4nGPgEpE7wdDw/z8jQ8P//wwMDAwAOBcGAvblkqEAAAAASUVORK5CYII=';
const PNG_C     = 'iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAFklEQVR4nGPkUbJgYGBgYmBg2OP0CwAIeAJieHFEfQAAAABJRU5ErkJggg==';
const JPEG_EXIF = '/9j/4AAQSkZJRgABAQAAAQABAAD/4QAiRXhpZgAATU0AKgAAAAgAAQESAAMAAAABAAYAAAAAAAD/2wBDAAYEBQYFBAYGBQYHBwYIChAKCgkJChQODwwQFxQYGBcUFhYaHSUfGhsjHBYWICwgIyYnKSopGR8tMC0oMCUoKSj/2wBDAQcHBwoIChMKChMoGhYaKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCj/wAARCAACAAQDASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwD5soooroMD/9k=';
const WEBP      = 'UklGRjYAAABXRUJQVlA4ICoAAACQAQCdASoCAAIAAUAmJaQAAudFrAAA/vTHIXTZLxuaawCV96GBbfEhgAA=';
const WEBP_ANIM = 'UklGRsoAAABXRUJQVlA4WAoAAAACAAAAAQAAAQAAQU5JTQYAAAAAAAAAAABBTk1GSgAAAAAAAAAAAAEAAAEAAGQAAAJWUDggMgAAADABAJ0BKgIAAgABQCYloAADcAD+8ut///mwP/bz/wR6Af//0uD//pcH//S4P/SkAAAAQU5NRkwAAAAAAAAAAAABAAABAABkAAAAVlA4IDQAAAA0AQCdASoCAAIAAAAmJaAAA3AA/ukiH//3nz//ufP/+58/6M///yn7//I4//8jj/5QIAAA';
const APNG      = 'iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAACGFjVEwAAAACAAAAAPONk3AAAAAaZmNUTAAAAAAAAAACAAAAAgAAAAAAAAAAAAEACgAA6FTcAAAAABZJREFUeJxj/M/AwMDAwMTAwMDAwAAADR0BA2rCm+kAAAAaZmNUTAAAAAEAAAACAAAAAgAAAAAAAAAAAAEACgAAcyc21AAAABpmZEFUAAAAAnicY2T4z8DAwMDEwMDAwMAAAAweAQOlpvviAAAAAElFTkSuQmCC';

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

/**
 * Returns the fixed error code thrown by a callback, or '' when it succeeds.
 *
 * @param callable $callback Callback.
 * @return string
 */
function codex_error_of( callable $callback ): string {
	try {
		$callback();
	} catch ( ImageReferenceException $exception ) {
		return $exception->get_error_code();
	}
	return '';
}

function codex_png_chunk( string $type, string $body ): string {
	return pack( 'N', strlen( $body ) ) . $type . $body . hex2bin( hash( 'crc32b', $type . $body ) );
}

function codex_png( int $width, int $height, string $idat, int $color_type = 2, int $bit_depth = 8, string $extra = '' ): string {
	return "\x89PNG\r\n\x1a\n"
		. codex_png_chunk( 'IHDR', pack( 'NNCCCCC', $width, $height, $bit_depth, $color_type, 0, 0, 0 ) )
		. $extra
		. codex_png_chunk( 'IDAT', $idat )
		. codex_png_chunk( 'IEND', '' );
}

/**
 * Ancillary private chunks of at most 64 KiB that total exactly $total bytes.
 *
 * Decoders cap single ancillary chunks (libpng: 8,000,000 bytes), so real
 * images near the byte limit, like this padding, use many small chunks.
 *
 * @param int $total Total bytes, 0 or at least 12.
 * @return string
 */
function codex_padding_chunks( int $total ): string {
	$chunks = '';
	while ( $total > 0 ) {
		$payload   = min( 65536, $total - 12 );
		$remainder = $total - 12 - $payload;
		if ( $remainder > 0 && $remainder < 12 ) {
			$payload -= 12;
		}
		$chunks .= codex_png_chunk( 'prVt', str_repeat( 'P', $payload ) );
		$total  -= 12 + $payload;
	}
	return $chunks;
}

function codex_decodable_png( int $width, int $height, int $channels = 3 ): string {
	$row = "\x00" . str_repeat( "\x10\x20\x30\x40", (int) ceil( $width * $channels / 4 ) );
	$row = substr( $row, 0, 1 + $width * $channels );
	return codex_png( $width, $height, (string) gzcompress( str_repeat( $row, $height ), 6 ), 4 === $channels ? 6 : 2 );
}

// --- Valid corpus ---------------------------------------------------------
$codex_has_webp = ImageReference::can_decode( 'image/webp' );
$codex_valid    = array(
	'png with alpha'          => array( PNG_A, 'image/png', 2, 2 ),
	'second distinct png'     => array( PNG_B, 'image/png', 2, 2 ),
	'jpeg with orientation 6' => array( JPEG_EXIF, 'image/jpeg', 4, 2 ),
);
if ( $codex_has_webp ) {
	$codex_valid['webp'] = array( WEBP, 'image/webp', 2, 2 );
}
foreach ( $codex_valid as $codex_name => list( $codex_data, $codex_mime, $codex_w, $codex_h ) ) {
	$codex_reference = ImageReference::from_base64( $codex_data, $codex_mime );
	$codex_payload   = $codex_reference->to_payload();
	$codex_assert(
		$codex_mime === $codex_reference->mime_type()
			&& $codex_w === $codex_reference->width()
			&& $codex_h === $codex_reference->height()
			&& array( 'mimeType', 'dataBase64', 'sha256' ) === array_keys( $codex_payload )
			&& $codex_data === $codex_payload['dataBase64']
			&& hash( 'sha256', (string) base64_decode( $codex_data, true ) ) === $codex_payload['sha256'],
		"valid {$codex_name} must validate with its original bytes and hash"
	);
	$codex_assert(
		$codex_reference->sha256() === ImageReference::from_data_uri( 'data:' . $codex_mime . ';base64,' . $codex_data )->sha256(),
		"{$codex_name} as a data URI must give the same identity"
	);
	$codex_assert(
		$codex_reference->sha256() === ImageReference::from_file( new File( 'data:' . $codex_mime . ';base64,' . $codex_data ) )->sha256(),
		"{$codex_name} as an inline SDK file must give the same identity"
	);
}
$codex_assert(
	ImageReference::from_base64( PNG_A, 'image/png' )->sha256() !== ImageReference::from_base64( PNG_B, 'image/png' )->sha256(),
	'distinct references must have distinct identities'
);
if ( ! $codex_has_webp ) {
	$codex_assert( 'image_edit_unavailable' === codex_error_of( static function () { ImageReference::from_base64( WEBP, 'image/webp' ); } ), 'WebP without a decoder must report the site limitation' );
}

// --- Invalid inputs fail with fixed codes before any transport ------------
$codex_png_a     = (string) base64_decode( PNG_A, true );
$codex_bad_crc   = $codex_png_a;
$codex_idat      = strpos( $codex_bad_crc, 'IDAT' );
$codex_crc_at    = $codex_idat + 4 + unpack( 'N', substr( $codex_bad_crc, $codex_idat - 4, 4 ) )[1];
$codex_bad_crc[ $codex_crc_at ] = chr( ord( $codex_bad_crc[ $codex_crc_at ] ) ^ 0xFF );
$codex_invalid   = array(
	'bad idat checksum'      => array( base64_encode( $codex_bad_crc ), 'image/png' ),
	'apng animation'         => array( APNG, 'image/png' ),
	'animated webp'          => array( WEBP_ANIM, 'image/webp' ),
	'png declared jpeg'      => array( PNG_A, 'image/jpeg' ),
	'jpeg declared png'      => array( JPEG_EXIF, 'image/png' ),
	'svg'                    => array( base64_encode( "<svg xmlns='http://www.w3.org/2000/svg'/>" ), 'image/svg+xml' ),
	'svg declared png'       => array( base64_encode( "<svg xmlns='http://www.w3.org/2000/svg'/>" ), 'image/png' ),
	'gif'                    => array( 'R0lGODlhAQABAAAAACw=', 'image/gif' ),
	'empty'                  => array( '', 'image/png' ),
	'invalid base64'         => array( 'not base64!', 'image/png' ),
	'url-safe alphabet'      => array( strtr( PNG_B, '+/', '-_' ), 'image/png' ),
	'missing padding'        => array( rtrim( PNG_A, '=' ), 'image/png' ),
	'noncanonical padding'   => array( 'QR==', 'image/png' ),
	'whitespace'             => array( PNG_A . "\n", 'image/png' ),
	'trailing data'          => array( base64_encode( $codex_png_a . "\x00" ), 'image/png' ),
	'trailing base64 block'  => array( PNG_A . 'AAAA', 'image/png' ),
	'signature only'         => array( base64_encode( "\x89PNG\r\n\x1a\n" ), 'image/png' ),
	'corrupt pixels'         => array( base64_encode( codex_png( 2, 2, "\x00\x01\x02\x03 not a zlib stream" ) ), 'image/png' ),
	'bad filter byte'        => array( base64_encode( codex_png( 2, 2, (string) gzcompress( str_repeat( "\x09" . str_repeat( "\x00", 6 ), 2 ) ) ) ), 'image/png' ),
	'webp trailing data'     => array( base64_encode( (string) base64_decode( WEBP, true ) . "\x00\x00" ), 'image/webp' ),
);
foreach ( $codex_invalid as $codex_name => list( $codex_data, $codex_mime ) ) {
	$codex_assert( 'invalid_reference' === codex_error_of( static function () use ( $codex_data, $codex_mime ) { ImageReference::from_base64( $codex_data, $codex_mime ); } ), "{$codex_name} must be an invalid reference" );
}

foreach (
	array(
		'url'               => 'https://example.test/image.png',
		'path'              => '/tmp/image.png',
		'svg data uri'      => 'data:image/svg+xml;base64,' . base64_encode( '<svg/>' ),
		'no base64 marker'  => 'data:image/png,' . PNG_A,
		'two data uris'     => 'data:image/png;base64,' . PNG_A . ',data:image/png;base64,' . PNG_B,
		'data uri newline'  => 'data:image/png;base64,' . PNG_A . "\n",
		'empty'             => '',
		'zero'              => '0',
		'uppercase scheme'  => 'DATA:image/png;base64,' . PNG_A,
	) as $codex_name => $codex_uri
) {
	$codex_assert( 'invalid_reference' === codex_error_of( static function () use ( $codex_uri ) { ImageReference::from_data_uri( $codex_uri ); } ), "{$codex_name} must not be accepted as a reference" );
}

$codex_assert(
	'invalid_reference' === codex_error_of( static function () { ImageReference::from_file( new File( 'https://example.test/image.png', 'image/png' ) ); } ),
	'a remote SDK file must be refused without fetching'
);

// --- Decompression bomb and bounds ----------------------------------------
$codex_bomb = codex_png( 16384, 16384, (string) gzcompress( str_repeat( "\x00", 1048576 ), 9 ) );
$codex_assert( strlen( $codex_bomb ) < 8192, 'the bomb fixture is small' );
$codex_assert( 'request_too_large' === codex_error_of( static function () use ( $codex_bomb ) { ImageReference::from_base64( base64_encode( $codex_bomb ), 'image/png' ); } ), 'a decompression bomb is refused from its header' );

foreach ( array( array( 4097, 1 ), array( 1, 4097 ), array( 4096, 2930 ) ) as list( $codex_w, $codex_h ) ) {
	$codex_header_only = codex_png( $codex_w, $codex_h, (string) gzcompress( "\x00\x00\x00" ) );
	$codex_assert( 'request_too_large' === codex_error_of( static function () use ( $codex_header_only ) { ImageReference::from_base64( base64_encode( $codex_header_only ), 'image/png' ); } ), "{$codex_w}x{$codex_h} is one over a pixel bound" );
}

$codex_exact_pixels = codex_decodable_png( 4000, 3000, 4 );
$codex_exact_ref    = ImageReference::from_base64( base64_encode( $codex_exact_pixels ), 'image/png' );
$codex_assert( 4000 === $codex_exact_ref->width() && 3000 === $codex_exact_ref->height(), 'exactly 12 million RGBA pixels validate with a full decode' );

// Ancillary private chunks pad a real image to exactly the byte limit.
$codex_small_idat = (string) gzcompress( str_repeat( "\x00\x10\x20\x30\x40\x50\x60", 2 ), 6 );
$codex_padding    = ImageReference::MAX_BYTES - strlen( codex_png( 2, 2, $codex_small_idat ) );
$codex_exact      = codex_png( 2, 2, $codex_small_idat, 2, 8, codex_padding_chunks( $codex_padding ) );
$codex_assert( ImageReference::MAX_BYTES === strlen( $codex_exact ), 'exact byte fixture has the limit size' );
$codex_exact_base64 = base64_encode( $codex_exact );
$codex_assert( ImageReference::MAX_BASE64_BYTES === strlen( $codex_exact_base64 ), 'exact byte fixture has the base64 limit size' );
$codex_assert( '' === codex_error_of( static function () use ( $codex_exact_base64 ) { ImageReference::from_base64( $codex_exact_base64, 'image/png' ); } ), 'exactly 8 MiB validates' );
$codex_over = codex_png( 2, 2, $codex_small_idat, 2, 8, codex_padding_chunks( $codex_padding + 1 ) );
$codex_assert( 'request_too_large' === codex_error_of( static function () use ( $codex_over ) { ImageReference::from_base64( base64_encode( $codex_over ), 'image/png' ); } ), 'one byte over 8 MiB is too large' );
$codex_assert( '' === codex_error_of( static function () use ( $codex_exact_base64 ) { ImageReference::from_data_uri( 'data:image/png;base64,' . $codex_exact_base64 ); } ), 'an exactly 8 MiB data URI validates' );
$codex_assert( 'request_too_large' === codex_error_of( static function () { ImageReference::from_data_uri( 'data:image/png;base64,' . str_repeat( 'A', ImageReference::MAX_BASE64_BYTES + 4 ) ); } ), 'an over-long data URI is too large before decoding' );
$codex_assert( 'request_too_large' === codex_error_of( static function () { ImageReference::from_data_uri( 'data:image/png;base64,' . str_repeat( 'A', ImageReference::MAX_BASE64_BYTES + 400 ) ); } ), 'a far over-long data URI is too large before any pattern match' );

// Memory headroom is checked before allocating the decoded image.
ini_set( 'memory_limit', (string) ( memory_get_usage() + 16 * 1048576 ) ); // phpcs:ignore WordPress.PHP.IniSet.memory_limit_Disallowed -- Test harness.
$codex_assert( 'request_too_large' === codex_error_of( static function () use ( $codex_exact_pixels ) { ImageReference::from_base64( base64_encode( $codex_exact_pixels ), 'image/png' ); } ), 'a decode that cannot fit in memory is refused before decoding' );
ini_set( 'memory_limit', '512M' ); // phpcs:ignore WordPress.PHP.IniSet.memory_limit_Disallowed -- Test harness.

// --- Output validation ----------------------------------------------------
$codex_out = ImageReference::validate_output_png( PNG_C );
$codex_assert( hash( 'sha256', (string) base64_decode( PNG_C, true ) ) === $codex_out['sha256'] && 2 === $codex_out['width'], 'a valid PNG output validates' );
foreach (
	array(
		'jpeg output'    => JPEG_EXIF,
		'bad crc output' => base64_encode( $codex_bad_crc ),
		'apng output'    => APNG,
		'not a string'   => null,
		'empty'          => '',
		'with newline'   => PNG_C . "\n",
	) as $codex_name => $codex_value
) {
	$codex_assert( 'invalid_reference' === codex_error_of( static function () use ( $codex_value ) { ImageReference::validate_output_png( $codex_value ); } ), "{$codex_name} must be refused" );
}

if ( $codex_failures > 0 ) {
	fwrite( STDERR, "{$codex_failures} of {$codex_tests} image edit checks failed.\n" );
	exit( 1 );
}

echo "Image edit regression checks passed ({$codex_tests} assertions).\n";
