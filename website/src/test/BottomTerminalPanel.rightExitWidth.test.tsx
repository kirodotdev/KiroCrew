/**
 * A right-docked terminal keeps its width reserved for the chat row while its
 * exit animation runs, and releases it only when that exit completes, so a
 * fold's sessions list never widens under a dock that is still on screen.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { act, renderHook, waitFor } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import BottomTerminalPanel from '../components/BottomTerminalPanel'
import {
  __resetBottomTerminal, openBottomTerminal, closeBottomTerminal, setTerminalPosition, setBottomTerminalWidth,
  useRightDockExitWidth, removeTab, shownTabId,
} from '../hooks/useBottomTerminal'

const getOnlyTabId = () => shownTabId()!

vi.mock('../components/LazyCliPanel', () => ({
  default: ({ sessionId }: { sessionId: string }) => <textarea aria-label="terminal input" data-testid={`cli-${sessionId}`} />,
}))
vi.mock('../components/terminalSessions', () => ({
  preloadTerminal: vi.fn(),
  disposeTerminalSession: vi.fn(),
  useDeleteTerminalSession: () => ({ mutate: vi.fn() }),
}))
vi.mock('../utils/terminalRegistry', () => ({
  getTerminalTitle: () => '',
  useTerminalTitle: () => '',
  disposeTerminalConnection: vi.fn(),
}))
vi.mock('../utils/terminalPopout', () => ({
  openPopout: vi.fn(),
  isPopoutOpen: vi.fn(() => false),
  focusPopout: vi.fn(),
  bringBack: vi.fn(),
  returnSelfToMain: vi.fn(),
}))
vi.mock('../hooks/usePanelTabs', () => ({ usePanelTabs: () => ({}) }))

afterEach(() => { act(() => { __resetBottomTerminal() }) })

describe('closing a right-docked terminal', () => {
  it('holds the dock width from close start until the exit animation completes', async () => {
    act(() => { setTerminalPosition('right'); setBottomTerminalWidth(420); openBottomTerminal() })
    const { container } = renderWithProviders(<BottomTerminalPanel />)
    const reserve = renderHook(() => useRightDockExitWidth())
    expect(reserve.result.current).toBe(0)

    act(() => { closeBottomTerminal() })
    // Close start: the panel is still mounted and animating out, so the width stays reserved.
    expect(reserve.result.current).toBe(420)

    // The exit completes (framer-motion's onExitComplete) and the reserve is released.
    await waitFor(() => { expect(container.querySelector('[aria-label="terminal input"]')).toBeNull() })
    await waitFor(() => { expect(reserve.result.current).toBe(0) })
  })

  it('removing the last tab reserves the width like the close action', () => {
    act(() => { setTerminalPosition('right'); setBottomTerminalWidth(420); openBottomTerminal() })
    const reserve = renderHook(() => useRightDockExitWidth())
    const id = getOnlyTabId()
    act(() => { removeTab(id) })
    expect(reserve.result.current).toBe(420)
  })

  it('a panel that mounts closed releases a width reserved while it was unmounted', () => {
    act(() => { setTerminalPosition('right'); setBottomTerminalWidth(420); openBottomTerminal() })
    const reserve = renderHook(() => useRightDockExitWidth())
    // Closed with no panel on screen (e.g. another window's change): no exit to wait for.
    act(() => { closeBottomTerminal() })
    expect(reserve.result.current).toBe(420)
    renderWithProviders(<BottomTerminalPanel />)
    expect(reserve.result.current).toBe(0)
  })

  it('a close adopted from another window reserves the width too', () => {
    act(() => { setTerminalPosition('right'); setBottomTerminalWidth(420); openBottomTerminal() })
    const reserve = renderHook(() => useRightDockExitWidth())
    const key = 'mc-bottom-terminal'
    // Another window removed the last tab: the shared layout now has none.
    const layout = JSON.parse(localStorage.getItem(key)!)
    localStorage.setItem(key, JSON.stringify({ ...layout, tabs: [], activeId: null }))
    act(() => { window.dispatchEvent(new StorageEvent('storage', { key, storageArea: localStorage })) })
    expect(reserve.result.current).toBe(420)
  })

  it('reserves nothing for a bottom dock', () => {
    act(() => { setTerminalPosition('bottom'); openBottomTerminal() })
    renderWithProviders(<BottomTerminalPanel />)
    const reserve = renderHook(() => useRightDockExitWidth())
    act(() => { closeBottomTerminal() })
    expect(reserve.result.current).toBe(0)
  })
})
