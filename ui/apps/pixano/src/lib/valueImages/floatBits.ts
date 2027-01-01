/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

/**
 * The bits of floating-point numbers, which JavaScript does not expose: the next 64-bit float
 * above or below a number (C's `nextafter`), the float16 nearest to a number, the float16 that 16
 * bits write, and the exact value of a 64-bit float as a whole number times a power of two.
 */

import {
  FLOAT16_EXPONENT_BIAS,
  FLOAT16_EXPONENT_MASK,
  FLOAT16_EXPONENT_SHIFT,
  FLOAT16_IMPLICIT_BIT,
  FLOAT16_MANTISSA_BITS,
  FLOAT16_MANTISSA_MASK,
  FLOAT16_MIN_EXPONENT,
  FLOAT16_OVERFLOW,
  FLOAT16_SIGN_BIT,
  FLOAT16_SUBNORMAL_STEP,
  FLOAT64_BYTES,
  FLOAT64_EXPONENT_BIAS,
  FLOAT64_EXPONENT_MASK,
  FLOAT64_EXPONENT_SHIFT,
  FLOAT64_HIGH_MANTISSA_MASK,
  FLOAT64_MANTISSA_BITS,
  FLOAT64_SIGN_BIT,
  FLOAT64_SUBNORMAL_EXPONENT,
  HALF,
  HIGH_WORD_OFFSET,
  LOW_WORD_OFFSET,
  WORD_BITS,
  WORD_VALUES,
} from "./valueImageConstants";

// The bits of a 64-bit float, read and written through one scratch buffer, high word first.
const scratch = new DataView(new ArrayBuffer(FLOAT64_BYTES));

/** The next 64-bit floating-point number above `x`: Python's `math.nextafter(x, math.inf)`. */
export function nextUp(x: number): number {
  if (Number.isNaN(x) || x === Infinity) return x;
  if (x === 0) return Number.MIN_VALUE;
  scratch.setFloat64(0, x);
  let high = scratch.getUint32(HIGH_WORD_OFFSET);
  let low = scratch.getUint32(LOW_WORD_OFFSET);
  if (x > 0) {
    // One more unit in the last place: the magnitude grows.
    low = (low + 1) % WORD_VALUES;
    if (low === 0) high += 1;
  } else {
    // A negative number moves up as its magnitude shrinks.
    if (low === 0) high -= 1;
    low = (low + WORD_VALUES - 1) % WORD_VALUES;
  }
  scratch.setUint32(HIGH_WORD_OFFSET, high);
  scratch.setUint32(LOW_WORD_OFFSET, low);
  return scratch.getFloat64(0);
}

/** The next 64-bit floating-point number below `x`: Python's `math.nextafter(x, -math.inf)`. */
export function nextDown(x: number): number {
  return -nextUp(-x);
}

/**
 * The exponent of the highest bit of a positive, finite 64-bit float that is not subnormal: `e`
 * for a number in `[2^e, 2^(e + 1))`. Read from its bits, where `Math.log2` may round.
 */
function binaryExponent(magnitude: number): number {
  scratch.setFloat64(0, magnitude);
  const biased =
    (scratch.getUint32(HIGH_WORD_OFFSET) >>> FLOAT64_EXPONENT_SHIFT) & FLOAT64_EXPONENT_MASK;
  return biased - FLOAT64_EXPONENT_BIAS;
}

/** Round half to even: the whole number nearest to `value`, the even one of two as near. */
function roundHalfEven(value: number): number {
  const floor = Math.floor(value);
  const fraction = value - floor;
  if (fraction > HALF) return floor + 1;
  if (fraction < HALF) return floor;
  return floor % 2 === 0 ? floor : floor + 1;
}

/**
 * The float16 nearest to `x`, rounded half to even, as numpy converts a 64-bit float to `float16`
 * and as `Math.f16round` does where the browser has it. Beyond the largest float16, an infinity.
 */
export function roundToFloat16(x: number): number {
  if (!Number.isFinite(x) || x === 0) return x;
  const magnitude = Math.abs(x);
  if (magnitude >= FLOAT16_OVERFLOW) return x > 0 ? Infinity : -Infinity;
  // The unit in the last place of the float16s around `magnitude`: a power of two, so that the
  // division and the product are exact. Below 2^-14, the step of the subnormals.
  const unit =
    magnitude < 2 ** FLOAT16_MIN_EXPONENT
      ? FLOAT16_SUBNORMAL_STEP
      : 2 ** (binaryExponent(magnitude) - FLOAT16_MANTISSA_BITS);
  const rounded = roundHalfEven(magnitude / unit) * unit;
  return x < 0 ? -rounded : rounded;
}

/** The float16 that 16 bits write, as a number: exact, since a 64-bit float holds every float16. */
export function float16FromBits(bits: number): number {
  const exponent = (bits >>> FLOAT16_EXPONENT_SHIFT) & FLOAT16_EXPONENT_MASK;
  const mantissa = bits & FLOAT16_MANTISSA_MASK;
  let magnitude: number;
  if (exponent === 0) magnitude = mantissa * FLOAT16_SUBNORMAL_STEP;
  else if (exponent === FLOAT16_EXPONENT_MASK) magnitude = mantissa === 0 ? Infinity : NaN;
  else {
    const scale = 2 ** (exponent - FLOAT16_EXPONENT_BIAS - FLOAT16_MANTISSA_BITS);
    magnitude = (FLOAT16_IMPLICIT_BIT + mantissa) * scale;
  }
  return bits & FLOAT16_SIGN_BIT ? -magnitude : magnitude;
}

/** The exact value of a finite 64-bit float: `mantissa × 2^exponent`. */
export interface BinaryParts {
  readonly mantissa: bigint;
  readonly exponent: number;
}

/**
 * Split a finite 64-bit float into a whole number and a power of two, exactly: 0.75 is 3 × 2^-2.
 * The whole number is odd, or 0 with the exponent 0.
 */
export function binaryParts(x: number): BinaryParts {
  if (!Number.isFinite(x)) throw new RangeError(`${x} is not a finite number`);
  if (x === 0) return { mantissa: 0n, exponent: 0 };
  scratch.setFloat64(0, x);
  const high = scratch.getUint32(HIGH_WORD_OFFSET);
  const low = scratch.getUint32(LOW_WORD_OFFSET);
  const biased = (high >>> FLOAT64_EXPONENT_SHIFT) & FLOAT64_EXPONENT_MASK;
  let mantissa = (BigInt(high & FLOAT64_HIGH_MANTISSA_MASK) << BigInt(WORD_BITS)) | BigInt(low);
  let exponent = FLOAT64_SUBNORMAL_EXPONENT;
  if (biased !== 0) {
    mantissa |= 1n << BigInt(FLOAT64_MANTISSA_BITS);
    exponent = biased - FLOAT64_EXPONENT_BIAS - FLOAT64_MANTISSA_BITS;
  }
  while ((mantissa & 1n) === 0n) {
    mantissa >>= 1n;
    exponent += 1;
  }
  return { mantissa: high & FLOAT64_SIGN_BIT ? -mantissa : mantissa, exponent };
}
