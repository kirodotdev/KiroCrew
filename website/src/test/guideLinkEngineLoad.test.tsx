import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter, useLocation, useNavigate } from 'react-router-dom'
import { store } from '../store'
import { guideApi } from '../api/guide'
import { GuideProvider, useGuide } from '../guide/GuideContext'
import * as linkEvents from '../guide/guideLinkEvents'
import GuideLinkNotice from '../guide/guideLinkNotice'
import { NavigationLeaveGuardProvider, useRegisterNavigationLeaveGuard } from '../components/NavigationLeaveGuard'
import { attachReport, type ErrorReport } from '../utils/errorReport'
import { i18nT } from '../i18n/t'

const loader = vi.hoisted(() => ({
  load: vi.fn<() => Promise<unknown>>(),
  loaded: false,
  resolveLink: vi.fn(() => ({ ok: false, reason: 'refused' })),
}))
vi.mock('../guide/guideEngineLoader', () => ({
  loadGuideEngine: loader.load,
  loadedGuideEngine: () => loader.loaded ? { resolveGuideLink: loader.resolveLink } : null,
  useGuideEngine: () => null,
}))

const href = '/go/place/chat.older-sessions'
const mayLeave = vi.fn(() => true)
let qc: QueryClient

function Press() {
  const guide = useGuide()!
  const location = useLocation()
  const navigate = useNavigate()
  useRegisterNavigationLeaveGuard(mayLeave)
  return <>
    <button onClick={() => guide.openLink(href, { replace: true })}>Open</button>
    <button onClick={() => guide.openLink('/go/place/chat.composer')}>Supersede</button>
    <button onClick={() => navigate('/members')}>Move</button>
    <output data-testid="location">{location.pathname}</output>
  </>
}

function renderPress() {
  qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <Provider store={store}>
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={[href]}>
          <NavigationLeaveGuardProvider>
            <GuideProvider><Press /><GuideLinkNotice /></GuideProvider>
          </NavigationLeaveGuardProvider>
        </MemoryRouter>
      </QueryClientProvider>
    </Provider>,
  )
  fireEvent.click(screen.getByRole('button', { name: 'Open' }))
  expect(loader.load).toHaveBeenCalledTimes(1)
}

beforeEach(() => {
  loader.load.mockReset()
  loader.loaded = false
  loader.resolveLink.mockClear()
  mayLeave.mockReset().mockReturnValue(true)
  vi.spyOn(guideApi, 'pending').mockResolvedValue({ guides: [] })
})
afterEach(() => { cleanup(); qc?.clear(); vi.restoreAllMocks() })

it.each([
  ['Move', 'reject'], ['Supersede', 'reject'],
  ['Move', 'resolve'], ['Supersede', 'resolve'],
] as const)('ignores a loader %s-abandoned press on %s', async (abandon, outcome) => {
  let resolve!: () => void
  let reject!: (error: Error) => void
  const pending = new Promise<void>((yes, no) => { resolve = yes; reject = no })
  // A superseding press stays pending, independently of the abandoned load.
  loader.load.mockReturnValueOnce(pending).mockReturnValue(new Promise(() => {}))
  const notice = vi.spyOn(linkEvents, 'announceGuideLinkNotice')
  renderPress()
  fireEvent.click(screen.getByRole('button', { name: abandon }))
  const location = screen.getByTestId('location').textContent

  // Settle the guideEngineLoader import seam before asserting absent side effects.
  await act(async () => {
    if (outcome === 'reject') reject(new Error('guide chunk unavailable'))
    else { loader.loaded = true; resolve() }
    await pending.catch(() => {})
  })
  expect(screen.getByTestId('location').textContent).toBe(location)
  expect(notice).not.toHaveBeenCalled()
  expect(loader.resolveLink).not.toHaveBeenCalled()
  expect(mayLeave).not.toHaveBeenCalled()
})

it.each([true, false])('reports a load failure and respects the live leave guard (%s)', async (allowLeave) => {
  let reject!: (error: Error) => void
  const pending = new Promise<void>((_yes, no) => { reject = no })
  loader.load.mockReturnValue(pending)
  const notice = vi.spyOn(linkEvents, 'announceGuideLinkNotice')
  const report: ErrorReport = { id: 'load-failure', at: 0, source: 'window', message: 'guide chunk unavailable', route: href }
  const error = attachReport(new Error(report.message), report)
  renderPress()
  // Work can become dirty while the guideEngineLoader import is pending.
  mayLeave.mockReturnValue(allowLeave)
  await act(async () => { reject(error); await pending.catch(() => {}) })

  expect(notice).toHaveBeenCalledExactlyOnceWith('load_failed', { report })
  const shown = screen.getByTestId('guide-link-error')
  expect(shown.getAttribute('role')).toBe('alert')
  expect(shown.textContent).toContain(i18nT('components.guideLayer.engine_load_failed_reload'))
  expect(shown.textContent).not.toContain(i18nT('components.guideLinkNotice.refused'))
  expect(mayLeave).toHaveBeenCalledTimes(1)
  expect(screen.getByTestId('location').textContent).toBe(allowLeave ? '/' : href)
})

it('replays the current link with its replace option after loading', async () => {
  let resolve!: () => void
  const pending = new Promise<void>(yes => { resolve = yes })
  loader.load.mockReturnValue(pending)
  renderPress()
  await act(async () => { loader.loaded = true; resolve(); await pending })
  expect(loader.resolveLink).toHaveBeenCalledExactlyOnceWith(href)
  expect(screen.getByTestId('location').textContent).toBe('/')
})
