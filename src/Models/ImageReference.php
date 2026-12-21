<?php
/**
 * One bounded, validated inline raster reference for a Codex image edit.
 *
 * @package AIProviderForCodex
 */

declare( strict_types=1 );

namespace AIProviderForCodex\Models;

use WordPress\AiClient\Files\DTO\File;

if ( ! defined( 'ABSPATH' ) ) {
	exit;
}

/**
 * Validates exactly one inline PNG, JPEG or WebP image before it can reach the runtime.
 *
 * Nothing here fetches a URL, reads a path or resizes an image: a reference
 * that is not already a canonical, bounded, single-frame raster that the site's
 * image library can fully decode is rejected. The SHA-256 covers the original
 * validated bytes and binds the edit request to this exact reference.
 */
final class ImageReference {

	/** Maximum compressed bytes per input or output image. */
	public const MAX_BYTES = 8388608;

	/** Maximum canonical base64 length for MAX_BYTES. */
	public const MAX_BASE64_BYTES = 11184812;

	/** Maximum pixels per side. */
	public const MAX_SIDE = 4096;

	/** Maximum total pixels. */
	public const MAX_PIXELS = 12000000;

	/** Supported reference MIME types. */
	public const SUPPORTED_MIME_TYPES = [ 'image/png', 'image/jpeg', 'image/webp' ];

	/**
	 * Detected MIME type.
	 *
	 * @var string
	 */
	private $mime_type;

	/**
	 * Canonical base64 bytes.
	 *
	 * @var string
	 */
	private $data_base64;

	/**
	 * SHA-256 of the original decoded bytes.
	 *
	 * @var string
	 */
	private $sha256;

	/**
	 * Width in pixels.
	 *
	 * @var int
	 */
	private $width;

	/**
	 * Height in pixels.
	 *
	 * @var int
	 */
	private $height;

	/**
	 * Decoded byte length.
	 *
	 * @var int
	 */
	private $byte_length;

	/**
	 * Creates a validated reference. Use the named constructors.
	 *
	 * @param string $mime_type Detected MIME type.
	 * @param string $data_base64 Canonical base64.
	 * @param string $sha256 SHA-256 of the decoded bytes.
	 * @param int    $width Width.
	 * @param int    $height Height.
	 * @param int    $byte_length Decoded byte length.
	 */
	private function __construct( string $mime_type, string $data_base64, string $sha256, int $width, int $height, int $byte_length ) {
		$this->mime_type   = $mime_type;
		$this->data_base64 = $data_base64;
		$this->sha256      = $sha256;
		$this->width       = $width;
		$this->height      = $height;
		$this->byte_length = $byte_length;
	}

	/**
	 * Validates an inline SDK file. Remote files are never fetched.
	 *
	 * @param File $file Prompt file part.
	 * @return self
	 * @throws ImageReferenceException When the file is not one valid inline raster image.
	 */
	public static function from_file( File $file ): self {
		if ( ! $file->isInline() || null === $file->getBase64Data() ) {
			throw self::invalid( esc_html__( 'Only an inline reference image can be edited. Image URLs are never fetched.', 'scriptorium-ai-provider-for-codex' ) );
		}

		return self::from_base64( (string) $file->getBase64Data(), strtolower( $file->getMimeType() ) );
	}

	/**
	 * Validates a strict base64 data URI such as the AI plugin's `reference` input.
	 *
	 * @param string $data_uri Data URI.
	 * @return self
	 * @throws ImageReferenceException When the value is not one valid inline raster image.
	 */
	public static function from_data_uri( string $data_uri ): self {
		if ( strlen( $data_uri ) > self::MAX_BASE64_BYTES + 64 ) {
			throw self::too_large();
		}

		if ( 1 !== preg_match( '#\Adata:(image/(?:png|jpeg|webp));base64,([A-Za-z0-9+/]+={0,2})\z#', $data_uri, $matches ) ) {
			throw self::invalid();
		}

		return self::from_base64( $matches[2], $matches[1] );
	}

