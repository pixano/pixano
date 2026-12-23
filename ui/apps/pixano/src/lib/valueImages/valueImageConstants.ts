/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

/**
 * The numbers of the value images: their files, their numbers, their ranges, their palettes and
 * what the browser remembers of them.
 */

// ─── Images ─────────────────────────────────────────────────────────────────────

/**
 * The most pixels of a value image that the browser decodes: 2^28, the largest area of a canvas in
 * Chrome and Safari, since each value image is painted on a canvas of its own size. Each pixel
 * takes up to 8 bytes of numbers and 4 of colors.
 */
export const MAX_VALUE_IMAGE_PIXELS = 2 ** 28;

/**
 * The most pixels on a side of a value image that the browser decodes: 32767, Firefox's limit on
 * each side of a canvas, the smallest of the desktop browsers. A canvas past it draws nothing.
 */
export const MAX_VALUE_IMAGE_SIDE = 32767;

/** The bits of a byte, and what a byte keeps of a whole number: its low 8 bits. */
export const BITS_PER_BYTE = 8;
export const BYTE_MASK = 0xff;

/** The base of hexadecimal digits, and the bits that each one writes. */
export const HEX_RADIX = 16;
export const BITS_PER_HEX_DIGIT = 4;

// ─── Floating-point numbers (IEEE 754) ──────────────────────────────────────────

/** The bytes of a 64-bit float, and where its high and its low 32 bits lie, high word first. */
export const FLOAT64_BYTES = 8;
export const HIGH_WORD_OFFSET = 0;
export const LOW_WORD_OFFSET = 4;

/** The bits of a word, and the count of their values, 2^32. */
export const WORD_BITS = 32;
export const WORD_VALUES = 2 ** WORD_BITS;

/** The fields of the high word of a 64-bit float: its sign, its exponent and its top mantissa bits. */
export const FLOAT64_SIGN_BIT = 0x80000000;
export const FLOAT64_EXPONENT_SHIFT = 20;
export const FLOAT64_EXPONENT_MASK = 0x7ff;
export const FLOAT64_HIGH_MANTISSA_MASK = 0xfffff;
export const FLOAT64_EXPONENT_BIAS = 1023;
export const FLOAT64_MANTISSA_BITS = 52;

/** The exponent of the last bit of a subnormal 64-bit float: the smallest one is 2^-1074. */
export const FLOAT64_SUBNORMAL_EXPONENT = -1074;

/** The fields of the 16 bits of a float16: its sign, its exponent and its mantissa. */
export const FLOAT16_SIGN_BIT = 0x8000;
export const FLOAT16_EXPONENT_SHIFT = 10;
export const FLOAT16_EXPONENT_MASK = 0x1f;
export const FLOAT16_MANTISSA_MASK = 0x3ff;
export const FLOAT16_EXPONENT_BIAS = 15;
export const FLOAT16_MANTISSA_BITS = 10;
export const FLOAT16_IMPLICIT_BIT = 0x400;

/** The exponent of the smallest normal float16, 2^-14, and the step of its subnormals, 2^-24. */
export const FLOAT16_MIN_EXPONENT = -14;
export const FLOAT16_SUBNORMAL_STEP = 2 ** -24;

/**
 * Half a unit in the last place above the largest float16, 65504: from there on, a number rounds
 * to infinity, the even mantissa of 2^16 winning the tie.
 */
export const FLOAT16_OVERFLOW = 65520;

/** A half, where rounding to the nearest whole number breaks a tie. */
export const HALF = 0.5;

// ─── Compressed data ────────────────────────────────────────────────────────────

/**
 * The most bytes that one byte of compressed data gives, by compression: Deflate 1032 (a copy of
 * 258 bytes for two codes of one bit each), LZW less than 4096 (each code takes 9 bits or more and
 * gives a string of its table, which holds 4096 at most), PackBits 64 (a run of 128 bytes from 2).
 * Data that must give more cannot be whole, and is refused before anything is allocated for it.
 */
export const MAX_DEFLATE_EXPANSION = 1032;
export const MAX_LZW_EXPANSION = 4096;
export const MAX_PACKBITS_EXPANSION = 64;

/**
 * The bytes of Deflate data handed to the browser's decompression at a time. It inflates them
 * before it takes more, so that data that inflates past what it must give is stopped at most
 * 1032 times as many bytes, about 16 MiB, after it: those of the rest of the piece that gave the
 * last byte that it must give, or, when this piece ends with it, of the next one, read to find
 * whether the data ends there, before its Adler-32.
 */
