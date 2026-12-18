/**
 * The rail's open tab must be inside the scrolling tab list. Opening Settings at
 * /settings/security/docs on a laptop-height window left the highlighted
 * Security row clipped under the "More below" strip, because nothing scrolled
 * the list to it. jsdom does no layout, so row and list rectangles are stubbed.
 */
import { describe, it, expect, afterEach, vi } from 'vitest'
import { render, screen, cleanup, fireEvent, act } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import SidePanelLayout, { type SidePanelTab } from '../components/SidePanelLayout'

const mobile = vi.hoisted(() => ({ value: false }))
vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => mobile.value }))

const TABS: SidePanelTab[] = [
  { key: 'overview', label: 'Overview', icon: null },
  { key: 'security', label: 'Security', icon: null },
]

const rect = (top: number, bottom: number) => ({ top, bottom, left: 0, right: 0, width: 0, height: bottom - top, x: 0, y: top, toJSON: () => ({}) }) as DOMRect

/** A ResizeObserver that delivers once on observe(), as a browser does, and keeps
 *  its callbacks so a test can deliver a later resize. */
const observers = new Set<() => void>()
class TestResizeObserver {
  private cb: () => void
  constructor(cb: ResizeObserverCallback) { this.cb = () => cb([], this as unknown as ResizeObserver) }
  observe() { observers.add(this.cb); this.cb() }
  unobserve() {}
  disconnect() { observers.delete(this.cb) }
}
const resize = () => act(() => { [...observers].forEach(cb => cb()) })

/** The list spans 0-100 px; the Security row is placed by the caller. */
function renderAt(securityRow: [number, number], { overflowing = false, open = 'security' } = {}) {
  mobile.value = false
  observers.clear()
  vi.stubGlobal('ResizeObserver', TestResizeObserver)
  const proto = window.HTMLElement.prototype
  vi.spyOn(proto, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
    // The "More below" strip takes 25 px from the list once it is mounted.
    if (this.dataset.testid === 'side-panel-tab-list') return rect(0, document.querySelector('[data-testid="side-panel-tab-list-more"]') ? 75 : 100)
    // Overview always sits inside the list; only Security is placed by the caller.
    if (this.getAttribute('aria-current') === 'page') return this.textContent === 'Security' ? rect(...securityRow) : rect(10, 40)
    return rect(0, 0)
  })
  if (overflowing) {
    vi.spyOn(proto, 'clientHeight', 'get').mockImplementation(() => (document.querySelector('[data-testid="side-panel-tab-list-more"]') ? 75 : 100))
    vi.spyOn(proto, 'scrollHeight', 'get').mockReturnValue(300)
  }
  const scrollTop = vi.spyOn(proto, 'scrollTop', 'set').mockImplementation(() => {})
  const ui = () => (
    <MemoryRouter initialEntries={['/settings']}>
      <SidePanelLayout title="Settings" tabs={TABS} rememberKey="test-active-row" defaultTab={open}>
        {tab => <div>{tab}</div>}
      </SidePanelLayout>
    </MemoryRouter>
  )
  const view = render(ui())
  return Object.assign(scrollTop, { rerenderUi: () => view.rerender(ui()) })
}

describe('side-panel rail: open tab stays in view', () => {
  afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); cleanup() })

  it('scrolls the list down when the open row is clipped at the bottom', () => {
    const set = renderAt([90, 130])
    expect(screen.getByRole('button', { name: 'Security' }).getAttribute('aria-current')).toBe('page')
    expect(set).toHaveBeenCalled()
  })

  it('follows the list resize once the "More below" strip has shortened it', () => {
    const set = renderAt([90, 130], { overflowing: true })
    expect(screen.queryByTestId('side-panel-tab-list-more')).not.toBeNull()
    // First pass: list bottom 100, row bottom 130. The strip then mounts and the
    // list's own resize fires: list bottom 75.
    resize()
    const values = set.mock.calls.map(c => c[0])
    expect(values[0]).toBe(30)
    expect(values[values.length - 1]).toBe(55)
  })

  it('scrolls the list up when the open row sits above the visible list', () => {
    const set = renderAt([-40, -10])
    expect(set).toHaveBeenCalledWith(-40)
    expect(set.mock.calls.every(c => c[0] === -40)).toBe(true)
  })

  it('scrolls to the row when the tab changes after mount', () => {
    const set = renderAt([90, 130], { open: 'overview' })
    expect(set).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: 'Security' }))
    expect(screen.getByRole('button', { name: 'Security' }).getAttribute('aria-current')).toBe('page')
    expect(set).toHaveBeenCalledWith(30)
  })

  it('starts the reveal when the desktop rail mounts after a switch from the phone layout', () => {
    const set = renderAt([90, 130], { open: 'security' })
    set.mockClear()
    // Back to the phone layout and then to desktop again: the rail is a new node.
    mobile.value = true
    set.rerenderUi()
    mobile.value = false
    set.rerenderUi()
    expect(set).toHaveBeenCalledWith(30)
  })

  it('stops following the list once the person scrolls with the "More below" cue', () => {
    const set = renderAt([90, 130], { overflowing: true })
    const cue = screen.getByTestId('side-panel-tab-list-more')
    cue.parentElement!.querySelector<HTMLElement>('[data-testid="side-panel-tab-list"]')!.scrollBy = vi.fn()
    fireEvent.pointerDown(cue)
    set.mockClear()
    resize()
    expect(set).not.toHaveBeenCalled()
  })

  it('leaves the list alone when the open row is already visible', () => {
    const set = renderAt([20, 60])
    expect(set).not.toHaveBeenCalled()
  })
})
