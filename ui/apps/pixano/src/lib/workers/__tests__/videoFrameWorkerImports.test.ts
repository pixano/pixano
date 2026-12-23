/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { existsSync, readFileSync, statSync } from "node:fs";
import { dirname, relative, resolve, sep } from "node:path";
import { fileURLToPath } from "node:url";
import ts from "typescript";
import { describe, expect, it } from "vitest";

// The frame worker runs in a thread of its own, with no DOM: a store that it imported would be a
// copy of its own, not the page's, and a Svelte module needs the page. What it loads, from module to
// module, stays clear of the stores, of Svelte, and of the page's modules that hold them: the
// loader of still images, the video operations, the session of the ranges and the palettes.

/** The folder of the app's sources, from which the aliases of `vitest.config.ts` start. */
const SOURCES = fileURLToPath(new URL("../../../", import.meta.url));
const ALIASES: ReadonlyArray<readonly [string, string]> = [
  ["$lib", "lib"],
  ["$components", "components"],
];
const WORKER = "lib/workers/videoFrameWorker.ts";

/** What the worker must not load: a module of the app, by its path from `src/`, or a package. */
const FORBIDDEN_MODULES: ReadonlyArray<readonly [RegExp, string]> = [
  [/^lib\/stores\//, "a store"],
  [/\.svelte(\.ts)?$/, "a Svelte module"],
  [/^lib\/utils\/imageLoadUtils\.ts$/, "the loader of still images"],
  [/^lib\/utils\/videoOperations\.ts$/, "the video operations of the page"],
  [/^lib\/valueImages\/valueDisplaySession\.ts$/, "the session of the ranges"],
  [/^lib\/coloring\//, "the palettes of the page"],
];
const FORBIDDEN_PACKAGES: ReadonlyArray<readonly [RegExp, string]> = [[/^svelte(\/|$)/, "Svelte"]];

/**
 * The modules that a module loads when it runs: what it imports, its side-effect imports, what it
 * exports from another module and what it imports as it runs, but not what it imports or exports
 * for their types (`import type`, `export type`). An import of types alone written
 * `import { type A }` still loads its module: `verbatimModuleSyntax`, which the app sets, keeps it
 * as `import {}`.
 */
function loadedSpecifiers(file: string, code: string): string[] {
  const source = ts.createSourceFile(file, code, ts.ScriptTarget.Latest, false, ts.ScriptKind.TS);
  const specifiers: string[] = [];
  const visit = (node: ts.Node) => {
    if (ts.isImportDeclaration(node)) {
      if (!node.importClause?.isTypeOnly && ts.isStringLiteral(node.moduleSpecifier)) {
        specifiers.push(node.moduleSpecifier.text);
      }
    } else if (ts.isExportDeclaration(node)) {
      if (!node.isTypeOnly && node.moduleSpecifier && ts.isStringLiteral(node.moduleSpecifier)) {
        specifiers.push(node.moduleSpecifier.text);
      }
    } else if (ts.isCallExpression(node) && node.expression.kind === ts.SyntaxKind.ImportKeyword) {
      const [specifier] = node.arguments;
      if (specifier !== undefined && ts.isStringLiteralLike(specifier)) {
        specifiers.push(specifier.text);
      }
    }
    ts.forEachChild(node, visit);
  };
  visit(source);
  return specifiers;
}

/** The path of a module from `src/`, with `/` between its folders. */
function pathOf(file: string): string {
  return relative(SOURCES, file).split(sep).join("/");
}

/** The file of a module of the app, as vitest resolves it, or null for a package. */
function fileOf(specifier: string, importer: string): string | null {
  const [path] = specifier.split("?");
  let base: string | null = null;
  if (path.startsWith(".")) base = resolve(dirname(importer), path);
  for (const [alias, folder] of ALIASES) {
    if (path === alias || path.startsWith(`${alias}/`)) {
      base = resolve(SOURCES, folder + path.slice(alias.length));
    }
  }
  if (base === null) return null;
  for (const file of [base, `${base}.ts`, `${base}/index.ts`, `${base}.js`]) {
    if (existsSync(file) && statSync(file).isFile()) return file;
  }
  throw new Error(`'${specifier}', which ${pathOf(importer)} imports, is no file`);
}

/** What loads a module, from its entry: the chain of the modules that import one another. */
function chainTo(file: string, importers: ReadonlyMap<string, string | null>): string {
  const chain = [pathOf(file)];
  for (let at = importers.get(file); at; at = importers.get(at)) chain.unshift(pathOf(at));
  return chain.join(" -> ");
}

/**
 * What a module loads, from module to module, and what of it is forbidden, by the chain that loads
 * it: a forbidden module is not walked further.
 */
function walkFrom(entry: string) {
  const start = resolve(SOURCES, entry);
  const importers = new Map<string, string | null>([[start, null]]);
  const forbidden: string[] = [];
  const pending = [start];
  while (pending.length > 0) {
    const file = pending.pop();
    const reasons = FORBIDDEN_MODULES.filter(([pattern]) => pattern.test(pathOf(file)));
    if (file !== start && reasons.length > 0) {
      forbidden.push(`${chainTo(file, importers)}: ${reasons.map(([, why]) => why).join(", ")}`);
      continue;
    }
    for (const specifier of loadedSpecifiers(file, readFileSync(file, "utf8"))) {
      const imported = fileOf(specifier, file);
      if (imported === null) {
        const packages = FORBIDDEN_PACKAGES.filter(([pattern]) => pattern.test(specifier));
        for (const [, why] of packages) {
          forbidden.push(`${chainTo(file, importers)} -> ${specifier}: ${why}`);
        }
      } else if (!importers.has(imported)) {
        importers.set(imported, file);
        pending.push(imported);
      }
    }
  }
  return { modules: [...importers.keys()].map(pathOf), forbidden };
}

describe("the frame worker's imports", () => {
  it("load no store, no Svelte module and none of the page's modules that hold them", () => {
    const { modules, forbidden } = walkFrom(WORKER);
    expect(modules).toContain("lib/api/viewsApi.ts");
    expect(forbidden).toEqual([]);
  });

  it("are walked far enough to find a store where a module loads one", () => {
    // The video operations of the page load the stores: the walk of their imports finds them.
    const { forbidden } = walkFrom("lib/utils/videoOperations.ts");
    expect(forbidden).toContainEqual(
      expect.stringMatching(/\.svelte\.ts: a store, a Svelte module$/),
    );
  });

  it("tell what a module loads when it runs from what it imports for its types", () => {
    const code = [
      'import type { A } from "./typesOnly";',
      'import type B from "./defaultType";',
      'import { type C } from "./inlineTypes";',
      'import { d, type E } from "./mixed";',
      'import "./sideEffect";',
      'export type { F } from "./exportedTypes";',
      'export { g } from "./exported";',
      'export * from "./everything";',
      'export const later = () => import("./later");',
    ].join("\n");
    expect(loadedSpecifiers("module.ts", code)).toEqual([
      "./inlineTypes",
      "./mixed",
      "./sideEffect",
      "./exported",
      "./everything",
      "./later",
    ]);
  });
});
