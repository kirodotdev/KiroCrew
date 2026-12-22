/**
 * A tour's next stop on the page the person is on is entered at the press of
 * Next or of the highlighted place, with no Continue card and no navigation.
 * The cases under "guards" keep what main already does (Continue, one report,
 * no stray `target_missing`) and pass before and after the change.
 *
 * The router is a real BrowserRouter over the window's history: the in-place
 * rule reads `window.location`, ahead of the router's own location.
 */
import { describe, it, expect, vi, beforeAll, beforeEach, afterEach } from 'vitest'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { BrowserRouter, useLocation, useNavigate } from 'react-router-dom'
import { http, HttpResponse } from 'msw'
import { useState, type ReactNode } from 'react'
import { server } from '../../integration/mocks/server'
import '../api/client'
import { store } from '../store'
import { setActiveSlot } from '../store/chatSlice'
import { NavigationLeaveGuardProvider, useGuardedLeave, useRegisterNavigationLeaveGuard } from '../components/NavigationLeaveGuard'
import { applyGuideUpdate, type Guide, type GuideAction } from '../api/guide'
import { _resetViewedThreadForTests } from '../lib/viewedThread'
import { i18nT } from '../i18n/t'
import { GuideProvider } from './GuideContext'
import { loadGuideEngine } from './guideEngineLoader'
import GuideLayer from './GuideLayer'
import GuideOfferCard from './GuideOfferCard'
import { GUIDE_TARGET_WAIT_MS } from './useGuideStepTracker'
import { GUIDE_BUILD_DIGEST, GUIDE_PLANS } from '../uiLocations/guidePlans.gen'
import { marks } from '../test/guideTargets'
import { waitFor, guide, claimed, LocationProbe, T0 } from '../test/GuideLayerTestUtils'
import type { Call } from '../test/GuideLayerTestUtils'

const base = vi.hoisted(() => ({ path: '' }))
vi.mock('../lib/basePath', async (importOriginal) => {
  const real = await importOriginal<typeof import('../lib/basePath')>()
  return { ...real, appPathname: (pathname: string = window.location.pathname) => real.appPathname(pathname, base.path) }
})

const PAGE = '/capabilities?tab=skills'
const STOPS = ['skills.add', 'skills.create', 'skills.refresh'] as const
const NOTES = ['First stop.', 'Second stop.', 'Third stop.']
const show = (location_id: string, note: string): GuideAction => ({ id: 'ui.show', params: { location_id }, build_digest: GUIDE_BUILD_DIGEST, note })
const samePageTour = () => guide({ actions: STOPS.map((id, i) => show(id, NOTES[i])) })

let calls: Call[]
let current: Guide
let qc: QueryClient
/** Progress answers wait here while a test holds them. */
let held: Array<() => void> | null
let refuseProgress: boolean

const progressCalls = () => calls.filter(c => c.path === '/api/guide/progress')
const stepText = () => screen.queryByTestId('guide-step-text')?.textContent ?? null
const release = () => { const r = held ?? []; held = null; r.forEach(fn => fn()) }
/** The gateway's answer to an `observed` report on a one-step stop. */
const advanced = (g: Guide): Guide => (g.action_index + 1 < g.actions.length
  ? { ...g, revision: g.revision + 1, action_index: g.action_index + 1, step_index: 0 }
  : { ...g, revision: g.revision + 1, status: 'completed' })

/** Whether *testId* was ever in the document since the call, however briefly. */
function everShown(testId: string): () => boolean {
  let seen = !!screen.queryByTestId(testId)
  const obs = new MutationObserver(() => { seen ||= !!document.querySelector(`[data-testid="${testId}"]`) })
  obs.observe(document.body, { childList: true, subtree: true })
  return () => { obs.disconnect(); return seen }
}

function Place({ id, onClick, onMouseDown }: { id: string; onClick?: () => void; onMouseDown?: () => void }) {
  return (
    <button
      type="button"
      onClick={onClick}
      onMouseDown={onMouseDown}
      data-testid={`place-${id}`}
      {...marks({ location: id }, (el) => {
        if (!el) return
        el.getBoundingClientRect = () => ({ top: 200, left: 40, width: 120, height: 28, right: 160, bottom: 228, x: 40, y: 200, toJSON: () => ({}) }) as DOMRect
      })}
    >
      {id}
    </button>
  )
}

