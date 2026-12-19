/**
 * Guide links, the tab's half (`docs/request-for-change/rfc-guide-links.md`):
 * what a press may open (B1-B4), that rendering does nothing (B5), the one
 * press that starts the guide, and what the person sees when it cannot.
 */
import { readdirSync, readFileSync, statSync } from 'node:fs'
import path from 'node:path'
import { describe, it, expect, beforeAll, beforeEach, afterEach, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { http, HttpResponse } from 'msw'
import { server } from '../../integration/mocks/server'
import '../api/client'
import { store } from '../store'
import { sseConnected, sseDisconnected } from '../store/dashboardSlice'
import { TAB_ID } from '../api/tabId'
import { NavigationLeaveGuardProvider } from '../components/NavigationLeaveGuard'
import MarkdownRenderer from '../components/MarkdownRenderer'
import { SETTINGS_REGISTRY } from '../components/commandPalette/settingsRegistry.gen'
import { settingsRoute } from '../components/commandPalette/settingsRoute'
import { GUIDE_CAUTION_LOCATIONS, GUIDE_PLANS } from '../uiLocations/guidePlans.gen'
import { i18nT } from '../i18n/t'
import type { Guide } from '../api/guide'
import { GuideProvider } from './GuideContext'
import { loadGuideEngine } from './guideEngineLoader'
import GuideLinkNotice from './guideLinkNotice'
import GoLinkPage from './GoLinkPage'
import GoLink from './GoLink'
import { guideLinkPath, isGuideLinkHref, parseGuideLink, resolveGuideLink } from './guideLinks'
import { isSensitiveSetting, isTrustRootLocationId } from './findTargetPolicy'
import { isLinkGuidableSetting } from './guideLinkRule'
import { LocationProbe } from '../test/GuideLayerTestUtils'
import { Navigate, Route, Routes, useNavigate } from 'react-router-dom'
import { announceGuideLinkNotice } from './guideLinkEvents'

const guidable = SETTINGS_REGISTRY.find(e => isLinkGuidableSetting(e) && e.tab === 'browser')!
const leftOut = SETTINGS_REGISTRY.find(e => !isLinkGuidableSetting(e) && !isSensitiveSetting(e))!
const sensitive = SETTINGS_REGISTRY.find(e => e.tab === 'security')!

describe('what a link may open (B1-B4)', () => {
  it('parses only /go/<kind>/<id>', () => {
    expect(parseGuideLink('/go/setting/a.b')).toEqual({ kind: 'setting', id: 'a.b' })
    expect(parseGuideLink('/go/setting/a.b?x=1')).toEqual({ kind: 'setting', id: 'a.b' })
    for (const href of ['/settings/browser', '/go/setting', '/go/setting/a/b', 'https://x/go/setting/a', '', undefined]) {
      expect(isGuideLinkHref(href)).toBe(false)
    }
    expect(guideLinkPath('place', 'chat.older-sessions')).toBe('/go/place/chat.older-sessions')
  })

  it('opens a guidable setting as settings.show, with its registry route as the fallback', () => {
    const res = resolveGuideLink(guideLinkPath('setting', guidable.id))
    expect(res).toEqual({ ok: true, kind: 'setting', id: guidable.id, action: { id: 'settings.show', params: { setting_id: guidable.id } }, fallbackRoute: settingsRoute(guidable) })
  })

  it('refuses every setting the gateway leaves out, the ceiling first', () => {
    expect(resolveGuideLink(guideLinkPath('setting', leftOut.id))).toEqual({ ok: false, reason: 'refused' })
    expect(resolveGuideLink(guideLinkPath('setting', sensitive.id))).toEqual({ ok: false, reason: 'refused' })
    for (const e of SETTINGS_REGISTRY) {
      if (!isLinkGuidableSetting(e) || isSensitiveSetting(e)) expect(resolveGuideLink(guideLinkPath('setting', e.id)).ok, e.id).toBe(false)
    }
  })

  it('opens a place only when it is curated, off the ceiling and not a removal', () => {
    expect(resolveGuideLink('/go/place/auto:settings.tab.security:x')).toEqual({ ok: false, reason: 'refused' })
    expect(resolveGuideLink(guideLinkPath('place', GUIDE_CAUTION_LOCATIONS[0]))).toEqual({ ok: false, reason: 'refused' })
    let opened = 0
    for (const [id, plan] of Object.entries(GUIDE_PLANS)) {
      const res = resolveGuideLink(guideLinkPath('place', id))
      if (!res.ok) continue
      opened += 1
      expect(res.action).toEqual({ id: 'ui.show', params: { location_id: id } })
      expect(isTrustRootLocationId(id) || GUIDE_CAUTION_LOCATIONS.includes(id)).toBe(false)
      for (const p of plan.placements) for (const st of p.steps) expect(st.caution, id).not.toBe(true)
    }
    expect(opened).toBeGreaterThan(0)
  })

  it('opens a setting whose id a label rename moved, by its old id', () => {
    const current = resolveGuideLink(guideLinkPath('setting', 'developer.kiro-agent-sub-agents'))
    expect(current).not.toEqual({ ok: false, reason: 'unknown' })
    expect(resolveGuideLink(guideLinkPath('setting', 'developer.kas-sub-agents'))).toEqual(current)
  })

  it('says unknown for an id this build does not have', () => {
    expect(resolveGuideLink('/go/setting/no.such-setting')).toEqual({ ok: false, reason: 'unknown' })
    expect(resolveGuideLink('/go/place/no.such-place')).toEqual({ ok: false, reason: 'unknown' })
    expect(resolveGuideLink('/go/other/x')).toEqual({ ok: false, reason: 'unknown' })
  })
})

describe('no dead links', () => {
  const SRC = path.resolve(__dirname, '..')
  const files = (dir: string): string[] => readdirSync(dir).flatMap(name => {
    const full = path.join(dir, name)
    if (statSync(full).isDirectory()) return name === 'node_modules' ? [] : files(full)
    return /\.(tsx?|json)$/.test(name) && !/\.test\.tsx?$/.test(name) ? [full] : []
  })

  it('every authored GoLink and /go/ link names a place a link may open', () => {
    const found: string[] = []
    for (const file of files(SRC)) {
      const text = readFileSync(file, 'utf-8')
      for (const m of text.matchAll(/<GoLink\s+kind="(setting|place)"\s+id="([^"]+)"/g)) found.push(guideLinkPath(m[1] as 'setting' | 'place', m[2]))
      for (const m of text.matchAll(/\(\/go\/(setting|place)\/([A-Za-z0-9_.:-]+)\)/g)) found.push(`/go/${m[1]}/${m[2]}`)
    }
    for (const href of found) expect(resolveGuideLink(href).ok, href).toBe(true)
  })
})

let opens: Record<string, unknown>[]
let answer: () => Response

function renderWith(ui: React.ReactNode, at = '/chat/slot-A') {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <Provider store={store}>
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={[at]}>
          <NavigationLeaveGuardProvider>
            <GuideProvider>
              {ui}
              <GuideLinkNotice />
              <LocationProbe />
            </GuideProvider>
          </NavigationLeaveGuardProvider>
        </MemoryRouter>
      </QueryClientProvider>
    </Provider>,
  )
}

