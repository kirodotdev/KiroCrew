// @vitest-environment jsdom
/**
 * The empty Dashboard tab's layout browser (`CrewDashboardLayouts`, opened from
 * `CrewDashboardEmpty`).
 *
 * The rule these cases hold is the empty state's own: nothing is applied from the tab.
 * Both actions only put text in the chat box through `onAct`, and a demo is fetched
 * only for a card that has come near the viewport.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { api, type DashboardLayout } from '../api/client'
import { renderWithProviders } from './helpers'
import CrewDashboardEmpty from '../pages/members/CrewDashboardEmpty'

const mints: string[] = []
vi.mock('../hooks/useSandboxDoc', () => ({
  useSandboxDoc: (srcdoc: string | null) => {
    if (srcdoc && !mints.includes(srcdoc)) mints.push(srcdoc)
    return {
      url: srcdoc ? `/sandbox-doc/${mints.indexOf(srcdoc)}` : null,
      pending: false,
      failed: false,
      stalled: false,
      retry: () => {},
    }
  },
}))

/** Cards near the viewport, by element, so a case decides which ones "scrolled in". */
const near = new Set<Element>()
const observers: Array<{ cb: IntersectionObserverCallback; els: Element[] }> = []
class FakeObserver {
  els: Element[] = []
  constructor(public cb: IntersectionObserverCallback) {
    observers.push(this)
  }
  observe(el: Element) {
    this.els.push(el)
  }
  disconnect() {}
  unobserve() {}
  takeRecords() {
    return []
  }
}
function scrollIn(index: number) {
  const thumbs = screen.getAllByTestId('crew-dashboard-layout-thumb')
  const el = thumbs[index]
  near.add(el)
  for (const o of observers) {
    if (o.els.includes(el)) {
      act(() => {
        o.cb([{ isIntersecting: true, target: el } as IntersectionObserverEntry], o as unknown as IntersectionObserver)
      })
    }
  }
}

const LAYOUTS: DashboardLayout[] = [
  { id: 'pr-watch', title: 'PR watch', question: 'Why a pull request is still red, and who clears it.', source: 'builtin', demo: true },
  { id: 'standup', title: 'Standup', question: 'What changed since you last looked.', source: 'builtin', demo: true },
  { id: 'my-own', title: 'My own page', question: 'Whatever the operator wrote.', source: 'user', demo: false },
]

function mount(onAct = vi.fn()) {
  renderWithProviders(
    <CrewDashboardEmpty slug="oncall" member="oncall" displayName="On Call" onAct={onAct} />,
  )
  fireEvent.click(screen.getByTestId('crew-dashboard-browse-layouts'))
  return onAct
}

describe('CrewDashboardLayouts', () => {
  beforeEach(() => {
    mints.length = 0
    near.clear()
    observers.length = 0
    vi.stubGlobal('IntersectionObserver', FakeObserver)
    vi.spyOn(api, 'memberDashboardLayouts').mockResolvedValue({ layouts: LAYOUTS })
    vi.spyOn(api, 'memberDashboardLayoutDemo').mockImplementation(async (_s, _m, id) => ({
      template_id: id,
      html: `<p>demo of ${id}</p>`,
    }))
  })
  afterEach(() => {
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it('opens from the empty page and lists every layout', async () => {
    mount()
    const cards = await screen.findAllByTestId('crew-dashboard-layout')
    expect(cards).toHaveLength(3)
    expect(screen.getByText('PR watch')).toBeInTheDocument()
    expect(screen.getByText('Why a pull request is still red, and who clears it.')).toBeInTheDocument()
    expect(api.memberDashboardLayouts).toHaveBeenCalledWith('oncall', 'oncall')
  })

  it('fetches a demo only for a card that has scrolled into view', async () => {
    mount()
    await screen.findAllByTestId('crew-dashboard-layout')
    // Two cards have demos and neither is near the viewport yet.
    expect(api.memberDashboardLayoutDemo).not.toHaveBeenCalled()
    expect(screen.queryAllByTestId('crew-dashboard-layout-frame')).toHaveLength(0)
    scrollIn(1)
    await waitFor(() => expect(screen.getAllByTestId('crew-dashboard-layout-frame')).toHaveLength(1))
    expect(api.memberDashboardLayoutDemo).toHaveBeenCalledTimes(1)
    expect(vi.mocked(api.memberDashboardLayoutDemo).mock.calls[0][2]).toBe('standup')
    const frame = screen.getByTestId('crew-dashboard-layout-frame')
    // The tab's own sandbox, and a thumbnail no one can tab into.
    expect(frame.getAttribute('sandbox')).toBe('allow-scripts')
    expect(frame.getAttribute('tabindex')).toBe('-1')
    expect(mints.some((m) => m.includes('demo of standup'))).toBe(true)
  })

  it('puts the as-is and the like-it prompts in the chat box, and applies nothing', async () => {
    const onAct = mount()
    fireEvent.click((await screen.findAllByTestId('crew-dashboard-layout-open'))[0])
    expect(await screen.findByTestId('crew-dashboard-layout-detail')).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('crew-dashboard-layout-use'))
    expect(onAct).toHaveBeenLastCalledWith(expect.stringContaining('pr-watch'))
    fireEvent.click(screen.getByTestId('crew-dashboard-layout-adapt'))
    expect(onAct).toHaveBeenLastCalledWith(expect.stringContaining('like the pr-watch layout'))
    expect(onAct).toHaveBeenCalledTimes(2)
  })

  it("shows an operator page's name and question with no demo", async () => {
    mount()
    fireEvent.click((await screen.findAllByTestId('crew-dashboard-layout-open'))[2])
    expect(await screen.findByTestId('crew-dashboard-layout-no-demo')).toBeInTheDocument()
    expect(screen.queryByTestId('crew-dashboard-layout-demo')).toBeNull()
    expect(api.memberDashboardLayoutDemo).not.toHaveBeenCalled()
  })

  it('goes back from a layout to the grid, and from the grid to the empty page', async () => {
    mount()
    fireEvent.click((await screen.findAllByTestId('crew-dashboard-layout-open'))[0])
    fireEvent.click(await screen.findByTestId('crew-dashboard-layouts-back'))
    expect(await screen.findAllByTestId('crew-dashboard-layout')).toHaveLength(3)
    fireEvent.click(screen.getByTestId('crew-dashboard-layouts-back'))
    expect(await screen.findByTestId('crew-dashboard-suggestions')).toBeInTheDocument()
  })

  it('has no browse entry without a slug to read layouts for', () => {
    renderWithProviders(<CrewDashboardEmpty member="oncall" onAct={vi.fn()} />)
    expect(screen.queryByTestId('crew-dashboard-browse-layouts')).toBeNull()
    expect(screen.getAllByTestId('crew-dashboard-suggestion')).toHaveLength(2)
  })
})
