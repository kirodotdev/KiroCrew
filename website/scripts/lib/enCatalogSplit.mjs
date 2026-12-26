/**
 * The English catalog ships in two parts: the keys the first load names, and the rest.
 *
 * English is the fallback for every language, so the whole catalog (~1.3 MB of
 * the ~8.4 MB first load) sat in the `first-load-shared` chunk, though the first
 * screen names well under half of its keys. In a build this plugin:
 *
 *  1. walks the static import graph from `src/main.tsx` (the modules
 *     `dist/index.html` modulepreloads, and some more; `import()` edges are not
 *     followed) and collects every string literal in it;
 *  2. keeps in `en.json` / `en.manual.json` only the keys one of those literals
 *     names (`firstLoadKeyFilter` says how a literal names a key);
 *  3. serves every other key as `virtual:kirocrew-en-rest` (the `en-rest` chunk);
 *  4. makes lazy code under `src/` (outside `src/i18n/`) settle only once the rest
 *     is registered (`withEnglishRest`, src/i18n/enRest.ts): every lazy component
 *     factory (`lazy`, `lazyRetry`, `lazyPage`, `React.lazy`), and every other
 *     `import()` whose module, or a module it imports, names a left-out key (a
 *     loader that renders what it loads without a lazy component). So nothing
 *     lazy renders a bare key, whatever language is active.
 *
 * Step 4 wraps a factory's returned expression, and an `import()` itself only
 * where it must: `import('./X').then((m) => …)` is the shape the bundler reads
 * to drop a lazy module's unused exports, and wrapping every `import()` hides
 * it (lazy chunks merge and grow). A top-level `await` gate is no better: any
 * top-level `await` in the graph makes the bundler emit a facade chunk per lazy
 * entry, one more request per lazy load.
 *
 * Over-counting is safe (a key stays in the first load) and under-counting is
 * not, so the walk errs wide: a type-only named import still counts as an edge,
 * and any literal counts, whether or not it reaches `t()`. Keys are never
 * assembled at runtime (`dynamicKeys.test.ts`), which is what makes a literal
 * scan sound. `scripts/check-en-catalog-split.mjs` re-checks the result against
 * the chunks the build emitted.
 *
 * Outside a build (dev server, vitest) nothing is split or wrapped: the JSON
 * files load whole and the rest module is empty.
 */
import { existsSync, readFileSync, statSync } from 'node:fs'
import path from 'node:path'
import ts from 'typescript'

export const EN_REST_ID = 'virtual:kirocrew-en-rest'
const RESOLVED_REST_ID = '\0' + EN_REST_ID
/** The calls whose first argument is a lazy component factory. */
const LAZY_FACTORY_CALLS = new Set(['lazy', 'lazyRetry', 'lazyPage'])
/** Asset written in analyze mode for the bundle check: the keys left out of the first load. */
export const SPLIT_REPORT_FILE = 'en-catalog-split.json'

const SOURCE_EXT = ['.ts', '.tsx', '.js', '.jsx', '.mjs']
const RESOLVE_EXT = [...SOURCE_EXT, '.json']

/** Leaf key paths of a nested catalog, `a.b.c` -> value. */
export function flattenCatalog(obj, prefix = '', out = new Map()) {
  for (const [key, value] of Object.entries(obj)) {
    const p = prefix ? `${prefix}.${key}` : key
    if (value !== null && typeof value === 'object' && !Array.isArray(value)) flattenCatalog(value, p, out)
    else out.set(p, value)
  }
  return out
}

/** The nested catalog holding only the leaves `keep` accepts; empty branches are dropped. */
export function pickCatalog(obj, keep, prefix = '') {
  const out = {}
  for (const [key, value] of Object.entries(obj)) {
    const p = prefix ? `${prefix}.${key}` : key
    if (value !== null && typeof value === 'object' && !Array.isArray(value)) {
      const sub = pickCatalog(value, keep, p)
      if (Object.keys(sub).length > 0) out[key] = sub
    } else if (keep(p)) {
      out[key] = value
    }
  }
  return out
}

/**
 * Whether a leaf key is named by the first load, given its literals and
 * template-literal heads.
 *
 * A literal names a key when it is the key, the key's base before a `_suffix`
 * of the last segment (plural `_one` / `_other`, ordinal, context), a branch
 * above it at least two segments deep (`returnObjects`), or a template head it
 * starts with.
 */
