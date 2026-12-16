/**
 * `pathOpenerTarget` (`apps/pathOpener.ts`): which registered page, or which
 * installed app's declared page, a surface showing a file may hand the path to,
 * read from synthetic registry rows and app records so the rule is pinned without
 * any particular app.
 */
import { lazy } from 'react'
import { describe, expect, it } from 'vitest'

import type { BuiltinAppEntry } from '../apps/builtinRegistry'
import { pathOpenerLink, pathOpenerTarget } from '../apps/pathOpener'

const component = lazy(async () => ({ default: () => null }))
const entry = (appId: string, opensPathParam?: string): BuiltinAppEntry => ({ component, appId, opensPathParam })

const installed = (name: string, route: string, extra: Record<string, unknown> = {}) => ({
  name,
  displayName: name.toUpperCase(),
  enabled: true,
  origin: 'builtin',
  manifest: { ui: { pages: [{ route, label: `${name} page` }] } },
  ...extra,
})

describe('pathOpenerTarget', () => {
  it('is null when no registered page declares a path parameter', () => {
    const registry = { '/a': entry('app-a') }
    expect(pathOpenerTarget([installed('app-a', '/a')], registry)).toBeNull()
  })

  it('names the declaring page by its nav label, route and parameter', () => {
    const registry = { '/a': entry('app-a'), '/b': entry('app-b', 'path') }
    const apps = [installed('app-a', '/a'), installed('app-b', '/b')]
    expect(pathOpenerTarget(apps, registry)).toEqual({ label: 'app-b page', route: '/b', param: 'path' })
  })

  it('takes the first declaring page in registration order', () => {
    const registry = { '/b': entry('app-b', 'p'), '/c': entry('app-c', 'q') }
    const apps = [installed('app-c', '/c'), installed('app-b', '/b')]
    expect(pathOpenerTarget(apps, registry)?.route).toBe('/b')
  })

  it('skips a page whose app is missing, disabled, orphaned or AppHost-routed', () => {
    const registry = { '/b': entry('app-b', 'path'), '/c': entry('app-c', 'path') }
    for (const b of [
      [],
      [installed('app-b', '/b', { enabled: false })],
      [installed('app-b', '/b', { orphaned: true })],
      [installed('app-b', '/b', { manifest: { ui: { pages: [{ route: '/b', label: 'b' }], entry: 'ui/index.js' } } })],
    ]) {
      expect(pathOpenerTarget([...b, installed('app-c', '/c')], registry)?.route).toBe('/c')
    }
  })

  it('skips a parameter that would need encoding to sit in the link', () => {
    const registry = { '/b': entry('app-b', 'a&b'), '/c': entry('app-c', 'path') }
    const apps = [installed('app-b', '/b'), installed('app-c', '/c')]
    expect(pathOpenerTarget(apps, registry)?.route).toBe('/c')
  })
})

// An installed app whose first manifest page reads the path from `param`.
const declaring = (name: string, param: string | undefined, extra: Record<string, unknown> = {}) => ({
  name,
  enabled: true,
  origin: 'registry',
  manifest: { ui: { entry: 'dist/index.mjs', pages: [{ route: `/apps/${name}`, label: `${name} page`, opensPathParam: param }] } },
  ...extra,
})

describe('pathOpenerTarget: an installed app that declares opensPathParam', () => {
  it('opens at the route the app opens at, with its declared parameter', () => {
    expect(pathOpenerTarget([declaring('app-x', 'path')], {})).toEqual({ label: 'app-x page', route: '/apps/app-x', param: 'path' })
  })

  it('opens an adopted former built-in at its legacy route', () => {
    const adopted = declaring('app-x', 'path', { adoption: { state: 'adopted', legacyNav: { route: '/former-x', icon: '' } } })
    expect(pathOpenerTarget([adopted], {})?.route).toBe('/former-x')
  })

  it('comes after a registry page that qualifies, and takes the first app in list order', () => {
    const registry = { '/b': entry('app-b', 'p') }
    expect(pathOpenerTarget([declaring('app-x', 'path'), installed('app-b', '/b')], registry)?.route).toBe('/b')
    expect(pathOpenerTarget([declaring('app-x', 'path'), declaring('app-y', 'path')], {})?.route).toBe('/apps/app-x')
  })

  it('ranks an app adopted from a pin ahead of an installed app listed before it', () => {
    const adopted = declaring('app-z', 'path', { adoption: { state: 'adopted', legacyNav: { route: '/former-z', icon: '' } } })
    expect(pathOpenerTarget([declaring('app-x', 'path'), adopted], {})?.route).toBe('/former-z')
    // A record the gateway has not adopted ranks as an installed app, in list order.
    const pending = declaring('app-z', 'path', { adoption: { state: 'pending', legacyNav: { route: '/former-z', icon: '' } } })
    expect(pathOpenerTarget([declaring('app-x', 'path'), pending], {})?.route).toBe('/apps/app-x')
    // An adopted app that cannot open a path still yields to an installed one that can.
    const unusable = declaring('app-z', 'a&b', { adoption: { state: 'adopted', legacyNav: { route: '/former-z', icon: '' } } })
    expect(pathOpenerTarget([declaring('app-x', 'path'), unusable], {})?.route).toBe('/apps/app-x')
  })

  it('skips an app that is disabled, orphaned, a builtin, or declares an unusable parameter', () => {
    for (const skipped of [
      declaring('app-x', 'path', { enabled: false }),
      declaring('app-x', 'path', { orphaned: true }),
      declaring('app-x', 'path', { origin: 'builtin' }),
      declaring('app-x', 'a&b'),
      // The listing is untrusted JSON: a non-string never reaches the link.
      declaring('app-x', 7 as unknown as string),
    ]) {
      expect(pathOpenerTarget([skipped, declaring('app-y', 'q')], {})?.route).toBe('/apps/app-y')
    }
  })

  it('reads only the first page, the one the app opens at', () => {
    const second = declaring('app-x', undefined)
    second.manifest.ui.pages.push({ route: '/apps/app-x/other', label: 'other', opensPathParam: 'path' })
    expect(pathOpenerTarget([second], {})).toBeNull()
  })
})

describe('pathOpenerLink', () => {
  it('URL-encodes the path under the declared parameter', () => {
    const url = new URL(pathOpenerLink({ route: '/b', param: 'path' }, '/home/u/notes & drafts/a#1.md'), 'http://x')
    expect(url.pathname).toBe('/b')
    expect(url.searchParams.get('path')).toBe('/home/u/notes & drafts/a#1.md')
  })
})