	/**
	 * Validates canonical base64 bytes against a declared MIME type.
	 *
	 * @param string $data_base64 Canonical base64 without a data URI prefix.
	 * @param string $declared_mime Declared MIME type.
	 * @return self
	 * @throws ImageReferenceException When validation fails.
	 */
	public static function from_base64( string $data_base64, string $declared_mime ): self {
		if ( ! in_array( $declared_mime, self::SUPPORTED_MIME_TYPES, true ) ) {
			throw self::invalid( esc_html__( 'The reference image must be a PNG, JPEG or WebP image.', 'scriptorium-ai-provider-for-codex' ) );
		}

		$bytes = self::strict_base64_decode( $data_base64 );
		$info  = self::inspect( $bytes, $declared_mime );
		self::full_decode( $bytes, $info['mime_type'], $info['width'], $info['height'] );

		return new self(
			$info['mime_type'],
			$data_base64,
			hash( 'sha256', $bytes ),
			$info['width'],
			$info['height'],
			strlen( $bytes )
		);
	}

	/**
	 * Validates a returned edit image: one canonical, bounded, fully decodable PNG.
	 *
	 * @param mixed $data_base64 Base64 image data.
	 * @return array{sha256:string,width:int,height:int,bytes:int}
	 * @throws ImageReferenceException When the output is not such a PNG.
	 */
	public static function validate_output_png( $data_base64 ): array {
		if ( ! is_string( $data_base64 ) ) {
			throw self::invalid( esc_html__( 'The edited image is not a valid PNG.', 'scriptorium-ai-provider-for-codex' ) );
		}

		$bytes = self::strict_base64_decode( $data_base64 );
		$info  = self::inspect( $bytes, 'image/png' );
		self::full_decode( $bytes, 'image/png', $info['width'], $info['height'] );

		return [
			'sha256' => hash( 'sha256', $bytes ),
			'width'  => $info['width'],
			'height' => $info['height'],
			'bytes'  => strlen( $bytes ),
		];
	}

	/**
	 * Whether this site can fully decode PNG and JPEG references.
	 *
	 * WebP references additionally need WebP support and are rejected with a
	 * clear message when it is missing.
	 *
	 * @return bool
	 */
	public static function decoder_available(): bool {
		return self::can_decode( 'image/png' ) && self::can_decode( 'image/jpeg' );
	}

	/**
	 * Whether GD or Imagick can decode one MIME type.
	 *
	 * @param string $mime_type MIME type.
	 * @return bool
	 */
	public static function can_decode( string $mime_type ): bool {
		return self::gd_supports( $mime_type ) || self::imagick_supports( $mime_type );
	}

	/**
	 * Returns the PHP-to-sidecar reference envelope.
	 *
	 * @return array{mimeType:string,dataBase64:string,sha256:string}
	 */
	public function to_payload(): array {
		return [
			'mimeType'   => $this->mime_type,
			'dataBase64' => $this->data_base64,
			'sha256'     => $this->sha256,
		];
	}

	/**
	 * SHA-256 of the original validated bytes.
	 *
	 * @return string
	 */
	public function sha256(): string {
		return $this->sha256;
	}

	/**
	 * Detected MIME type.
	 *
	 * @return string
	 */
	public function mime_type(): string {
		return $this->mime_type;
	}

	/**
	 * Width in pixels.
	 *
	 * @return int
	 */
	public function width(): int {
		return $this->width;
	}

	/**
	 * Height in pixels.
	 *
	 * @return int
	 */
	public function height(): int {
		return $this->height;
	}

	/**
	 * Decoded byte length.
	 *
	 * @return int
	 */
	public function byte_length(): int {
		return $this->byte_length;
	}

	/**
	 * Decodes canonical, padded, standard-alphabet base64 within the byte limits.
	 *
	 * @param string $value Base64 text.
	 * @return string
	 * @throws ImageReferenceException When the text is not canonical base64 or is too large.
	 */
	private static function strict_base64_decode( string $value ): string {
		if ( '' === $value ) {
			throw self::invalid();
		}

		if ( strlen( $value ) > self::MAX_BASE64_BYTES ) {
			throw self::too_large();
		}

		if ( 0 !== strlen( $value ) % 4 || 1 !== preg_match( '#\A[A-Za-z0-9+/]*={0,2}\z#', $value ) ) {
			throw self::invalid();
		}

		$bytes = base64_decode( $value, true ); // phpcs:ignore WordPress.PHP.DiscouragedPHPFunctions.obfuscation_base64_decode -- Validating inline image data.

		if ( false === $bytes || '' === $bytes || base64_encode( $bytes ) !== $value ) { // phpcs:ignore WordPress.PHP.DiscouragedPHPFunctions.obfuscation_base64_encode -- Canonical form check.
			throw self::invalid();
		}

		if ( strlen( $bytes ) > self::MAX_BYTES ) {
			throw self::too_large();
		}

		return $bytes;
	}

