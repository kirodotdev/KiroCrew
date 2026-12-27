/**
 * Close all with two running terminals, confirmed after the link dropped: the shell
 * cannot be stopped offline, so their tabs stay and nothing is torn down. The
 * close reads the connection when it runs, not when the menu was opened.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, act, within } from '@testing-library/react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createTestStore } from './helpers'
import { sseConnected, sseDisconnected } from '../store/dashboardSlice'

vi.mock('../lib/embedded', () => ({ isEmbeddedPane: vi.fn(() => true) }))
const term = vi.hoisted(() => ({ dispose: vi.fn(), del: vi.fn() }))
vi.mock('../components/terminalSessions', () => ({
  disposeTerminalSession: term.dispose,
  useDeleteTerminalSession: () => ({ mutate: term.del }),
}))
vi.mock('../pages/chat/ActivityViewer', () => ({ default: () => null }))
vi.mock('../components/DiffPanel', () => ({ default: () => null }))
vi.mock('../components/DetailPanel', () => ({ default: () => null }))
vi.mock('../components/MarkdownPanel', () => ({ default: () => null }))
vi.mock('../components/ArtifactPanel', () => ({ default: () => null }))
vi.mock('../pages/chat/FolderPanel', () => ({ default: () => null }))
vi.mock('../components/WebPreviewPanel', () => ({ default: () => null }))
vi.mock('../components/McpAppFrame', () => ({ default: () => null }))
vi.mock('../components/LazyCliPanel', () => ({ default: () => null }))
vi.mock('../utils/terminalRegistry', () => ({ useTerminalEnabled: () => true, useTerminalTitle: () => 'Terminal' }))
vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => false }))
vi.mock('../components/sessionEnvironmentHooks', () => ({ useSlotEnvironmentPlacement: () => ({ remote: null, error: null }) }))

globalThis.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} } as never

import SidePanel from '../pages/chat/SidePanel'
import { usePanelTabs, __resetPanelTabs } from '../hooks/usePanelTabs'

const SLOT = 'chat-1'
let ctl: ReturnType<typeof usePanelTabs> | null = null

function Harness() {
  const tabsCtl = usePanelTabs(SLOT)
  ctl = tabsCtl
  return <SidePanel tabsCtl={tabsCtl} slot={SLOT} onFileSave={async () => {}} onClose={() => {}} canDockBottom={false} />
}

describe('SidePanel Close all offline', () => {
  beforeEach(() => { localStorage.clear(); __resetPanelTabs(); ctl = null; term.dispose.mockClear(); term.del.mockClear() })

  it('keeps running terminals when the close is confirmed after the link dropped', async () => {
    const store = createTestStore()
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
    render(<QueryClientProvider client={qc}><Provider store={store}><Harness /></Provider></QueryClientProvider>)
    act(() => { store.dispatch(sseConnected()) })
    // Two shells: Close all asks before stopping more than one.
    act(() => { ctl!.openTerminal(); ctl!.openTerminal() })
    const ids = ctl!.tabs.filter(t => t.kind === 'terminal').map(t => t.id)
    expect(ids).toHaveLength(2)

    act(() => { fireEvent.contextMenu(screen.getAllByRole('tab', { name: /Terminal/ })[0]) })
    await act(async () => { fireEvent.click(await screen.findByRole('menuitem', { name: /close all/i })) })
    const dialog = await screen.findByRole('dialog')
    act(() => { store.dispatch(sseDisconnected()) })
    const confirm = within(dialog).getByRole('button', { name: /close terminals/i })
    await act(async () => { fireEvent.click(confirm) })

    expect(term.del).not.toHaveBeenCalled()
    expect(term.dispose).not.toHaveBeenCalled()
    for (const id of ids) expect(ctl!.tabs.some(t => t.id === id)).toBe(true)
  })
})
