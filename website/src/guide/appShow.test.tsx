/**
 * `app.show` in the dashboard: the resolver opens the app's page, and the step
 * finds the control only inside that app's own root, registered by the SDK
 * hook for that app. `AppHost` draws that root around the routed page only,
 * as a box-less `display: contents` element (a real browser proves the
 * layout; see the PR's real-gateway run).
 *
 * jsdom lays nothing out, so each control fakes its own box.
 */
import { describe, it, expect, afterEach, vi } from 'vitest'
import { act, cleanup, render, screen } from '@testing-library/react'
import type { ReactNode } from 'react'
import { resolveGuideAction } from './guideActions'
import { appTargetRef, findAppTarget, guideAppRootProps, GUIDE_APP_ATTR } from './appTargets'
import { isGuideTargetVisible, resolveGuideTarget } from './useGuideStepTracker'
import { guideUntrusted } from './guideMarkers'
import { renderWithProviders } from '../test/helpers'
import AppHost from '../components/AppHost'
import { renderHook } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { useGuideTitleVars } from './useGuideTitleVars'
import type { ResolvedGuideAction } from './guideActions'

const BOX = { top: 100, left: 100, width: 40, height: 20 }

function boxed(el: Element | null) {
  if (!el) return
  ;(el as HTMLElement).getBoundingClientRect = () => ({ ...BOX, right: 140, bottom: 120, x: 100, y: 100, toJSON: () => ({}) }) as DOMRect
}

function Control({ app, id, label }: { app: string; id: string; label: string }) {
  const own = appTargetRef(app, id)
  return <button type="button" ref={(el) => { boxed(el); own?.(el) }}>{label}</button>
}

function Root({ app, children }: { app: string; children: ReactNode }) {
  return <div className="contents" {...guideAppRootProps(app)}>{children}</div>
}

const ACTION = { id: 'app.show', params: { app: 'ledger-lens', target: 'export' }, label: 'Export', page: '/reports' }

afterEach(() => {
  cleanup()
  localStorage.clear()
})

describe('app.show resolver', () => {
  it('opens the app page with the declared page and points at the target', () => {
    const r = resolveGuideAction(ACTION)
    expect(r.ok).toBe(true)
    if (!r.ok) return
    expect(r.action.titleVars).toEqual({ app: 'ledger-lens', label: 'Export' })
    expect(r.action.steps).toHaveLength(1)
    expect(r.action.steps[0].target).toEqual({ kind: 'appTarget', app: 'ledger-lens', target: 'export' })
    expect(r.action.enter.to({ pathname: '/chat', search: '' })).toBe('/apps/ledger-lens?guide_page=%2Freports')
    // Already there: the guide stays where the person is.
    expect(r.action.enter.to({ pathname: '/apps/ledger-lens', search: '?guide_page=%2Freports' })).toBe('/apps/ledger-lens?guide_page=%2Freports')
    const bare = resolveGuideAction({ ...ACTION, page: '' })
    expect(bare.ok && bare.action.enter.to({ pathname: '/chat', search: '' })).toBe('/apps/ledger-lens')
  })

  it.each([
    [{ ...ACTION, page: '/a/../b' }],
    [{ ...ACTION, page: '/%2e%2e/x' }],
    [{ ...ACTION, page: '//evil.example' }],
    [{ ...ACTION, page: '/a?x=1' }],
    [{ ...ACTION, label: '' }],
    [{ ...ACTION, params: { app: '../x', target: 'export' } }],
    [{ ...ACTION, params: { app: 'ledger-lens', target: 'Export' } }],
    [{ ...ACTION, params: { app: 'ledger-lens', target: 'export', selector: '#x' } }],
  ])('refuses a malformed record %#', (action) => {
    expect(resolveGuideAction(action).ok).toBe(false)
  })
})

