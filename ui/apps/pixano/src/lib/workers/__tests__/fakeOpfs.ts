/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

/**
 * The origin private file system (OPFS) that `navigator.storage.getDirectory()` gives, held in
 * memory, for the tests of the frame worker: folders, files that a writable stream writes when it
 * closes, as the browser commits them, and folders removed with what they hold. A handle of a file
 * or a folder that was removed fails as the browser's does. Each kind of call can be held at a
 * gate until a test lets it go, to catch the worker in the middle of a write, or fail with an
 * error that a test chooses, such as a used-up quota.
 */

/** The calls of the file system that a gate can hold. */
export type FileSystemCall =
  | "getDirectoryHandle"
  | "getFileHandle"
  | "removeEntry"
  | "getFile"
  | "createWritable"
  | "write"
  | "close";

/** A gate that holds the calls that reach it while it is closed, and lets them all go when it opens. */
export class Gate {
  private closed = false;
  private waiting: Array<() => void> = [];

  close(): void {
    this.closed = true;
  }

  open(): void {
    this.closed = false;
    const waiting = this.waiting;
    this.waiting = [];
    for (const release of waiting) release();
  }

  /** How many calls wait at the gate. */
  get held(): number {
    return this.waiting.length;
  }

  async pass(): Promise<void> {
    if (!this.closed) return;
    await new Promise<void>((resolve) => this.waiting.push(resolve));
  }
}

function notFound(name: string): DOMException {
  return new DOMException(`'${name}' could not be found.`, "NotFoundError");
}

function checkName(name: string): void {
  // The browser refuses a name that names no entry.
  if (name === "" || name === "." || name === ".." || name.includes("/")) {
    throw new TypeError(`'${name}' is not a valid name.`);
  }
}

abstract class FakeHandle {
  constructor(
    readonly name: string,
    protected readonly fileSystem: FakeOpfs,
    readonly parent: FakeDirectoryHandle | null,
  ) {}

  /** Its path from the root, as `folder/file.bin`. */
  get path(): string {
    if (this.parent === null) return "";
    return this.parent.path === "" ? this.name : `${this.parent.path}/${this.name}`;
  }

  /** Whether it is still in the file system: none of its folders was removed. */
  get attached(): boolean {
    if (this.parent === null) return (this as FakeHandle) === this.fileSystem.root;
    return this.parent.entries.get(this.name) === (this as FakeHandle) && this.parent.attached;
  }

  protected checkAttached(): void {
    if (!this.attached) throw notFound(this.name);
  }
}

export class FakeFileHandle extends FakeHandle {
  readonly kind = "file";
  bytes = new Uint8Array(0);

  async getFile(): Promise<File> {
    await this.fileSystem.reach("getFile");
    this.checkAttached();
    const file = new File([this.bytes], this.name);
    this.fileSystem.onGetFile?.(file, this.path);
    return file;
  }

  async createWritable(): Promise<FakeWritableFileStream> {
    await this.fileSystem.reach("createWritable");
    this.checkAttached();
    return new FakeWritableFileStream(this, this.fileSystem);
  }
}

/** A writable stream of a file: what it writes replaces the file when it closes. */
export class FakeWritableFileStream {
  private readonly pieces: Uint8Array[] = [];

  constructor(
    private readonly file: FakeFileHandle,
    private readonly fileSystem: FakeOpfs,
  ) {}

  async write(data: Blob | ArrayBuffer | ArrayBufferView | string): Promise<void> {
    await this.fileSystem.reach("write");
    if (data instanceof Blob) {
      this.pieces.push(new Uint8Array(await data.arrayBuffer()));
    } else if (typeof data === "string") {
      this.pieces.push(new TextEncoder().encode(data));
    } else if (data instanceof ArrayBuffer) {
      this.pieces.push(new Uint8Array(data.slice(0)));
    } else {
      this.pieces.push(
        new Uint8Array(data.buffer.slice(data.byteOffset, data.byteOffset + data.byteLength)),
      );
    }
  }

  async close(): Promise<void> {
    await this.fileSystem.reach("close");
    if (!this.file.attached) throw notFound(this.file.name);
    const length = this.pieces.reduce((total, piece) => total + piece.length, 0);
    const bytes = new Uint8Array(length);
    let at = 0;
    for (const piece of this.pieces) {
      bytes.set(piece, at);
      at += piece.length;
    }
    this.file.bytes = bytes;
  }
}

