/**
 * The tab menu's batch close (Close all tabs, Close other tabs) asks before it
 * drops a file tab's unsaved comments, the way that tab's own close does.
 *
 * A mounted file tab holds unsaved comments when it has an open comment draft
 * or comments a full localStorage refused to store
 * (`MarkdownPanelHandle.hasUnsavedComments`). The batch names those tabs in its
 * confirmation. Cancel keeps every tab. Discard tells each such panel to drop
 * them (`discardComments`), so a draft's saved copy does not come back when
 * the file is reopened.
 *
 * `MarkdownPanel` is a stub exposing the real handle shape; `comments` sets
 * which files hold unsaved comments and records which were discarded.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, act, waitFor } from '@testing-library/react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createTestStore } from './helpers'
import { i18nT } from '../i18n/t'
import { batchCloseConfirm } from '../components/TabCloseMenu'

const comments = vi.hoisted(() => ({
  unsaved: new Set<string>(),
  discarded: [] as string[],
}))

vi.mock('../components/MarkdownPanel', async () => {
  const React = await import('react')
  type Handle = import('../components/MarkdownPanel').MarkdownPanelHandle
  const Stub = React.forwardRef<Handle, { filePath: string; onClose: () => void }>(function Stub({ filePath, onClose }, ref) {
    React.useImperativeHandle(ref, () => ({
      requestClose: () => onClose(),
      requestNavigate: (nav) => nav(() => true),
      hasUnsavedComments: () => comments.unsaved.has(filePath),
      discardComments: () => { comments.discarded.push(filePath) },
    }), [filePath, onClose])
    return null
  })
  return { default: Stub }
})
// Every file is still on disk, so the batch's last-copy preflight asks nothing.
vi.mock('../utils/fileReadQuery', async importOriginal => ({
  ...(await importOriginal<typeof import('../utils/fileReadQuery')>()),
  fetchFileRead: vi.fn(async () => ({ ok: true, status: 200 })),
}))
vi.mock('../pages/chat/ActivityViewer', () => ({ default: () => null }))
vi.mock('../components/DiffPanel', () => ({ default: () => null }))
vi.mock('../components/DetailPanel', () => ({ default: () => null }))
vi.mock('../components/ArtifactPanel', () => ({ default: () => null }))
vi.mock('../pages/chat/FolderPanel', () => ({ default: () => null }))
vi.mock('../components/WebPreviewPanel', () => ({ default: () => null }))
vi.mock('../components/McpAppFrame', () => ({ default: () => null }))
vi.mock('../components/LazyCliPanel', () => ({ default: () => null }))
vi.mock('../components/terminalSessions', () => ({
  disposeTerminalSession: vi.fn(),
  useDeleteTerminalSession: () => ({ mutate: vi.fn() }),
}))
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

function renderPanel() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  return render(
    <QueryClientProvider client={queryClient}>
      <Provider store={createTestStore()}>
        <Harness />
      </Provider>
    </QueryClientProvider>,
  )
}

const hasTab = (id: string) => ctl!.tabs.some(t => t.id === id)

async function chooseFromMenu(tabName: string, item: string) {
  fireEvent.contextMenu(screen.getByRole('tab', { name: new RegExp(tabName) }))
  fireEvent.click(await screen.findByRole('menuitem', { name: item }))
}

describe('SidePanel batch close asks before dropping unsaved comments', () => {
  beforeEach(() => {
    localStorage.clear()
    __resetPanelTabs()
    ctl = null
    comments.unsaved = new Set()
    comments.discarded = []
    renderPanel()
    act(() => {
      ctl!.openFile('/srv/one.md', 'one', SLOT)
      ctl!.openFile('/srv/two.md', 'two', SLOT)
      ctl!.setActive('file:/srv/two.md')
    })
  })

  it('Close all tabs names a tab with unsaved comments and keeps every tab on Cancel', async () => {
    comments.unsaved.add('/srv/one.md')
    await chooseFromMenu('two\\.md', i18nT('components.bottomTerminalPanel.close_all_tabs'))
    const dialog = await screen.findByRole('dialog')
    expect(dialog.textContent).toContain(i18nT('components.tabCloseMenu.unsaved_comments_lost'))
    expect(dialog.textContent).toContain('one.md')
    fireEvent.click(screen.getByRole('button', { name: i18nT('components.confirmDialog.cancel') }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(hasTab('file:/srv/one.md')).toBe(true)
    expect(hasTab('file:/srv/two.md')).toBe(true)
    expect(comments.discarded).toEqual([])
  })

  it('a confirmed Close other tabs discards the comments of the tabs it closes', async () => {
    comments.unsaved.add('/srv/one.md')
    await chooseFromMenu('two\\.md', i18nT('components.bottomTerminalPanel.close_other_tabs'))
    await screen.findByRole('dialog')
    fireEvent.click(screen.getByRole('button', { name: i18nT('components.markdownPanel.discard_comment_button') }))
    await waitFor(() => expect(hasTab('file:/srv/one.md')).toBe(false))
    expect(hasTab('file:/srv/two.md')).toBe(true)
    expect(comments.discarded).toEqual(['/srv/one.md'])
  })

  it('closes unasked when no tab holds unsaved comments', async () => {
    await chooseFromMenu('two\\.md', i18nT('components.bottomTerminalPanel.close_all_tabs'))
    await waitFor(() => expect(ctl!.tabs.some(t => t.kind === 'file')).toBe(false))
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('paints every batch prompt above a kept tab\'s open comment box', () => {
    // A kept tab's box floats at z-[9999] even when comments are not a close target.
    expect(batchCloseConfirm([], [], [], [], [{ name: 'one.md' }])?.layer).toBe('top')
    expect(batchCloseConfirm([{ name: 'one.md' }], [])?.layer).toBe('top')
  })
})
