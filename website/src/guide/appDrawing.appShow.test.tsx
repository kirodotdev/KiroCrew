/**
 * An agent's `app.show` guide on an app's page, drawn by that app's own
 * components (`useGuideUi`): the same components and props as the page's own
 * steps (`PageGuide.test.tsx`), reporting through the guide's own calls.
 */
import { describe, it, expect, afterEach, beforeAll, beforeEach, vi } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { http, HttpResponse } from 'msw'
import { server } from '../../integration/mocks/server'
import '../api/client'
import { store } from '../store'
import { setActiveSlot } from '../store/chatSlice'
import { NavigationLeaveGuardProvider } from '../components/NavigationLeaveGuard'
import type { Guide } from '../api/guide'
import { _resetViewedThreadForTests } from '../lib/viewedThread'
import { AppGuide, useGuideUi, type GuideStepProps, type GuideUi } from '../app-sdk/appGuide'
import { GuideProvider } from './GuideContext'
import { loadGuideEngine } from './guideEngineLoader'
import GuideLayer from './GuideLayer'
import GuideOfferCard from './GuideOfferCard'
import AppGuideHost from './AppGuideHost'
import { appTargetRef, guideAppRootProps } from './appTargets'
import { claimed, guide, tickTracker, waitFor } from '../test/GuideLayerTestUtils'
import './PageGuide'

const APP = 'ledger-lens'
const show = (target: string, label: string, over: Record<string, unknown> = {}) => ({ id: 'app.show', params: { app: APP, target }, label, page: '', ...over })

let current: Guide
let outcomes: string[]

function Control({ id }: { id: string }) {
  const own = appTargetRef(APP, id)
  return (
    <button type="button" ref={(el) => {
      if (el) el.getBoundingClientRect = () => ({ top: 100, left: 120, width: 60, height: 24, right: 180, bottom: 124, x: 120, y: 100, toJSON: () => ({}) }) as DOMRect
      own?.(el)
    }}>{id}</button>
  )
}

const seen: GuideStepProps[] = []
function Bubble(props: GuideStepProps) {
  seen.push(props)
  return (
    <div data-testid="bubble">
      {`${props.text} (${props.step}/${props.total})`}
      <button type="button" onClick={() => { props.next(); props.next() }}>Go on</button>
      <button type="button" onClick={props.close}>Stop</button>
    </div>
  )
}
const Circle = () => <i data-testid="circle" />
const Broken = () => { throw new Error('bad drawing') }

function Page({ ui, own, exportShown }: { ui: GuideUi; own: boolean; exportShown: boolean }) {
  useGuideUi(ui)
  return (
    <>
      {exportShown && <Control id="export" />}
      <Control id="filter" />
      {own && <AppGuide steps={[{ target: 'filter', text: 'The page\'s own step.' }]} step={0} onStep={() => {}} />}
    </>
  )
}

/** Renders the page and starts the agent's guide; the result shows or hides the Export control. */
async function start(ui: GuideUi, own = false) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const tree = (exportShown: boolean) => (
    <Provider store={store}>
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={[`/apps/${APP}`]}>
          <NavigationLeaveGuardProvider>
            <GuideProvider>
              <GuideLayer />
              <GuideOfferCard guideId="g1" slotKey="slot-A" />
              <AppGuideHost app={APP} displayName="Ledger Lens" active>
                <div {...guideAppRootProps(APP)}><Page ui={ui} own={own} exportShown={exportShown} /></div>
              </AppGuideHost>
            </GuideProvider>
          </NavigationLeaveGuardProvider>
        </MemoryRouter>
      </QueryClientProvider>
    </Provider>
  )
  const view = render(tree(true))
  fireEvent.click(await screen.findByTestId('guide-start'))
  // The agent's note is drawn only by its step, never by the page's own
  // guide; then its control is drawn, by the app or by us.
  await waitFor(() => expect(screen.getByTestId('guide-step-note')).toBeTruthy(), { timeout: 5000 })
  await waitFor(() => expect(screen.queryByTestId('bubble') ?? screen.queryByTestId('guide-target-outline')).toBeTruthy())
  return (exportShown: boolean) => view.rerender(tree(exportShown))
}

