/**
 * The English catalog split (scripts/lib/enCatalogSplit.mjs) and its bundle gate
 * (scripts/check-en-catalog-split.mjs): which keys a literal keeps in the first
 * load, how the rest is cut, which lazy factories wait for the rest, and that
 * the gate names a first-load chunk that asks for a left-out key.
 */
import { describe, it, expect, afterEach } from 'vitest'
import { mkdtempSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import path from 'node:path'

import {
  enCatalogSplitPlugin,
  firstLoadKeyFilter,
  flattenCatalog,
  pickCatalog,
  restKeyIndex,
  reachesRestKey,
  restKeysNamed,
  scanFirstLoad,
  wrapForEnglishRest,
} from '../../scripts/lib/enCatalogSplit.mjs'

const CATALOG = {
  app: { close: 'Close', open: 'Open' },
  pages: {
    chat: { send: 'Send', items_one: '{{count}} item', items_other: '{{count}} items' },
    settings: { title: 'Settings', theme: { dark: 'Dark', light: 'Light' } },
    tabs: { a: 'A', b: 'B' },
  },
}

describe('firstLoadKeyFilter', () => {
  const keep = firstLoadKeyFilter(
    new Set(['app.close', 'pages.chat.items', 'pages.settings.theme', 'pages']),
    new Set(['pages.tabs.', 'no-dot']),
  )
  const kept = [...flattenCatalog(CATALOG).keys()].filter(keep).sort()

  it('keeps a named key, the plural forms of a named base, a named branch and a template head', () => {
    expect(kept).toEqual([
      'app.close',
      'pages.chat.items_one',
      'pages.chat.items_other',
      'pages.settings.theme.dark',
      'pages.settings.theme.light',
      'pages.tabs.a',
      'pages.tabs.b',
    ])
  })

  it('does not take a whole namespace for a one-word literal', () => {
    // 'pages' is a route name in this app far more often than a catalog branch.
    expect(kept).not.toContain('pages.chat.send')
    expect(kept).not.toContain('pages.settings.title')
  })
})

describe('pickCatalog', () => {
  it('cuts the nested catalog to the kept leaves and drops empty branches', () => {
    expect(pickCatalog(CATALOG, (k: string) => k.startsWith('pages.settings.theme'))).toEqual({
      pages: { settings: { theme: { dark: 'Dark', light: 'Light' } } },
    })
  })

  it('splits into two parts that hold every leaf exactly once', () => {
    const keep = (k: string) => k.startsWith('app.')
    const first = flattenCatalog(pickCatalog(CATALOG, keep))
    const rest = flattenCatalog(pickCatalog(CATALOG, (k: string) => !keep(k)))
    expect([...first.keys(), ...rest.keys()].sort()).toEqual([...flattenCatalog(CATALOG).keys()].sort())
  })
})

let dir: string | null = null
afterEach(() => {
  if (dir) rmSync(dir, { recursive: true, force: true })
  dir = null
})

type Hooks = {
  configResolved: (c: { command: string; mode: string }) => void
  buildStart: (this: { error: (m: string) => never }) => void
  load: (id: string) => string | null
  transform: (code: string, id: string) => { code: string } | null
}

/** A website tree whose first load (main.tsx + 100 leaves) names `app.close` only. */
function buildSplitFixture(): { src: string; plugin: Hooks } {
  dir = mkdtempSync(path.join(tmpdir(), 'en-split-plugin-'))
  const src = path.join(dir, 'src')
  mkdirSync(path.join(src, 'i18n', 'locales'), { recursive: true })
  mkdirSync(path.join(src, 'leaf'), { recursive: true })
  const leaves = Array.from({ length: 100 }, (_, i) => `l${i}`)
  for (const l of leaves) writeFileSync(path.join(src, 'leaf', `${l}.ts`), `export const ${l} = 1\n`)
  writeFileSync(path.join(src, 'main.tsx'), [
    ...leaves.map((l) => `import { ${l} } from './leaf/${l}'`),
    "export const label = t('app.close')",
  ].join('\n'))
  writeFileSync(path.join(src, 'i18n', 'locales', 'en.json'), JSON.stringify({ app: { close: 'Close' }, pages: { chat: { send: 'Send' } } }))
  writeFileSync(path.join(src, 'i18n', 'locales', 'en.manual.json'), JSON.stringify({ app: { open: 'Open' } }))
  const plugin = enCatalogSplitPlugin({ root: dir }) as unknown as Hooks
  plugin.configResolved({ command: 'build', mode: 'production' })
  plugin.buildStart.call({ error: (m: string) => { throw new Error(m) } })
  return { src, plugin }
}

const HELPER = '"/src/i18n/enRest.ts"'

const IMPORT_LINE = 'import { withEnglishRest as __kcWithEnglishRest, withEnglishRestFactory as __kcWithEnglishRestFactory } '
  + `from ${HELPER};`

describe('wrapForEnglishRest', () => {
  it('wraps the body of each lazy, lazyRetry, lazyPage and React.lazy factory that imports', () => {
    const code = [
      "const A = lazy(() => import('./A'))",
      "const B = lazyRetry(() => import('./B').then((m) => ({ default: m.B })), 'B')",
      "const C = lazyPage(() => import('./C'))",
      "const D = React.lazy(() => import('./D'))",
    ].join('\n')
    expect(wrapForEnglishRest(code, 'x.tsx', '/src/i18n/enRest.ts')).toBe([
      IMPORT_LINE,
      "const A = lazy(() => __kcWithEnglishRest(import('./A')))",
      // The `.then` stays on the import(), the shape the bundler tree-shakes by.
      "const B = lazyRetry(() => __kcWithEnglishRest(import('./B').then((m) => ({ default: m.B }))), 'B')",
      "const C = lazyPage(() => __kcWithEnglishRest(import('./C')))",
      "const D = React.lazy(() => __kcWithEnglishRest(import('./D')))",
    ].join('\n'))
  })

  it('wraps any other lazy factory whole: a reference, a call, a block body', () => {
    const code = [
      'const E = lazy(loadPlayer)',
      "const F = lazyRetry<P>(loadTerminalModule, { title: () => t('x.y') })",
      'const G = lazy(() => { note(); return load() })',
    ].join('\n')
    expect(wrapForEnglishRest(code, 'x.tsx', '/src/i18n/enRest.ts')).toBe([
      IMPORT_LINE,
      'const E = lazy(__kcWithEnglishRestFactory(loadPlayer))',
      "const F = lazyRetry<P>(__kcWithEnglishRestFactory(loadTerminalModule), { title: () => t('x.y') })",
      'const G = lazy(__kcWithEnglishRestFactory(() => { note(); return load() }))',
    ].join('\n'))
  })

  it('wraps another import() only when its module needs the rest', () => {
    const code = [
      "const m = import('./CliPanel').then((x) => (loaded = x))",
      "idle(() => import('./warm'))",
      "const k = z.lazy(() => schema)",
    ].join('\n')
    const needsRest = (spec: string) => spec === './CliPanel'
    expect(wrapForEnglishRest(code, 'x.ts', '/src/i18n/enRest.ts', needsRest)).toBe([
      IMPORT_LINE,
      "const m = __kcWithEnglishRest(import('./CliPanel')).then((x) => (loaded = x))",
      "idle(() => import('./warm'))",
      // Only React's lazy: another library's `lazy` is left alone.
      "const k = z.lazy(() => schema)",
    ].join('\n'))
    expect(wrapForEnglishRest("idle(() => import('./warm'))\n", 'x.ts', '/h.ts', needsRest)).toBeNull()
  })
})

describe('reachesRestKey', () => {
  it('follows static imports to a module naming a left-out key, stopping at the first load', () => {
    dir = mkdtempSync(path.join(tmpdir(), 'en-split-reach-'))
    const src = path.join(dir, 'src')
    mkdirSync(src, { recursive: true })
    const file = (name: string, text: string) => { writeFileSync(path.join(src, name), text); return path.join(src, name) }
    const panel = file('Panel.tsx', "import { copy } from './copyLabel'\nexport const P = () => copy\n")
    file('copyLabel.ts', "export const copy = t('pages.chat.send')\n")
    const quiet = file('Quiet.ts', "import { top } from './Top'\nexport const q = top\n")
    const top = file('Top.ts', "export const top = 'pages.chat.send'\n")
    const opts = () => ({ srcDir: src, firstLoad: new Set([top]), index: restKeyIndex(['pages.chat.send']), cache: new Map() })
    expect(reachesRestKey(panel, opts())).toBe(true)
    // Top is first-load code, so what it names is in the first load already.
    expect(reachesRestKey(quiet, opts())).toBe(false)
  })
})

describe('enCatalogSplitPlugin', () => {
  it('serves the first-load keys from the JSON files and the rest from the virtual module', () => {
    const { src, plugin } = buildSplitFixture()
    const posix = (p: string) => p.split(path.sep).join('/')
    expect(JSON.parse(plugin.load(posix(path.join(src, 'i18n', 'locales', 'en.json')))!)).toEqual({ app: { close: 'Close' } })
    expect(JSON.parse(plugin.load(posix(path.join(src, 'i18n', 'locales', 'en.manual.json')))!)).toEqual({})
    expect(plugin.load('\0virtual:kirocrew-en-rest')).toBe(
      `export default ${JSON.stringify({ app: { open: 'Open' }, pages: { chat: { send: 'Send' } } })}\n`,
    )
  })

  it('wraps lazy code in app code only, not in the i18n runtime or a library', () => {
    const { src, plugin } = buildSplitFixture()
    const id = (rel: string) => path.join(src, rel).split(path.sep).join('/')
    const code = "const P = lazy(() => import('./P'))\n"
    expect(plugin.transform(code, id('pages/Chat.tsx'))?.code).toContain('__kcWithEnglishRest(import(')
    // A loader whose module names a left-out key is wrapped; one whose module does not, is not.
    writeFileSync(path.join(src, 'Panel.tsx'), "export const P = () => t('pages.chat.send')\n")
    writeFileSync(path.join(src, 'Quiet.tsx'), "export const Q = () => t('app.close')\n")
    expect(plugin.transform("load(import('./Panel'))\n", id('host.ts'))?.code).toContain("__kcWithEnglishRest(import('./Panel'))")
    expect(plugin.transform("load(import('./Quiet'))\n", id('host.ts'))).toBeNull()
    expect(plugin.transform(code, id('i18n/x.ts'))).toBeNull()
    expect(plugin.transform(code, `${id('')}../node_modules/x/index.js`)).toBeNull()
  })

  it('splits and wraps nothing outside a build', () => {
    dir = mkdtempSync(path.join(tmpdir(), 'en-split-serve-'))
    const plugin = enCatalogSplitPlugin({ root: dir }) as unknown as Hooks
    plugin.configResolved({ command: 'serve', mode: 'development' })
    plugin.buildStart.call({ error: (m: string) => { throw new Error(m) } })
    expect(plugin.load('\0virtual:kirocrew-en-rest')).toBe('export default {}\n')
    expect(plugin.transform("const P = lazy(() => import('./P'))\n", path.join(dir, 'src', 'a.ts'))).toBeNull()
  })
})

describe('scanFirstLoad', () => {
  it('follows static and re-export edges, not import() or type-only ones', () => {
    dir = mkdtempSync(path.join(tmpdir(), 'en-split-'))
    const src = path.join(dir, 'src')
    mkdirSync(path.join(src, 'lib'), { recursive: true })
    writeFileSync(path.join(src, 'main.tsx'), [
      "import { a } from './lib/a'",
      "import type { T } from './lib/typeOnly'",
      "export { b } from '@/lib/b'",
      "const Lazy = () => import('./lib/lazy')",
      "export const x = <div title={t('app.close')}>{`pages.tabs.${a}`}</div>",
    ].join('\n'))
    writeFileSync(path.join(src, 'lib', 'a.ts'), "export const a = 'pages.chat.items'\n")
    writeFileSync(path.join(src, 'lib', 'b.ts'), "export const b = 'from.b'\n")
    writeFileSync(path.join(src, 'lib', 'typeOnly.ts'), "export type T = 'from.type'\n")
    writeFileSync(path.join(src, 'lib', 'lazy.ts'), "export const l = 'from.lazy'\n")

    const scan = scanFirstLoad({ entry: path.join(src, 'main.tsx'), srcDir: src })
    expect([...scan.files].map((f) => path.relative(src, f)).sort()).toEqual(
      ['lib/a.ts', 'lib/b.ts', 'main.tsx'].map((p) => p.split('/').join(path.sep)),
    )
    expect(scan.literals.has('app.close')).toBe(true)
    expect(scan.literals.has('pages.chat.items')).toBe(true)
    expect(scan.literals.has('from.b')).toBe(true)
    expect(scan.literals.has('from.lazy')).toBe(false)
    expect(scan.literals.has('from.type')).toBe(false)
    expect([...scan.templateHeads]).toContain('pages.tabs.')
  })
})

describe('restKeysNamed (the gate and the bundle check)', () => {
  const index = restKeyIndex(['pages.chat.send', 'pages.chat.items_one', 'pages.chat.items_other', 'pages.settings.title'])

  it('names a left-out key code asks for, by key, plural base, branch or template head', () => {
    const chunk = 'a("pages.chat.send");b(`pages.chat.items`);c(\'pages.chat\');d(`pages.settings.${x}`)'
    expect(restKeysNamed(chunk, index)).toEqual([
      'pages.chat (pages.chat.send)',
      'pages.chat.items (pages.chat.items_one)',
      'pages.chat.send (pages.chat.send)',
      'pages.settings.${...} (pages.settings.title)',
    ])
  })

  it('passes a chunk that names only first-load keys and other dotted strings', () => {
    expect(restKeysNamed('a("app.close");b("assets/x.js");c("Node.js");d("pages")', index)).toEqual([])
  })
})

describe('a second HTML entry', () => {
  // The walk starts at src/main.tsx only, so the portal entry's own keys are in
  // the rest, and its pages are static imports no lazy wrapper waits on. Its
  // first paint must wait for the rest itself, or a build shows bare keys.
  it('the Kiro Crew Server portal loads the English rest before it renders', () => {
    const main = readFileSync(path.join(__dirname, '..', 'kiroCrewServer', 'main.tsx'), 'utf8')
    expect(main).toMatch(/import \{ loadEnglishRest \} from '\.\.\/i18n\/enRest'/)
    expect(main).toMatch(/const catalogReady = Promise\.all\(\[[\s\S]*loadEnglishRest\(\),[\s\S]*\]\)/)
    expect(main).toMatch(/catalogReady\.then\(/)
  })
})