function GoTo({ to }: { to: string }) {
  const navigate = useNavigate()
  return <button type="button" data-testid="go" onClick={() => navigate(to)}>go</button>
}

function renderTour(extra: ReactNode = STOPS.map(id => <Place key={id} id={id} />)) {
  qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <Provider store={store}>
      <QueryClientProvider client={qc}>
        <BrowserRouter basename={base.path || undefined}>
          <NavigationLeaveGuardProvider>
            <GuideProvider>
              <GuideLayer />
              <GuideOfferCard guideId="g1" slotKey="slot-A" />
              <LocationProbe />
              {extra}
            </GuideProvider>
          </NavigationLeaveGuardProvider>
        </BrowserRouter>
      </QueryClientProvider>
    </Provider>,
  )
}

/** Start from the chat (one history entry for the tour's page), on stop 1. */
async function startTour() {
  fireEvent.click(await screen.findByTestId('guide-start'))
  await waitFor(() => expect(stepText()).toBe(NOTES[0]))
  expect(screen.getByTestId('loc').textContent).toBe(PAGE)
}

async function pressNext() {
  await waitFor(() => expect((screen.getByTestId('guide-next') as HTMLButtonElement).disabled).toBe(false))
  fireEvent.click(screen.getByTestId('guide-next'))
}

/** Press the highlighted place once its press is watched (a passive effect of
 *  the outlining render). The answer is held until the press's after-handlers
 *  macrotask has run, as a real round trip outlasts it. */
async function pressPlace(id: string) {
  await screen.findByTestId('guide-target-outline')
  await act(async () => {})
  await act(async () => {})
  held = []
  fireEvent.click(screen.getByTestId(`place-${id}`))
  await act(async () => { await vi.advanceTimersByTimeAsync(0) })
  release()
}

/** A frame for the guide the gateway now holds, delivered as the socket delivers it. */
const deliverFrame = () => act(() => { applyGuideUpdate(qc, current) })

beforeAll(async () => { await loadGuideEngine() })

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true })
  vi.setSystemTime(T0)
  calls = []
  held = null
  refuseProgress = false
  current = samePageTour()
  _resetViewedThreadForTests()
  store.dispatch(setActiveSlot('slot-A'))
  window.history.replaceState(null, '', `${base.path}/chat/slot-A`)
  const record = async (name: string, request: Request) => {
    calls.push({ path: `/api/guide/${name}`, body: (await request.json()) as Record<string, unknown>, headers: request.headers })
  }
  server.use(
    http.get('/api/guide/pending', () => HttpResponse.json({ guides: [current] })),
    http.post('/api/guide/claim', async ({ request }) => { await record('claim', request); current = claimed(current); return HttpResponse.json({ guide: current }) }),
    http.post('/api/guide/progress', async ({ request }) => {
      await record('progress', request)
      if (!refuseProgress) current = advanced(current)
      if (held) await new Promise<void>(r => held!.push(r))
      if (refuseProgress) return HttpResponse.json({ error: 'boom' }, { status: 500 })
      return HttpResponse.json({ guide: current })
    }),
    http.post('/api/guide/cancel', async ({ request }) => {
      await record('cancel', request)
      current = { ...current, revision: current.revision + 1, status: 'cancelled' }
      return HttpResponse.json({ guide: current })
    }),
    ...['heartbeat', 'replan', 'dismiss'].map(name => http.post(`/api/guide/${name}`, async ({ request }) => { await record(name, request); return HttpResponse.json({ guide: current }) })),
  )
})

afterEach(() => {
  release()
  cleanup()
  base.path = ''
  vi.restoreAllMocks()
  vi.useRealTimers()
})