const opened = (sid: string): Guide => ({
  guide_id: 'gl1', slot_key: `guide-link:${TAB_ID}`, status: 'active', revision: 2, owner_tab: TAB_ID,
  action_index: 0, step_index: 0, actions: [{ id: 'settings.show', params: { setting_id: sid } }],
  reason: '', expires_at: null, lease_expires_at: null,
})

// No guide is drawn until the lazily imported guide engine lands, and only
// the first test to render one pays that import. Load it once up front, so an
// offer's findBy waits on the pending read alone however slow the import is.
beforeAll(async () => { await loadGuideEngine() })

beforeEach(() => {
  opens = []
  answer = () => HttpResponse.json(opened(guidable.id))
  server.use(
    http.get('/api/guide/pending', () => HttpResponse.json({ guides: [] })),
    http.post('/api/guide/open', async ({ request }) => {
      opens.push((await request.json()) as Record<string, unknown>)
      return answer()
    }),
  )
})

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

const md = (href: string) => <MarkdownRenderer content={`See [the setting](${href}).`} />

describe('a press (B5, one step)', () => {
  it('rendering a message with a link sends nothing and moves nothing', async () => {
    renderWith(md(guideLinkPath('setting', guidable.id)))
    const link = await screen.findByRole('link', { name: 'the setting' })
    expect(link.getAttribute('href')).toBe(guideLinkPath('setting', guidable.id))
    await act(async () => {})
    expect(opens).toEqual([])
    expect(screen.getByTestId('loc').textContent).toBe('/chat/slot-A')
  })

  it('one plain press opens the guide in this tab and walks to the setting', async () => {
    renderWith(md(guideLinkPath('setting', guidable.id)))
    fireEvent.click(await screen.findByRole('link', { name: 'the setting' }))
    await waitFor(() => expect(opens).toHaveLength(1))
    expect(opens[0]).toEqual({ tab_id: TAB_ID, actions: [{ id: 'settings.show', params: { setting_id: guidable.id } }], placements: [null] })
    await waitFor(() => expect(screen.getByTestId('loc').textContent).toBe(settingsRoute(guidable)))
  })

  it('a modified press is left to the browser', async () => {
    renderWith(md(guideLinkPath('setting', guidable.id)))
    fireEvent.click(await screen.findByRole('link', { name: 'the setting' }), { metaKey: true })
    await act(async () => {})
    expect(opens).toEqual([])
  })

  it('a link the tab refuses asks nothing and shows the notice, which closes', async () => {
    renderWith(md(guideLinkPath('setting', leftOut.id)))
    fireEvent.click(await screen.findByRole('link', { name: 'the setting' }))
    const notice = await screen.findByTestId('guide-link-notice')
    expect(notice.textContent).toContain(i18nT('components.guideLinkNotice.refused'))
    expect(notice.textContent).toContain(i18nT('components.guideLinkNotice.open_settings'))
    // This tab's own check, before any request: not an error.
    expect(screen.queryByTestId('guide-link-error')).toBeNull()
    expect(opens).toEqual([])
    expect(screen.getByTestId('loc').textContent).toBe('/chat/slot-A')
    fireEvent.click(screen.getByRole('button', { name: i18nT('components.notifications.notificationBanner.dismiss_notification') }))
    expect(screen.queryByTestId('guide-link-notice')).toBeNull()
  })

  it('an unknown id shows the notice with the way to update', async () => {
    renderWith(md('/go/setting/no.such-setting'))
    fireEvent.click(await screen.findByRole('link', { name: 'the setting' }))
    const notice = await screen.findByTestId('guide-link-notice')
    expect(notice.textContent).toContain(i18nT('components.guideLinkNotice.unknown'))
    expect(notice.textContent).toContain(i18nT('components.guideLinkNotice.check_updates'))
    // The way forward opens the About page, where the update check is.
    fireEvent.click(screen.getByRole('link', { name: i18nT('components.guideLinkNotice.check_updates') }))
    await waitFor(() => expect(screen.getByTestId('loc').textContent).toBe('/settings/about'))
    expect(screen.queryByTestId('guide-link-notice')).toBeNull()
  })

  it('a gateway refusal shows the notice and never opens the route', async () => {
    answer = () => HttpResponse.json({ error: 'no', code: 'link_refused' }, { status: 403 })
    renderWith(md(guideLinkPath('setting', guidable.id)))
    fireEvent.click(await screen.findByRole('link', { name: 'the setting' }))
    await screen.findByTestId('guide-link-notice')
    // A failed request: the shared error surface, with the same words.
    expect(screen.getByTestId('guide-link-error').textContent).toContain(i18nT('components.guideLinkNotice.refused'))
    expect(screen.getByTestId('loc').textContent).toBe('/chat/slot-A')
  })

  it('an older gateway without the route opens the plain route', async () => {
    answer = () => new HttpResponse('404: Not Found', { status: 404 })
    renderWith(md(guideLinkPath('setting', guidable.id)))
    fireEvent.click(await screen.findByRole('link', { name: 'the setting' }))
    await waitFor(() => expect(screen.getByTestId('loc').textContent).toBe(settingsRoute(guidable)))
    expect(screen.queryByTestId('guide-link-notice')).toBeNull()
  })
})

