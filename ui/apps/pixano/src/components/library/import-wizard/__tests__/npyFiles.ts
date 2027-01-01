/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

/** `.npy` files for the tests of the preflight: their header as numpy writes it, and zeros after it. */

import { NPY_HEADER_LENGTH_OFFSET, NPY_MAGIC } from "../wizardConstants";

// numpy pads the magic, the version, the length and the header to a multiple of 64 bytes.
const ALIGNMENT = 64;
const VERSION_1_LENGTH_BYTES = 2;
const LATER_LENGTH_BYTES = 4;

/** The header of a `.npy` holding numbers of this type, in an array of this shape. */
export const npyHeader = (descr: string, shape: string): string =>
  `{'descr': '${descr}', 'fortran_order': False, 'shape': ${shape}, }`;

/** The bytes that an array of this shape holds, of numbers of `itemBytes` bytes. */
export const dataBytesOf = (shape: readonly number[], itemBytes: number): number =>
  shape.reduce((bytes, length) => bytes * length, itemBytes);

/**
 * The bytes of a `.npy` with this header, of this version ("1.0", "2.0", "3.0"), followed by
 * `dataBytes` bytes of zeros: its numbers, or a part of them.
 */
export function npyBytes(header: string, version = "1.0", dataBytes = 0): Uint8Array {
  const [major, minor] = version.split(".").map(Number);
  const lengthBytes = major === 1 ? VERSION_1_LENGTH_BYTES : LATER_LENGTH_BYTES;
  const start = NPY_HEADER_LENGTH_OFFSET + lengthBytes;
  const padding = (ALIGNMENT - ((start + header.length + 1) % ALIGNMENT)) % ALIGNMENT;
  const padded = `${header}${" ".repeat(padding)}\n`;
  const bytes = new Uint8Array(start + padded.length + dataBytes);
  bytes.set([...NPY_MAGIC, major, minor]);
  const view = new DataView(bytes.buffer);
  if (lengthBytes === VERSION_1_LENGTH_BYTES) {
    view.setUint16(NPY_HEADER_LENGTH_OFFSET, padded.length, true);
  } else {
    view.setUint32(NPY_HEADER_LENGTH_OFFSET, padded.length, true);
  }
  for (let index = 0; index < padded.length; index++) {
    bytes[start + index] = padded.charCodeAt(index);
  }
  return bytes;
}

/** A `.npy` file with this header, of this version, followed by `dataBytes` bytes. */
export const npyFile = (header: string, version = "1.0", dataBytes = 0): Blob =>
  new Blob([npyBytes(header, version, dataBytes)]);