describe('a same-page tour goes straight to its next stop', () => {
  it('Next at stop 1 and 2 goes on with no Continue card, adds no history entry, and one Back leaves the page', async () => {
    renderTour()
    await startTour()
    const length = window.history.length
    const continued = everShown('guide-continue')
    await pressNext()
    await waitFor(() => expect(stepText()).toBe(NOTES[1]))
    await pressNext()
    await waitFor(() => expect(stepText()).toBe(NOTES[2]))
    await pressNext()
    expect((await screen.findByTestId('guide-result')).textContent).toContain(i18nT('components.guideLayer.finished_completed'))
    expect(continued()).toBe(false)
    expect(progressCalls()).toHaveLength(3)
    expect(window.history.length).toBe(length)
    expect(screen.getByTestId('loc').textContent).toBe(PAGE)
    act(() => { window.history.back() })
    await waitFor(() => expect(screen.getByTestId('loc').textContent).toBe('/chat/slot-A'))
  })

  it('pressing the highlighted place does the same at every stop', async () => {
    renderTour()
    await startTour()
    const length = window.history.length
    const continued = everShown('guide-continue')
    for (let i = 0; i < STOPS.length - 1; i += 1) {
      await pressPlace(STOPS[i])
      await waitFor(() => expect(stepText()).toBe(NOTES[i + 1]))
      expect(progressCalls()).toHaveLength(i + 1)
    }
    await pressPlace(STOPS[2])
    expect((await screen.findByTestId('guide-result')).textContent).toContain(i18nT('components.guideLayer.finished_completed'))
    expect(continued()).toBe(false)
    expect(window.history.length).toBe(length)
  })

  it('a frame landing before the answer shows exactly one stop 2 card and no Continue', async () => {
    renderTour()
    await startTour()
    const continued = everShown('guide-continue')
    held = []
    await pressNext()
    await waitFor(() => expect(held).toHaveLength(1))
    deliverFrame()
    await waitFor(() => expect(stepText()).toBe(NOTES[1]))
    release()
    await waitFor(() => expect(screen.getAllByTestId('guide-next')).toHaveLength(1))
    expect(screen.getAllByTestId('guide-step-text')).toHaveLength(1)
    expect(stepText()).toBe(NOTES[1])
    expect(continued()).toBe(false)
  })

  it('a sub-path build reads the address in the router\'s frame: no Continue', async () => {
    base.path = '/proxy/kirocrew'
    window.history.replaceState(null, '', `${base.path}/chat/slot-A`)
    renderTour()
    await startTour()
    expect(window.location.pathname).toBe(`${base.path}/capabilities`)
    const continued = everShown('guide-continue')
    await pressNext()
    await waitFor(() => expect(stepText()).toBe(NOTES[1]))
    expect(continued()).toBe(false)
  })

  it('a control whose leave asks first, with stop 2 seen while the dialog is open: after the confirm, "you left this step" with its way back', async () => {
    renderTour(<LeavingTour stop2Shown="always" />)
    await startTour()
    await pressPlace(STOPS[0])
    await screen.findByTestId('discard')
    await waitFor(() => expect(progressCalls()).toHaveLength(1))
    await waitFor(() => expect(stepText()).toBe(NOTES[1]))
    await screen.findByTestId('guide-target-outline')
    fireEvent.click(screen.getByTestId('discard-confirm'))
    await waitFor(() => expect(screen.getByTestId('loc').textContent).toBe('/apps'))
    await waitFor(() => expect(screen.getByText(i18nT('components.guideLayer.left_step'))).toBeTruthy())
    expect(screen.getByTestId('guide-go-back')).toBeTruthy()
    expect(screen.queryByTestId('guide-continue')).toBeNull()
    await act(async () => { await vi.advanceTimersByTimeAsync(GUIDE_TARGET_WAIT_MS + 2_000) })
    expect(progressCalls().filter(c => c.body.outcome === 'target_missing')).toHaveLength(0)
  })
})

/** Stop 1's place leaves for /apps through the page's leave guard, which opens a discard dialog. */
function LeavingTour({ stop2Shown }: { stop2Shown: 'always' | 'after-confirm' }) {
  const navigate = useNavigate()
  const guardedLeave = useGuardedLeave()
  const [resume, setResume] = useState<(() => void) | null>(null)
  const [confirmed, setConfirmed] = useState(false)
  // The draft lives on the tour's page: Start, from the chat, is never asked.
  const onPage = useLocation().pathname === '/capabilities'
  useRegisterNavigationLeaveGuard((r) => {
    if (!onPage) return true
    if (r) setResume(() => r)
    return false
  })
  return (
    <>
      <Place id={STOPS[0]} onClick={() => guardedLeave(() => navigate('/apps'))} />
      {(stop2Shown === 'always' || confirmed) && <Place id={STOPS[1]} />}
      <Place id={STOPS[2]} />
      {resume && (
        <div role="dialog" data-testid="discard">
          <button type="button" data-testid="discard-confirm" onClick={() => { setConfirmed(true); setResume(null); resume() }}>discard</button>
        </div>
      )}
    </>
  )
}