describe('a link outside the provider', () => {
  function renderOutside() {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    return render(
      <Provider store={store}>
        <QueryClientProvider client={qc}>
          <MemoryRouter initialEntries={['/chat/slot-A']}>
            <NavigationLeaveGuardProvider>
              <GuideProvider><LocationProbe /></GuideProvider>
              <GoLink kind="setting" id={guidable.id}>outside</GoLink>
            </NavigationLeaveGuardProvider>
          </MemoryRouter>
        </QueryClientProvider>
      </Provider>,
    )
  }

  it('hands its press to the provider in the same window', async () => {
    renderOutside()
    fireEvent.click(await screen.findByRole('link', { name: 'outside' }))
    await waitFor(() => expect(opens).toHaveLength(1))
  })

  it('cannot be started by a script event without a press', async () => {
    renderOutside()
    await screen.findByRole('link', { name: 'outside' })
    act(() => { window.dispatchEvent(new CustomEvent('kc:guide-link-open', { detail: { href: guideLinkPath('setting', guidable.id) }, cancelable: true })) })
    await act(async () => {})
    expect(opens).toEqual([])
  })
})

describe('review fixes', () => {
  it('a backticked label still opens the link', async () => {
    renderWith(<MarkdownRenderer content={`See [\`Which browser\`](${guideLinkPath('setting', guidable.id)}).`} />)
    const link = await screen.findByRole('link')
    fireEvent.click(link.querySelector('code') ?? link)
    await waitFor(() => expect(opens).toHaveLength(1))
  })

  it('the latest press wins over a slower earlier answer', async () => {
    const other = SETTINGS_REGISTRY.find(e => isLinkGuidableSetting(e) && e.tab === 'about')!
    let release: () => void = () => undefined
    const gate = new Promise<void>(r => { release = r })
    const cancels: unknown[] = []
    server.use(
      http.post('/api/guide/open', async ({ request }) => {
        opens.push((await request.json()) as Record<string, unknown>)
        await gate
        return HttpResponse.json(opened(guidable.id))
      }),
      http.post('/api/guide/cancel', async ({ request }) => {
        cancels.push(await request.json())
        return HttpResponse.json({ ...opened(guidable.id), status: 'cancelled', owner_tab: null })
      }),
    )
    renderWith(<MarkdownRenderer content={`[first](${guideLinkPath('setting', guidable.id)}) [second](${guideLinkPath('setting', other.id)})`} />)
    fireEvent.click(await screen.findByRole('link', { name: 'first' }))
    await waitFor(() => expect(opens).toHaveLength(1))
    fireEvent.click(screen.getByRole('link', { name: 'second' }))
    await waitFor(() => expect(screen.getByTestId('loc').textContent).toBe(settingsRoute(other)))
    release()
    await waitFor(() => expect(cancels).toHaveLength(1))
    expect(screen.getByTestId('loc').textContent).toBe(settingsRoute(other))
  })

  it('the notice survives the automatic redirects of a direct load', async () => {
    store.dispatch(sseConnected())
    renderWith(<Routes><Route path="/go/:kind/:id" element={<GoLinkPage />} /><Route path="/" element={<Navigate to="/chat" replace />} /><Route path="*" element={null} /></Routes>, '/go/setting/no.such-setting')
    await waitFor(() => expect(screen.getByTestId('loc').textContent).toBe('/chat'))
    expect(screen.getByTestId('guide-link-notice').textContent).toContain(i18nT('components.guideLinkNotice.unknown'))
  })
})