describe('finding an app target', () => {
  it('finds the control the app marked inside its own root', () => {
    render(<Root app="ledger-lens"><Control app="ledger-lens" id="export" label="Export" /></Root>)
    const el = findAppTarget('ledger-lens', 'export')
    expect(el?.textContent).toBe('Export')
    expect(resolveGuideTarget({ kind: 'appTarget', app: 'ledger-lens', target: 'export' })).toBe(el)
    expect(isGuideTargetVisible(el)).toBe(true)
  })

  it('never reaches another app through this app root, nor a control outside any root', () => {
    render(
      <>
        <Root app="ledger-lens"><Control app="other-app" id="export" label="Other export" /></Root>
        <Control app="ledger-lens" id="export" label="Loose export" />
      </>,
    )
    expect(findAppTarget('ledger-lens', 'export')).toBeNull()
    expect(findAppTarget('other-app', 'export')).toBeNull()
  })

  it('points at none when two copies are shown', () => {
    render(
      <Root app="ledger-lens">
        <Control app="ledger-lens" id="export" label="Export" />
        <Control app="ledger-lens" id="export" label="Export again" />
      </Root>,
    )
    expect(findAppTarget('ledger-lens', 'export')).toBeNull()
  })

  it('never points into untrusted content the app page draws', () => {
    render(
      <Root app="ledger-lens">
        <div {...guideUntrusted}><Control app="ledger-lens" id="export" label="Export" /></div>
      </Root>,
    )
    expect(findAppTarget('ledger-lens', 'export')).toBeNull()
  })

  it('a plain element in an app root is not a guide target', () => {
    render(<Root app="ledger-lens"><button type="button" ref={boxed}>Save</button></Root>)
    expect(isGuideTargetVisible(screen.getByText('Save'))).toBe(false)
  })
})

const mounts = vi.hoisted(() => ({ n: 0 }))

vi.mock('../components/appBundleImport', async () => {
  const { useEffect } = await import('react')
  function TheApp() {
    useEffect(() => { mounts.n += 1 }, [])
    return <div data-testid="the-app">app body</div>
  }
  return { importAppBundle: () => Promise.resolve({ default: TheApp }) }
})

// The app body sits behind AppHost's React.lazy over the mocked importAppBundle,
// inside AppHost's Suspense, so the wait is that lazy chunk resolving and committing.
const LAZY_APP_TIMEOUT_MS = 5000

describe('AppHost guide root', () => {
  async function host(entry?: string) {
    const view = renderWithProviders(<AppHost app={{ name: 'ledger-lens', enabled: true, manifest: { ui: { entry: 'index.mjs' } } }} entry={entry} />)
    await act(async () => { for (let i = 0; i < 5; i++) await Promise.resolve() })
    await screen.findByTestId('the-app', undefined, { timeout: LAZY_APP_TIMEOUT_MS })
    return view
  }

  it('wraps the routed page in a box-less app root', async () => {
    await host()
    const root = document.querySelector<HTMLElement>(`[${GUIDE_APP_ATTR}="ledger-lens"]`)
    expect(root?.hasAttribute('data-guide-untrusted')).toBe(true)
    expect(root?.style.display).toBe('contents')
    expect(root?.getAttributeNames().sort()).toEqual(['data-guide-app', 'data-guide-untrusted', 'style'])
    expect(root?.children).toHaveLength(1)
    expect(root?.contains(screen.getByTestId('the-app'))).toBe(true)
  })

  it('adds no root to a side-panel tab', async () => {
    await host('panel.mjs')
    expect(document.querySelector(`[${GUIDE_APP_ATTR}]`)).toBeNull()
  })

  it('keeps the page mounted across re-renders', async () => {
    mounts.n = 0
    const view = await host()
    view.rerender(<AppHost app={{ name: 'ledger-lens', enabled: true, manifest: { ui: { entry: 'index.mjs' } } }} />)
    await act(async () => { for (let i = 0; i < 5; i++) await Promise.resolve() })
    expect(mounts.n).toBe(1)
  })
})

describe('the guide title names the app as the person knows it', () => {
  function titleVars(action: ResolvedGuideAction | null, apps?: unknown) {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    if (apps !== undefined) client.setQueryData(['apps'], apps)
    const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>
    return renderHook(() => useGuideTitleVars(action), { wrapper }).result.current
  }
  const appShow = { id: 'app.show', titleKey: 'k', titleVars: { app: 'ledger-lens', label: 'Export' }, steps: [], enter: { kind: 'navigate', to: () => '/' } } as ResolvedGuideAction

  it('swaps in the display name from the cached app list', () => {
    expect(titleVars(appShow, [{ name: 'ledger-lens', displayName: 'Ledger Lens' }])).toEqual({ app: 'Ledger Lens', label: 'Export' })
  })

  it('keeps the checked name with no cached list or no row for the app', () => {
    expect(titleVars(appShow)).toEqual({ app: 'ledger-lens', label: 'Export' })
    expect(titleVars(appShow, [{ name: 'other-app', displayName: 'Other' }])).toEqual({ app: 'ledger-lens', label: 'Export' })
  })

  it('leaves every other action, and no action, as it is', () => {
    const other = { ...appShow, id: 'ui.find', titleVars: { label: 'Export' } } as ResolvedGuideAction
    expect(titleVars(other, [])).toEqual({ label: 'Export' })
    expect(titleVars(null)).toBeUndefined()
  })
})