export const DEFLATE_PIECE_BYTES = 16384;

/**
 * The sizes of the pieces in which the piece of Deflate data where the browser's decompression
 * broke the stream is handed over again, smaller and smaller, down to one byte, so that every byte
 * before the one where it breaks gives its bytes. Pieces of 128 bytes first find the one where it
 * breaks: a piece of 16384 bytes then takes some 256 steps rather than 16384.
 */
export const DEFLATE_REFINED_PIECE_BYTES: readonly number[] = [128, 1];

/**
 * The zlib header of Deflate data (RFC 1950), 2 bytes. Its first byte holds the method, 8 for
 * Deflate, in its low 4 bits, and the window in its high 4 bits, 7 at most for 2^15 bytes. Read as
 * a 16-bit number, the two are a multiple of 31. The bit 0x20 of the second says that a preset
 * dictionary follows, which libtiff does not read and PNG forbids.
 */
export const ZLIB_HEADER_BYTES = 2;
export const ZLIB_METHOD_MASK = 0x0f;
export const ZLIB_DEFLATE_METHOD = 8;
export const ZLIB_WINDOW_SHIFT = 4;
export const ZLIB_MAX_WINDOW_INFO = 7;
export const ZLIB_HEADER_CHECK = 31;
export const ZLIB_PRESET_DICTIONARY = 0x20;

/**
 * The Adler-32 that ends a zlib stream (RFC 1950), 4 bytes, most significant first, right after its
 * Deflate data: two sums of the bytes that the data gives, modulo 65521, the second of the first.
 * zlib adds 5552 bytes at most before it takes the modulo (`NMAX`), the most whose sums still hold
 * in 32 bits.
 */
export const ADLER32_BYTES = 4;
export const ADLER32_MODULUS = 65521;
export const ADLER32_RUN_BYTES = 5552;

/** The codes of the LZW of TIFF: clear the table, end the data, and the first that adds a string. */
export const LZW_CLEAR_CODE = 256;
export const LZW_END_CODE = 257;
export const LZW_FIRST_STRING_CODE = 258;

/** The bits of an LZW code: 9 after each clear, 12 at most, which address a table of 4096 strings. */
export const LZW_MIN_CODE_BITS = 9;
export const LZW_MAX_CODE_BITS = 12;
export const LZW_TABLE_SIZE = 2 ** LZW_MAX_CODE_BITS;

/**
 * The strings that libtiff counts in the table of LZW before it refuses a code that adds one: the
 * 4096 of the table less one, and 1024 that no code reaches (`CSIZE`, `tif_lzw.c`). Data must
 * clear the table before.
 */
export const LZW_LIBTIFF_TABLE_SIZE = LZW_TABLE_SIZE - 1 + 1024;

/** The PackBits header, a signed byte, that stands for no run: -128. */
export const PACKBITS_NO_OPERATION = -128;

// ─── .npy files ─────────────────────────────────────────────────────────────────

/** The first bytes of a `.npy` file, "\x93NUMPY" (`NPY_MAGIC`, `src/pixano/datasets/value_images.py`). */
export const NPY_MAGIC: readonly number[] = [0x93, 0x4e, 0x55, 0x4d, 0x50, 0x59];

/** Where the version of a `.npy` lies: its major number, then its minor number. */
export const NPY_VERSION_OFFSET = 6;

/** Where the length of the header of a `.npy` lies, after its version. */
export const NPY_HEADER_LENGTH_OFFSET = 8;

/** How many bytes the length of the header takes in a `.npy` of version 1.0. */
export const NPY_SHORT_LENGTH_BYTES = 2;

/** How many bytes the length of the header takes in a `.npy` of version 2.0 or 3.0. */
export const NPY_LONG_LENGTH_BYTES = 4;

/** The major versions of a `.npy`: 1 and 2 write their header in Latin-1, 3 in UTF-8. */
export const NPY_FIRST_VERSION = 1;
export const NPY_SECOND_VERSION = 2;
export const NPY_UTF8_VERSION = 3;

/** The longest header of a `.npy` that numpy reads (`max_header_size`), and that the browser reads. */
export const NPY_MAX_HEADER_LENGTH = 10000;

// ─── PNG files ──────────────────────────────────────────────────────────────────