	/**
	 * Sniffs the MIME type and checks structure, single-frame headers and dimensions.
	 *
	 * @param string $bytes Decoded bytes.
	 * @param string $declared_mime Declared MIME type.
	 * @return array{mime_type:string,width:int,height:int}
	 * @throws ImageReferenceException When the structure is invalid or the image is too large.
	 */
	private static function inspect( string $bytes, string $declared_mime ): array {
		$detected = self::sniff_mime( $bytes );

		if ( null === $detected || $detected !== $declared_mime ) {
			throw self::invalid( esc_html__( 'The reference image type does not match its contents.', 'scriptorium-ai-provider-for-codex' ) );
		}

		if ( 'image/png' === $detected ) {
			list( $width, $height ) = self::png_info( $bytes );
		} elseif ( 'image/jpeg' === $detected ) {
			list( $width, $height ) = self::jpeg_info( $bytes );
		} else {
			list( $width, $height ) = self::webp_info( $bytes );
		}

		if ( $width <= 0 || $height <= 0 ) {
			throw self::invalid();
		}

		if ( $width > self::MAX_SIDE || $height > self::MAX_SIDE || $width * $height > self::MAX_PIXELS ) {
			throw self::too_large();
		}

		return [
			'mime_type' => $detected,
			'width'     => $width,
			'height'    => $height,
		];
	}

	/**
	 * Detects PNG, JPEG or WebP from magic bytes.
	 *
	 * @param string $bytes Decoded bytes.
	 * @return string|null
	 */
	private static function sniff_mime( string $bytes ): ?string {
		if ( 0 === strncmp( $bytes, "\x89PNG\r\n\x1a\n", 8 ) ) {
			return 'image/png';
		}

		if ( 0 === strncmp( $bytes, "\xff\xd8\xff", 3 ) ) {
			return 'image/jpeg';
		}

		if ( strlen( $bytes ) >= 12 && 'RIFF' === substr( $bytes, 0, 4 ) && 'WEBP' === substr( $bytes, 8, 4 ) ) {
			return 'image/webp';
		}

		return null;
	}

	/**
	 * Walks every PNG chunk, verifying CRCs, ordering, termination and no animation.
	 *
	 * @param string $bytes PNG bytes.
	 * @return array{0:int,1:int}
	 * @throws ImageReferenceException When the PNG is malformed or animated.
	 */
	private static function png_info( string $bytes ): array {
		$total = strlen( $bytes );

		if ( $total < 33 ) {
			throw self::invalid();
		}

		$offset   = 8;
		$width    = 0;
		$height   = 0;
		$saw_ihdr = false;
		$saw_idat = false;
		$saw_iend = false;

		while ( $offset + 12 <= $total ) {
			$length_bytes = unpack( 'N', substr( $bytes, $offset, 4 ) );
			$length       = is_array( $length_bytes ) ? (int) $length_bytes[1] : -1;
			$type         = substr( $bytes, $offset + 4, 4 );
			$data_start   = $offset + 8;
			$data_end     = $data_start + $length;
			$crc_end      = $data_end + 4;

			if ( $length < 0 || $length > self::MAX_BYTES || $crc_end > $total ) {
				throw self::invalid();
			}

			$body = (string) substr( $bytes, $data_start, $length );

			if ( ! hash_equals( hash( 'crc32b', $type . $body ), bin2hex( substr( $bytes, $data_end, 4 ) ) ) ) {
				throw self::invalid();
			}

			if ( ! $saw_ihdr ) {
				if ( 'IHDR' !== $type || 13 !== $length ) {
					throw self::invalid();
				}

				$dimensions = unpack( 'Nwidth/Nheight', substr( $body, 0, 8 ) );
				$width      = is_array( $dimensions ) ? (int) $dimensions['width'] : 0;
				$height     = is_array( $dimensions ) ? (int) $dimensions['height'] : 0;
				$saw_ihdr   = true;
			} elseif ( 'acTL' === $type ) {
				throw self::invalid( esc_html__( 'Animated images cannot be edited.', 'scriptorium-ai-provider-for-codex' ) );
			} elseif ( 'IDAT' === $type ) {
				$saw_idat = true;
			} elseif ( 'IEND' === $type ) {
				if ( 0 !== $length ) {
					throw self::invalid();
				}

				$saw_iend = true;
				$offset   = $crc_end;
				break;
			}

			$offset = $crc_end;
		}

		// The loop already required IHDR as the first chunk.
		if ( ! $saw_idat || ! $saw_iend || $offset !== $total ) {
			throw self::invalid();
		}

		return [ $width, $height ];
	}