export function firstLoadKeyFilter(literals, templateHeads) {
  const heads = [...templateHeads].filter((h) => h.includes('.'))
  return (key) => {
    if (literals.has(key)) return true
    const dot = key.lastIndexOf('.')
    const last = key.slice(dot + 1)
    for (let i = last.indexOf('_'); i > 0; i = last.indexOf('_', i + 1)) {
      if (literals.has(key.slice(0, dot + 1 + i))) return true
    }
    // From the second segment on: one-word literals ('pages', 'apps', 'settings')
    // are route and folder names far more often than catalog branches.
    for (let i = key.indexOf('.', key.indexOf('.') + 1); i > 0; i = key.indexOf('.', i + 1)) {
      if (literals.has(key.slice(0, i))) return true
    }
    return heads.some((h) => key.startsWith(h))
  }
}

function resolveSource(spec, fromFile, srcDir) {
  const bare = spec.split('?')[0]
  let base
  if (bare.startsWith('@/')) base = path.join(srcDir, bare.slice(2))
  else if (bare.startsWith('.')) base = path.resolve(path.dirname(fromFile), bare)
  else return null
  const candidates = [base, ...RESOLVE_EXT.map((e) => base + e), ...RESOLVE_EXT.map((e) => path.join(base, 'index' + e))]
  return candidates.find((c) => existsSync(c) && statSync(c).isFile()) ?? null
}

/**
 * One source file's string literals, template heads and static import targets
 * (`import()` edges and type-only imports excluded). Cached per `cache`.
 */
function readModule(file, srcDir, cache) {
  let mod = cache.get(file)
  if (mod) return mod
  mod = { literals: [], templateHeads: [], deps: [] }
  cache.set(file, mod)
  if (!SOURCE_EXT.includes(path.extname(file))) return mod
  const kind = file.endsWith('x') ? ts.ScriptKind.TSX : ts.ScriptKind.TS
  const sf = ts.createSourceFile(file, readFileSync(file, 'utf8'), ts.ScriptTarget.Latest, false, kind)
  const visit = (node) => {
    if (ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node)) mod.literals.push(node.text)
    else if (ts.isTemplateHead(node)) mod.templateHeads.push(node.text)
    if ((ts.isImportDeclaration(node) || ts.isExportDeclaration(node)) && node.moduleSpecifier
      && ts.isStringLiteral(node.moduleSpecifier)) {
      const typeOnly = ts.isImportDeclaration(node) ? node.importClause?.isTypeOnly : node.isTypeOnly
      if (!typeOnly) {
        const target = resolveSource(node.moduleSpecifier.text, file, srcDir)
        if (target) mod.deps.push(target)
      }
    }
    ts.forEachChild(node, visit)
  }
  visit(sf)
  return mod
}

/**
 * The source files the entry reaches through static imports, and every string
 * literal and template head they hold.
 */
export function scanFirstLoad({ entry, srcDir, cache = new Map() }) {
  const files = new Set()
  const literals = new Set()
  const templateHeads = new Set()
  const stack = [entry]
  while (stack.length > 0) {
    const file = stack.pop()
    if (files.has(file)) continue
    files.add(file)
    const mod = readModule(file, srcDir, cache)
    for (const l of mod.literals) literals.add(l)
    for (const h of mod.templateHeads) templateHeads.add(h)
    stack.push(...mod.deps)
  }
  return { files, literals, templateHeads }
}

/**
 * Whether loading `file` runs code that names a left-out key: `file` or a module
 * it reaches through static imports, stopping at first-load modules (every key
 * they name is in the first load).
 */
export function reachesRestKey(file, { srcDir, firstLoad, index, cache, memo = new Map() }) {
  const stack = [file]
  const seen = new Set()
  while (stack.length > 0) {
    const f = stack.pop()
    if (seen.has(f) || firstLoad.has(f)) continue
    seen.add(f)
    const known = memo.get(f)
    if (known === true) return true
    if (known === false) continue
    const mod = readModule(f, srcDir, cache)
    if (mod.literals.some((l) => index.has(l)) || mod.templateHeads.some((h) => index.has(h))) {
      memo.set(file, true)
      return true
    }
    stack.push(...mod.deps)
  }
  // Everything reachable from a file seen here was seen too, and none names a key.
  for (const f of seen) memo.set(f, false)
  return false
}