/** The first bytes of a PNG file. */
export const PNG_SIGNATURE: readonly number[] = [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a];

/**
 * Where the length of the first chunk of a PNG lies, and its type, "IHDR", then its fields after
 * it.
 */
export const PNG_IHDR_LENGTH_OFFSET = 8;
export const PNG_IHDR_TYPE_OFFSET = 12;
export const PNG_IHDR_WIDTH_OFFSET = 16;
export const PNG_IHDR_HEIGHT_OFFSET = 20;
export const PNG_IHDR_BIT_DEPTH_OFFSET = 24;
export const PNG_IHDR_COLOR_TYPE_OFFSET = 25;
export const PNG_IHDR_COMPRESSION_OFFSET = 26;
export const PNG_IHDR_FILTER_OFFSET = 27;
export const PNG_IHDR_INTERLACE_OFFSET = 28;

/** The bytes of a PNG up to the end of the fields of its IHDR chunk, where its CRC lies. */
export const PNG_HEADER_BYTES = 29;
export const PNG_IHDR_CRC_OFFSET = PNG_HEADER_BYTES;

/** The bytes of the fields of an IHDR chunk, its length: libpng refuses any other. */
export const PNG_IHDR_DATA_BYTES = 13;

/** The name of the first chunk of a PNG, which holds its size and its type. */
export const PNG_IHDR = "IHDR";

/** The PNG color type of a palette, whose one number per pixel stands for a color. */
export const PNG_PALETTE_COLOR_TYPE = 3;

/** How many numbers a pixel holds, by PNG color type: gray, RGB, palette, gray and alpha, RGBA. */
export const PNG_CHANNELS: Readonly<Record<number, number>> = { 0: 1, 2: 3, 3: 1, 4: 2, 6: 4 };

/** The bit depths of a PNG that hold a type of numbers of DATA-62: 8 and 16 bits. */
export const PNG_BYTE_DEPTH = 8;
export const PNG_WORD_DEPTH = 16;

/**
 * The methods that the IHDR chunk of a PNG says, as PNG has them and libpng reads them: its one
 * compression method, Deflate; its one filter method, the five filters of a row; and its two
 * interlace methods, none, the rows one after the other, and Adam7. libpng refuses any other.
 */
export const PNG_DEFLATE_COMPRESSION = 0;
export const PNG_ADAPTIVE_FILTERING = 0;
export const PNG_NO_INTERLACE = 0;
export const PNG_ADAM7_INTERLACE = 1;

/** The bytes of the length, of the type and of the CRC of a chunk of a PNG, around its data. */
export const PNG_CHUNK_LENGTH_BYTES = 4;
export const PNG_CHUNK_TYPE_BYTES = 4;
export const PNG_CHUNK_CRC_BYTES = 4;

/**
 * The CRC of a chunk of a PNG, over its type and its data (ISO 3309, as zlib computes it): the
 * polynomial, its bits in reverse order, and the 32 bits of ones that start the sum and that end
 * it, flipped.
 */
export const CRC32_POLYNOMIAL = 0xedb88320;
export const CRC32_ONES = 0xffffffff;

/** The chunks of a PNG that hold the data of its image, one after the other, and that end it. */
export const PNG_IDAT = "IDAT";
export const PNG_IEND = "IEND";

/** A pass over the pixels of a PNG: the column and the row of its first pixel, and its steps. */
export interface PngPass {
  readonly left: number;
  readonly top: number;
  /** The columns from one of its pixels to the next in a row of the image. */
  readonly across: number;
  /** The rows from one of its rows to the next in the image. */
  readonly down: number;
}

/** The one pass of a PNG that is not interlaced, over every pixel, row by row. */
export const PNG_ONE_PASS: readonly PngPass[] = [{ left: 0, top: 0, across: 1, down: 1 }];

/** The seven passes of an interlaced PNG (Adam7), in the order in which its data holds them. */
export const PNG_ADAM7_PASSES: readonly PngPass[] = [
  { left: 0, top: 0, across: 8, down: 8 },
  { left: 4, top: 0, across: 8, down: 8 },
  { left: 0, top: 4, across: 4, down: 8 },
  { left: 2, top: 0, across: 4, down: 4 },
  { left: 0, top: 2, across: 2, down: 4 },
  { left: 1, top: 0, across: 2, down: 2 },
  { left: 0, top: 1, across: 1, down: 2 },
];