beforeAll(async () => { await loadGuideEngine() })

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true })
  seen.length = 0
  outcomes = []
  current = guide({ actions: [show('export', 'Export', { note: 'Your boss asks for this file.' }), show('filter', 'Filter', { caution: true })] })
  _resetViewedThreadForTests()
  store.dispatch(setActiveSlot('slot-A'))
  server.use(
    http.get('/api/guide/pending', () => HttpResponse.json({ guides: [current] })),
    http.post('/api/guide/claim', () => { current = claimed(current); return HttpResponse.json({ guide: current }) }),
    http.post('/api/guide/progress', async ({ request }) => {
      const body = (await request.json()) as { outcome: string }
      outcomes.push(body.outcome)
      const last = current.action_index + 1 >= current.actions.length
      current = { ...current, revision: current.revision + 1, ...(last ? { status: 'completed' } : { action_index: current.action_index + 1 }) }
      return HttpResponse.json({ guide: current })
    }),
    http.post('/api/guide/cancel', () => {
      outcomes.push('cancel')
      current = { ...current, revision: current.revision + 1, status: 'cancelled' }
      return HttpResponse.json({ guide: current })
    }),
    ...['heartbeat', 'replan', 'dismiss'].map(name => http.post(`/api/guide/${name}`, () => HttpResponse.json({ guide: current }))),
  )
})

afterEach(() => {
  vi.restoreAllMocks()
  vi.useRealTimers()
})