/** A quoted dotted string, and a template head ending in `.` before `${`. */
const QUOTED_KEY = /(["'`])([A-Za-z][\w-]*(?:\.[\w-]+)+)\1/g
const TEMPLATE_HEAD = /`([A-Za-z][\w-]*(?:\.[\w-]+)*\.)\$\{/g

/**
 * Every string that names one of `restKeys` by the rules `firstLoadKeyFilter`
 * keeps a key by (the key, its base before a `_suffix`, a branch two or more
 * segments deep), mapped to one key it names.
 */
export function restKeyIndex(restKeys) {
  const named = new Map()
  for (const key of restKeys) {
    named.set(key, key)
    const dot = key.lastIndexOf('.')
    const last = key.slice(dot + 1)
    for (let i = last.indexOf('_'); i > 0; i = last.indexOf('_', i + 1)) {
      if (!named.has(key.slice(0, dot + 1 + i))) named.set(key.slice(0, dot + 1 + i), key)
    }
    for (let i = key.indexOf('.', key.indexOf('.') + 1); i > 0; i = key.indexOf('.', i + 1)) {
      if (!named.has(key.slice(0, i))) named.set(key.slice(0, i), key)
    }
    // Template heads keep every key they start: `pages.` names all of pages.*.
    for (let i = key.indexOf('.'); i > 0; i = key.indexOf('.', i + 1)) {
      if (!named.has(key.slice(0, i + 1))) named.set(key.slice(0, i + 1), key)
    }
  }
  return named
}

/** The left-out keys `code` names, each as `<string> (<a key it names>)`, sorted. */
export function restKeysNamed(code, index) {
  const found = new Set()
  for (const m of code.matchAll(QUOTED_KEY)) {
    if (index.has(m[2])) found.add(`${m[2]} (${index.get(m[2])})`)
  }
  for (const m of code.matchAll(TEMPLATE_HEAD)) {
    if (index.has(m[1])) found.add(`${m[1]}\${...} (${index.get(m[1])})`)
  }
  return [...found].sort()
}

const isImportCall = (n) => ts.isCallExpression(n) && n.expression.kind === ts.SyntaxKind.ImportKeyword

/**
 * Make `code` load the English rest before any lazy code it starts can render:
 *
 *  - a lazy component factory, the first argument of a call in
 *    `LAZY_FACTORY_CALLS` (or `React.lazy`): an arrow `() => BODY` holding an
 *    `import()` becomes `() => __kcWithEnglishRest(BODY)`, any other factory F
 *    becomes `__kcWithEnglishRestFactory(F)`;
 *  - any other `import('<spec>')` for which `needsRest(spec)` holds (a module
 *    that renders what it loads without a lazy component) becomes
 *    `__kcWithEnglishRest(import('<spec>'))`.
 *
 * `null` when nothing is wrapped.
 */
export function wrapForEnglishRest(code, fileName, helperSpecifier, needsRest = () => false) {
  const sf = ts.createSourceFile(fileName, code, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX)
  const holdsImport = (node) => {
    let found = false
    const visit = (n) => {
      if (found) return
      if (isImportCall(n)) found = true
      else ts.forEachChild(n, visit)
    }
    visit(node)
    return found
  }
  /** [start, end, before, after], never overlapping. */
  const edits = []
  const visit = (node) => {
    if (ts.isCallExpression(node) && node.arguments.length > 0) {
      const callee = node.expression
      const name = ts.isIdentifier(callee) ? callee.text
        : ts.isPropertyAccessExpression(callee) && ts.isIdentifier(callee.expression) && callee.expression.text === 'React'
          ? callee.name.text : null
      if (name && LAZY_FACTORY_CALLS.has(name)) {
        const factory = node.arguments[0]
        // An expression body keeps `import(...).then((m) => …)` as written: the
        // bundler reads that shape to drop the lazy module's unused exports.
        if (ts.isArrowFunction(factory) && !ts.isBlock(factory.body) && holdsImport(factory.body)) {
          edits.push([factory.body.getStart(sf), factory.body.getEnd(), '__kcWithEnglishRest(', ')'])
        } else {
          edits.push([factory.getStart(sf), factory.getEnd(), '__kcWithEnglishRestFactory(', ')'])
        }
        // Whatever the factory itself imports is covered by its wrap.
        for (const arg of node.arguments.slice(1)) visit(arg)
        visit(callee)
        return
      }
    }
    if (isImportCall(node) && node.arguments.length > 0 && ts.isStringLiteralLike(node.arguments[0])
      && needsRest(node.arguments[0].text)) {
      edits.push([node.getStart(sf), node.getEnd(), '__kcWithEnglishRest(', ')'])
      return
    }
    ts.forEachChild(node, visit)
  }
  visit(sf)
  if (edits.length === 0) return null
  let out = code
  // From the end, so earlier offsets stay valid.
  for (const [start, end, before, after] of edits.sort((a, b) => b[0] - a[0])) {
    out = `${out.slice(0, start)}${before}${out.slice(start, end)}${after}${out.slice(end)}`
  }
  return 'import { withEnglishRest as __kcWithEnglishRest, withEnglishRestFactory as __kcWithEnglishRestFactory } '
    + `from ${JSON.stringify(helperSpecifier)};\n${out}`
}

/**
 * @param {object} opts
 * @param {string} opts.root  the website directory
 * @param {boolean} opts.disabled  keep English whole (an edition build adds first-load code this walk cannot see)
 */
export function enCatalogSplitPlugin({ root, disabled = false }) {
  const srcDir = path.join(root, 'src')
  // Module ids use forward slashes on every platform; compare against those.
  const posix = (p) => p.split(path.sep).join('/')
  const srcId = posix(srcDir) + '/'
  const localesId = posix(path.join(srcDir, 'i18n', 'locales'))
  const i18nId = posix(path.join(srcDir, 'i18n')) + '/'
  const helper = posix(path.join(srcDir, 'i18n', 'enRest.ts'))
  const localesDir = path.join(srcDir, 'i18n', 'locales')
  const parts = { 'en.json': null, 'en.manual.json': null }
  let rest = {}
  let restKeys = []
  /** What `reachesRestKey` needs, set by buildStart. */
  let reach = null
  let splitting = false
  let analyze = false

  return {
    name: 'kirocrew-en-catalog-split',
    // Listed after ui-auto-stamp and the React Compiler pass, which are `pre` too:
    // the stamp checks each file's exact source text, so it must see it unwrapped.
    enforce: 'pre',
    configResolved(config) {
      splitting = config.command === 'build' && !disabled
      analyze = config.mode === 'analyze'
    },
    buildStart() {
      if (!splitting) return
      const read = (name) => JSON.parse(readFileSync(path.join(localesDir, name), 'utf8'))
      const generated = read('en.json')
      const manual = read('en.manual.json')
      const cache = new Map()
      const { literals, templateHeads, files } = scanFirstLoad({ entry: path.join(srcDir, 'main.tsx'), srcDir, cache })
      if (files.size < 100) this.error(`the first-load walk from src/main.tsx found only ${files.size} files`)
      const eager = firstLoadKeyFilter(literals, templateHeads)
      parts['en.json'] = pickCatalog(generated, eager)
      parts['en.manual.json'] = pickCatalog(manual, eager)
      // Merged the way enCatalog.ts merges: en.manual.json wins a collision.
      rest = pickCatalog(mergeNested(generated, manual), (k) => !eager(k))
      restKeys = [...flattenCatalog(rest).keys()].sort()
      reach = { srcDir, firstLoad: files, index: restKeyIndex(restKeys), cache, memo: new Map() }
    },
    resolveId(id) {
      return id === EN_REST_ID ? RESOLVED_REST_ID : null
    },
    load(id) {
      if (id === RESOLVED_REST_ID) return `export default ${splitting ? JSON.stringify(rest) : '{}'}\n`
      if (!splitting) return null
      const file = id.split('?')[0]
      if (path.posix.dirname(file) !== localesId) return null
      const part = parts[path.posix.basename(file)]
      return part ? JSON.stringify(part) : null
    },
    transform(code, id) {
      if (!splitting || id.startsWith('\0') || id.includes('/node_modules/')) return null
      const file = id.split('?')[0]
      if (!file.startsWith(srcId) || file.startsWith(i18nId)) return null
      if (!SOURCE_EXT.includes(path.extname(file)) || !/import\(|lazy/.test(code)) return null
      const native = path.normalize(file)
      const needsRest = (spec) => {
        const target = resolveSource(spec, native, srcDir)
        return target !== null && reachesRestKey(target, reach)
      }
      const out = wrapForEnglishRest(code, file, helper, needsRest)
      return out === null ? null : { code: out, map: null }
    },
    generateBundle() {
      if (!splitting || !analyze) return
      this.emitFile({
        type: 'asset',
        fileName: SPLIT_REPORT_FILE,
        source: JSON.stringify({ version: 1, restKeys }),
      })
    },
  }
}

function mergeNested(a, b) {
  const out = { ...a }
  for (const [k, v] of Object.entries(b)) {
    out[k] = v !== null && typeof v === 'object' && out[k] !== null && typeof out[k] === 'object' ? mergeNested(out[k], v) : v
  }
  return out
}