	/**
	 * Reads JPEG frame dimensions from the single start-of-frame segment.
	 *
	 * @param string $bytes JPEG bytes.
	 * @return array{0:int,1:int}
	 * @throws ImageReferenceException When no unique frame header is found.
	 */
	private static function jpeg_info( string $bytes ): array {
		$total = strlen( $bytes );

		if ( $total < 4 || "\xff\xd8" !== substr( $bytes, 0, 2 ) ) {
			throw self::invalid();
		}

		$offset     = 2;
		$dimensions = null;
		$sof        = [ 0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF ];

		while ( $offset < $total ) {
			while ( $offset < $total && 0xFF === ord( $bytes[ $offset ] ) ) {
				++$offset;
			}

			if ( $offset >= $total ) {
				break;
			}

			$marker = ord( $bytes[ $offset ] );
			++$offset;

			if ( 0xD9 === $marker ) {
				break;
			}

			if ( 0x01 === $marker || ( $marker >= 0xD0 && $marker <= 0xD7 ) ) {
				continue;
			}

			if ( $offset + 2 > $total ) {
				throw self::invalid();
			}

			$length_bytes = unpack( 'n', substr( $bytes, $offset, 2 ) );
			$length       = is_array( $length_bytes ) ? (int) $length_bytes[1] : 0;

			if ( $length < 2 || $offset + $length > $total ) {
				throw self::invalid();
			}

			if ( in_array( $marker, $sof, true ) ) {
				if ( null !== $dimensions || $length < 7 ) {
					throw self::invalid();
				}

				$frame      = unpack( 'nheight/nwidth', substr( $bytes, $offset + 3, 4 ) );
				$dimensions = is_array( $frame ) ? [ (int) $frame['width'], (int) $frame['height'] ] : null;
			}

			if ( 0xDA === $marker ) {
				break;
			}

			$offset += $length;
		}

		if ( null === $dimensions ) {
			throw self::invalid();
		}

		return $dimensions;
	}

