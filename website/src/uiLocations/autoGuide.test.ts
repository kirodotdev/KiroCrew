/**
 * Phase 4 of the live UI map: auto render-site ids, guide policy, auto plans
 * and the build-time `data-ui-auto` marker (`scripts/lib/ui-index.mjs`,
 * `scripts/lib/ui-auto-stamp.mjs`). Synthetic inputs pin each rule; one run of
 * the real generator pins the shipped shape (unique, stable ids, stamps only
 * on audited primitives) and, asked of the TypeScript compiler, that every
 * guidable placement's route really draws its control.
 */
import { afterAll, describe, expect, it } from 'vitest'
import { spawnSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import * as fs from 'node:fs'
import * as os from 'node:os'
import * as path from 'node:path'
import ts from 'typescript'

import {
  AUDITED_PRIMITIVES,
  autoSiteIds,
  autoSitePolicy,
  autoStampManifest,
  buildAutoArtifact,
  buildUiIndex,
  GUIDE_CAUTION_IDS,
  GUIDE_DENY_IDS,
  parseSource,
  scanCandidates,
  scanImports,
} from '../../scripts/lib/ui-index.mjs'
import { applyAutoStamps } from '../../scripts/lib/ui-auto-stamp.mjs'
import { UI_CONDITIONS, UI_REVEAL_STATES } from './conditions'

type AutoLoc = {
  id: string; guide_policy?: string; placements?: { requires: unknown[] }[]
  guide_plan?: { placements: { id: string; route: string | null; steps: { id: string; location: string }[] }[] }
}
type Artifact = { base_build_digest: string; build_digest: string; coverage: Record<string, unknown>; locations: AutoLoc[] }
type Cand = { page: string | null; pages?: string[]; tab: string | null; key: string; rel: string; pos: number }
const cand = (rel: string, pos: number, key = 'k.retry', page = 'page.schedule'): Cand => ({ page, tab: null, key, rel, pos })

describe('autoSiteIds', () => {
  it('names each site by parent, file stem and label key', () => {
    expect(autoSiteIds([cand('src/pages/SchedulePage.tsx', 5)])).toEqual(['auto:page.schedule:SchedulePage:k.retry'])
    expect(autoSiteIds([{ ...cand('src/a/Rail.tsx', 1), page: 'shell' }])).toEqual(['auto:shell:Rail:k.retry'])
    expect(autoSiteIds([{ ...cand('src/a/X.tsx', 1), tab: 'tab.capabilities.mcp' }])).toEqual(['auto:tab.capabilities.mcp:X:k.retry'])
  })

  it('is collision-free per page: one file drawing the label twice, two files with one stem', () => {
    const cs = [cand('src/a/Page.tsx', 90), cand('src/a/Page.tsx', 10), cand('src/b/Page.tsx', 3)]
    const ids = autoSiteIds(cs)
    expect(new Set(ids).size).toBe(3)
    expect(ids).toEqual(['auto:page.schedule:Page:k.retry:2', 'auto:page.schedule:Page:k.retry', 'auto:page.schedule:Page:k.retry:3'])
  })

  it('is stable: input order never changes a site\'s id', () => {
    const cs = [cand('src/a/Page.tsx', 90), cand('src/a/Page.tsx', 10), cand('src/b/Page.tsx', 3), cand('src/c/Other.tsx', 1, 'k.other')]
    const want = new Map(cs.map((c, i) => [c, autoSiteIds(cs)[i]]))
    const shuffled = [cs[3], cs[2], cs[0], cs[1]]
    autoSiteIds(shuffled).forEach((id, i) => expect(id).toBe(want.get(shuffled[i])))
  })

  it('names a site several pages share under the shared parent', () => {
    expect(autoSiteIds([{ ...cand('src/a/Row.tsx', 1), page: null, pages: ['page.a', 'page.b'] }])).toEqual(['auto:shared:Row:k.retry'])
  })

  it('does not merge two pages that share a label (search grouping is separate)', () => {
    const ids = autoSiteIds([cand('src/X.tsx', 1, 'k.retry', 'page.a'), cand('src/X.tsx', 1, 'k.retry', 'page.b')])
    expect(ids[0]).not.toBe(ids[1])
  })
})

describe('autoSitePolicy', () => {
  const site = 'auto:page.schedule:SchedulePage:k.retry'
  const base = { page: 'page.schedule', tab: null, primitive: 'Btn', spread: false, danger: false, inContainer: false }
  const ctx = { siteId: site, deny: new Set<string>(), english: 'Retry' }

  it('defaults to search-only; point needs a reviewed primitive', () => {
    expect(autoSitePolicy({ ...base, primitive: null }, ctx).policy).toBe('search-only')
    expect(autoSitePolicy(base, ctx)).toEqual({ policy: 'point', reason: 'audited_primitive' })
  })

  it('reviews Toggle, TabsTrigger and DropdownMenuItem beside the buttons', () => {
    expect(AUDITED_PRIMITIVES).toMatchObject({
      Toggle: 'src/components/ui.tsx',
      TabsTrigger: 'src/components/ui/tabs.tsx',
      DropdownMenuItem: 'src/components/ui/dropdown-menu.tsx',
    })
    for (const primitive of ['Toggle', 'TabsTrigger']) expect(autoSitePolicy({ ...base, primitive }, ctx).policy).toBe('point')
    // A menu item exists only while its menu is open: a closed container keeps it search-only.
    expect(autoSitePolicy({ ...base, primitive: 'DropdownMenuItem', inContainer: true }, ctx).reason).toBe('in_container')
  })

  it('the deny list wins over an audited primitive', () => {
    expect(autoSitePolicy(base, { ...ctx, deny: new Set([site]) })).toEqual({ policy: 'deny', reason: 'denied' })
  })

  it('a control that removes something is guidable with a caution, by its label or the caution list', () => {
    for (const english of ['Delete everything', 'Remove', 'Uninstall', 'Reset', 'Erase', 'Clear all', 'Clear data'])
      expect(autoSitePolicy(base, { ...ctx, english })).toEqual({ policy: 'caution', reason: 'caution_label' })
    expect(autoSitePolicy(base, { ...ctx, caution: new Set([site]) })).toEqual({ policy: 'caution', reason: 'caution_listed' })
    // Caution never makes a site pointable: that still takes a reviewed primitive.
    expect(autoSitePolicy({ ...base, primitive: null }, { ...ctx, english: 'Delete' }).policy).toBe('search-only')
  })

  it('a danger-styled control that removes nothing is a plain pointer', () => {
    for (const english of ['Sign out', 'Deny', 'Deploy anyway', 'Clear selection', 'Stop', 'Cancel'])
      expect(autoSitePolicy({ ...base, danger: true }, { ...ctx, english })).toEqual({ policy: 'point', reason: 'audited_primitive' })
  })

  it('the agent\'s own ceiling stays denied, by parent tab or by a file its tab draws', () => {
    for (const page of ['settings.tab.security', 'settings.tab.computer-use', 'settings.tab.secrets']) {
      expect(autoSitePolicy({ ...base, page }, ctx)).toEqual({ policy: 'deny', reason: 'trust_root' })
      expect(autoSitePolicy({ ...base, page, danger: true }, ctx).policy).toBe('deny')
    }
    // Remote Crew (Instances) is the user's own setup, not the agent's ceiling.
    expect(autoSitePolicy({ ...base, page: 'settings.tab.instances' }, ctx).policy).toBe('point')
    expect(autoSitePolicy({ ...base, trustRoot: true }, ctx)).toEqual({ policy: 'deny', reason: 'trust_root' })
    expect(autoSitePolicy({ ...base, page: null, pages: ['page.a', 'page.settings'], trustRoot: true }, ctx).policy).toBe('deny')
  })

  it('the ceiling-label lint only keeps a site search-only; it never promotes', () => {
    for (const english of ['Approve all', 'Grant access', 'Trust this app', 'Allow'])
      expect(autoSitePolicy(base, { ...ctx, english })).toEqual({ policy: 'search-only', reason: 'sensitive_lint' })
    expect(autoSitePolicy({ ...base, primitive: null }, { ...ctx, english: 'Perfectly harmless' }).policy).toBe('search-only')
  })

  it('a spread or a closed container keeps it search-only', () => {
    expect(autoSitePolicy({ ...base, spread: true }, ctx).reason).toBe('spread_props')
    expect(autoSitePolicy({ ...base, inContainer: true }, ctx).reason).toBe('in_container')
  })
})

describe('scanned site facts', () => {
  const src = `import { Btn, IconButton as IB } from './components/ui'
import { i18nT } from './i18n/t'
export function F() {
  return (<div>
    <Btn onClick={go}>{i18nT('k.go')}</Btn>
    <Btn danger onClick={go}>{i18nT('k.rm')}</Btn>
    <Btn danger={false} {...rest}>{i18nT('k.ok')}</Btn>
    <DropdownMenuContent><Btn>{i18nT('k.in')}</Btn></DropdownMenuContent>
    <button type="button" data-ui-location="x.y">{i18nT('k.cur')}</button>
  </div>)
}
`
  const sf = parseSource(src, '/virtual/src/F.tsx')
  const cs = scanCandidates(src, '/virtual/src/F.tsx', 'src/F.tsx', sf) as Record<string, unknown>[]
  const by = (k: string) => cs.find((c) => (c.keys as string[])[0] === k)!

  it('records the danger prop, spreads, containers and the insert offset', () => {
    expect(by('k.go')).toMatchObject({ tag: 'Btn', danger: false, spread: false, inContainer: false })
    expect(by('k.rm').danger).toBe(true)
    expect(by('k.ok')).toMatchObject({ danger: false, spread: true })
    expect(by('k.in').inContainer).toBe(true)
    expect(src.slice((by('k.go').tagEnd as number) - 4, by('k.go').tagEnd as number)).toBe('<Btn')
  })

  it('remembers the exported name each import binds, so an alias is not the primitive', () => {
    const edge = (scanImports(sf) as { spec: string; imported: Record<string, string> }[]).find((e) => e.spec === './components/ui')!
    expect(edge.imported).toEqual({ Btn: 'Btn', IB: 'IconButton' })
    expect(Object.keys(AUDITED_PRIMITIVES)).toEqual(expect.arrayContaining(['Btn', 'IconButton']))
  })
})

describe('the marker step', () => {
  const src = `export const A = () => <Btn onClick={go}>{t('k.a')}</Btn>\nexport const B = () => <Btn data-ui-location="x.y">{t('k.b')}</Btn>\n`
  const sf = parseSource(src, '/virtual/src/A.tsx')
  const cs = scanCandidates(src, '/virtual/src/A.tsx', 'src/A.tsx', sf) as { tagEnd: number; openEnd: number; tag: string }[]
  const stamps = cs.map((c, i) => ({ rel: 'src/A.tsx', tagEnd: c.tagEnd, openEnd: c.openEnd, tag: c.tag, siteId: `auto:page.a:A:k.${i}` }))
  const m = autoStampManifest({ stamps, textOf: () => src, buildDigest: 'sha256:x' })
  const entry = m.files['src/A.tsx']

  it('stamps the listed site right after its tag name, and skips a curated element', () => {
    const r = applyAutoStamps(src, entry)
    expect(r.stamped).toBe(1)
    expect(r.code).toContain('<Btn data-ui-auto="auto:page.a:A:k.0" onClick={go}>')
    expect(r.code).toContain('<Btn data-ui-location="x.y">')
    expect(r.code).not.toContain('auto:page.a:A:k.1')
  })

  it('leaves a file whose text moved on unstamped, and refuses a manifest that does not fit', () => {
    expect(applyAutoStamps(`${src}\n`, entry)).toEqual({ code: `${src}\n`, skipped: 'stale' })
    const bad = { ...entry, stamps: [{ ...entry.stamps[0], offset: entry.stamps[0].offset + 1 }] }
    expect(() => applyAutoStamps(src, bad)).toThrow(/no <Btn tag ends/)
    const quote = { ...entry, stamps: [{ ...entry.stamps[0], site: 'auto:a:b:c" onclick="x' }] }
    expect(() => applyAutoStamps(src, quote)).toThrow(/malformed site id/)
  })

  it('hashes exactly the text it was cut from', () => {
    expect(entry.sha256).toBe(createHash('sha256').update(src).digest('hex'))
  })
})

describe('auto locations from buildUiIndex', () => {
  const EN = {
    'nav.chat': 'Sessions', 'nav.settings': 'Settings', 'nav.schedule': 'Schedule', 'k.share': 'Share the job', 'k.shrm': 'Remove the job', 'tab.chat': 'Chat', 'k.toggle': 'Show sessions', 'k.setting': 'A setting',
    'k.retry': 'Retry the job', 'k.save': 'Save the job', 'k.dup': 'Duplicate job', 'k.del': 'Delete the job', 'k.wipe': 'Wipe the job',
  }
  const ROUTES = [
    { path: '/chat', catchAll: false, redirect: null },
    { path: '/schedule', catchAll: false, redirect: null },
    { path: '/settings', catchAll: false, redirect: null },
    { path: '/settings/:tab', catchAll: false, redirect: null },
  ]
  const build = (autoCandidates: unknown[], guideDeny?: string[], guideCaution?: string[], schedule: Record<string, unknown> = {}) => buildUiIndex({
    surfaces: [
      { navId: 'chat', route: '/chat', label: 'Sessions', labelKey: 'nav.chat', group: 'Main' },
      { navId: 'settings', route: '/settings', label: 'Settings', labelKey: 'nav.settings', group: 'Bottom' },
      { navId: 'schedule', route: '/schedule', label: 'Schedule', labelKey: 'nav.schedule', group: 'Main', ...schedule },
    ],
    extraPages: [], extraTitleKeys: {}, capabilityTabs: [], settingsSubs: {}, settingsTabPreview: {},
    settingsTabs: [{ id: 'chat', key: 'tab.chat' }],
    settingsEntries: [{ id: 'chat.a-setting', label: 'A setting', labelKey: 'k.setting', tab: 'chat', type: 'toggle', occurrence: 1 }],
    agentSettings: [{ id: 'chat.a-setting', label: 'A setting', tab: 'chat', route: '/settings/chat?highlight=chat.a-setting' }],
    descriptors: { 'chat.toggle': { kind: 'toggle', placements: [{ surface: 'chat', parent: 'page.chat', entry: 'toolbar' }] } },
    markerSites: [{ id: 'chat.toggle', rel: 'F.tsx', line: 1, resolved: { source: { key: 'k.toggle' }, excluded: [] } }],
    previewEnablers: {}, catalogs: { en: EN }, locales: ['en'], productName: 'Kiro Crew',
    routes: ROUTES, conditions: UI_CONDITIONS, revealStates: UI_REVEAL_STATES,
    resolveGuide: () => ({ ok: false, reason: 'none' }),
    autoCandidates,
    ...(guideDeny ? { guideDeny } : {}),
    ...(guideCaution ? { guideCaution } : {}),
  } as never) as { index: { locations: AutoLoc[] }; errors: string[]; auto: { stamps: { siteId: string }[]; policy: Record<string, number> } }
  const c = (key: string, siteId: string, over: Record<string, unknown> = {}) => ({
    page: 'page.chat', tab: null, key, kind: 'button', rel: 'src/S.tsx', line: 1, pos: 1, tagEnd: 4, openEnd: 9, tag: 'Btn',
    primitive: 'Btn', spread: false, danger: false, inContainer: false, siteId, ...over,
  })
  const all = () => build([
    c('k.retry', 'auto:page.chat:S:k.retry'),
    c('k.save', 'auto:page.chat:S:k.save', { primitive: null }),
    c('k.dup', 'auto:page.chat:S:k.dup'),
    c('k.dup', 'auto:page.chat:T:k.dup', { rel: 'src/T.tsx' }),
    c('k.del', 'auto:page.chat:S:k.del', { danger: true }),
    c('k.wipe', 'auto:page.chat:S:k.wipe'),
  ])
  const byId = (r: ReturnType<typeof build>) => new Map(r.index.locations.map((l) => [l.id as string, l]))

  it('only a guidable location gets a plan, with one step at its site; search-only is the default', () => {
    const r = all()
    expect(r.errors).toEqual([])
    const m = byId(r)
    expect(m.get('auto:page.chat:k.retry')).toMatchObject({
      guide_policy: 'point',
      guide_plan: { version: 2, placements: [{ id: 'any', route: '/chat', steps: [{ id: 'any:auto:page.chat:k.retry', location: 'auto:page.chat:S:k.retry' }] }] },
    })
    expect(m.get('auto:page.chat:k.save')!.guide_policy).toBe('search-only')
    expect(m.get('auto:page.chat:k.save')!.guide_plan).toBeUndefined()
    // Two render sites behind one search entry: which one is meant is unknown.
    expect(m.get('auto:page.chat:k.dup')!.guide_policy).toBe('search-only')
    // A destructive control (by prop or by label) is guidable with a caution on its step.
    for (const k of ['k.del', 'k.wipe']) {
      const loc = m.get(`auto:page.chat:${k}`)!
      expect(loc.guide_policy).toBe('caution')
      expect(loc.guide_plan!.placements[0].steps[0]).toMatchObject({ location: `auto:page.chat:S:${k}`, caution: true })
    }
    expect(m.get('auto:page.chat:k.retry')!.guide_plan!.placements[0].steps[0]).not.toHaveProperty('caution')
    expect(r.auto.stamps.map((s) => s.siteId).sort()).toEqual(['auto:page.chat:S:k.del', 'auto:page.chat:S:k.retry', 'auto:page.chat:S:k.wipe'])
    expect(r.auto.policy).toEqual({ point: 1, caution: 2, 'search-only': 2, deny: 0 })
    // Curated locations are point unless denied, caution-listed or opted out.
    expect(m.get('chat.toggle')!.guide_policy).toBe('point')
  })

  it('a deny-listed auto location (or site) is denied, and stamps nothing', () => {
    for (const deny of ['auto:page.chat:k.retry', 'auto:page.chat:S:k.retry']) {
      const r = build([c('k.retry', 'auto:page.chat:S:k.retry')], [deny])
      const retry = byId(r).get('auto:page.chat:k.retry')!
      expect(retry.guide_policy).toBe('deny')
      expect(retry.guide_plan).toBeUndefined()
      expect(r.auto.stamps).toEqual([])
    }
  })

  it('a control several pages share has one placement per page, all at its one site', () => {
    const shared = { page: null, pages: ['page.chat', 'page.schedule'], rel: 'src/Row.tsx' }
    const r = build([
      c('k.share', 'auto:shared:Row:k.share', shared),
      c('k.shrm', 'auto:shared:Row:k.shrm', { ...shared, danger: true }),
    ])
    expect(r.errors).toEqual([])
    const loc = byId(r).get('auto:shared:k.share')!
    expect(loc.guide_policy).toBe('point')
    expect(loc.guide_plan!.placements).toEqual([
      { id: 'pa', route: '/chat', steps: [{ id: 'pa:auto:shared:k.share', location: 'auto:shared:Row:k.share', label_key: 'k.share' }] },
      { id: 'pb', route: '/schedule', steps: [{ id: 'pb:auto:shared:k.share', location: 'auto:shared:Row:k.share', label_key: 'k.share' }] },
    ])
    expect(byId(r).get('auto:shared:k.shrm')!.guide_policy).toBe('caution')
    // Under a trust-root tab's panel, a shared control is never guided.
    const denied = build([c('k.share', 'auto:shared:Row:k.share', { ...shared, trustRoot: true })])
    expect(byId(denied).get('auto:shared:k.share')!.guide_policy).toBe('deny')
    expect(denied.auto.stamps).toEqual([])
  })

  it('a caution-listed auto location is guidable with a caution', () => {
    const r = build([c('k.retry', 'auto:page.chat:S:k.retry')], undefined, ['auto:page.chat:k.retry'])
    const retry = byId(r).get('auto:page.chat:k.retry')!
    expect(retry.guide_policy).toBe('caution')
    expect(retry.guide_plan!.placements[0].steps[0]).toMatchObject({ caution: true })
  })

  it("keeps a page's on/off switch on its rail row, so a control on the page is still guided", () => {
    const r = build([c('k.retry', 'auto:page.schedule:S:k.retry', { page: 'page.schedule' })], undefined, undefined, { configSwitch: 'dashboard.schedule_enabled' })
    expect(r.errors).toEqual([])
    const m = byId(r)
    expect(m.get('page.schedule')!.placements![0].requires).toEqual([{ kind: 'condition', id: 'page_switched_on' }])
    const retry = m.get('auto:page.schedule:k.retry')!
    expect(retry.placements!.map((p) => p.requires)).toEqual([[]])
    expect(retry.guide_policy).toBe('point')
  })

  it('the artifact counts the policies and carries its own digest over the base', () => {
    const r = all()
    const a = buildAutoArtifact(r.index as never, { baseInputDigest: 'sha256:t', baseBuildDigest: 'sha256:b', inputDigest: 'sha256:i' }) as Artifact
    expect(a.base_build_digest).toBe('sha256:b')
    expect(a.coverage).toMatchObject({ auto_point: 1, auto_caution: 2, auto_search_only: 2, auto_denied: 0 })
    expect(a.build_digest).toMatch(/^sha256:[0-9a-f]{64}$/)
    const again = buildAutoArtifact(r.index as never, { baseInputDigest: 'sha256:t', baseBuildDigest: 'sha256:other', inputDigest: 'sha256:i' }) as Artifact
    expect(again.build_digest).not.toBe(a.build_digest)
  })
})

/**
 * Where the auto tier says a control is, asked of the TypeScript compiler instead
 * of the generator: from the components a route's `<Route element>` names, follow
 * every imported component (and anything from a `.tsx` file) to the file that
 * declares it, through re-exports and `import(...).then(m => m.Name)` picks.
 * Only `src/` is loaded, so a package's types cost nothing.
 */
const WEB = path.resolve(__dirname, '../..')
// Forward slashes, as the compiler writes every file name on each platform,
// so the `startsWith(SRC)` checks below hold on Windows too.
const SRC = path.join(WEB, 'src').split(path.sep).join('/')
type Placed = { id: string; label_key: string; guide_policy?: string; placements: { route: string; parent_ids: string[] }[]; guide_plan?: { placements: { route: string | null; steps: { location: string }[] }[] } }

/** `import('./x').then(m => … m.Name …)`: the names read off `m`, or null when `m` is used whole. */
function thenPicks(call: ts.CallExpression): string[] | null {
  const then = call.parent
  if (!ts.isPropertyAccessExpression(then) || then.name.text !== 'then' || !ts.isCallExpression(then.parent)) return null
  const fn = then.parent.arguments[0]
  if (!fn || !(ts.isArrowFunction(fn) || ts.isFunctionExpression(fn)) || fn.parameters.length !== 1) return null
  const param = fn.parameters[0].name
  if (!ts.isIdentifier(param)) return null
  const names: string[] = []
  let whole = false
  const visit = (n: ts.Node) => {
    if (ts.isIdentifier(n) && n !== param && n.text === param.text) {
      if (ts.isPropertyAccessExpression(n.parent) && n.parent.expression === n) names.push(n.parent.name.text)
      else whole = true
    }
    ts.forEachChild(n, visit)
  }
  visit(fn.body)
  return whole || names.length === 0 ? null : names
}

/** The compiler's file graph: file -> the files whose declarations it uses in code (not in types). */
function compilerGraph() {
  const options: ts.CompilerOptions = {
    jsx: ts.JsxEmit.Preserve, module: ts.ModuleKind.ESNext, moduleResolution: ts.ModuleResolutionKind.Bundler,
    target: ts.ScriptTarget.ES2022, baseUrl: WEB, paths: { '@/*': ['src/*'] }, noEmit: true, noLib: true, types: [],
    allowImportingTsExtensions: true,
  }
  // Every file outside src/ (a package's types) reads as empty: nothing it
  // declares can be a site, and parsing it is most of the cost.
  const host = ts.createCompilerHost(options)
  const read = host.getSourceFile.bind(host)
  host.getSourceFile = (f, lang, ...rest) => (f.startsWith(SRC) ? read(f, lang, ...rest) : ts.createSourceFile(f, '', lang))
  const program = ts.createProgram([path.join(SRC, 'main.tsx'), path.join(SRC, 'App.tsx')], options, host)
  const cache = ts.createModuleResolutionCache(WEB, (f) => f, options)
  const resolve = (spec: string, from: string) => ts.resolveModuleName(spec, from, options, host, cache).resolvedModule
  const checker = program.getTypeChecker()
  const rel = (f: string) => path.relative(WEB, f).split(path.sep).join('/')
  const declFiles = (sym: ts.Symbol | undefined) => {
    if (!sym) return []
    const s = sym.flags & ts.SymbolFlags.Alias ? checker.getAliasedSymbol(sym) : sym
    return (s.declarations ?? []).map((d) => d.getSourceFile().fileName).filter((f) => f.startsWith(SRC) && !f.endsWith('.d.ts'))
  }
  const graph = new Map<string, Set<string>>()
  const elementRoots: { path: string; files: Set<string> }[] = []
  // What the app shell draws on every page: main.tsx's imports and what
  // App.tsx uses outside its route elements.
  const shellRoots = new Set<string>()
  const shellExpanded = new Set<string>()
  // App.tsx declarations one route element already followed.
  let expanded = new Set<string>()
  for (const sf of program.getSourceFiles()) {
    if (!sf.fileName.startsWith(SRC)) continue
    const out = new Set<string>()
    // Each value import's local name -> the files that declare what it names
    // (the compiler follows every re-export). An import counts as used: lint
    // refuses an unused one, so no walk over every identifier is needed.
    const imports = new Map<string, string[]>()
    // Top-level `const X = …` initializers, for App.tsx's route elements.
    const locals = new Map<string, ts.Node>()
    for (const st of sf.statements) {
      if (ts.isImportDeclaration(st) && st.importClause && !st.importClause.isTypeOnly) {
        const c = st.importClause
        if (c.name) imports.set(c.name.text, declFiles(checker.getSymbolAtLocation(c.name)))
        const nb = c.namedBindings
        if (nb && ts.isNamedImports(nb)) {
          for (const e of nb.elements) if (!e.isTypeOnly) imports.set(e.name.text, declFiles(checker.getSymbolAtLocation(e.name)))
        }
        if (nb && ts.isNamespaceImport(nb) && ts.isStringLiteral(st.moduleSpecifier)) {
          const m = resolve(st.moduleSpecifier.text, sf.fileName)
          imports.set(nb.name.text, m && m.resolvedFileName.startsWith(SRC) ? [m.resolvedFileName] : [])
        }
      }
      if (ts.isExportDeclaration(st) && !st.isTypeOnly && st.moduleSpecifier && ts.isStringLiteral(st.moduleSpecifier)) {
        // A re-export is used by whoever takes the whole module (a lazy
        // `import()` of a barrel); a named import resolves past it instead.
        const m = resolve(st.moduleSpecifier.text, sf.fileName)
        if (m) out.add(rel(m.resolvedFileName))
      }
      if (ts.isVariableStatement(st)) {
        for (const d of st.declarationList.declarations) if (ts.isIdentifier(d.name) && d.initializer) locals.set(d.name.text, d.initializer)
      }
    }
    // Only what can draw: a component (PascalCase, as JSX needs it), or
    // anything declared in a `.tsx` file (a renderer table, a render helper).
    // A helper or constant from a `.ts` file draws nothing.
    const draws = (name: string) => imports.get(name)!.filter((f) => (/^[A-Z]/.test(name) && /[a-z]/.test(name)) || f.endsWith('.tsx'))
    for (const name of imports.keys()) for (const f of draws(name)) if (f !== sf.fileName) out.add(rel(f))
    const visit = (n: ts.Node, inRoute: Set<string> | null) => {
      if (ts.isTypeNode(n) || ts.isInterfaceDeclaration(n) || ts.isTypeAliasDeclaration(n) || ts.isImportDeclaration(n) || ts.isExportDeclaration(n)) return
      if (ts.isJsxAttribute(n) && n.name.getText(sf) === 'element' && rel(sf.fileName) === 'src/App.tsx') {
        const route = ts.isJsxAttributes(n.parent) ? n.parent.parent : null
        const p = route && ts.isJsxOpeningLikeElement(route)
          ? route.attributes.properties.find((a) => ts.isJsxAttribute(a) && a.name.getText(sf) === 'path') as ts.JsxAttribute | undefined
          : undefined
        if (p?.initializer && ts.isStringLiteral(p.initializer)) {
          const files = new Set<string>()
          elementRoots.push({ path: p.initializer.text, files })
          expanded = new Set()
          ts.forEachChild(n, (c) => visit(c, files))
          return
        }
      }
      let used: string[] = []
      // A name being declared or a property name is not a use.
      const propertyName = !!n.parent && ((ts.isPropertyAccessExpression(n.parent) || ts.isPropertyAssignment(n.parent) || ts.isVariableDeclaration(n.parent) || ts.isFunctionDeclaration(n.parent) || ts.isParameter(n.parent) || ts.isBindingElement(n.parent) || ts.isJsxAttribute(n.parent)) && (n.parent as { name?: ts.Node }).name === n)
      if (ts.isIdentifier(n) && !propertyName && inRoute && imports.has(n.text)) {
        used = draws(n.text)
      } else if (ts.isIdentifier(n) && !propertyName && !inRoute && rel(sf.fileName) === 'src/App.tsx' && imports.has(n.text)) {
        for (const g of draws(n.text)) shellRoots.add(rel(g))
      } else if (ts.isIdentifier(n) && !propertyName && !inRoute && rel(sf.fileName) === 'src/App.tsx' && locals.has(n.text) && !shellExpanded.has(n.text)) {
        // The shell's own lazy parts (`const GuideLayer = lazy(() => import(...))`).
        shellExpanded.add(n.text)
        visit(locals.get(n.text)!, shellRoots)
      } else if (ts.isIdentifier(n) && !propertyName && inRoute && locals.has(n.text) && !expanded.has(n.text)) {
        // A route element names a component App.tsx declares itself
        // (`const SettingsPage = lazyPage(() => import(...))`): what that
        // declaration uses is what the route draws.
        expanded.add(n.text)
        visit(locals.get(n.text)!, inRoute)
      }
      else if (ts.isCallExpression(n) && n.expression.kind === ts.SyntaxKind.ImportKeyword && n.arguments[0] && ts.isStringLiteral(n.arguments[0])) {
        // `import('./x').then(m => m.Name)`: the `m.Name` reads say what it takes.
        const m = resolve(n.arguments[0].text, sf.fileName)
        const names = m ? thenPicks(n) : null
        const target = m ? program.getSourceFile(m.resolvedFileName) : undefined
        const modSym = target ? checker.getSymbolAtLocation(target) : undefined
        if (names && modSym) {
          const exports = checker.getExportsOfModule(modSym)
          used = names.flatMap((x) => declFiles(exports.find((s) => s.name === x)))
        } else if (m) used = [m.resolvedFileName]
      }
      for (const f of used) if (f !== sf.fileName) { out.add(rel(f)); inRoute?.add(rel(f)) }
      ts.forEachChild(n, (c) => visit(c, inRoute))
    }
    // Past its imports, a file adds only lazy `import()` calls, and App.tsx its routes.
    if (rel(sf.fileName) === 'src/App.tsx' || sf.text.includes('import(')) visit(sf, null)
    if (rel(sf.fileName) === 'src/main.tsx') for (const g of out) if (g !== 'src/App.tsx') shellRoots.add(g)
    graph.set(rel(sf.fileName), out)
  }
  return { graph, elementRoots, shellRoots }
}

function routePattern(p: string) {
  const body = p.split('/').filter(Boolean).map((seg) => {
    if (seg === '*') return '(?:/.*)?'
    const opt = seg.endsWith('?')
    const s = opt ? seg.slice(0, -1) : seg
    const part = s.startsWith(':') ? '/[^/]+' : `/${s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}`
    return opt ? `(?:${part})?` : part
  }).join('')
  return new RegExp(`^${body || '/'}/?$`)
}

describe('the real generator', () => {
  const dir = fs.mkdtempSync(path.join(process.env.KIROCREW_SCRATCH ?? os.tmpdir(), 'ui-auto-'))
  const gen = () => {
    const out = path.join(dir, `${Math.random().toString(36).slice(2)}`)
    fs.mkdirSync(out)
    const r = spawnSync(process.execPath, [path.resolve(__dirname, '../../scripts/gen-ui-index.mjs'), '--out', path.join(out, 'i.json'),
      '--auto-out', path.join(out, 'a.json'), '--sites-out', path.join(out, 's.json')], { encoding: 'utf-8', timeout: 120_000 })
    expect(r.status, r.stderr).toBe(0)
    return { auto: JSON.parse(fs.readFileSync(path.join(out, 'a.json'), 'utf-8')), sites: JSON.parse(fs.readFileSync(path.join(out, 's.json'), 'utf-8')) }
  }
  afterAll(() => { fs.rmSync(dir, { recursive: true, force: true }) })
  const first = gen()

  it('places Memory page controls on Settings > Memory, never on Customize or the bare Settings page', { timeout: 120_000 }, () => {
    const memory = (first.auto.locations as Placed[]).filter((l) => l.label_key.startsWith('pages.overview.memoryTab.'))
    expect(memory.length).toBeGreaterThan(0)
    for (const l of memory) {
      expect(l.placements.map((p) => p.route), l.id).toEqual(['/settings/memory'])
      expect(l.placements[0].parent_ids, l.id).toEqual(['page.settings', 'settings.tab.memory'])
    }
    // The page's Settings panel is shown only after its tab is opened, which an
    // auto plan cannot do: nothing there carries a guide.
    const dismiss = memory.find((m) => m.label_key === 'pages.overview.memoryTab.dismiss_summary_result')
    expect(dismiss?.guide_policy).toBe('search-only')
    expect(dismiss?.guide_plan).toBeUndefined()
  })

  it('offers no guide to a control behind a tab or panel the plan does not open', () => {
    const byKey = (key: string) => (first.auto.locations as Placed[]).filter((l) => l.label_key === key)
    // Fit view: drawn by the graph panel, one entry of MemoryPageShell's panel map.
    const fit = byKey('pages.overview.memoryGraphTab.fit_view')
    expect(fit.length).toBeGreaterThan(0)
    for (const l of fit) expect(l.guide_plan, l.id).toBeUndefined()
    // Back up now: a card several pages share; on Settings it is under Memory > Recovery.
    const backup = byKey('pages.overview.memoryBackupsCard.back_up_now')
    expect(backup.length).toBeGreaterThan(0)
    for (const l of backup) {
      expect(l.guide_plan, l.id).toBeUndefined()
      expect(l.placements.map((p) => p.route), l.id).not.toContain('/settings')
    }
    // Disable (multi-instance): InstancesPanel.tsx also exports StatusBadge and
    // AddInstanceForm, which other pages take without drawing InstancesPanel.
    for (const l of byKey('pages.settings.instancesPanel.disable_multi_instance_management')) expect(l.guide_plan, l.id).toBeUndefined()
  })

  it('offers a guide only on a route whose page uses the guided control\'s file', { timeout: 180_000 }, () => {
    const fileOf = new Map<string, string>()
    for (const [rel, f] of Object.entries((first.sites.files as Record<string, { stamps: { site: string }[] }>))) for (const s of f.stamps) fileOf.set(s.site, rel)
    const { graph, elementRoots, shellRoots } = compilerGraph()
    // Never back through the entry points: a page importing a context from
    // App.tsx does not draw every route App.tsx holds.
    const entry = new Set(['src/App.tsx', 'src/main.tsx'])
    const reach = (starts: Iterable<string>) => {
      const seen = new Set<string>([...starts].filter((x) => !entry.has(x)))
      const queue = [...seen]
      while (queue.length) for (const g of graph.get(queue.pop()!) ?? []) if (!seen.has(g) && !entry.has(g)) { seen.add(g); queue.push(g) }
      return seen
    }
    const byRoute = new Map<string, Set<string>>()
    const reachOf = (route: string) => {
      const url = route.split('?')[0]
      if (!byRoute.has(url)) {
        // The most specific route table entry that serves the URL.
        const hits = elementRoots.filter((r) => r.path !== '*' && routePattern(r.path).test(url))
          .sort((a, b) => b.path.replace(/[:*?].*$/, '').length - a.path.replace(/[:*?].*$/, '').length)
        byRoute.set(url, hits.length ? reach(hits[0].files) : new Set())
      }
      return byRoute.get(url)!
    }
    const shell = reach(shellRoots)
    expect(shell.has('src/guide/GuideLayer.tsx')).toBe(true)
    expect(shell.has('src/pages/SettingsPage.tsx')).toBe(false)
    const misplaced: string[] = []
    let checked = 0
    for (const l of (first.auto.locations as Placed[])) {
      for (const p of l.guide_plan?.placements ?? []) {
        const file = fileOf.get(p.steps[0].location)
        expect(file, p.steps[0].location).toBeDefined()
        checked++
        // A null route is the app shell, drawn on every page.
        const drawn = p.route === null ? shell : reachOf(p.route)
        if (!drawn.has(file!)) misplaced.push(`${l.id} on ${p.route ?? 'every page'} (${file})`)
      }
    }
    expect(checked).toBeGreaterThan(100)
    expect(misplaced).toEqual([])
  })

  it('stamps only reviewed primitives, each site once, each the site its guidable plan names', { timeout: 120_000 }, () => {
    const stamps = Object.entries(first.sites.files as Record<string, { stamps: { tag: string; site: string }[] }>)
      .flatMap(([rel, f]) => f.stamps.map((s) => ({ rel, ...s })))
    expect(stamps.length).toBeGreaterThan(0)
    for (const s of stamps) expect(Object.keys(AUDITED_PRIMITIVES)).toContain(s.tag)
    const ids = stamps.map((s) => s.site)
    expect(new Set(ids).size).toBe(ids.length)
    const guidable = (first.auto.locations as AutoLoc[]).filter((l) => l.guide_policy === 'point' || l.guide_policy === 'caution')
    const planned = guidable.map((l) => l.guide_plan!.placements[0].steps[0].location)
    expect([...planned].sort()).toEqual([...ids].sort())
    expect(first.sites.build_digest).toBe(first.auto.build_digest)
    // No plan on anything but a guidable location; a shared plan names one site in every placement.
    for (const l of first.auto.locations as AutoLoc[]) if (l.guide_plan) expect(['point', 'caution']).toContain(l.guide_policy)
    for (const l of guidable) expect(new Set(l.guide_plan!.placements.map((p) => p.steps[0].location)).size).toBe(1)
    expect(guidable.some((l) => l.id.startsWith('auto:shared:') && l.guide_plan!.placements.length > 1)).toBe(true)
    expect(guidable.some((l) => l.guide_policy === 'caution')).toBe(true)
    // Nothing under the agent's own ceiling is ever planned.
    for (const l of guidable as (AutoLoc & { placements: { parent_ids: string[] }[] })[]) {
      for (const p of l.placements) expect(p.parent_ids.some((id) => id.startsWith('settings.tab.security') || id === 'settings.tab.computer-use' || id === 'settings.tab.secrets')).toBe(false)
    }
    for (const st of stamps) expect(st.rel).not.toMatch(/^src\/pages\/settings\/(?:SecurityPanel[A-Za-z]*|ComputerUsePanel|SecretsPanel)\.tsx$/)
    expect(GUIDE_CAUTION_IDS.length).toBeGreaterThan(0)
    expect(GUIDE_DENY_IDS.every((id) => !GUIDE_CAUTION_IDS.includes(id))).toBe(true)
  })

  it('names every site the same on a rebuild of the same tree', { timeout: 120_000 }, () => {
    expect(gen().sites).toEqual(first.sites)
  })
})
