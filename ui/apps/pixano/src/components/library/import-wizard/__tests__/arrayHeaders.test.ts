/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { describe, expect, it } from "vitest";

import { arrayVerdict, npyHeaderVerdict, type ArrayVerdict } from "../arrayHeaders";
import { NPY_HEADER_LENGTH_OFFSET, NPY_MAX_HEADER_LENGTH } from "../wizardConstants";
import { dataBytesOf, npyBytes, npyFile, npyHeader } from "./npyFiles";

// Whether a file of a folder of arrays is an image, as the import judges it from its header
// (`_npy_header`, IO-142): the import leaves out the folder when the first file whose header reads
// is not one, and a broken file says nothing of the others (IO-143).

const verdict = (descr: string, shape: string): ArrayVerdict =>
  npyHeaderVerdict(npyHeader(descr, shape), "a.npy");

const IMAGE: ArrayVerdict = { kind: "image" };
const notAnImage = (reason: string): ArrayVerdict => ({ kind: "not_an_image", reason });
const broken = (reason: string): ArrayVerdict => ({ kind: "broken", reason });

const typeRefusal = (type: string): ArrayVerdict =>
  notAnImage(
    `'a.npy' holds values of type ${type}, and an image holds one real number per pixel: ` +
      "an integer or a floating-point number of 8 to 64 bits",
  );

const shapeRefusal = (shape: string): ArrayVerdict =>
  notAnImage(
    `'a.npy' holds an array of shape ${shape}, and an image holds one number per pixel, in rows ` +
      "and columns",
  );

const cutShort = (shapeAndType: string, needed: string, held: number): ArrayVerdict =>
  broken(
    `'a.npy' is a .npy cut short: its shape ${shapeAndType} numbers takes ${needed} bytes, and ` +
      `it holds ${held} after its header`,
  );

const unreadable = (why: string): ArrayVerdict =>
  broken(`'a.npy' cannot be read as an image: ${why}`);

// The numbers of an image of 480 rows and 640 columns of uint16.
const IMAGE_BYTES = dataBytesOf([480, 640], 2);