describe('the notice leaves', () => {
  function Nav() {
    const navigate = useNavigate()
    return <button type="button" onClick={() => navigate('/settings')}>elsewhere</button>
  }

  it('shows one notice at a time, the latest press replacing it', async () => {
    renderWith(<></>)
    act(() => { announceGuideLinkNotice('refused') })
    act(() => { announceGuideLinkNotice('unknown') })
    const notices = await screen.findAllByTestId('guide-link-notice')
    expect(notices).toHaveLength(1)
    expect(notices[0].textContent).toContain(i18nT('components.guideLinkNotice.unknown'))
  })

  it('a guide engine load failure says to reload, with a Reload page button', async () => {
    renderWith(<></>)
    act(() => { announceGuideLinkNotice('load_failed', {}) })
    const notice = await screen.findByTestId('guide-link-error')
    expect(notice.textContent).toContain(i18nT('components.guideLayer.engine_load_failed_reload'))
    expect(notice.textContent).not.toContain(i18nT('components.guideLinkNotice.refused'))
    const reload = vi.spyOn(window.location, 'reload').mockImplementation(() => {})
    fireEvent.click(screen.getByRole('button', { name: i18nT('components.errorBoundary.reload_page') }))
    expect(reload).toHaveBeenCalledTimes(1)
  })

  it('goes away when the person leaves the page it appeared on', async () => {
    renderWith(<Nav />)
    act(() => { announceGuideLinkNotice('refused') })
    await screen.findByTestId('guide-link-notice')
    fireEvent.click(screen.getByRole('button', { name: 'elsewhere' }))
    await waitFor(() => expect(screen.queryByTestId('guide-link-notice')).toBeNull())
    act(() => { announceGuideLinkNotice('unknown') })
    expect(await screen.findByTestId('guide-link-notice')).toBeTruthy()
  })
})

