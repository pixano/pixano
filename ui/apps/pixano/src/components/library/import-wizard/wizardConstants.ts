/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

/**
 * The numbers of the import wizard: those of its folder preflight and of the `.npy` headers it
 * reads, and the defaults of the pixel values that Review shows.
 */

/** How many files a warning of the preflight names, before it counts the others. */
export const LEFT_OUT_SAMPLES = 3;

/** How many bytes of a file the preflight reads first: where a `.npy` starts. */
export const NPY_HEAD_BYTES = 16;

/** The first bytes of a `.npy` file, "\x93NUMPY" (`NPY_MAGIC`, `src/pixano/datasets/value_images.py`). */
export const NPY_MAGIC: readonly number[] = [0x93, 0x4e, 0x55, 0x4d, 0x50, 0x59];

/** Where the version of a `.npy` lies: its major number, then its minor number. */
export const NPY_VERSION_OFFSET = 6;

/** Where the length of the header of a `.npy` lies, after its version. */
export const NPY_HEADER_LENGTH_OFFSET = 8;

/**
 * How many bytes the length of the header of a `.npy` takes, by the version of the file: the only
 * versions that hold an array of numbers. The import refuses version 3.0 as no image, and cannot
 * read a file of another version (`_npy_header`).
 */
export const NPY_HEADER_LENGTH_BYTES: Readonly<Record<string, number>> = { "1.0": 2, "2.0": 4 };

/**
 * The version of a `.npy` that writes the names of the fields of its records in UTF-8: it holds no
 * array of numbers, and the import refuses it as no image (`_npy_header`).
 */
export const NPY_RECORDS_VERSION = "3.0";

/**
 * The sizes, in bytes, of the other numbers that numpy knows by their kind and their size, which a
 * pixel does not hold: a bool, the long floating-point and complex numbers of the Linux machines
 * that run the server, the complex numbers and the dates. numpy knows no other size of these
 * kinds, nor of an integer: the import cannot read a `.npy` that gives one (`descr_to_dtype`).
 */
export const NPY_OTHER_TYPE_SIZES: Readonly<Record<string, readonly string[]>> = {
  b: ["1"],
  f: ["16"],
  c: ["8", "16", "32"],
  M: ["8"],
  m: ["8"],
};

/** The kinds of numpy's types of any length: text, bytes ("a" is an old name of "S") and raw bytes. */
export const NPY_ANY_LENGTH_KINDS: readonly string[] = ["U", "S", "a", "V"];

/** The longest header of a `.npy` that numpy reads (`max_header_size`): it refuses a longer one. */
export const NPY_MAX_HEADER_LENGTH = 10000;

/** The sizes, in bytes, of the integers that a pixel may hold (DATA-62). */
export const PIXEL_INTEGER_SIZES: readonly string[] = ["1", "2", "4", "8"];

/** The sizes, in bytes, of the floating-point numbers that a pixel may hold (DATA-62). */
export const PIXEL_FLOAT_SIZES: readonly string[] = ["2", "4", "8"];

/** The bits of a byte, which numpy's names of types count. */
export const BITS_PER_BYTE = 8;

/** The scale of the pixel values of a view that declares none (DATA-62): Review does not show it. */
export const DEFAULT_PIXEL_SCALE = 1;

/** The offset of the pixel values of a view that declares none (DATA-62): Review does not show it. */
export const DEFAULT_PIXEL_OFFSET = 0;