describe("npyHeaderVerdict", () => {
  it("takes one real number per pixel, of 8 to 64 bits, in rows and columns", () => {
    const types = [
      "|u1",
      "|i1",
      "<u2",
      ">u2",
      "<i2",
      "<u4",
      "<i4",
      "<u8",
      ">i8",
      "<f2",
      "<f4",
      "<f8",
    ];
    for (const type of types) expect(verdict(type, "(480, 640)")).toEqual(IMAGE);
  });

  it("does not count the axes of length 1 beside the rows and the columns", () => {
    for (const shape of ["(1, 640)", "(480, 1)", "(480, 640, 1)", "(1, 480, 640)", "(1, 1)"]) {
      expect(verdict("<u2", shape)).toEqual(IMAGE);
    }
  });

  it("reads the lengths that Python 2 wrote with an L", () => {
    expect(verdict("<u2", "(480L, 640L)")).toEqual(IMAGE);
    expect(verdict("<u2", "(512L,)")).toEqual(shapeRefusal("(512,)"));
  });

  it("finds no image in the other shapes, written as Python writes them", () => {
    expect(verdict("<f4", "(512,)")).toEqual(shapeRefusal("(512,)"));
    expect(verdict("|u1", "(480, 640, 3)")).toEqual(shapeRefusal("(480, 640, 3)"));
    expect(verdict("<f8", "()")).toEqual(shapeRefusal("()"));
    expect(verdict("<u2", "(0, 640)")).toEqual(shapeRefusal("(0, 640)"));
  });

  it("finds no image in numbers that are no real number of 8 to 64 bits, by numpy's names", () => {
    expect(verdict("|b1", "(4, 4)")).toEqual(typeRefusal("bool"));
    expect(verdict("<c8", "(4, 4)")).toEqual(typeRefusal("complex64"));
    expect(verdict("<c16", "(4, 4)")).toEqual(typeRefusal("complex128"));
    expect(verdict("<f16", "(4, 4)")).toEqual(typeRefusal("float128"));
    expect(verdict("<M8[ns]", "(4, 4)")).toEqual(typeRefusal("datetime64[ns]"));
    expect(verdict("<m8[s]", "(4, 4)")).toEqual(typeRefusal("timedelta64[s]"));
    expect(verdict("<U5", "(4, 4)")).toEqual(typeRefusal("<U5"));
    expect(verdict("|S5", "(4, 4)")).toEqual(typeRefusal("|S5"));
    expect(verdict("|V8", "(4, 4)")).toEqual(typeRefusal("|V8"));
  });

  it("never loads Python objects", () => {
    expect(verdict("|O", "(4, 4)")).toEqual(
      notAnImage("'a.npy' holds Python objects, which are never loaded"),
    );
  });

  it("finds no image in records and sub-arrays", () => {
    const records =
      "{'descr': [('x', '<f4'), ('y', '<f4')], 'fortran_order': False, 'shape': (4, 4), }";
    expect(npyHeaderVerdict(records, "a.npy")).toEqual(
      notAnImage(
        "'a.npy' holds records or sub-arrays, and an image holds one real number per pixel",
      ),
    );
  });

  it("leaves to the import a type that numpy names otherwise than by its size", () => {
    expect(verdict("float64", "(4, 4)")).toEqual(IMAGE);
    expect(npyHeaderVerdict(npyHeader("float64", "(4, 4)"), "a.npy", 0)).toEqual(IMAGE);
  });

  it("finds broken a kind and a size that numpy does not know, which the import cannot read", () => {
    // A single bit turns the '2' of '<u2' into a '3'.
    for (const type of ["<u3", "<i16", "<f3", "|b2", "<c4", "<x5"]) {
      expect(verdict(type, "(480, 640)")).toEqual(
        unreadable(`its header gives the type ${type}, which numpy does not know`),
      );
    }
  });

  it("finds broken a negative length, which numpy never writes", () => {
    expect(verdict("<u2", "(-6, 8)")).toEqual(
      unreadable("its header gives the shape (-6, 8), and an axis has no negative length"),
    );
    // Whatever its shape says else.
    expect(verdict("<f4", "(-512,)")).toEqual(
      unreadable("its header gives the shape (-512,), and an axis has no negative length"),
    );
  });

  it("finds broken a shape whose numbers the bytes after the header do not hold, counted exactly", () => {
    const header = npyHeader("<u2", "(600, 800)");
    expect(npyHeaderVerdict(header, "a.npy", dataBytesOf([600, 800], 2))).toEqual(IMAGE);
    expect(npyHeaderVerdict(header, "a.npy", 10)).toEqual(
      cutShort("(600, 800) of uint16", "960000", 10),
    );
    expect(npyHeaderVerdict(npyHeader(">i8", "(480L, 1, 640L)"), "a.npy", 8)).toEqual(
      cutShort("(480, 1, 640) of int64", "2457600", 8),
    );
    // More bytes than a number of JavaScript counts exactly: 1.28 × 10^20.
    expect(npyHeaderVerdict(npyHeader("<f8", "(4000000000, 4000000000)"), "a.npy", 16)).toEqual(
      cutShort("(4000000000, 4000000000) of float64", "128000000000000000000", 16),
    );
  });

  it("finds broken a header that gives no type or no shape", () => {
    expect(npyHeaderVerdict("{'fortran_order': False, 'shape': (4, 4), }", "a.npy")).toEqual(
      unreadable("its header does not give the type of its numbers"),
    );
    expect(npyHeaderVerdict("{'descr': '<u2', 'fortran_order': False, }", "a.npy")).toEqual(
      unreadable("its header does not give the shape of its array"),
    );
  });

  it("reads the shape before the type, as numpy does", () => {
    const noShape = unreadable("its header does not give the shape of its array");
    expect(npyHeaderVerdict("{'descr': '<c8', 'fortran_order': False, }", "a.npy")).toEqual(
      noShape,
    );
    expect(npyHeaderVerdict("{'descr': '|O', 'fortran_order': False, }", "a.npy")).toEqual(noShape);
    expect(
      npyHeaderVerdict("{'descr': [('x', '<f4')], 'fortran_order': False, 'shape': 4, }", "a.npy"),
    ).toEqual(noShape);
  });
});