/** The filters of a row of a PNG, by the byte that starts the row. */
export const PNG_FILTER_NONE = 0;
export const PNG_FILTER_SUB = 1;
export const PNG_FILTER_UP = 2;
export const PNG_FILTER_AVERAGE = 3;
export const PNG_FILTER_PAETH = 4;

// ─── TIFF files ─────────────────────────────────────────────────────────────────

/** The first bytes of a TIFF, little-endian or big-endian ("II", "MM"), classic (42) or BigTIFF (43). */
export const TIFF_LITTLE_ENDIAN = 0x4949;
export const TIFF_BIG_ENDIAN = 0x4d4d;
export const TIFF_CLASSIC_MAGIC = 42;
export const TIFF_BIG_MAGIC = 43;

/** Where a classic TIFF and a BigTIFF give the offset of their first image. */
export const TIFF_CLASSIC_IFD_POINTER = 4;
export const TIFF_BIG_IFD_POINTER = 8;

/** The bytes of a tag entry, and of the value that it holds itself, in a classic TIFF and a BigTIFF. */
export const TIFF_CLASSIC_ENTRY_BYTES = 12;
export const TIFF_CLASSIC_INLINE_BYTES = 4;
export const TIFF_BIG_ENTRY_BYTES = 20;
export const TIFF_BIG_INLINE_BYTES = 8;

/** Where the type and the count of its values lie in a tag entry. */
export const TIFF_ENTRY_TYPE_OFFSET = 2;
export const TIFF_ENTRY_COUNT_OFFSET = 4;

/** The most tags of an image that the browser reads, as the server (`_MAX_TIFF_ENTRIES`). */
export const TIFF_MAX_ENTRIES = 4096;

/** The TIFF tags that the browser reads (TIFF 6.0). */
export const TIFF_TAG = {
  imageWidth: 256,
  imageLength: 257,
  bitsPerSample: 258,
  compression: 259,
  photometric: 262,
  fillOrder: 266,
  stripOffsets: 273,
  samplesPerPixel: 277,
  rowsPerStrip: 278,
  stripByteCounts: 279,
  predictor: 317,
  tileWidth: 322,
  tileLength: 323,
  tileOffsets: 324,
  tileByteCounts: 325,
  sampleFormat: 339,
} as const;

/** The TIFF field types of whole numbers, and the bytes of each of their values. */
export const TIFF_FIELD_BYTES: Readonly<Record<number, number>> = {
  1: 1, // BYTE
  3: 2, // SHORT
  4: 4, // LONG
  6: 1, // SBYTE
  8: 2, // SSHORT
  9: 4, // SLONG
  13: 4, // IFD
  16: 8, // LONG8
  17: 8, // SLONG8
  18: 8, // IFD8
};

/** The TIFF field types of signed whole numbers. */
export const TIFF_SIGNED_FIELDS: readonly number[] = [6, 8, 9, 17];

/** The kinds of numbers of a TIFF, by SampleFormat: unsigned, signed and floating-point numbers. */
export const TIFF_SAMPLE_KINDS: Readonly<Record<number, string>> = {
  1: "uint",
  2: "int",
  3: "float",
};
export const TIFF_UNSIGNED_FORMAT = 1;

/** The Photometric of a TIFF whose numbers are grays, black at 0, and of a palette. */
export const TIFF_BLACK_IS_ZERO = 1;
export const TIFF_PALETTE = 3;

/** The compressions of TIFF that their tags name. */
export const TIFF_NO_COMPRESSION = 1;
export const TIFF_LZW = 5;
export const TIFF_DEFLATE = 8;
export const TIFF_PACKBITS = 32773;
export const TIFF_OLD_DEFLATE = 32946;
export const TIFF_COMPRESSION_NAMES: Readonly<Record<number, string>> = {
  1: "none",
  5: "LZW",
  7: "JPEG",
  8: "Deflate",
  32773: "PackBits",
  32946: "Deflate",
};

/**
 * The FillOrder of a TIFF whose bytes hold their bits least significant first, which libtiff
 * reverses in the data of each strip or tile before it decodes it.
 */
export const TIFF_REVERSED_FILL_ORDER = 2;

/** The predictors of TIFF: none, horizontal differencing, and the floating-point predictor. */
export const TIFF_NO_PREDICTOR = 1;
export const TIFF_HORIZONTAL_PREDICTOR = 2;
export const TIFF_FLOATING_POINT_PREDICTOR = 3;

