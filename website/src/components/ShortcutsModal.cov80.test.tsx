import { describe, it, expect, vi, beforeEach, onTestFinished } from 'vitest'
import { render, screen, fireEvent, renderHook, act } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import ShortcutsModal, {
  useShortcutPrefs,
  groupShortcuts,
  ShortcutRow,
  KeyCapSequence,
  SearchEverywhereRow,
  PanelToggleRows,
  GlobalHotkeyRow,
} from './ShortcutsModal'
import { loadChatConfig, saveChatConfig } from '../pages/chat/ChatSettings'
import { shortcutLabel } from '../hooks/useKeyboardShortcuts'
import { api } from '../api/client'
import { loadKeyboardLayout } from '../lib/shortcutRegistry'
import { ShortcutsPanel } from '../pages/settings/ShortcutsPanel'
import { renderWithProviders } from '../test/helpers'
import { attachReport, buildErrorReport, consumeChatHandoff, installSoftNavigate, __resetNavSeamForTests } from '../utils/errorReport'

function renderWithQuery(ui: React.ReactElement) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>)
}

describe('ShortcutsModal & subcomponents', () => {
  beforeEach(() => {
    localStorage.clear()
    vi.clearAllMocks()
  })

  it('handles useShortcutPrefs correctly', () => {
    const dispatchSpy = vi.spyOn(window, 'dispatchEvent')
    const { result } = renderHook(() => useShortcutPrefs())
    expect(result.current.enabled).toBe(true)
    expect(result.current.macCtrl).toBe(true)

    act(() => {
      result.current.toggle(false)
    })
    expect(result.current.enabled).toBe(false)
    expect(dispatchSpy).toHaveBeenCalled()

    act(() => {
      result.current.toggleMacCtrl(false)
    })
    expect(result.current.macCtrl).toBe(false)
    expect(dispatchSpy).toHaveBeenCalledTimes(2)
    expect(result.current.saveError).toBeNull()
  })

  it('keeps the stored value and reports an error when storage refuses the save', () => {
    const { result } = renderHook(() => useShortcutPrefs())
    const realSet = Storage.prototype.setItem
    const spy = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (this: Storage, k, v) {
      if (k === 'mc-keyboard-shortcuts') throw new DOMException('full', 'QuotaExceededError')
      return realSet.call(this, k, v)
    })
    act(() => {
      result.current.toggle(false)
    })
    spy.mockRestore()
    expect(result.current.enabled).toBe(true)
    expect(localStorage.getItem('mc-keyboard-shortcuts')).toBeNull()
    expect(result.current.saveError).toMatch(/storage is full/)

    act(() => {
      result.current.toggle(false)
    })
    expect(result.current.enabled).toBe(false)
    expect(result.current.saveError).toBeNull()
  })

  it('handles groupShortcuts with and without macCtrl', () => {
    const navigationShortcuts = groupShortcuts('chat-navigation', true)
    expect(navigationShortcuts.length).toBeGreaterThan(0)

    const noCtrlShortcuts = groupShortcuts('chat-navigation', false)
    expect(noCtrlShortcuts.length).toBeGreaterThan(0)
  })

  it('renders ShortcutRow correctly', () => {
    renderWithQuery(<ShortcutRow label="Test Action" keys={['Alt', 'T']} />)
    expect(screen.getByText('Test Action')).toBeInTheDocument()
    expect(screen.getByText('Alt')).toBeInTheDocument()
    expect(screen.getByText('T')).toBeInTheDocument()
  })

  it('renders KeyCapSequence with and without plus separator', () => {
    const { rerender } = renderWithQuery(<KeyCapSequence caps={['Cmd', 'K']} plus />)
    expect(screen.getByText('Cmd')).toBeInTheDocument()
    expect(screen.getByText('K')).toBeInTheDocument()
    expect(screen.getByText('+')).toBeInTheDocument()

    rerender(<KeyCapSequence caps={['Shift', 'Shift']} plus={false} />)
    expect(screen.queryByText('+')).not.toBeInTheDocument()
  })

  it('renders SearchEverywhereRow', () => {
    renderWithQuery(<SearchEverywhereRow />)
    expect(screen.getByText(/search everywhere/i)).toBeInTheDocument()
  })

  it('SearchEverywhereRow in double-shift mode shows only ⇧⇧, not a Ctrl+K alias (issue #20363)', () => {
    // ⌘K/Ctrl+K no longer fires in double-shift mode, so the reference row must
    // not advertise it — the row would otherwise promise a dead shortcut.
    localStorage.setItem('mc-quicksearch-shortcut', JSON.stringify({ mode: 'double-shift' }))
    renderWithQuery(<SearchEverywhereRow />)
    // The double-Shift gesture renders as two Shift caps (non-mac test env) —
    // a key legend. No Ctrl/Cmd + K alias is shown (it no longer fires here).
    expect(screen.getAllByText('Shift').length).toBe(2)
    expect(screen.queryByText('Ctrl')).toBeNull()
    expect(screen.queryByText('⌘')).toBeNull()
    expect(screen.queryByText('K')).toBeNull()
    localStorage.removeItem('mc-quicksearch-shortcut')
  })

  it('SearchEverywhereRow in mod-k mode shows Ctrl+K as the gesture', () => {
    // mod-k is where the chord is the real trigger, so it is still shown.
    localStorage.setItem('mc-quicksearch-shortcut', JSON.stringify({ mode: 'mod-k' }))
    renderWithQuery(<SearchEverywhereRow />)
    expect(screen.getByText('Ctrl')).toBeInTheDocument()
    expect(screen.getByText('K')).toBeInTheDocument()
    localStorage.removeItem('mc-quicksearch-shortcut')
  })

  it('renders PanelToggleRows with custom ids', () => {
    const { rerender } = renderWithQuery(<PanelToggleRows ids={['left-sidebar', 'session-panel', 'side-panel']} />)
    expect(screen.getAllByText(/toggle|sidebar|panel/i).length).toBeGreaterThan(0)

    rerender(<PanelToggleRows ids={['side-panel']} />)
    expect(screen.getAllByText(/side panel/i).length).toBeGreaterThan(0)
  })

  it('renders GlobalHotkeyRow when hotkey is configured', () => {
    const { container } = renderWithQuery(<GlobalHotkeyRow />)
    expect(container).toBeInTheDocument()
  })

  it('renders ShortcutsModal and filters items dynamically when searching', () => {
    const onClose = vi.fn()
    renderWithQuery(<ShortcutsModal onClose={onClose} />)

    // Verify search input is present
    const searchInput = screen.getByRole('textbox')
    expect(searchInput).toBeInTheDocument()

    // Type a specific search query ('chat')
    fireEvent.change(searchInput, { target: { value: 'chat' } })

    // Verify matching content displays
    const chatMatches = screen.queryAllByText(/chat/i)
    expect(chatMatches.length).toBeGreaterThan(0)

    // Verify non-matching items disappear
    expect(screen.queryByText(/toggle theme/i)).not.toBeInTheDocument()
    expect(screen.queryByText(/stop speaking/i)).not.toBeInTheDocument()

    // Type non-matching search query
    fireEvent.change(searchInput, { target: { value: 'nonexistentquery12345' } })
    expect(screen.getByTestId('filtered-empty')).toBeInTheDocument()
    expect(screen.getByText(/nonexistentquery12345/i)).toBeInTheDocument()

    // Click clear button in FilteredEmpty
    fireEvent.click(screen.getByTestId('filtered-empty-clear'))
    expect(searchInput).toHaveValue('')

    // Type query and verify clear button on search input
    fireEvent.change(searchInput, { target: { value: 'search' } })
    const clearBtn = screen.getByTestId('shortcuts-search-clear')
    expect(clearBtn).toBeInTheDocument()
    fireEvent.click(clearBtn)
    expect(searchInput).toHaveValue('')

    // Search by section name
    fireEvent.change(searchInput, { target: { value: 'panel' } })
    expect(screen.queryAllByText(/panel/i).length).toBeGreaterThan(0)

    // Search by chord with '+' separator
    fireEvent.change(searchInput, { target: { value: 'alt+k' } })
    expect(screen.queryAllByText(/keyboard shortcuts/i).length).toBeGreaterThan(0)
  })

  it('lists Tab and Shift+Tab for indenting a list line, found by searching the key (#14848)', () => {
    renderWithQuery(<ShortcutsModal onClose={vi.fn()} />)
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'tab' } })
    const caps = (label: string) => screen.getByText(label).parentElement?.querySelector('[data-testid="shortcut-combo"]')?.textContent
    expect(caps('Indent list line')).toBe('Tab')
    expect(caps('Outdent list line')).toBe('Shift+Tab')
  })

  it('leaves the Tab rows out while Style Markdown While Typing is on, where Tab does not indent', () => {
    saveChatConfig({ ...loadChatConfig(), inlineMarkdown: true })
    const ids = groupShortcuts('actions', true).map(s => s.id)
    expect(ids).toContain('edit-last-message')
    expect(ids).not.toContain('list-indent')
    expect(ids).not.toContain('list-outdent')
  })

  it('lists no key that stops the running turn: Stop is the button alone', () => {
    const ids = groupShortcuts('actions', true).map(s => s.id)
    expect(ids).not.toContain('stop-turn')
    expect(groupShortcuts('actions', true).map(s => shortcutLabel(s))).not.toContain('Stop generation')
  })

  it('lists the Split View shortcut only when Split View is enabled', () => {
    expect(groupShortcuts('actions', true).map(s => s.id)).not.toContain('split-view')
    expect(groupShortcuts('actions', true, { splitViewEnabled: false }).map(s => s.id)).not.toContain('split-view')
    const enabled = groupShortcuts('actions', true, { splitViewEnabled: true })
    const entry = enabled.find(s => s.id === 'split-view')
    expect(entry).toBeDefined()
    expect(shortcutLabel(entry!)).toBe('Enter split view')
  })

  it.each([
    { session_grid: false, types: 'd', listed: false },
    { session_grid: true, types: 'd', listed: true },
    { session_grid: true, types: 'в', listed: false },
  ])('lists the split key only while it works: $session_grid, $types', async ({ session_grid, types, listed }) => {
    const getLayoutMap = async () => new Map([['KeyD', types]])
    Object.defineProperty(navigator, 'keyboard', { configurable: true, value: { getLayoutMap } })
    onTestFinished(() => { Reflect.deleteProperty(navigator, 'keyboard') })
    await loadKeyboardLayout()
    const client = new QueryClient()
    client.setQueryData(['dashboardConfig'], { session_grid })
    for (const list of [<ShortcutsPanel />, <ShortcutsModal onClose={vi.fn()} />]) {
      const { unmount } = renderWithProviders(<QueryClientProvider client={client}>{list}</QueryClientProvider>)
      const row = screen.queryByText('Enter split view')?.parentElement
      expect(row?.querySelector('[data-testid="shortcut-combo"]')?.textContent).toBe(listed ? 'Ctrl+D' : undefined)
      unmount()
    }
  })

  it('says so in both lists when the Split View setting cannot be read', async () => {
    const read = vi.spyOn(api, 'dashboardConfig')
    onTestFinished(() => read.mockRestore())
    for (const list of [<ShortcutsPanel />, <ShortcutsModal onClose={vi.fn()} />]) {
      read.mockRejectedValue(new Error('config read failed'))
      const { unmount, queryClient } = renderWithProviders(list)
      const notice = await screen.findByTestId('split-view-read-error')
      expect(notice).toHaveTextContent("Split View's shortcut is not listed here")
      // Settings alone hands off: the window can stand over an unsaved draft.
      expect(notice.querySelectorAll('button')).toHaveLength(list.type === ShortcutsPanel ? 2 : 1)
      expect(screen.queryByText('Enter split view')).toBeNull()
      expect(screen.getByText('Search all chats')).toBeInTheDocument()
      read.mockResolvedValue({ session_grid: true })
      fireEvent.click(screen.getByText('Try again'))
      expect(await screen.findByText('Enter split view')).toBeInTheDocument()
      expect(screen.queryByTestId('split-view-read-error')).toBeNull()
      // With an answer held, a later failure takes nothing away and says nothing.
      read.mockRejectedValue(new Error('config read failed'))
      await act(() => queryClient.refetchQueries({ queryKey: ['dashboardConfig'] }))
      expect(queryClient.getQueryState(['dashboardConfig'])?.status).toBe('error')
      expect(screen.getByText('Enter split view')).toBeInTheDocument()
      expect(screen.queryByTestId('split-view-read-error')).toBeNull()
      unmount()
    }
  })

  it('keeps the failed read status and message for Ask the agent while Try again reads', async () => {
    installSoftNavigate(vi.fn())
    onTestFinished(() => {
      consumeChatHandoff()
      __resetNavSeamForTests()
    })
    const err = attachReport(new Error('config read failed'), buildErrorReport({
      source: 'api',
      status: 503,
      message: 'config read failed',
      endpoint: '/api/config',
    }))
    const read = vi.spyOn(api, 'dashboardConfig').mockRejectedValueOnce(err)
    onTestFinished(() => read.mockRestore())
    const { queryClient } = renderWithProviders(<ShortcutsPanel />)
    await screen.findByTestId('split-view-read-error')

    let resolveRetry!: (value: { session_grid?: boolean }) => void
    read.mockImplementationOnce(() => new Promise((resolve) => { resolveRetry = resolve }))
    fireEvent.click(screen.getByText('Try again'))
    // While the retry runs with no cached data, React Query has cleared `error`.
    expect(queryClient.getQueryState(['dashboardConfig'])?.error).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Ask the agent' }))
    const staged = consumeChatHandoff()
    expect(staged).toContain('config read failed')
    expect(staged).toContain('503')

    resolveRetry({ session_grid: true })
    expect(await screen.findByText('Enter split view')).toBeInTheDocument()
  })

  it('handles Escape key: clears search input first, then closes modal', () => {
    const onClose = vi.fn()
    renderWithQuery(<ShortcutsModal onClose={onClose} />)

    const searchInput = screen.getByRole('textbox')
    fireEvent.change(searchInput, { target: { value: 'test' } })
    expect(searchInput).toHaveValue('test')

    // First Escape: clears search query
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(searchInput).toHaveValue('')
    expect(onClose).not.toHaveBeenCalled()

    // Second Escape: closes modal
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(onClose).toHaveBeenCalledTimes(1)
  })

  it('closes modal on backdrop and close button click', () => {
    const onClose = vi.fn()
    const { rerender } = renderWithQuery(<ShortcutsModal onClose={onClose} />)

    // Click backdrop (dialog overlay)
    const dialog = screen.getByRole('dialog')
    fireEvent.click(dialog)
    expect(onClose).toHaveBeenCalledTimes(1)

    // Click modal close button
    onClose.mockClear()
    rerender(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <ShortcutsModal onClose={onClose} />
      </QueryClientProvider>,
    )
    const closeButtons = screen.getAllByLabelText(/close/i)
    fireEvent.click(closeButtons[0])
    expect(onClose).toHaveBeenCalledTimes(1)
  })
})