	/**
	 * Walks the RIFF container, rejecting animation and trailing data.
	 *
	 * @param string $bytes WebP bytes.
	 * @return array{0:int,1:int}
	 * @throws ImageReferenceException When the WebP is malformed or animated.
	 */
	private static function webp_info( string $bytes ): array {
		$total = strlen( $bytes );

		if ( $total < 20 ) {
			throw self::invalid();
		}

		$riff = unpack( 'V', substr( $bytes, 4, 4 ) );

		if ( ! is_array( $riff ) || (int) $riff[1] + 8 !== $total ) {
			throw self::invalid();
		}

		$offset     = 12;
		$dimensions = null;
		$saw_image  = false;

		while ( $offset + 8 <= $total ) {
			$fourcc     = substr( $bytes, $offset, 4 );
			$size_bytes = unpack( 'V', substr( $bytes, $offset + 4, 4 ) );
			$size       = is_array( $size_bytes ) ? (int) $size_bytes[1] : -1;
			$body_start = $offset + 8;
			$body_end   = $body_start + $size;

			if ( $size < 0 || $body_end > $total ) {
				throw self::invalid();
			}

			$body = (string) substr( $bytes, $body_start, $size );

			if ( 'ANIM' === $fourcc || 'ANMF' === $fourcc ) {
				throw self::invalid( esc_html__( 'Animated images cannot be edited.', 'scriptorium-ai-provider-for-codex' ) );
			}

			if ( 'VP8X' === $fourcc ) {
				if ( $size < 10 || 0 !== ( ord( $body[0] ) & 0x02 ) ) {
					throw self::invalid( esc_html__( 'Animated images cannot be edited.', 'scriptorium-ai-provider-for-codex' ) );
				}

				$dimensions = [
					1 + self::uint24le( substr( $body, 4, 3 ) ),
					1 + self::uint24le( substr( $body, 7, 3 ) ),
				];
			} elseif ( 'VP8 ' === $fourcc ) {
				if ( $size < 10 || "\x9d\x01\x2a" !== substr( $body, 3, 3 ) ) {
					throw self::invalid();
				}

				$frame      = unpack( 'vwidth/vheight', substr( $body, 6, 4 ) );
				$dimensions = is_array( $frame ) ? [ (int) $frame['width'] & 0x3FFF, (int) $frame['height'] & 0x3FFF ] : null;
				$saw_image  = true;
			} elseif ( 'VP8L' === $fourcc ) {
				if ( $size < 5 || 0x2F !== ord( $body[0] ) ) {
					throw self::invalid();
				}

				$bits       = unpack( 'V', substr( $body, 1, 4 ) );
				$value      = is_array( $bits ) ? (int) $bits[1] : 0;
				$dimensions = [ ( $value & 0x3FFF ) + 1, ( ( $value >> 14 ) & 0x3FFF ) + 1 ];
				$saw_image  = true;
			}

			$offset = $body_end + ( $size & 1 );
		}

		if ( $offset !== $total || null === $dimensions || ! $saw_image ) {
			throw self::invalid();
		}

		return $dimensions;
	}

	/**
	 * Reads a little-endian 24-bit unsigned integer.
	 *
	 * @param string $bytes Three bytes.
	 * @return int
	 */
	private static function uint24le( string $bytes ): int {
		return ord( $bytes[0] ) | ( ord( $bytes[1] ) << 8 ) | ( ord( $bytes[2] ) << 16 );
	}

	/**
	 * Fully decodes the image with GD or Imagick after checking memory headroom.
	 *
	 * @param string $bytes Image bytes.
	 * @param string $mime_type Detected MIME type.
	 * @param int    $width Expected width.
	 * @param int    $height Expected height.
	 * @return void
	 * @throws ImageReferenceException When no library can decode it, memory is short or decoding fails.
	 */
	private static function full_decode( string $bytes, string $mime_type, int $width, int $height ): void {
		if ( ! self::can_decode( $mime_type ) ) {
			throw new ImageReferenceException(
				'image_edit_unavailable',
				'image/webp' === $mime_type
					? esc_html__( 'This site cannot check WebP images. Use a PNG or JPEG reference image.', 'scriptorium-ai-provider-for-codex' )
					: esc_html__( 'This site has no image library that can check the reference image.', 'scriptorium-ai-provider-for-codex' )
			);
		}

		self::ensure_memory_headroom( $width, $height, strlen( $bytes ) );

		if ( self::gd_supports( $mime_type ) ) {
			// phpcs:ignore WordPress.PHP.DevelopmentFunctions.error_log_set_error_handler -- Decoder warnings would otherwise leak into output.
			set_error_handler( static function (): bool { return true; } );
			try {
				$image = imagecreatefromstring( $bytes );
			} catch ( \Throwable $exception ) {
				$image = false;
			} finally {
				restore_error_handler();
			}

			if ( false === $image ) {
				throw self::invalid();
			}

			$matches = imagesx( $image ) === $width && imagesy( $image ) === $height;

			if ( PHP_VERSION_ID < 80000 ) {
				imagedestroy( $image );
			}

			if ( ! $matches ) {
				throw self::invalid();
			}

			return;
		}

		try {
			$imagick = new \Imagick();
			$imagick->readImageBlob( $bytes );
			$frames   = $imagick->getNumberImages();
			$geometry = $imagick->getImageGeometry();
			$imagick->clear();
		} catch ( \Throwable $exception ) {
			throw self::invalid();
		}

		if ( 1 !== (int) $frames || (int) $geometry['width'] !== $width || (int) $geometry['height'] !== $height ) {
			throw self::invalid();
		}
	}

