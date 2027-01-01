/**
 * Beside a reported fold the fold owns two shell states: the sessions list ends
 * at it, and the rail stays compact where an expanded one would push the list
 * across the fold. Neither offers a control that
 * would do nothing on screen and still rewrite the saved preference.
 */
import { describe, it, expect, afterEach, beforeEach, vi } from 'vitest'
import { act, cleanup, fireEvent, render, renderHook, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { RailBrandToggle } from '../shell/nav/railChrome'
import { i18nT } from '../i18n/t'
import { registerSessionsListClose, __resetSessionsListOnScreen } from '../hooks/useSessionsListOnScreen'

const segmentsMock = vi.hoisted(() => ({ value: null as null | { x: number; width: number }[] }))
vi.mock('../hooks/useViewportSegments', async (orig) => ({
  ...(await orig<typeof import('../hooks/useViewportSegments')>()),
  useViewportSegments: () => segmentsMock.value,
}))

const popoutMock = vi.hoisted(() => ({ value: false }))
vi.mock('../utils/terminalPopout', async (orig) => ({
  ...(await orig<typeof import('../utils/terminalPopout')>()),
  useTerminalPoppedOut: () => popoutMock.value,
}))

const insetMock = vi.hoisted(() => ({ left: 0 }))
vi.mock('../hooks/useDrawerSwipe', async (orig) => ({
  ...(await orig<typeof import('../hooks/useDrawerSwipe')>()),
  safeAreaLeft: () => insetMock.left,
}))

import { useSidebarResize } from '../pages/chat-sidebar/resize'
import { CHAT_PANE_MIN_W } from '../pages/chat/useSidePanelSize'
import { SIDEBAR_LS_KEY } from '../pages/chat-sidebar/persistence'
import { setFocusModeEnabled, __resetFocusMode } from '../hooks/useFocusMode'
import { setRailWidth, __resetRailWidth } from '../hooks/useRailWidth'
import { openBottomTerminal, closeBottomTerminal, setTerminalPosition, setBottomTerminalWidth, setTerminalFullscreen, releaseRightDockExit, __resetBottomTerminal } from '../hooks/useBottomTerminal'
import { setTerminalEnabledFlag } from '../utils/terminalRegistry'

afterEach(() => { cleanup(); __resetSessionsListOnScreen() })

describe('the rail toggle while a fold holds the rail compact', () => {
  it('a press calls toggleNav; with a closable list its description says the press frees the rail', () => {
    const unregister = registerSessionsListClose(() => true)
    const toggleNav = vi.fn(() => true)
    render(<RailBrandToggle effectiveCollapsed locked toggleNav={toggleNav} avatar="" branding={undefined as never} botName="Kiro Crew" />)
    // The name, its visible tip and the description all say what the press does; no padlock.
    const button = screen.getByRole('button', { name: i18nT('app.sidebar_hide_list_to_widen') })
    expect(button).toHaveAttribute('title', i18nT('app.sidebar_hide_list_to_widen'))
    expect(button).not.toHaveAttribute('aria-disabled')
    expect(button).toHaveAccessibleDescription(i18nT('app.sidebar_locked_frees_hint'))
    expect(screen.queryByTestId('rail-locked-cue')).toBeNull()
    fireEvent.click(button)
    expect(toggleNav).toHaveBeenCalledTimes(1)
    // The press freed the rail, so there is no hold to explain.
    expect(screen.queryByTestId('rail-lock-note')).toBeNull()
    act(() => unregister())
  })

  it('a press that cannot free the rail shows why, and promises no close', () => {
    const toggleNav = vi.fn(() => false)
    render(<RailBrandToggle effectiveCollapsed locked toggleNav={toggleNav} avatar="" branding={undefined as never} botName="Kiro Crew" />)
    const button = screen.getByRole('button', { name: i18nT('app.sidebar_compact_while_folded') })
    expect(button).not.toHaveAttribute('aria-describedby')
    expect(button).toHaveAttribute('title', i18nT('app.sidebar_compact_while_folded'))
    expect(screen.queryByTestId('rail-locked-cue')).toBeNull()
    fireEvent.click(button)
    expect(toggleNav).toHaveBeenCalledTimes(1)
    expect(screen.getByTestId('rail-lock-note')).toHaveTextContent(i18nT('app.sidebar_compact_while_folded'))
  })

  it('with no sessions, a tap shows a note that names the hinge, and no padlock', () => {
    render(<RailBrandToggle effectiveCollapsed locked toggleNav={vi.fn(() => false)} avatar="" branding={undefined as never} botName="Kiro Crew" />)
    const button = screen.getByRole('button', { name: i18nT('app.sidebar_compact_while_folded') })
    fireEvent.pointerDown(button, { pointerType: 'touch' })
    fireEvent.focus(button)
    fireEvent.click(button)
    // The hover tip never shows on touch, so the press note says it.
    expect(screen.getByTestId('rail-lock-note')).toHaveTextContent(i18nT('app.sidebar_compact_while_folded'))
    expect(i18nT('app.sidebar_compact_while_folded')).toMatch(/hinge/)
    expect(screen.queryByTestId('rail-locked-cue')).toBeNull()
  })

  it('while the list can close, the visible focus tip is exactly the button name (the label find_ui indexes)', () => {
    const unregister = registerSessionsListClose(() => true)
    render(<RailBrandToggle effectiveCollapsed locked toggleNav={vi.fn(() => true)} avatar="" branding={undefined as never} botName="Kiro Crew" />)
    const name = i18nT('app.sidebar_hide_list_to_widen')
    fireEvent.focus(screen.getByRole('button', { name }))
    // The sr-only description holds the hinge sentence; the visible tip shows the name only.
    const hint = i18nT('app.sidebar_locked_frees_hint')
    expect(screen.getAllByText(hint).every(el => el.classList.contains('sr-only'))).toBe(true)
    expect(screen.getAllByText(name).some(el => !el.classList.contains('sr-only'))).toBe(true)
    act(() => unregister())
  })

  describe('a press on the locked toggle says why below the mark', () => {
    const note = i18nT('app.sidebar_compact_while_folded')
    afterEach(() => { segmentsMock.value = null })
    const renderLocked = () => render(<RailBrandToggle effectiveCollapsed locked toggleNav={vi.fn(() => false)} avatar="" branding={undefined as never} botName="Kiro Crew" />)
    afterEach(() => { vi.useRealTimers() })

    it('a tap shows the reason with no padlock, and it clears after its time', () => {
      vi.useFakeTimers()
      renderLocked()
      const button = screen.getByRole('button')
      fireEvent.pointerDown(button, { pointerType: 'touch' })
      fireEvent.click(button)
      expect(screen.getByTestId('rail-lock-note')).toHaveTextContent(note)
      expect(screen.queryByTestId('rail-locked-cue')).toBeNull()
      act(() => { vi.advanceTimersByTime(2000) })
      expect(screen.queryByTestId('rail-lock-note')).toBeNull()
    })

    it('renders the reason in the overlay root, outside the rail, so the rail cannot clip it', () => {
      const { container } = renderLocked()
      fireEvent.click(screen.getByRole('button'))
      const shown = screen.getByTestId('rail-lock-note')
      expect(container.contains(shown)).toBe(false)
    })

    it('sits below the mark, so it cannot cover the sessions header beside the rail', () => {
      renderLocked()
      const button = screen.getByRole('button')
      vi.spyOn(button, 'getBoundingClientRect').mockReturnValue({ top: 10, left: 8, width: 58, height: 44, right: 66, bottom: 54, x: 8, y: 10, toJSON: () => ({}) } as DOMRect)
      fireEvent.click(button)
      const style = screen.getByTestId('rail-lock-note').style
      // The sessions header row is level with the mark (its top to its bottom),
      // so a note whose top is below the mark's bottom cannot intersect it.
      expect(parseFloat(style.top)).toBeGreaterThanOrEqual(54)
    })

    it('beside a fold, ends before the hinge: its width is bounded and it wraps', () => {
      segmentsMock.value = [{ x: 0, width: 384 }, { x: 384, width: 384 }]
      renderLocked()
      const button = screen.getByRole('button')
      vi.spyOn(button, 'getBoundingClientRect').mockReturnValue({ top: 10, left: 17, width: 58, height: 44, right: 75, bottom: 54, x: 17, y: 10, toJSON: () => ({}) } as DOMRect)
      fireEvent.click(button)
      const note = screen.getByTestId('rail-lock-note')
      expect(parseFloat(note.style.left) + parseFloat(note.style.maxWidth)).toBeLessThanOrEqual(384)
      expect(note.className).toContain('whitespace-normal')
    })

    it('the hover/focus tip on the locked toggle also sits below the mark and ends at the fold', () => {
      segmentsMock.value = [{ x: 0, width: 384 }, { x: 384, width: 384 }]
      renderLocked()
      const button = screen.getByRole('button')
      vi.spyOn(button, 'getBoundingClientRect').mockReturnValue({ top: 10, left: 17, width: 58, height: 44, right: 75, bottom: 54, x: 17, y: 10, toJSON: () => ({}) } as DOMRect)
      fireEvent.mouseEnter(button)
      const tip = screen.getByTestId('rail-expand-tip')
      expect(parseFloat(tip.style.top)).toBeGreaterThanOrEqual(54)
      expect(parseFloat(tip.style.left) + parseFloat(tip.style.maxWidth)).toBeLessThanOrEqual(384)
    })

    for (const key of ['{Enter}', ' '] as const) {
      it(`a keyboard press (${key === ' ' ? 'Space' : 'Enter'}) shows it, and blur clears it`, async () => {
        const user = userEvent.setup()
        renderLocked()
        await user.tab()
        await user.keyboard(key)
        expect(screen.getByTestId('rail-lock-note')).toHaveTextContent(note)
        await user.tab()
        expect(screen.queryByTestId('rail-lock-note')).toBeNull()
      })
    }
  })

  it('an unlocked toggle shows no locked cue and still toggles', () => {
    const toggleNav = vi.fn()
    render(<RailBrandToggle effectiveCollapsed toggleNav={toggleNav} avatar="" branding={undefined as never} botName="Kiro Crew" />)
    expect(screen.queryByTestId('rail-locked-cue')).toBeNull()
    fireEvent.click(screen.getByRole('button'))
    expect(toggleNav).toHaveBeenCalledTimes(1)
  })

  it('stays in the tab order, so a keyboard user reaches the reason', () => {
    render(<RailBrandToggle effectiveCollapsed locked toggleNav={vi.fn(() => false)} avatar="" branding={undefined as never} botName="Kiro Crew" />)
    const button = screen.getByRole('button', { name: i18nT('app.sidebar_compact_while_folded') })
    // Focusable and in the tab order (a disabled button would be neither).
    expect(button).not.toBeDisabled()
    expect(button.tabIndex).toBe(0)
  })

  it('says why in its name and title, not that it would expand', () => {
    render(<RailBrandToggle effectiveCollapsed locked toggleNav={vi.fn(() => false)} avatar="" branding={undefined as never} botName="Kiro Crew" />)
    const button = screen.getByRole('button')
    expect(button).toHaveAttribute('title', i18nT('app.sidebar_compact_while_folded'))
    expect(button).toHaveAccessibleName(i18nT('app.sidebar_compact_while_folded'))
    expect(button.getAttribute('title')).not.toBe(i18nT('app.expand_sidebar'))
  })

  // The title and the accessible name are two copies of one expression (the
  // ui-index reader cannot follow a shared value), so this pins them together.
  for (const [state, props] of [
    ['locked', { effectiveCollapsed: true, locked: true }],
    ['collapsed', { effectiveCollapsed: true, locked: false }],
    ['expanded', { effectiveCollapsed: false, locked: false }],
  ] as const) {
    it(`the title equals the accessible name when ${state}`, () => {
      render(<RailBrandToggle {...props} toggleNav={vi.fn()} avatar="" branding={undefined as never} botName="Kiro Crew" />)
      const button = screen.getByRole('button')
      expect(button.getAttribute('title')).toBeTruthy()
      expect(button).toHaveAccessibleName(button.getAttribute('title')!)
    })
  }

  it('keeps the expand name when the rail is free', () => {
    render(<RailBrandToggle effectiveCollapsed toggleNav={vi.fn()} avatar="" branding={undefined as never} botName="Kiro Crew" />)
    const button = screen.getByRole('button', { name: i18nT('app.expand_sidebar') })
    expect(button).toBeEnabled()
    expect(button).not.toHaveAttribute('aria-disabled')
  })
})

describe('the sessions list beside a reported fold', () => {
  beforeEach(() => { localStorage.setItem(SIDEBAR_LS_KEY, '300') })
  afterEach(() => { segmentsMock.value = null; localStorage.clear() })

  it('paints to the fold and reports the lock that hides the resize handle', () => {
    segmentsMock.value = [{ x: 0, width: 475.5 }, { x: 475.5, width: 475.5 }]
    const { result } = renderHook(() => useSidebarResize({ onWidthChange: undefined, onDragChange: undefined, boardActive: false }))
    expect(result.current.foldLocked).toBe(true)
    expect(result.current.paintedSidebarWidth).toBe(475.5 - 236)
    expect(localStorage.getItem(SIDEBAR_LS_KEY)).toBe('300')
  })

  it('reports the fold lock after the width, so the host pairs them in one commit', () => {
    segmentsMock.value = [{ x: 0, width: 475.5 }, { x: 475.5, width: 475.5 }]
    const calls: string[] = []
    renderHook(() => useSidebarResize({
      onWidthChange: w => calls.push(`width:${w}`),
      onDragChange: undefined,
      onFoldLockChange: locked => calls.push(`lock:${locked}`),
      boardActive: false,
    }))
    expect(calls).toEqual([`width:${475.5 - 236}`, 'lock:true'])
  })

  it('reports no lock for an embedded chat page, which keeps its own width', () => {
    segmentsMock.value = [{ x: 0, width: 475.5 }, { x: 475.5, width: 475.5 }]
    const onFoldLockChange = vi.fn()
    renderHook(() => useSidebarResize({ onWidthChange: undefined, onDragChange: undefined, onFoldLockChange, embedded: true, boardActive: false }))
    expect(onFoldLockChange).toHaveBeenCalledTimes(1)
    expect(onFoldLockChange).toHaveBeenCalledWith(false)
  })

  it('in focus mode, ends at the fold past the content column\'s 8px gutter', () => {
    segmentsMock.value = [{ x: 0, width: 384 }, { x: 384, width: 384 }]
    act(() => { setRailWidth(0); setFocusModeEnabled(true, { echo: false }) })
    try {
      const { result } = renderHook(() => useSidebarResize({ onWidthChange: undefined, onDragChange: undefined, boardActive: false }))
      // The list starts at x=8 (focus mode's FOCUS_INSET gutter) and ends at the fold, x=384.
      expect(result.current.paintedSidebarWidth).toBe(384 - 8)
    } finally {
      act(() => { __resetFocusMode(); __resetRailWidth() })
    }
  })

  describe('beside a terminal docked on the right', () => {
    // 867px web-app book pose (475.5 | 391.5) with a 420px terminal on the right:
    // main gives the chat pane 113px with the compact rail (evidence/probe-main.log).
    const BOOK_867 = [{ x: 0, width: 475.5 }, { x: 475.5, width: 391.5 }]
    const chatW = (rail: number, list: number) => 867 - 420 - rail - list
    beforeEach(() => {
      Object.defineProperty(window, 'innerWidth', { configurable: true, value: 867 })
      segmentsMock.value = BOOK_867
      popoutMock.value = false
      // The shell renders the dock only while the terminal is enabled (App.tsx).
      act(() => { setTerminalEnabledFlag(true); openBottomTerminal(); setTerminalPosition('right'); setBottomTerminalWidth(420) })
    })
    afterEach(() => {
      act(() => { __resetBottomTerminal(); __resetRailWidth(); setTerminalEnabledFlag(false) })
      popoutMock.value = false
      Object.defineProperty(window, 'innerWidth', { configurable: true, value: 1024 })
    })

    it('a popped-out terminal reserves no row width: the list ends at the fold again', () => {
      act(() => { setRailWidth(74) })
      // The popout keeps `open` true, but the shell shows a detached bar below the row, not the dock.
      popoutMock.value = true
      const { result } = renderHook(() => useSidebarResize({ onWidthChange: undefined, onDragChange: undefined, boardActive: false }))
      expect(result.current.paintedSidebarWidth).toBe(475.5 - 74)
    })

    it('a disabled terminal reserves no row width', () => {
      act(() => { setRailWidth(74); setTerminalEnabledFlag(false) })
      const { result } = renderHook(() => useSidebarResize({ onWidthChange: undefined, onDragChange: undefined, boardActive: false }))
      expect(result.current.paintedSidebarWidth).toBe(475.5 - 74)
    })

    it('leaves the chat pane at least main\'s width, and the list still stops short of the fold', () => {
      act(() => { setRailWidth(74) })
      const { result } = renderHook(() => useSidebarResize({ onWidthChange: undefined, onDragChange: undefined, boardActive: false }))
      const list = result.current.paintedSidebarWidth
      expect(chatW(74, list)).toBeGreaterThanOrEqual(113)
      expect(74 + list).toBeLessThanOrEqual(475.5)
      // Still the fold's list: no resize handle, nothing stored.
      expect(result.current.foldLocked).toBe(true)
      expect(localStorage.getItem(SIDEBAR_LS_KEY)).toBe('300')
    })

    for (const dock of [420, 460, 470, 477]) {
      it(`with the expanded rail and a ${dock}px dock, the chat pane keeps its minimum width`, () => {
        act(() => { setRailWidth(236); setBottomTerminalWidth(dock) })
        const { result } = renderHook(() => useSidebarResize({ onWidthChange: undefined, onDragChange: undefined, boardActive: false }))
        const list = result.current.paintedSidebarWidth
        // The row left beside rail and dock goes to the chat pane first: under
        // 320px the list collapses to 0 and the chat takes every remaining pixel.
        const left = 867 - dock - 236
        expect(list).toBe(Math.max(0, left - CHAT_PANE_MIN_W))
        expect(left - list).toBe(Math.min(left, Math.max(CHAT_PANE_MIN_W, left - list)))
      })
    }

    it('in focus mode, the content column\'s 8px gutter comes out of the list, not the chat pane', () => {
      act(() => { setRailWidth(0); setFocusModeEnabled(true, { echo: false }) })
      try {
        const { result } = renderHook(() => useSidebarResize({ onWidthChange: undefined, onDragChange: undefined, boardActive: false }))
        const list = result.current.paintedSidebarWidth
        expect(867 - 420 - 8 - list).toBeGreaterThanOrEqual(CHAT_PANE_MIN_W)
      } finally {
        act(() => { __resetFocusMode() })
      }
    })

    it('on close, the list waits for the dock\'s exit to complete before it widens', () => {
      act(() => { setRailWidth(74) })
      const { result } = renderHook(() => useSidebarResize({ onWidthChange: undefined, onDragChange: undefined, boardActive: false }))
      const before = result.current.paintedSidebarWidth
      const chatBefore = chatW(74, before)
      act(() => { closeBottomTerminal() })
      // Close start: the dock is still animating out, so the list keeps its width
      // and the transcript keeps its allocation.
      expect(result.current.paintedSidebarWidth).toBe(before)
      expect(chatW(74, result.current.paintedSidebarWidth)).toBe(chatBefore)
      // The exit completes: the dock is gone and the list ends at the fold again.
      act(() => { releaseRightDockExit() })
      expect(result.current.paintedSidebarWidth).toBe(475.5 - 74)
      expect(867 - 74 - result.current.paintedSidebarWidth).toBeGreaterThanOrEqual(chatBefore)
    })

    it('with the terminal closed or fullscreen, the list ends at the fold again', () => {
      act(() => { setRailWidth(74) })
      const { result } = renderHook(() => useSidebarResize({ onWidthChange: undefined, onDragChange: undefined, boardActive: false }))
      act(() => { setTerminalFullscreen(true) })
      expect(result.current.paintedSidebarWidth).toBe(475.5 - 74)
      act(() => { setTerminalFullscreen(false); closeBottomTerminal() })
      // No panel is mounted here to finish the exit, so complete it by hand.
      act(() => { releaseRightDockExit() })
      expect(result.current.paintedSidebarWidth).toBe(475.5 - 74)
    })
  })

  it('a board opened while folded does not rewrite the saved width', () => {
    segmentsMock.value = [{ x: 0, width: 475.5 }, { x: 475.5, width: 475.5 }]
    const { result } = renderHook(() => useSidebarResize({ onWidthChange: undefined, onDragChange: undefined, boardActive: false }))
    act(() => { result.current.widenForBoard(900) })
    expect(localStorage.getItem(SIDEBAR_LS_KEY)).toBe('300')
  })

  it('folding mid-drag ends the drag, and the release saves nothing', () => {
    const onDragChange = vi.fn()
    const { result, rerender } = renderHook(() => useSidebarResize({ onWidthChange: undefined, onDragChange, boardActive: false }))
    const handle = { setPointerCapture() {}, releasePointerCapture() {} }
    const ev = (clientX: number, type = 'pointermove') =>
      ({ type, pointerType: 'mouse', button: 0, pointerId: 1, clientX, clientY: 0, currentTarget: handle, preventDefault() {} }) as unknown as React.PointerEvent
    act(() => { result.current.sidebarResize.onPointerDown(ev(300, 'pointerdown')) })
    act(() => { result.current.sidebarResize.onPointerMove(ev(380)) })
    expect(document.body.style.userSelect).toBe('none')
    expect(onDragChange).toHaveBeenLastCalledWith(true)

    segmentsMock.value = [{ x: 0, width: 475.5 }, { x: 475.5, width: 475.5 }]
    rerender()
    expect(result.current.foldLocked).toBe(true)
    expect(document.body.style.userSelect).toBe('')
    expect(document.body.style.cursor).toBe('')
    expect(onDragChange).toHaveBeenLastCalledWith(false)

    // A release that still reaches the hook (the handle came back on unfolding) is inert.
    segmentsMock.value = null
    rerender()
    const painted = result.current.paintedSidebarWidth
    act(() => { result.current.sidebarResize.onPointerMove(ev(500)) })
    act(() => { result.current.sidebarResize.onPointerUp(ev(500, 'pointerup')) })
    expect(result.current.paintedSidebarWidth).toBe(painted)
    expect(localStorage.getItem(SIDEBAR_LS_KEY)).toBe('300')
  })

  it('an embedded chat page (the App Kit ChatPanel) keeps its own width beside a fold', () => {
    localStorage.removeItem(SIDEBAR_LS_KEY)
    segmentsMock.value = [{ x: 0, width: 475.5 }, { x: 475.5, width: 475.5 }]
    const { result } = renderHook(() => useSidebarResize({ onWidthChange: undefined, onDragChange: undefined, embedded: true, boardActive: false }))
    expect(result.current.foldLocked).toBe(false)
    expect(result.current.paintedSidebarWidth).toBe(260)
    act(() => { result.current.widenForBoard(900) })
    expect(localStorage.getItem(SIDEBAR_LS_KEY)).toBe('900')
  })

  it("the dashboard's own chat page beside the same fold still locks", () => {
    localStorage.removeItem(SIDEBAR_LS_KEY)
    segmentsMock.value = [{ x: 0, width: 475.5 }, { x: 475.5, width: 475.5 }]
    const { result } = renderHook(() => useSidebarResize({ onWidthChange: undefined, onDragChange: undefined, embedded: false, boardActive: false }))
    expect(result.current.foldLocked).toBe(true)
    act(() => { result.current.widenForBoard(900) })
    expect(localStorage.getItem(SIDEBAR_LS_KEY)).toBeNull()
  })

  it('beside a fold with a 12px left safe-area inset, ends the list at the fold, not 12px past it', () => {
    insetMock.left = 12
    segmentsMock.value = [{ x: 0, width: 475.5 }, { x: 475.5, width: 475.5 }]
    const { result } = renderHook(() => useSidebarResize({ onWidthChange: undefined, onDragChange: undefined, boardActive: false }))
    expect(12 + 236 + result.current.paintedSidebarWidth).toBe(475.5)
    insetMock.left = 0
  })

  it('without a fold, paints the saved width and offers the handle', () => {
    const { result } = renderHook(() => useSidebarResize({ onWidthChange: undefined, onDragChange: undefined, boardActive: false }))
    expect(result.current.foldLocked).toBe(false)
    expect(result.current.paintedSidebarWidth).not.toBe(475.5 - 236)
  })
})