describe('the /go page', () => {
  it('retries while the gateway has not registered this tab yet', async () => {
    let refusals = 1
    server.use(http.post('/api/guide/open', async ({ request }) => {
      opens.push((await request.json()) as Record<string, unknown>)
      if (refusals > 0) { refusals -= 1; return HttpResponse.json({ error: 'no', code: 'not_own_tab' }, { status: 403 }) }
      return HttpResponse.json(opened(guidable.id))
    }))
    store.dispatch(sseConnected())
    renderWith(<Routes><Route path="/go/:kind/:id" element={<GoLinkPage />} /><Route path="*" element={null} /></Routes>, guideLinkPath('setting', guidable.id))
    await waitFor(() => expect(opens).toHaveLength(2), { timeout: 3000 })
    await waitFor(() => expect(screen.getByTestId('loc').textContent).toBe(settingsRoute(guidable)))
  })

  it('waits for the socket, then opens the guide and leaves /go', async () => {
    store.dispatch(sseDisconnected(null))
    renderWith(<Routes><Route path="/go/:kind/:id" element={<GoLinkPage />} /><Route path="*" element={null} /></Routes>, guideLinkPath('setting', guidable.id))
    await act(async () => {})
    expect(opens).toEqual([])
    store.dispatch(sseConnected())
    await waitFor(() => expect(opens).toHaveLength(1))
    await waitFor(() => expect(screen.getByTestId('loc').textContent).toBe(settingsRoute(guidable)))
  })
})