describe("arrayVerdict", () => {
  it("reads the header of a .npy of version 1.0 or 2.0", async () => {
    const image = npyHeader("<u2", "(480, 640)");
    expect(await arrayVerdict(npyFile(image, "1.0", IMAGE_BYTES), "a.npy")).toEqual(IMAGE);
    expect(await arrayVerdict(npyFile(image, "2.0", IMAGE_BYTES), "a.npy")).toEqual(IMAGE);
    expect(await arrayVerdict(npyFile(npyHeader("<f4", "(512,)"), "2.0"), "a.npy")).toEqual(
      shapeRefusal("(512,)"),
    );
  });

  it("finds broken a .npy whose file does not hold the numbers of its shape", async () => {
    const image = npyHeader("<u2", "(480, 640)");
    for (const version of ["1.0", "2.0"]) {
      expect(await arrayVerdict(npyFile(image, version, IMAGE_BYTES - 1), "a.npy")).toEqual(
        cutShort("(480, 640) of uint16", `${IMAGE_BYTES}`, IMAGE_BYTES - 1),
      );
    }
    expect(await arrayVerdict(npyFile(image), "a.npy")).toEqual(
      cutShort("(480, 640) of uint16", `${IMAGE_BYTES}`, 0),
    );
  });

  it("finds no image in a .npy of version 3.0, which holds no array of numbers", async () => {
    expect(await arrayVerdict(npyFile(npyHeader("<u2", "(4, 4)"), "3.0"), "a.npy")).toEqual(
      notAnImage("'a.npy' is a .npy of version 3.0, which holds no array of numbers"),
    );
  });

  it("finds broken a .npy of a version that numpy does not write", async () => {
    expect(await arrayVerdict(npyFile(npyHeader("<u2", "(4, 4)"), "4.0"), "a.npy")).toEqual(
      unreadable("numpy writes no .npy of version 4.0"),
    );
  });

  it("finds broken a .npy whose header is cut short, or says it is longer than its file", async () => {
    const whole = npyBytes(npyHeader("<u2", "(4, 4)"));
    expect(await arrayVerdict(new Blob([whole.slice(0, 40)]), "a.npy")).toEqual(
      unreadable("its header is cut short"),
    );
    expect(await arrayVerdict(new Blob([whole.slice(0, 9)]), "a.npy")).toEqual(
      unreadable("its header is cut short"),
    );
    const long = npyBytes(npyHeader("<u2", "(4, 4)"), "2.0");
    new DataView(long.buffer).setUint32(NPY_HEADER_LENGTH_OFFSET, NPY_MAX_HEADER_LENGTH + 1, true);
    expect(await arrayVerdict(new Blob([long]), "a.npy")).toEqual(
      unreadable("its header is cut short"),
    );
  });

  it("finds no image in a .npy whose whole header is longer than numpy reads, as for records", async () => {
    // As np.save writes a record of 600 named fields.
    const fields = Array.from({ length: 600 }, (_, index) => `('field_${index}', '<f4')`);
    const header = `{'descr': [${fields.join(", ")}], 'fortran_order': False, 'shape': (3,), }`;
    expect(header.length).toBeGreaterThan(NPY_MAX_HEADER_LENGTH);
    const records = npyBytes(header, "2.0");
    const length = new DataView(records.buffer).getUint32(NPY_HEADER_LENGTH_OFFSET, true);
    expect(await arrayVerdict(new Blob([records]), "a.npy")).toEqual(
      notAnImage(
        `'a.npy' has a header of ${length} characters, as numpy writes for records: ` +
          "an image holds one real number per pixel",
      ),
    );
  });

  it("counts a file of another format as an image, which the import judges", async () => {
    const tiff = new Uint8Array([0x49, 0x49, 0x2a, 0x00, 0x08, 0x00, 0x00, 0x00]);
    expect(await arrayVerdict(new Blob([tiff]), "a.tif")).toEqual(IMAGE);
    expect(await arrayVerdict(new Blob(["not an image"]), "a.tif")).toEqual(IMAGE);
    expect(await arrayVerdict(new Blob([]), "a.npy")).toEqual(IMAGE);
  });

  it("finds broken a file that the browser cannot read", async () => {
    const gone = {
      slice: () => ({ arrayBuffer: () => Promise.reject(new Error("The file is gone.")) }),
    } as unknown as Blob;
    expect(await arrayVerdict(gone, "a.npy")).toEqual(
      broken("'a.npy' cannot be read by the browser"),
    );
  });
});
