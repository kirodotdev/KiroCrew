/**
 * The dock terminal's overflow menu (Find, Copy all output, Fullscreen, Hide)
 * and its header Hide / Exit fullscreen slot (#10176, #9906, #41974, #44524).
 *
 * On Linux/Windows the shell keeps bare Ctrl+F (readline forward-char), so the
 * menu's Find item is a discoverable way into scrollback find beside
 * Ctrl+Shift+F, and fullscreen has no chord there at all: the menu row is the
 * way in and the header's Exit fullscreen the way out. The keycap each control
 * shows must be the chord that platform actually answers.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { screen, act } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { renderWithProviders } from './helpers'
import { TerminalTabsView } from '../components/BottomTerminalPanel'
import { __resetBottomTerminal, openBottomTerminal, addTab, setTerminalFullscreen, isBottomTerminalOpen } from '../hooks/useBottomTerminal'
import { openTerminalSearch, copyTerminalOutput } from '../components/terminalSessions'

const platformMock = vi.hoisted(() => ({ isMac: false }))
vi.mock('../utils/platform', async (orig) => ({
  ...(await orig<typeof import('../utils/platform')>()),
  get isMac() { return platformMock.isMac },
}))
const mobileMock = vi.hoisted(() => ({ mobile: false }))
vi.mock('../hooks/useIsMobile', async (orig) => ({
  ...(await orig<typeof import('../hooks/useIsMobile')>()),
  useIsMobile: () => mobileMock.mobile,
}))
vi.mock('../components/LazyCliPanel', () => ({
  default: ({ sessionId }: { sessionId: string }) => <div data-testid={`cli-${sessionId}`} />,
}))
vi.mock('../components/terminalSessions', () => ({
  preloadTerminal: vi.fn(),
  disposeTerminalSession: vi.fn(),
  useDeleteTerminalSession: () => ({ mutate: vi.fn() }),
  openTerminalSearch: vi.fn(() => true),
  copyTerminalOutput: vi.fn(),
}))
vi.mock('../utils/terminalRegistry', () => ({
  useTerminalTitle: () => '',
  disposeTerminalConnection: vi.fn(),
}))
vi.mock('../hooks/usePanelTabs', () => ({
  usePanelTabs: () => ({}),
}))

beforeEach(() => {
  __resetBottomTerminal()
  vi.clearAllMocks()
})
afterEach(() => {
  __resetBottomTerminal()
  platformMock.isMac = false
  mobileMock.mobile = false
})

async function openMenu() {
  await userEvent.click(screen.getByRole('button', { name: 'More actions' }))
  await act(async () => {})
}

async function closeMenu() {
  await userEvent.keyboard('{Escape}')
  await act(async () => {})
}

describe('TerminalTabsView overflow menu — Find', () => {
  it('opens the find bar on the ACTIVE terminal', async () => {
    openBottomTerminal()
    // A newly added tab becomes the active one.
    const activeId = addTab()
    renderWithProviders(<TerminalTabsView variant="dock" />)
    await openMenu()
    await userEvent.click(screen.getByRole('menuitem', { name: /Find/ }))
    expect(openTerminalSearch).toHaveBeenCalledTimes(1)
    expect(openTerminalSearch).toHaveBeenCalledWith(activeId)
    await act(async () => {})
  })

  it('Linux/Windows: Find shows Ctrl+Shift+F', async () => {
    platformMock.isMac = false
    openBottomTerminal()
    renderWithProviders(<TerminalTabsView variant="dock" />)
    await openMenu()
    expect(screen.getByTestId('terminal-find-shortcut').textContent).toBe('Ctrl+Shift+F')
  })

  it('macOS: Find shows ⌘F', async () => {
    platformMock.isMac = true
    openBottomTerminal()
    renderWithProviders(<TerminalTabsView variant="dock" />)
    await openMenu()
    expect(screen.getByTestId('terminal-find-shortcut').textContent).toBe('⌘F')
  })
})

describe('TerminalTabsView overflow menu — Copy all output', () => {
  it('copies the ACTIVE terminal', async () => {
    openBottomTerminal()
    addTab()
    const activeId = addTab()
    renderWithProviders(<TerminalTabsView variant="dock" />)
    await openMenu()
    await userEvent.click(screen.getByRole('menuitem', { name: 'Copy all output' }))
    expect(copyTerminalOutput).toHaveBeenCalledExactlyOnceWith(activeId)
    await act(async () => {})
  })
})

describe('TerminalTabsView header: Hide button, Fullscreen menu row', () => {
  it('docked: the header holds More actions and Hide, and Hide closes the panel in one click', async () => {
    openBottomTerminal()
    renderWithProviders(<TerminalTabsView variant="dock" />)
    const hide = screen.getByTestId('terminal-hide')
    expect(hide).toHaveAccessibleName('Hide terminal panel')
    expect(hide).toHaveAttribute('title', 'Hide terminal panel')
    // Icon-only: no visible word, the name lives in aria-label + title.
    expect(hide.textContent).toBe('')
    expect(hide.querySelector('svg')).not.toBeNull()
    expect(screen.queryByRole('button', { name: /fullscreen/i })).toBeNull()
    await userEvent.click(hide)
    expect(isBottomTerminalOpen()).toBe(false)
  })

  it('docked: the menu lists Fullscreen and Hide, and its Hide row closes the panel', async () => {
    openBottomTerminal()
    renderWithProviders(<TerminalTabsView variant="dock" />)
    await openMenu()
    expect(screen.getByRole('menuitem', { name: 'Fullscreen' })).toBeInTheDocument()
    await userEvent.click(screen.getByRole('menuitem', { name: 'Hide terminal panel' }))
    await act(async () => {})
    expect(isBottomTerminalOpen()).toBe(false)
  })

  it('the Fullscreen row maximizes, the header slot reads Exit fullscreen, and exiting brings Hide back', async () => {
    openBottomTerminal()
    renderWithProviders(<TerminalTabsView variant="dock" />)
    await openMenu()
    await userEvent.click(screen.getByRole('menuitem', { name: 'Fullscreen' }))
    await act(async () => {})
    const exit = screen.getByTestId('terminal-exit-fullscreen')
    expect(exit).toHaveAccessibleName('Exit fullscreen')
    expect(screen.queryByTestId('terminal-hide')).toBeNull()
    await userEvent.click(exit)
    // The slot is one element in both states, so focus stays on it.
    expect(screen.getByTestId('terminal-hide')).toBe(exit)
    expect(exit).toHaveFocus()
    expect(exit).toHaveAccessibleName('Hide terminal panel')
    expect(isBottomTerminalOpen()).toBe(true)
  })

  it('a double-click on Exit fullscreen exits but does not also hide the panel', async () => {
    openBottomTerminal()
    act(() => { setTerminalFullscreen(true) })
    renderWithProviders(<TerminalTabsView variant="dock" />)
    await userEvent.dblClick(screen.getByTestId('terminal-exit-fullscreen'))
    expect(screen.getByTestId('terminal-hide')).toBeInTheDocument()
    expect(isBottomTerminalOpen()).toBe(true)
  })

  it('fullscreen: the menu keeps Hide and has no Fullscreen row, and Hide closes the panel', async () => {
    openBottomTerminal()
    act(() => { setTerminalFullscreen(true) })
    renderWithProviders(<TerminalTabsView variant="dock" />)
    expect(screen.getByRole('button', { name: 'Exit fullscreen' })).toBeInTheDocument()
    await openMenu()
    expect(screen.queryByRole('menuitem', { name: /fullscreen/i })).toBeNull()
    await userEvent.click(screen.getByRole('menuitem', { name: 'Hide terminal panel' }))
    await act(async () => {})
    expect(isBottomTerminalOpen()).toBe(false)
  })

  it('Linux/Windows: no keycap on the Fullscreen row, and Exit fullscreen has no aria-keyshortcuts', async () => {
    platformMock.isMac = false
    openBottomTerminal()
    renderWithProviders(<TerminalTabsView variant="dock" />)
    await openMenu()
    expect(screen.queryByTestId('terminal-fullscreen-shortcut')).toBeNull()
    await closeMenu()
    act(() => { setTerminalFullscreen(true) })
    const exit = screen.getByTestId('terminal-exit-fullscreen')
    expect(exit).toHaveAttribute('title', 'Exit fullscreen')
    expect(exit).not.toHaveAttribute('aria-keyshortcuts')
  })

  it('macOS: the Fullscreen row shows ⇧⌘F, and Exit fullscreen names it in its tooltip', async () => {
    platformMock.isMac = true
    openBottomTerminal()
    renderWithProviders(<TerminalTabsView variant="dock" />)
    await openMenu()
    expect(screen.getByTestId('terminal-fullscreen-shortcut').textContent).toBe('⇧⌘F')
    await closeMenu()
    act(() => { setTerminalFullscreen(true) })
    const exit = screen.getByTestId('terminal-exit-fullscreen')
    expect(exit).toHaveAttribute('title', 'Exit fullscreen (⇧⌘F)')
    expect(exit).toHaveAttribute('aria-keyshortcuts', 'Meta+Shift+F')
  })

  it('macOS: ⇧⌘F on the focused Exit fullscreen button exits and is claimed from the global shortcut', async () => {
    platformMock.isMac = true
    openBottomTerminal()
    act(() => { setTerminalFullscreen(true) })
    renderWithProviders(<TerminalTabsView variant="dock" />)
    const seen: boolean[] = []
    const onDocKey = (e: KeyboardEvent) => { if (e.code === 'KeyF') seen.push(e.defaultPrevented) }
    document.addEventListener('keydown', onDocKey)
    try {
      act(() => { screen.getByTestId('terminal-exit-fullscreen').focus() })
      await userEvent.keyboard('{Meta>}{Shift>}f{/Shift}{/Meta}')
      expect(screen.queryByTestId('terminal-exit-fullscreen')).toBeNull()
      expect(screen.getByTestId('terminal-hide')).toBeInTheDocument()
      expect(seen).toEqual([true])
    } finally {
      document.removeEventListener('keydown', onDocKey)
    }
  })

  it('mobile: Hide stays in the header, and the menu has no Fullscreen or Hide row', async () => {
    mobileMock.mobile = true
    openBottomTerminal()
    renderWithProviders(<TerminalTabsView variant="dock" />)
    await openMenu()
    expect(screen.queryByTestId('terminal-menu-fullscreen')).toBeNull()
    expect(screen.queryByTestId('terminal-menu-hide')).toBeNull()
    await closeMenu()
    await userEvent.click(screen.getByRole('button', { name: 'Hide terminal panel' }))
    expect(isBottomTerminalOpen()).toBe(false)
  })

  it('narrowing into mobile while fullscreen drops fullscreen and brings Hide back', async () => {
    openBottomTerminal()
    act(() => { setTerminalFullscreen(true) })
    const { rerender } = renderWithProviders(<TerminalTabsView variant="dock" />)
    expect(screen.getByRole('button', { name: 'Exit fullscreen' })).toBeInTheDocument()
    mobileMock.mobile = true
    rerender(<TerminalTabsView variant="dock" />)
    await act(async () => {})
    expect(screen.queryByTestId('terminal-exit-fullscreen')).toBeNull()
    expect(screen.getByRole('button', { name: 'Hide terminal panel' })).toBeInTheDocument()
  })

  it('popout: no Hide or Exit fullscreen in the header', () => {
    openBottomTerminal()
    renderWithProviders(<TerminalTabsView variant="popout" />)
    expect(screen.queryByTestId('terminal-hide')).toBeNull()
    expect(screen.queryByTestId('terminal-exit-fullscreen')).toBeNull()
  })
})