describe('an agent\'s app.show drawn by the app', () => {
  it('gets the same props, keeps our strip and the agent\'s note, and reports one step once', async () => {
    await start({ highlight: Circle, showStep: Bubble })
    expect(screen.getByTestId('bubble').textContent).toContain('(1/2)')
    expect(seen.at(-1)).toMatchObject({ source: 'agent', app: APP, target: 'export', step: 1, total: 2, caution: false })
    expect(screen.getByTestId('circle')).toBeTruthy()
    expect(screen.queryByTestId('guide-target-outline')).toBeNull()
    expect(screen.getByTestId('guide-from-app').textContent).toBe(`From ${APP}`)
    expect(screen.getByTestId('guide-step-note').textContent).toContain('Your boss asks for this file.')

    // The bubble calls next() twice on one press.
    fireEvent.click(screen.getByText('Go on'))
    await waitFor(() => expect(outcomes).toEqual(['observed']))
    // The next action is offered as today, with Continue, in our card.
    fireEvent.click(await screen.findByTestId('guide-continue'))
    await waitFor(() => expect(screen.getByTestId('bubble').textContent).toContain('(2/2)'))
    expect(seen.at(-1)).toMatchObject({ target: 'filter', caution: true })
    expect(screen.getByTestId('guide-step-caution')).toBeTruthy()
    fireEvent.click(screen.getByText('Go on'))
    // Gone once the dashboard has the completed guide, not only the gateway.
    await waitFor(() => expect(screen.queryByTestId('bubble')).toBeNull())
    expect(current.status).toBe('completed')
    expect(outcomes).toEqual(['observed', 'observed'])
  })

  it('scrolls the agent\'s note and the caution with the app\'s part, outside the app\'s box, and keeps Close in the strip', async () => {
    current = guide({ actions: [show('export', 'Export', { note: 'Your boss asks for this file.', caution: true }), show('filter', 'Filter')] })
    await start({ showStep: Bubble })
    const strip = screen.getByTestId('guide-app-strip')
    const scroll = screen.getByTestId('guide-app-scroll')
    const box = screen.getByTestId('guide-app-step')
    const note = screen.getByTestId('guide-app-note')
    for (const id of ['guide-step-note', 'guide-step-caution']) {
      const el = screen.getByTestId(id)
      expect(scroll.contains(el)).toBe(true)
      expect(note.contains(el)).toBe(true)
      expect(box.contains(el)).toBe(false)
      expect(strip.contains(el)).toBe(false)
      expect(el.closest('[data-guide-untrusted]')).toBeNull()
    }
    // Above the app's box.
    expect(note.compareDocumentPosition(box) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(strip.contains(screen.getByTestId('guide-app-close'))).toBe(true)
    expect(scroll.contains(screen.getByTestId('guide-app-close'))).toBe(false)

    fireEvent.click(screen.getByText('Go on'))
    fireEvent.click(await screen.findByTestId('guide-continue'))
    await waitFor(() => expect(screen.getByTestId('bubble').textContent).toContain('(2/2)'))
    // No note and no caution: the block is empty, and so hidden.
    const empty = screen.getByTestId('guide-app-note')
    expect(empty.matches(':empty')).toBe(true)
    expect(empty.className).toContain('empty:hidden')
  })

  it('ignores a next() kept from a drawing whose control went away, also once it is drawn again', async () => {
    const setExportShown = await start({ showStep: Bubble })
    const late = seen.at(-1)!
    setExportShown(false)
    await waitFor(() => expect(screen.queryByTestId('bubble')).toBeNull())
    act(() => { late.next(); late.close() })
    await tickTracker(2)
    expect(outcomes).toEqual([])

    setExportShown(true)
    await screen.findByTestId('bubble')
    act(() => { late.next() })
    await tickTracker(2)
    expect(outcomes).toEqual([])
    fireEvent.click(screen.getByText('Go on'))
    await screen.findByTestId('guide-continue')
    expect(outcomes).toEqual(['observed'])
  })

  it.each([['the app\'s own button', 'Stop'], ['our Close', null]])('%s cancels it, never counting the step as done', async (_name, label) => {
    await start({ showStep: Bubble })
    fireEvent.click(label ? screen.getByText(label) : screen.getByTestId('guide-app-close'))
    await waitFor(() => expect(outcomes).toEqual(['cancel']))
  })

  it.each<[string, GuideUi]>([['with no drawing', {}], ['whose drawing throws', { highlight: Broken, showStep: Broken }]])('draws our own card for an app %s', async (_name, ui) => {
    vi.spyOn(console, 'error').mockImplementation(() => {})
    await start(ui)
    await tickTracker(2)
    expect(screen.getByTestId('guide-target-outline')).toBeTruthy()
    expect(screen.getByTestId('guide-step-text')).toBeTruthy()
    expect(screen.queryByTestId('guide-app-strip')).toBeNull()
    fireEvent.click(screen.getByTestId('guide-next'))
    await waitFor(() => expect(outcomes).toEqual(['observed']))
  })

  it.each([['the app\'s card stays inside the page area', { showStep: Bubble }, true], ['our own card keeps its usual place', {}, false]] as const)('%s', async (_name, ui, bound) => {
    // A page area from x=100 to x=500; centred on the control (x=150) a card
    // would start left of it, over the sidebar.
    const main = document.createElement('div')
    main.id = 'main-content'
    main.getBoundingClientRect = () => ({ top: 0, left: 100, width: 400, height: 768, right: 500, bottom: 768, x: 100, y: 0, toJSON: () => ({}) }) as DOMRect
    document.body.appendChild(main)
    try {
      await start(ui)
      await tickTracker(2)
      const style = screen.getByTestId('guide-pill').style
      const left = parseFloat(style.left)
      if (bound) {
        expect(left).toBeGreaterThanOrEqual(108)
        expect(left + parseFloat(style.width)).toBeLessThanOrEqual(492)
      } else {
        expect(left).toBeLessThan(100)
      }
    } finally {
      main.remove()
    }
  })

  it('goes before the page\'s own guide: one card at a time', async () => {
    await start({}, true)
    await tickTracker(2)
    expect(screen.getAllByTestId('guide-pill')).toHaveLength(1)
    expect(screen.queryByText('The page\'s own step.')).toBeNull()
  })
})