	/**
	 * Raises the image memory limit as core does, then refuses a decode that cannot fit.
	 *
	 * @param int $width Width.
	 * @param int $height Height.
	 * @param int $encoded_bytes Encoded size.
	 * @return void
	 * @throws ImageReferenceException When the decode would exceed the memory limit.
	 */
	private static function ensure_memory_headroom( int $width, int $height, int $encoded_bytes ): void {
		if ( function_exists( 'wp_raise_memory_limit' ) ) {
			wp_raise_memory_limit( 'image' );
		}

		$limit = self::memory_limit_bytes();

		if ( $limit <= 0 ) {
			return;
		}

		// Truecolor pixels plus decoder buffers and a working copy of the input.
		$required  = $width * $height * 5 + $encoded_bytes * 2 + 4194304;
		$available = $limit - memory_get_usage();

		if ( $required > $available ) {
			throw self::too_large( esc_html__( 'The reference image is too large to check within the PHP memory limit of this site.', 'scriptorium-ai-provider-for-codex' ) );
		}
	}

	/**
	 * Returns the PHP memory limit in bytes, or -1 when unlimited.
	 *
	 * @return int
	 */
	private static function memory_limit_bytes(): int {
		$value = trim( (string) ini_get( 'memory_limit' ) );

		if ( '' === $value || '-1' === $value ) {
			return -1;
		}

		if ( function_exists( 'wp_convert_hr_to_bytes' ) ) {
			return (int) wp_convert_hr_to_bytes( $value );
		}

		$number = (int) $value;
		$unit   = strtolower( substr( $value, -1 ) );

		if ( 'g' === $unit ) {
			return $number * 1073741824;
		}

		if ( 'm' === $unit ) {
			return $number * 1048576;
		}

		if ( 'k' === $unit ) {
			return $number * 1024;
		}

		return $number;
	}

	/**
	 * Whether GD can decode a MIME type.
	 *
	 * @param string $mime_type MIME type.
	 * @return bool
	 */
	private static function gd_supports( string $mime_type ): bool {
		if ( ! function_exists( 'imagecreatefromstring' ) || ! function_exists( 'imagetypes' ) ) {
			return false;
		}

		$types = imagetypes();

		if ( 'image/png' === $mime_type ) {
			return 0 !== ( $types & IMG_PNG );
		}

		if ( 'image/jpeg' === $mime_type ) {
			return 0 !== ( $types & IMG_JPG );
		}

		if ( 'image/webp' === $mime_type ) {
			return defined( 'IMG_WEBP' ) && 0 !== ( $types & IMG_WEBP );
		}

		return false;
	}

	/**
	 * Whether Imagick can decode a MIME type.
	 *
	 * @param string $mime_type MIME type.
	 * @return bool
	 */
	private static function imagick_supports( string $mime_type ): bool {
		if ( ! class_exists( '\Imagick' ) ) {
			return false;
		}

		$formats = [
			'image/png'  => 'PNG',
			'image/jpeg' => 'JPEG',
			'image/webp' => 'WEBP',
		];

		if ( ! isset( $formats[ $mime_type ] ) ) {
			return false;
		}

		try {
			return [] !== \Imagick::queryFormats( $formats[ $mime_type ] );
		} catch ( \Throwable $exception ) {
			return false;
		}
	}

	/**
	 * Creates an invalid-reference exception.
	 *
	 * @param string|null $message Safe message.
	 * @return ImageReferenceException
	 */
	private static function invalid( ?string $message = null ): ImageReferenceException {
		return new ImageReferenceException(
			'invalid_reference',
			null !== $message ? $message : __( 'The reference image is invalid.', 'scriptorium-ai-provider-for-codex' )
		);
	}

	/**
	 * Creates a too-large exception.
	 *
	 * @param string|null $message Safe message.
	 * @return ImageReferenceException
	 */
	private static function too_large( ?string $message = null ): ImageReferenceException {
		if ( null === $message ) {
			$message = sprintf(
				/* translators: 1: maximum megabytes, 2: maximum pixels per side, 3: maximum megapixels */
				__( 'The reference image exceeds the limits: %1$d MB, %2$d pixels per side and %3$d megapixels.', 'scriptorium-ai-provider-for-codex' ),
				8,
				self::MAX_SIDE,
				12
			);
		}

		return new ImageReferenceException( 'request_too_large', $message );
	}
}
