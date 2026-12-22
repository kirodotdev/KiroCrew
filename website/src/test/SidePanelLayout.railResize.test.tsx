/**
 * The desktop tab rail of SidePanelLayout (Settings, Capabilities) is a
 * drag-resizable column: its right edge carries the shared ResizeHandle grip
 * (col-resize cursor), a drag or an arrow key changes the rail width within
 * [min, max], and the width is persisted so a reload keeps it. The phone
 * layout has no rail, so it has no grip either.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, screen, cleanup, fireEvent, act } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import SidePanelLayout, { type SidePanelTab } from '../components/SidePanelLayout'
import {
  DEFAULT_NAV_WIDTH, MAX_NAV_WIDTH, MIN_NAV_WIDTH, NAV_PANE_MIN_WIDTH, NAV_WIDTH_KEY,
} from '../components/sidePanelNavWidth'

let mobile = false
vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => mobile }))

const TABS: SidePanelTab[] = [
  { key: 'overview', label: 'Overview', icon: null },
  { key: 'about', label: 'About', icon: null },
]

function renderLayout() {
  return render(
    <MemoryRouter initialEntries={['/settings']}>
      <SidePanelLayout title="Settings" tabs={TABS}>
        {tab => <div data-testid="pane">{tab}</div>}
      </SidePanelLayout>
    </MemoryRouter>,
  )
}

const rail = () => screen.getByRole('navigation', { name: 'Settings' })
const grip = () => screen.getByRole('separator', { name: 'Resize section list' })

function drag(handle: HTMLElement, from: number, to: number, id = 1) {
  fireEvent.pointerDown(handle, { clientX: from, pointerId: id })
  fireEvent.pointerMove(handle, { clientX: to, pointerId: id })
  fireEvent.pointerUp(handle, { clientX: to, pointerId: id })
}

describe('side-panel rail: drag its edge to resize', () => {
  beforeEach(() => { mobile = false; localStorage.clear(); sessionStorage.clear() })
  afterEach(() => { cleanup() })

  it('puts a col-resize grip on the rail edge, starting at the old fixed width', () => {
    renderLayout()
    expect(rail()).toContainElement(grip())
    expect(grip().className).toMatch(/\bcursor-col-resize\b/)
    expect(rail().style.width).toBe(`${DEFAULT_NAV_WIDTH}px`)
    expect(grip()).toHaveAttribute('aria-valuenow', String(DEFAULT_NAV_WIDTH))
  })

  it('a drag widens the rail and the width survives a remount', () => {
    renderLayout()
    drag(grip(), 200, 260)
    expect(rail().style.width).toBe(`${DEFAULT_NAV_WIDTH + 60}px`)
    expect(localStorage.getItem(NAV_WIDTH_KEY)).toBe(String(DEFAULT_NAV_WIDTH + 60))
    cleanup()
    renderLayout()
    expect(rail().style.width).toBe(`${DEFAULT_NAV_WIDTH + 60}px`)
  })

  it('clamps to [min, max]', () => {
    renderLayout()
    drag(grip(), 200, 9000)
    expect(rail().style.width).toBe(`${MAX_NAV_WIDTH}px`)
    drag(grip(), 200, -9000, 2)
    expect(rail().style.width).toBe(`${MIN_NAV_WIDTH}px`)
  })

  it('arrow keys move the edge', () => {
    renderLayout()
    fireEvent.keyDown(grip(), { key: 'ArrowRight' })
    expect(rail().style.width).toBe(`${DEFAULT_NAV_WIDTH + 16}px`)
  })

  it('ignores arrow keys during a pointer drag without changing the stored width', () => {
    renderLayout()
    const handle = grip()
    fireEvent.pointerDown(handle, { clientX: 200, pointerId: 1 })
    fireEvent.keyDown(handle, { key: 'ArrowRight' })
    fireEvent.pointerUp(handle, { clientX: 200, pointerId: 1 })
    expect(rail().style.width).toBe(`${DEFAULT_NAV_WIDTH}px`)
    expect(localStorage.getItem(NAV_WIDTH_KEY)).toBeNull()
  })

  it('shows no grip on the phone layout', () => {
    mobile = true
    renderLayout()
    expect(screen.queryByRole('separator', { name: 'Resize section list' })).toBeNull()
  })

  it('ends a drag in flight when the layout switches to the phone list', () => {
    const { rerender } = renderLayout()
    fireEvent.pointerDown(grip(), { clientX: 200, pointerId: 1 })
    expect(document.body.style.cursor).toBe('col-resize')
    mobile = true
    rerender(
      <MemoryRouter initialEntries={['/settings']}>
        <SidePanelLayout title="Settings" tabs={TABS}>
          {tab => <div data-testid="pane">{tab}</div>}
        </SidePanelLayout>
      </MemoryRouter>,
    )
    expect(document.body.style.cursor).toBe('')
    expect(document.body.style.userSelect).toBe('')
  })
})

describe('side-panel rail: leaves the pane its room', () => {
  // jsdom has no layout, so the layout's measured width comes from a stub
  // ResizeObserver that reports a fixed width once, on observe.
  const LAYOUT_WIDTH = NAV_PANE_MIN_WIDTH + 240
  const CAP = LAYOUT_WIDTH - NAV_PANE_MIN_WIDTH
  // Every stubbed observer: the layout's and the tab list's scroll-edge one.
  let observers: Array<(width: number) => void> = []
  const resizeLayout = (width: number) => act(() => { for (const fire of observers) fire(width) })
  beforeEach(() => {
    mobile = false
    localStorage.clear()
    sessionStorage.clear()
    observers = []
    vi.stubGlobal('ResizeObserver', class {
      constructor(private cb: ResizeObserverCallback) {}
      observe() {
        observers.push((width) => this.cb([{ contentRect: { width } } as ResizeObserverEntry], this as unknown as ResizeObserver))
        this.cb([{ contentRect: { width: LAYOUT_WIDTH } } as ResizeObserverEntry], this as unknown as ResizeObserver)
      }
      disconnect() {}
      unobserve() {}
    })
  })
  afterEach(() => { vi.unstubAllGlobals(); cleanup() })

  it('paints a stored width wider than the room at the cap, and keeps the stored width', () => {
    localStorage.setItem(NAV_WIDTH_KEY, String(MAX_NAV_WIDTH))
    renderLayout()
    expect(rail().style.width).toBe(`${CAP}px`)
    expect(grip()).toHaveAttribute('aria-valuemax', String(CAP))
    expect(localStorage.getItem(NAV_WIDTH_KEY)).toBe(String(MAX_NAV_WIDTH))
  })

  it('a drag starts from the painted width, with no dead zone', () => {
    localStorage.setItem(NAV_WIDTH_KEY, String(MAX_NAV_WIDTH))
    renderLayout()
    drag(grip(), 300, 280)
    expect(rail().style.width).toBe(`${CAP - 20}px`)
  })

  it('a press on the grip with no movement keeps the stored width', () => {
    localStorage.setItem(NAV_WIDTH_KEY, String(MAX_NAV_WIDTH))
    renderLayout()
    drag(grip(), 300, 300)
    expect(localStorage.getItem(NAV_WIDTH_KEY)).toBe(String(MAX_NAV_WIDTH))
  })

  it('regrows to the stored width when room returns, even after a press on the grip', () => {
    localStorage.setItem(NAV_WIDTH_KEY, String(MAX_NAV_WIDTH))
    renderLayout()
    drag(grip(), 300, 300)
    resizeLayout(NAV_PANE_MIN_WIDTH + 400)
    expect(rail().style.width).toBe(`${MAX_NAV_WIDTH}px`)
  })

  it('a push against the cap, by drag or arrow key, keeps the stored width', () => {
    localStorage.setItem(NAV_WIDTH_KEY, String(MAX_NAV_WIDTH))
    renderLayout()
    drag(grip(), 300, 400)
    fireEvent.keyDown(grip(), { key: 'ArrowRight' })
    expect(rail().style.width).toBe(`${CAP}px`)
    expect(localStorage.getItem(NAV_WIDTH_KEY)).toBe(String(MAX_NAV_WIDTH))
  })

  it('a cap that shrinks while the grip is held still does not rewrite the stored width', () => {
    localStorage.setItem(NAV_WIDTH_KEY, String(MAX_NAV_WIDTH))
    renderLayout()
    const handle = grip()
    fireEvent.pointerDown(handle, { clientX: 300, pointerId: 1 })
    resizeLayout(LAYOUT_WIDTH - 20)
    fireEvent.pointerUp(handle, { clientX: 300, pointerId: 1 })
    expect(localStorage.getItem(NAV_WIDTH_KEY)).toBe(String(MAX_NAV_WIDTH))
    resizeLayout(NAV_PANE_MIN_WIDTH + 400)
    expect(rail().style.width).toBe(`${MAX_NAV_WIDTH}px`)
  })

  it('shows no grip when the layout has no room to widen the rail', () => {
    renderLayout()
    resizeLayout(NAV_PANE_MIN_WIDTH + MIN_NAV_WIDTH)
    expect(screen.queryByRole('separator', { name: 'Resize section list' })).toBeNull()
    expect(rail().style.width).toBe(`${MIN_NAV_WIDTH}px`)
  })

  it('a drag cannot widen the rail past the cap', () => {
    renderLayout()
    drag(grip(), 200, 9000)
    expect(rail().style.width).toBe(`${CAP}px`)
  })
})