export class FakeDirectoryHandle extends FakeHandle {
  readonly kind = "directory";
  readonly entries = new Map<string, FakeDirectoryHandle | FakeFileHandle>();

  async getDirectoryHandle(
    name: string,
    options: { create?: boolean } = {},
  ): Promise<FakeDirectoryHandle> {
    await this.fileSystem.reach("getDirectoryHandle");
    checkName(name);
    this.checkAttached();
    const entry = this.entries.get(name);
    if (entry instanceof FakeDirectoryHandle) return entry;
    if (entry !== undefined) throw new DOMException(`'${name}' is a file.`, "TypeMismatchError");
    if (!options.create) throw notFound(name);
    const created = new FakeDirectoryHandle(name, this.fileSystem, this);
    this.entries.set(name, created);
    this.fileSystem.made.push(`${created.path}/`);
    return created;
  }

  async getFileHandle(name: string, options: { create?: boolean } = {}): Promise<FakeFileHandle> {
    await this.fileSystem.reach("getFileHandle");
    checkName(name);
    this.checkAttached();
    const entry = this.entries.get(name);
    if (entry instanceof FakeFileHandle) return entry;
    if (entry !== undefined) throw new DOMException(`'${name}' is a folder.`, "TypeMismatchError");
    if (!options.create) throw notFound(name);
    const created = new FakeFileHandle(name, this.fileSystem, this);
    this.entries.set(name, created);
    this.fileSystem.made.push(created.path);
    return created;
  }

  async removeEntry(name: string, options: { recursive?: boolean } = {}): Promise<void> {
    await this.fileSystem.reach("removeEntry");
    checkName(name);
    this.checkAttached();
    const entry = this.entries.get(name);
    if (entry === undefined) throw notFound(name);
    if (entry instanceof FakeDirectoryHandle && entry.entries.size > 0 && !options.recursive) {
      throw new DOMException(`'${name}' is not empty.`, "InvalidModificationError");
    }
    this.entries.delete(name);
  }
}

/** An origin private file system held in memory. */
export class FakeOpfs {
  readonly root: FakeDirectoryHandle = new FakeDirectoryHandle("", this, null);
  readonly gates: Readonly<Record<FileSystemCall, Gate>> = {
    getDirectoryHandle: new Gate(),
    getFileHandle: new Gate(),
    removeEntry: new Gate(),
    getFile: new Gate(),
    createWritable: new Gate(),
    write: new Gate(),
    close: new Gate(),
  };
  /** The error that each kind of call fails with, after its gate, when a test chooses one. */
  readonly failures: Partial<Record<FileSystemCall, Error>> = {};
  /** The path of each folder, followed by `/`, and of each file made, in the order made. */
  readonly made: string[] = [];
  /** Called with each file that `getFile` gives, and its path. */
  onGetFile: ((file: File, path: string) => void) | null = null;

  /** Let a call go on: once its gate lets it go, unless it fails with the error chosen for it. */
  async reach(call: FileSystemCall): Promise<void> {
    await this.gates[call].pass();
    const failure = this.failures[call];
    if (failure !== undefined) throw failure;
  }

  /** The `navigator.storage` of a browser whose origin has this file system. */
  storage(): { getDirectory: () => Promise<FakeDirectoryHandle> } {
    return { getDirectory: () => Promise.resolve(this.root) };
  }

  /** The paths of every file, and of every folder followed by `/`, in order. */
  paths(): string[] {
    const paths: string[] = [];
    const walk = (folder: FakeDirectoryHandle) => {
      for (const entry of folder.entries.values()) {
        if (entry instanceof FakeDirectoryHandle) {
          paths.push(`${entry.path}/`);
          walk(entry);
        } else {
          paths.push(entry.path);
        }
      }
    };
    walk(this.root);
    return paths.sort();
  }

  /** The bytes of the file at a path, or undefined when there is none. */
  fileAt(path: string): Uint8Array | undefined {
    let folder: FakeDirectoryHandle = this.root;
    const names = path.split("/");
    for (const name of names.slice(0, -1)) {
      const entry = folder.entries.get(name);
      if (!(entry instanceof FakeDirectoryHandle)) return undefined;
      folder = entry;
    }
    const file = folder.entries.get(names[names.length - 1]);
    return file instanceof FakeFileHandle ? file.bytes : undefined;
  }
}