describe('guards: what main already does stays', () => {
  it('a next stop on another page keeps Continue', async () => {
    current = guide({ actions: [show('skills.add', NOTES[0]), show('apps.sources', NOTES[1])] })
    renderTour(<><Place id="skills.add" /><Place id="apps.sources" /></>)
    await startTour()
    await pressNext()
    expect(await screen.findByTestId('guide-continue')).toBeTruthy()
    expect(screen.getByTestId('loc').textContent).toBe(PAGE)
  })

  it('a caution stop\'s confirm keeps Continue', async () => {
    const plan = GUIDE_PLANS['skills.add'] as { placements: { steps: { caution?: true }[] }[] }
    const lasts = plan.placements.map(p => p.steps[p.steps.length - 1])
    for (const st of lasts) st.caution = true
    try {
      renderTour(<><span {...marks({ confirm: '' })}><Place id={STOPS[0]} /></span><Place id={STOPS[1]} /><Place id={STOPS[2]} /></>)
      await startTour()
      await pressPlace(STOPS[0])
      await waitFor(() => expect(progressCalls()).toHaveLength(1))
      expect(await screen.findByTestId('guide-continue')).toBeTruthy()
    } finally {
      for (const st of lasts) delete st.caution
    }
  })

  it('a double Next makes one progress call', async () => {
    renderTour()
    await startTour()
    await pressNext()
    fireEvent.click(screen.getByTestId('guide-next'))
    await waitFor(() => expect(stepText() === NOTES[1] || !!screen.queryByTestId('guide-continue')).toBe(true))
    expect(progressCalls()).toHaveLength(1)
  })

  it('a rejected report keeps Next and its error, and a later move to stop 2 shows Continue', async () => {
    renderTour()
    await startTour()
    refuseProgress = true
    await pressNext()
    await screen.findByTestId('guide-error')
    expect(stepText()).toBe(NOTES[0])
    expect(screen.getByTestId('guide-next')).toBeTruthy()
    current = advanced(current)
    deliverFrame()
    expect(await screen.findByTestId('guide-continue')).toBeTruthy()
  })

  it('Cancel with the report held navigates nowhere, and a frame during its wait shows no stop 2 card and sends nothing more', async () => {
    renderTour()
    await startTour()
    const length = window.history.length
    held = []
    await pressNext()
    await waitFor(() => expect(held).toHaveLength(1))
    fireEvent.click(screen.getByRole('button', { name: i18nT('components.guideLayer.cancel_guide') }))
    deliverFrame()
    await act(async () => { await vi.advanceTimersByTimeAsync(1_000) })
    expect(stepText()).not.toBe(NOTES[1])
    expect(screen.queryByTestId('guide-next')).toBeNull()
    release()
    await waitFor(() => expect(calls.filter(c => c.path === '/api/guide/cancel')).toHaveLength(1))
    await act(async () => { await vi.advanceTimersByTimeAsync(1_000) })
    expect(progressCalls()).toHaveLength(1)
    expect(stepText()).toBeNull()
    expect(screen.getByTestId('loc').textContent).toBe(PAGE)
    expect(window.history.length).toBe(length)
  })

  it('the person leaving while the report is held: the frame and answer land, Continue shows and nothing reports a missing target', async () => {
    renderTour(<>{STOPS.map(id => <Place key={id} id={id} />)}<GoTo to="/apps" /></>)
    await startTour()
    held = []
    await pressNext()
    await waitFor(() => expect(held).toHaveLength(1))
    fireEvent.click(screen.getByTestId('go'))
    await waitFor(() => expect(screen.getByTestId('loc').textContent).toBe('/apps'))
    deliverFrame()
    release()
    expect(await screen.findByTestId('guide-continue')).toBeTruthy()
    await act(async () => { await vi.advanceTimersByTimeAsync(GUIDE_TARGET_WAIT_MS + 2_000) })
    expect(screen.getByTestId('guide-continue')).toBeTruthy()
    expect(screen.getByTestId('loc').textContent).toBe('/apps')
    expect(progressCalls().filter(c => c.body.outcome === 'target_missing')).toHaveLength(0)
  })

  it('a control whose leave asks first, with stop 2 absent until the confirm: Continue on the destination', async () => {
    renderTour(<LeavingTour stop2Shown="after-confirm" />)
    await startTour()
    await pressPlace(STOPS[0])
    await screen.findByTestId('discard')
    await waitFor(() => expect(progressCalls()).toHaveLength(1))
    await waitFor(() => expect(stepText()).not.toBe(NOTES[0]))
    fireEvent.click(screen.getByTestId('discard-confirm'))
    await waitFor(() => expect(screen.getByTestId('loc').textContent).toBe('/apps'))
    expect(await screen.findByTestId('guide-continue')).toBeTruthy()
    await act(async () => { await vi.advanceTimersByTimeAsync(GUIDE_TARGET_WAIT_MS + 2_000) })
    expect(progressCalls().filter(c => c.body.outcome === 'target_missing')).toHaveLength(0)
  })

  it('a control whose handler pushes a route marks nothing: back on the page, Continue still shows', async () => {
    renderTour(<><GoingPlace /><Place id={STOPS[1]} /><Place id={STOPS[2]} /></>)
    await startTour()
    await pressPlace(STOPS[0])
    await waitFor(() => expect(screen.getByTestId('loc').textContent).toBe('/apps'))
    expect(await screen.findByTestId('guide-continue')).toBeTruthy()
    act(() => { window.history.back() })
    await waitFor(() => expect(screen.getByTestId('loc').textContent).toBe(PAGE))
    await act(async () => { await vi.advanceTimersByTimeAsync(1_000) })
    expect(screen.getByTestId('guide-continue')).toBeTruthy()
  })

  it('a control whose handler moves the page to where the next stop stays put still shows Continue', async () => {
    renderTour(<><MovingPlace /><Place id={STOPS[1]} /><Place id={STOPS[2]} /></>)
    await startTour()
    await pressPlace(STOPS[0])
    await waitFor(() => expect(screen.getByTestId('loc').textContent).toBe(`${PAGE}&moved=1`))
    expect(await screen.findByTestId('guide-continue')).toBeTruthy()
  })

  it('a control that moves the page as its press begins, before the click, still shows Continue', async () => {
    renderTour(<><PressMovingPlace /><Place id={STOPS[1]} /><Place id={STOPS[2]} /></>)
    await startTour()
    await screen.findByTestId('guide-target-outline')
    await act(async () => {})
    await act(async () => {})
    fireEvent.pointerDown(screen.getByTestId(`place-${STOPS[0]}`))
    fireEvent.mouseDown(screen.getByTestId(`place-${STOPS[0]}`))
    fireEvent.mouseUp(screen.getByTestId(`place-${STOPS[0]}`))
    await waitFor(() => expect(screen.getByTestId('loc').textContent).toBe(`${PAGE}&moved=1`))
    await pressPlace(STOPS[0])
    expect(await screen.findByTestId('guide-continue')).toBeTruthy()
    expect(screen.getByTestId('loc').textContent).toBe(`${PAGE}&moved=1`)
  })
})

function GoingPlace() {
  const navigate = useNavigate()
  return <Place id={STOPS[0]} onClick={() => navigate('/apps')} />
}

/** Stop 1's place pushes its own page with one more query parameter. */
function MovingPlace() {
  const navigate = useNavigate()
  return <Place id={STOPS[0]} onClick={() => navigate(`${PAGE}&moved=1`)} />
}

/** The same move on mousedown, as a Radix tab trigger switches. */
function PressMovingPlace() {
  const navigate = useNavigate()
  return <Place id={STOPS[0]} onMouseDown={() => navigate(`${PAGE}&moved=1`)} />
}
