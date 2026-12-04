/**
 * Task Runner keeps its pop-out window after it stopped being the built-in app
 * `projects`: the rail's pop-out action and the pop-out frame both judge a route
 * with `hasPopoutPage`. An adopted former built-in keeps its pop-out at its
 * legacy route through `popoutPageCheck`, which reads that route from the
 * installed-apps list and never from a table of app ids.
 */
import { createElement } from 'react'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { describe, it, expect, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import { CorePopoutPage, corePopoutPage, hasPopoutPage, popoutPageCheck } from './corePopoutPages'
import { BUILTIN_COMPONENT_REGISTRY, hasBuiltinComponent } from '../apps/builtinRegistry'
import type { AppNavRecord } from '../appNav'
import { appRouteOf } from '../utils/appPopoutRoute'

vi.mock('./ProjectsPage', () => ({
  default: () => createElement('div', { 'data-testid': 'projects-page' }),
}))
vi.mock('./ChannelPage', () => ({
  default: () => createElement('div', { 'data-testid': 'channel-page' }),
}))

/** A route the compiled built-in registry ships a page for, read from the registry itself. */
const BUILTIN_ROUTE = Object.keys(BUILTIN_COMPONENT_REGISTRY)[0]

describe('core pop-out pages', () => {
  it('Task Runner is a core page, no longer a built-in app route, and still pops out', () => {
    expect(hasBuiltinComponent('/projects')).toBe(false)
    expect(hasPopoutPage('/projects')).toBe(true)
    expect(corePopoutPage('/projects')?.labelKey).toBe('nav.task_runner')
  })

  it('Channels is a core page too, and still pops out', async () => {
    expect(hasBuiltinComponent('/channels')).toBe(false)
    expect(hasPopoutPage('/channels')).toBe(true)
    expect(corePopoutPage('/channels')?.labelKey).toBe('nav.channels')
    render(createElement(CorePopoutPage, { entry: corePopoutPage('/channels')! }))
    expect(await screen.findByTestId('channel-page', {}, { timeout: 5000 })).toBeInTheDocument()
  })

  it('a sub-path stays inside its window, and an unknown route is not a pop-out', () => {
    expect(appRouteOf('/projects/run-1', hasPopoutPage)).toBe('/projects')
    expect(appRouteOf('/schedule', hasPopoutPage)).toBeNull()
    expect(hasPopoutPage('/constructor')).toBe(false)
    expect(corePopoutPage('/toString')).toBeUndefined()
  })

  it('the window renders Task Runner\'s own page', async () => {
    render(createElement(CorePopoutPage, { entry: corePopoutPage('/projects')! }))
    // Waits through the entry's React.lazy ProjectsPage import inside its Suspense.
    expect(await screen.findByTestId('projects-page', {}, { timeout: 5000 })).toBeInTheDocument()
  })

  it('a built-in app route still pops out', () => {
    expect(hasBuiltinComponent(BUILTIN_ROUTE)).toBe(true)
    expect(hasPopoutPage(BUILTIN_ROUTE)).toBe(true)
  })
})

/** An adopted former built-in as `/api/apps` lists it, at a legacy route no compiled page answers. */
const ADOPTED: AppNavRecord = {
  name: 'former-app',
  enabled: true,
  origin: 'registry',
  adoption: { state: 'adopted', legacyNav: { route: '/former-app', icon: '' } },
  manifest: { ui: { entry: 'dist/index.mjs', pages: [{ route: '/apps/former-app', label: 'Former' }] } },
}

describe('an adopted former built-in pops out at its legacy route', () => {
  it('pops out at the route the list names, with no compiled page for it', () => {
    expect(hasBuiltinComponent('/former-app')).toBe(false)
    expect(hasPopoutPage('/former-app')).toBe(false)
    const hasPage = popoutPageCheck([ADOPTED])
    expect(hasPage('/former-app')).toBe(true)
    // A sub-path stays inside that window, as a compiled page's does.
    expect(appRouteOf('/former-app/detail', hasPage)).toBe('/former-app')
    // Everything `hasPopoutPage` answers still pops out, and nothing else does.
    expect(hasPage('/projects')).toBe(true)
    expect(hasPage(BUILTIN_ROUTE)).toBe(true)
    expect(hasPage('/schedule')).toBe(false)
  })

  it('takes any route the list names: nothing here knows which app it is', () => {
    const other: AppNavRecord = {
      ...ADOPTED,
      name: 'another-former',
      adoption: { state: 'adopted', legacyNav: { route: '/another-former', icon: '' } },
    }
    const hasPage = popoutPageCheck([ADOPTED, other])
    expect(hasPage('/former-app')).toBe(true)
    expect(hasPage('/another-former')).toBe(true)
    expect(popoutPageCheck([other])('/former-app')).toBe(false)
  })

  it.each<[string, AppNavRecord]>([
    ['a builtin-owned record', { ...ADOPTED, origin: 'builtin' }],
    ['a record still staged', { ...ADOPTED, adoption: { state: 'staged' } }],
    ['an adopted record with no legacy route', { ...ADOPTED, adoption: { state: 'adopted' } }],
    ['an adopted record with no bundle', { ...ADOPTED, manifest: { ui: { pages: [] } } }],
    ['a legacy route that is not one kebab-case segment', {
      ...ADOPTED, adoption: { state: 'adopted', legacyNav: { route: '/former-app/x', icon: '' } },
    }],
  ])('%s adds no route: the judge is `hasPopoutPage` itself', (_label, record) => {
    expect(popoutPageCheck([record])).toBe(hasPopoutPage)
  })

  it('with no list yet, or an empty one, the judge is `hasPopoutPage` itself', () => {
    expect(popoutPageCheck(undefined)).toBe(hasPopoutPage)
    expect(popoutPageCheck([])).toBe(hasPopoutPage)
  })
})

/** Line and block comments blanked, so prose that names an app does not count. */
function stripComments(src: string): string {
  return src.replace(/\/\*[\s\S]*?\*\//g, '').replace(/(^|[^:])\/\/[^\n]*/g, '$1')
}

/** A quoted literal that IS the app's segment, its bare route, its `/apps/` route or a sub-path of one. */
function namesSegment(code: string, segment: string): boolean {
  const escaped = segment.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  return new RegExp(`['"\`](?:/apps)?/?${escaped}(?=['"\`/?#])`).test(code)
}

describe('the pop-out seam names no app', () => {
  // Every app the wheel pins for adoption, with the legacy route its rail row keeps.
  const PINS = (JSON.parse(readFileSync(
    join(__dirname, '..', '..', '..', 'src', 'kiro_crew', 'apps', 'adoption-pins.json'), 'utf8',
  )) as { pins: { name: string; legacyNav?: { route: string } }[] }).pins
  const SEGMENTS = [...new Set(PINS.flatMap(p => [p.name, ...(p.legacyNav ? [p.legacyNav.route.slice(1)] : [])]))]
  const SEAM_FILES = [
    'pages/corePopoutPages.tsx',
    'pages/AppPopoutFrame.tsx',
    'shell/nav/appRowPopoutAction.tsx',
    'linkOpen/LinkOpenLayer.tsx',
  ]

  it('the scan reads real pins and catches a literal route', () => {
    expect(SEGMENTS.length).toBeGreaterThan(0)
    const [first] = SEGMENTS
    expect(namesSegment(`if (route === '/${first}') return true`, first)).toBe(true)
    expect(namesSegment(`navigate("/apps/${first}/x")`, first)).toBe(true)
    expect(namesSegment(stripComments(`// the '/${first}' page\nconst x = 1`), first)).toBe(false)
  })

  it.each(SEAM_FILES)('%s carries no pinned app id or legacy route as a literal', (file) => {
    const code = stripComments(readFileSync(join(__dirname, '..', file), 'utf8'))
    expect(SEGMENTS.filter(segment => namesSegment(code, segment))).toEqual([])
  })
})