/** The bytes that a classic TIFF writes for the count of the tags of an image. */
export const TIFF_CLASSIC_COUNT_BYTES = 2;

// ─── Ranges ─────────────────────────────────────────────────────────────────────

/** The percentiles of the automatic range (DATA-60), out of 100. */
export const AUTOMATIC_LOW_PERCENTILE = 1;
export const AUTOMATIC_HIGH_PERCENTILE = 99;
export const PERCENT = 100;

/** The pixel types whose automatic range counts the pixels of each number rather than sorting them. */
export const MAX_COUNTED_TYPE_BYTES = 2;

// ─── Painting ───────────────────────────────────────────────────────────────────

/** The pixel types whose colors are looked up, one for each number of the type: 8 and 16 bits. */
export const MAX_LOOKUP_TYPE_BYTES = 2;

/** The most invalid values that painting compares one by one, rather than looking them up in a set. */
export const MAX_LISTED_INVALID_VALUES = 8;

/** The bits of the quotient from which a threshold between two colors is first approximated. */
export const QUOTIENT_BITS = 64;

/** The largest power of two by which a number is multiplied at once: 2^1000, a finite float. */
export const POWER_OF_TWO_STEP = 1000;

/**
 * Where the center of a pixel lies, from its corner: the crop of a value image shows, under each
 * pixel of its canvas, the pixel of the image under its center (UI-93).
 */
export const PIXEL_CENTER = 0.5;

// ─── Palettes ───────────────────────────────────────────────────────────────────

/** The grays of the gray palette, 0 black to 255 white, as DATA-61 paints the small pictures. */
export const GRAY_LEVELS = 256;

/**
 * The colors of Turbo, computed from its formula (`interpolateTurbo`): more than the 256 grays, so
 * that it tells smaller differences apart (UI-100).
 */
export const TURBO_COLORS = 1024;

/** The colors of the palettes that d3-scale-chromatic keeps as tables, Viridis and Magma. */
export const TABLE_PALETTE_COLORS = 256;

/** The alpha of an opaque color. */
export const OPAQUE_ALPHA = 255;

/** The channels of an RGB color, and of an RGBA pixel. */
export const RGB_CHANNELS = 3;
export const RGBA_CHANNELS = 4;

// ─── Pixel values ───────────────────────────────────────────────────────────────

/** The conversion of a view that declares none (DATA-62): the converted value is the number. */
export const DEFAULT_SCALE = 1;
export const DEFAULT_OFFSET = 0;

// ─── Numbers on the screen ──────────────────────────────────────────────────────

/** The significant digits of a converted value, as in `1500 (1.5 m)` (UI-107). */
export const CONVERTED_SIGNIFICANT_DIGITS = 6;

/** The most significant digits of the shortest decimal that reads back as a float32 or a float16. */
export const FLOAT32_MAX_DIGITS = 9;
export const FLOAT16_MAX_DIGITS = 5;

/** The longest number that a person may type for an end of a range. */
export const MAX_TYPED_NUMBER_LENGTH = 400;

/** The decimal digits of the largest finite 64-bit floating-point number, 1.79… × 10^308. */
export const MAX_FLOAT64_DIGITS = 309;

// ─── The range in the Display settings ──────────────────────────────────────────

/**
 * The most positions of the slider of a range (UI-95): one per whole number where its span holds
 * fewer, so that each position is one number of the files.
 */
export const RANGE_SLIDER_STEPS = 1000;

/** The most significant digits that `toPrecision` needs to write any 64-bit float back exactly. */
export const FLOAT64_SIGNIFICANT_DIGITS = 17;

/** The colors of the scale of a palette that the Display settings show (UI-100), and of a swatch. */
export const SCALE_GRADIENT_STOPS = 32;
export const PALETTE_SWATCH_STOPS = 8;

// ─── Files ──────────────────────────────────────────────────────────────────────

/** The last part of the route that serves an image stored in the dataset, which names no file. */
export const BLOB_ROUTE_SEGMENT = "blob";

// ─── What the browser remembers ─────────────────────────────────────────────────

/** The version of what the browser remembers of the ranges and the palettes of a dataset. */
export const VALUE_DISPLAY_SETTINGS_VERSION = 1;

/** The most views of a dataset whose range or palette the browser remembers. */
export const MAX_REMEMBERED_VIEWS = 64;

/** The longest logical name of a view that the browser remembers. */
export const MAX_VIEW_NAME_LENGTH = 512;
