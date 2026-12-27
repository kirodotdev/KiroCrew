/**
 * The side panel's "+" tab menu runs on the shared shadcn/Radix dropdown.
 *
 * Guards the two things the previous hand-rolled menu owned by hand and that a
 * regression would silently take away: the menu opens from the trigger with its
 * items exposed under the WAI-ARIA menu roles, and selecting an item opens that
 * view as a tab. Escape covers the dismissal path Radix now owns instead of the
 * document-level mousedown listener this replaced.
 */
import { describe, it, expect, vi, beforeEach, afterEach, onTestFinished } from 'vitest'
import { unregisteredMarkers } from './guideTargets'
import { render, screen, fireEvent, act, waitFor, within } from '@testing-library/react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createTestStore } from './helpers'

// Heavy tab bodies — none of them are what this test drives.
vi.mock('../pages/chat/ActivityViewer', () => ({ default: () => null }))
vi.mock('../components/DiffPanel', () => ({ default: () => null }))
vi.mock('../components/DetailPanel', () => ({ default: () => null }))
vi.mock('../components/MarkdownPanel', () => ({ default: () => null }))
vi.mock('../components/ArtifactPanel', () => ({ default: () => null }))
vi.mock('../pages/chat/FolderPanel', () => ({ default: () => null }))
vi.mock('../components/WebPreviewPanel', () => ({ default: () => null }))
vi.mock('../components/McpAppFrame', () => ({ default: () => null }))
vi.mock('../components/LazyCliPanel', () => ({
  default: () => null,
}))
vi.mock('../components/terminalSessions', () => ({
  disposeTerminalSession: vi.fn(),
  useDeleteTerminalSession: () => ({ mutate: vi.fn() }),
}))
// Terminal off: the menu then lists exactly the views the
// assertions below name, with no environment-dependent extras.
vi.mock('../utils/terminalRegistry', () => ({
  useTerminalEnabled: () => false,
  useTerminalTitle: () => 'Terminal',
}))
vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => false }))

// Disk preflight for a clean file tab's close batch (SidePanel.handleCloseTabs).
// Default: every file is present on disk, so a clean tab needs no confirmation;
// a test overrides this to make a file read 404 (gone) or fail.
const fileReadMock = vi.fn(async (_path: string) => ({ ok: true, status: 200, text: '', binary: false, truncated: false, redacted: false, lossy: false }))
vi.mock('../utils/fileReadQuery', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../utils/fileReadQuery')>()),
  fetchFileRead: (path: string) => fileReadMock(path),
}))

globalThis.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} } as never

import SidePanel, { newMenuSections, NEW_MENU_LABEL_KEY } from '../pages/chat/SidePanel'
import { usePanelTabs, __resetPanelTabs, type TabKind } from '../hooks/usePanelTabs'
import { iconForKind } from '../pages/chat/SidePanelTabIcons'
import type { ReactElement, ReactNode } from 'react'
import { LONG_PRESS_MS } from '../hooks/useLongPressReorder'
import { api } from '../api/client'
import { sseWorkflowEvent } from '../store/chatSlice'
import { turnOffCrewModeAsLts } from './crewModeOff'
import { applyLockedControls } from '../utils/editionLocks'

let panelController: ReturnType<typeof usePanelTabs>

function Harness({ onOpenHistorySearch }: { onOpenHistorySearch?: () => void }) {
  const tabsCtl = usePanelTabs('slot-a')
  panelController = tabsCtl
  return (
    <SidePanel
      tabsCtl={tabsCtl}
      slot="slot-a"
      onFileSave={async () => {}}
      onClose={() => {}}
      onOpenHistorySearch={onOpenHistorySearch}
    />
  )
}

const newClient = () => new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })

function renderPanel(queryClient = newClient(), store = createTestStore(), onOpenHistorySearch?: () => void) {
  return render(
    <QueryClientProvider client={queryClient}>
      <Provider store={store}>
        <Harness onOpenHistorySearch={onOpenHistorySearch} />
      </Provider>
    </QueryClientProvider>,
  )
}

const openMenu = () => act(() => {
  fireEvent.pointerDown(
    screen.getByRole('button', { name: 'Open side panel tab' }),
    { button: 0, ctrlKey: false, pointerType: 'mouse' },
  )
})

// The forwarding proof: every marker the render drew is registered by its ref.
afterEach(() => { expect(unregisteredMarkers()).toEqual([]) })

describe('side panel + menu (shadcn dropdown)', () => {
  beforeEach(() => { localStorage.clear() })

  it('opens as an ARIA menu with the view items', () => {
    renderPanel()
    expect(screen.queryByRole('menu')).toBeNull()
    openMenu()
    expect(screen.getByRole('menu')).toBeTruthy()
    for (const label of ['Pins', 'Issues', 'Subagents', 'Workflows', 'Side Chat', 'Preview']) {
      expect(screen.getByRole('menuitem', { name: label })).toBeTruthy()
    }
    // The permanently pinned views are always in the strip already, so they must
    // never be offered here.
    expect(screen.queryByRole('menuitem', { name: 'Files' })).toBeNull()
    // The diagnostics views are offered to everyone.
    expect(screen.getByRole('menuitem', { name: 'Logs' })).toBeTruthy()
    expect(screen.getByRole('menuitem', { name: 'Context breakdown' })).toBeTruthy()
  })

  it('opens the picked view as a tab', () => {
    renderPanel()
    openMenu()
    act(() => { fireEvent.click(screen.getByRole('menuitem', { name: 'Workflows' })) })
    expect(screen.getByRole('tab', { name: /Workflows/ })).toBeTruthy()
  })

  it('offers Workflows once this chat has a run, listed or live', async () => {
    // With no run the panel can only say there are none. The list is the
    // command center's entry, cached up front; its refetch never settles.
    const read = vi.spyOn(api, 'workflowRuns').mockReturnValue(new Promise(() => {}))
    onTestFinished(() => { read.mockRestore() })
    const queryClient = newClient()
    const listRun = (session_key: string) => queryClient.setQueryData(
      ['command-center', 'workflows'], { runs: [{ run_id: 'r1', status: 'finished', session_key }] })
    listRun('dashboard:slot-b')
    const store = createTestStore()
    renderPanel(queryClient, store)
    openMenu()
    expect(screen.getByRole('menuitem', { name: 'Subagents' })).toBeTruthy()
    expect(screen.queryByRole('menuitem', { name: 'Workflows' })).toBeNull()
    // A cache write reaches observers on React Query's next tick, so wait for it.
    act(() => { listRun('dashboard:slot-a') })
    expect(await screen.findByRole('menuitem', { name: 'Workflows' })).toBeTruthy()
    act(() => { listRun('dashboard:slot-b') })
    await waitFor(() => expect(screen.queryByRole('menuitem', { name: 'Workflows' })).toBeNull())
    act(() => { store.dispatch(sseWorkflowEvent({ run_id: 'live-1', session_key: 'dashboard:slot-a', type: 'run_started' })) })
    expect(screen.getByRole('menuitem', { name: 'Workflows' })).toBeTruthy()
  })

  it("offers Search while the host has a chat to search, and opens that chat's search", () => {
    const openSearch = vi.fn()
    renderPanel(newClient(), createTestStore(), openSearch)
    openMenu()
    act(() => { fireEvent.click(screen.getByRole('menuitem', { name: 'Search' })) })
    expect(openSearch).toHaveBeenCalledTimes(1)
    // The host draws the search; the strip gains no tab of its own for it.
    expect(screen.queryByRole('tab', { name: /Search/ })).toBeNull()
  })

  it('offers no Search where there is no chat to search', () => {
    renderPanel()
    openMenu()
    expect(screen.queryByRole('menuitem', { name: 'Search' })).toBeNull()
  })

  it('dismisses on Escape', () => {
    renderPanel()
    openMenu()
    act(() => { fireEvent.keyDown(screen.getByRole('menu'), { key: 'Escape' }) })
    expect(screen.queryByRole('menu')).toBeNull()
  })

  it('puts the Browser row\'s find_ui marker on that menu item alone', () => {
    // AddMenuItem forwards the marker to the menu item a person picks, and only
    // the Browser row carries one.
    renderPanel()
    openMenu()
    const marked = document.body.querySelectorAll('[data-ui-location="chat.side-panel.browser"]')
    expect(marked).toHaveLength(1)
    expect(marked[0].getAttribute('role')).toBe('menuitem')
    expect(marked[0].textContent).toBe('Preview')
    expect(screen.getByRole('menuitem', { name: 'Workflows' }).hasAttribute('data-ui-location')).toBe(false)
  })

  it('puts the Context breakdown row\'s find_ui marker on that menu item alone', () => {
    renderPanel()
    openMenu()
    const marked = document.body.querySelectorAll('[data-ui-location="chat.side-panel.context"]')
    expect(marked).toHaveLength(1)
    expect(marked[0].getAttribute('role')).toBe('menuitem')
    expect(marked[0].textContent).toBe('Context breakdown')
  })

  it('renders one separator between the groups and none at the edges', () => {
    renderPanel()
    openMenu()
    const menu = screen.getByRole('menu')
    const kids = Array.from(menu.children)
    const seps = kids.filter(el => el.getAttribute('role') === 'separator')
    // Three groups: session output, Side + Browser (Terminal is disabled in
    // this harness), then diagnostics. Three groups, two rules.
    expect(seps).toHaveLength(2)
    expect(kids[0].getAttribute('role')).toBe('menuitem')
    expect(kids[kids.length - 1].getAttribute('role')).toBe('menuitem')
    // Rules separate groups, so no two are adjacent.
    const roles = kids.map(el => el.getAttribute('role'))
    expect(roles.join(' ')).not.toContain('separator separator')
  })
})

describe('side panel Dashboard view', () => {
  beforeEach(() => { localStorage.clear() })

  it('offers the Dashboard entry, and opens it as a tab', () => {
    renderPanel()
    openMenu()
    act(() => { fireEvent.click(screen.getByRole('menuitem', { name: 'Dashboard' })) })
    expect(screen.getByRole('tab', { name: /Dashboard/ })).toBeTruthy()
  })

  it('keeps a persisted Dashboard tab on the strip', () => {
    const Seeded = () => {
      const tabsCtl = usePanelTabs('slot-a')
      if (!tabsCtl.tabs.some(t => t.kind === 'command-center')) tabsCtl.openView('command-center')
      return <SidePanel tabsCtl={tabsCtl} slot="slot-a" onFileSave={async () => {}} onClose={() => {}} />
    }
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
    render(
      <QueryClientProvider client={queryClient}>
        <Provider store={createTestStore()}>
          <Seeded />
        </Provider>
      </QueryClientProvider>,
    )
    expect(screen.getByRole('tab', { name: /Dashboard/ })).toBeTruthy()
  })
})

describe('side panel Crew tab in a build without conductor mode (LTS)', () => {
  beforeEach(() => { localStorage.clear(); turnOffCrewModeAsLts() })
  // A bucket restored from storage, as `usePanelTabs` does on a reload.
  const Seeded = () => {
    const tabsCtl = usePanelTabs('slot-a')
    panelController = tabsCtl
    if (!tabsCtl.tabs.some(t => t.kind === 'workers')) tabsCtl.openView('workers')
    return <SidePanel tabsCtl={tabsCtl} slot="slot-a" onFileSave={async () => {}} onClose={() => {}} />
  }
  const renderSeeded = () => {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
    render(
      <QueryClientProvider client={queryClient}>
        <Provider store={createTestStore()}>
          <Seeded />
        </Provider>
      </QueryClientProvider>,
    )
  }

  it('withholds a stored Crew tab, keeps it in the bucket, and neither the strip nor the + menu offers it', () => {
    renderSeeded()
    expect(screen.queryByRole('tab', { name: /^Board/ })).toBeNull()
    expect(screen.queryByTestId('crew-workers-none')).toBeNull()
    // Withheld, not closed: the stored tab is still there if the lock lifts.
    expect(panelController.tabs.some(t => t.kind === 'workers')).toBe(true)
    openMenu()
    expect(screen.queryByRole('menuitem', { name: 'Board' })).toBeNull()
  })

  it('shows the stored Crew tab again when the lock lifts', () => {
    renderSeeded()
    expect(screen.queryByRole('tab', { name: /^Board/ })).toBeNull()
    act(() => { applyLockedControls([]) })
    expect(screen.getByRole('tab', { name: /^Board/ })).toBeTruthy()
  })
})

describe('newMenuSections', () => {
  const DIAGNOSTICS = new Set(['logs', 'context', 'crewlog'] as const)
  const kinds = (o: { terminalEnabled: boolean; summaryEnabled?: boolean; crewMode?: boolean; searchAvailable?: boolean; backgroundTasks?: boolean }) =>
    newMenuSections({ summaryEnabled: true, hasWorkflowRuns: true, ...o }).map(g => g.items.map(i => i.kind))
  // Every gate open: the catalog as the menu offers it. The cases below compare
  // a gated menu with this one, so a new row needs no edit here.
  const ungated = () => kinds({ terminalEnabled: true })
  const without = (groups: string[][], ...gone: string[]) =>
    groups.map(g => g.filter(k => !gone.includes(k))).filter(g => g.length)

  it('partitions every catalogued view exactly once', () => {
    // Both gates open, so nothing is filtered but the auto-pinned views. Any
    // view added to NEW_MENU_LABEL_KEY without being placed in a group — or
    // placed in two — fails here instead of quietly vanishing from the menu.
    const flat = kinds({ terminalEnabled: true, crewMode: true, searchAvailable: true, backgroundTasks: true }).flat()
    const pinned = ['changes', 'files', 'artifacts']
    const catalogued = Object.keys(NEW_MENU_LABEL_KEY).filter(k => !pinned.includes(k))
    expect([...flat].sort()).toEqual([...catalogued].sort())
    expect(new Set(flat).size).toBe(flat.length)
  })

  it("draws each row with the glyph its tab wears on the strip", () => {
    // The menu keeps its own icon list, so a tab re-glyphed in one place and not
    // the other shows two icons for one view (the Board tab's bolt, for one).
    const rows = newMenuSections({ terminalEnabled: true, summaryEnabled: true, hasWorkflowRuns: true, crewMode: true, searchAvailable: true })
      .flatMap(g => g.items)
      .filter(i => i.kind !== 'search')
    const glyph = (n: ReactNode) => (n as ReactElement).type
    const mismatched = rows.filter(i => glyph(i.icon) !== glyph(iconForKind(i.kind as TabKind, [])))
    expect(mismatched.map(i => i.kind)).toEqual([])
    expect(rows.map(i => i.kind)).toContain('workers')
  })

  it('offers Background tasks only while the feature is on for the chat', () => {
    expect(kinds({ terminalEnabled: true }).flat()).not.toContain('background')
    expect(kinds({ terminalEnabled: true, backgroundTasks: true }).flat()).toContain('background')
  })

  it('withholds Pinned memory through hiddenViews alone', () => {
    const flat = newMenuSections({ terminalEnabled: true, summaryEnabled: true, hasWorkflowRuns: true, hiddenViews: new Set(['pinned-memory']) }).flatMap(g => g.items.map(i => i.kind))
    expect(flat).not.toContain('pinned-memory')
  })

  it('offers Workers only on a Crew Mode root or one of its workers', () => {
    expect(kinds({ terminalEnabled: true }).flat()).not.toContain('workers')
    expect(kinds({ terminalEnabled: true, crewMode: true }).flat()).toContain('workers')
  })

  it('hides Summary while session summaries are disabled', () => {
    // The feature is opt-in and its settings toggle ships separately, so
    // advertising the row while the flag is false sends every reader to a panel
    // that says it is off and offers no way to change that.
    const flat = kinds({ terminalEnabled: true, summaryEnabled: false }).flat()
    expect(flat).not.toContain('summary')
    // Only that row goes — its group still carries the rest, so the group is not
    // dropped and nothing else is collateral.
    expect(kinds({ terminalEnabled: true, summaryEnabled: false })).toEqual(without(ungated(), 'summary'))
  })

  it('keeps each group id fixed however the gates fall', () => {
    // The group id is the menu's React key. If it moved when a gate resolved,
    // React would remount the group and detach the row under the user's cursor
    // — `summaryEnabled` in particular starts undefined and flips when its
    // request lands, i.e. potentially mid-click. So the id a group reports must
    // depend only on its declaration, never on which rows survived.
    const idsFor = (o: { terminalEnabled: boolean; summaryEnabled: boolean }) =>
      newMenuSections({ ...o, hasWorkflowRuns: true }).map(g => g.id)

    // Gating a row must not touch its group's id.
    expect(idsFor({ terminalEnabled: true, summaryEnabled: false }))
      .toEqual(idsFor({ terminalEnabled: true, summaryEnabled: true }))

    // Dropping a whole group must not renumber the survivors: with every
    // diagnostics row withheld that group disappears, and the two that remain
    // keep the ids they had.
    expect(idsFor({ terminalEnabled: true, summaryEnabled: true }))
      .toEqual(['session-output', 'workspaces', 'diagnostics'])
    expect(newMenuSections({ terminalEnabled: true, summaryEnabled: true, hasWorkflowRuns: true, hiddenViews: DIAGNOSTICS }).map(g => g.id))
      .toEqual(['session-output', 'workspaces'])

    // And ids stay unique, or two groups would collide on one key.
    for (const terminalEnabled of [false, true]) {
      for (const summaryEnabled of [false, true]) {
        const ids = idsFor({ terminalEnabled, summaryEnabled })
        expect(new Set(ids).size).toBe(ids.length)
      }
    }
  })

  it('groups by session output, workspaces, then diagnostics', () => {
    const [output, workspaces, diagnostics, ...rest] = ungated()
    expect(rest).toEqual([])
    expect(output).toEqual(expect.arrayContaining(['summary', 'pins', 'pinned-memory', 'issues', 'git']))
    expect(workspaces).toEqual(expect.arrayContaining(['side', 'browser', 'terminal']))
    expect(new Set(diagnostics)).toEqual(new Set(DIAGNOSTICS))
  })

  it('drops a group the gates emptied instead of leaving a stray separator', () => {
    // A host that withholds every diagnostics row empties that group — the
    // case the empty-group filter exists for. No returned group is ever empty,
    // under any gate combination.
    for (const hiddenViews of [undefined, DIAGNOSTICS]) {
      for (const terminalEnabled of [false, true]) {
        for (const group of newMenuSections({ terminalEnabled, summaryEnabled: true, hasWorkflowRuns: true, hiddenViews })) {
          expect(group.items.length).toBeGreaterThan(0)
        }
      }
    }
    // Terminal off and diagnostics withheld: diagnostics gone outright,
    // Terminal dropped from Workspaces — two groups, not three with a hole.
    expect(newMenuSections({ terminalEnabled: false, summaryEnabled: true, hasWorkflowRuns: true, hiddenViews: DIAGNOSTICS }).map(g => g.items.map(i => i.kind)))
      .toEqual(without(ungated(), 'terminal', ...DIAGNOSTICS))
    // Terminal off alone: diagnostics stay.
    expect(kinds({ terminalEnabled: false })).toEqual(without(ungated(), 'terminal'))
  })
})


describe('workspace tab close menu', () => {
  beforeEach(() => { localStorage.clear(); __resetPanelTabs(); fileReadMock.mockResolvedValue({ ok: true, status: 200, text: '', binary: false, truncated: false, redacted: false, lossy: false }) })
  it('closes tabs to the right and preserves fixed views', async () => {
    renderPanel()
    act(() => {
      panelController.openView('issues')
      panelController.openView('browser')
      panelController.openView('workflows')
    })
    fireEvent.contextMenu(screen.getByRole('tab', { name: /Preview/ }), { clientX: 50, clientY: 50 })
    fireEvent.click(screen.getByRole('menuitem', { name: 'Close tabs to the right' }))
    await waitFor(() => expect(screen.queryByRole('tab', { name: /Workflows/ })).toBeNull())
    expect(screen.getByRole('tab', { name: /Preview/ })).toBeTruthy()
    expect(screen.getByRole('tab', { name: /Issues/ })).toBeTruthy()
    expect(screen.getByRole('tab', { name: 'Files' })).toBeTruthy()
  })

  it('closes other tabs and keeps the requested tab and fixed views', async () => {
    renderPanel()
    act(() => {
      panelController.openView('issues')
      panelController.openView('browser')
    })
    fireEvent.contextMenu(screen.getByRole('tab', { name: /Issues/ }))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Close other tabs' }))
    await waitFor(() => expect(screen.queryByRole('tab', { name: /Preview/ })).toBeNull())
    expect(screen.getByRole('tab', { name: /Issues/ })).toBeTruthy()
    expect(screen.getByRole('tab', { name: 'Files' })).toBeTruthy()
  })

  it('asks before bulk close discards file edits, and cancel retains every tab', async () => {
    renderPanel()
    act(() => {
      panelController.openFile('/tmp/draft.md', 'saved')
      panelController.patchTab('file:/tmp/draft.md', { content: 'unsaved' })
      panelController.openView('browser')
    })
    fireEvent.contextMenu(screen.getByRole('tab', { name: /Preview/ }))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Close all tabs' }))
    expect(await screen.findByText('Discard unsaved changes?')).toBeTruthy()
    // The dialog names what is lost rather than asking blind.
    expect(within(screen.getByRole('dialog')).getByText('draft.md')).toHaveAttribute('title', '/tmp/draft.md')
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(screen.getByRole('tab', { name: /draft.md/ })).toBeTruthy()
    expect(screen.getByRole('tab', { name: /Preview/ })).toBeTruthy()
    fireEvent.contextMenu(screen.getByRole('tab', { name: /Preview/ }))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Close all tabs' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Discard changes' }))
    await waitFor(() => expect(screen.queryByRole('tab', { name: /draft.md/ })).toBeNull())
    expect(screen.queryByRole('tab', { name: /Preview/ })).toBeNull()
    expect(screen.getByRole('tab', { name: 'Files' })).toBeTruthy()
  })

  it('the single × asks before it discards a dirty tab', async () => {
    // The editor is stubbed out here, so no tab guard is mounted and the ×
    // takes the batch preflight; `sidePanelTabChipCloseGuard.test.tsx` covers
    // the × asking through a mounted editor's own guard.
    renderPanel()
    act(() => {
      panelController.openFile('/tmp/draft.md', 'saved')
      panelController.patchTab('file:/tmp/draft.md', { content: 'unsaved' })
    })
    fireEvent.click(screen.getByRole('button', { name: 'Close tab' }))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText('draft.md')).toBeTruthy()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    expect(screen.getByRole('tab', { name: /draft.md/ })).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Close tab' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Discard changes' }))
    await waitFor(() => expect(screen.queryByRole('tab', { name: /draft.md/ })).toBeNull())
  })

  it('asks before a bulk close discards a clean file whose disk copy is gone', async () => {
    // The disk no longer holds this file, so the clean buffer is its only copy.
    fileReadMock.mockResolvedValue({ ok: false, status: 404, text: '', binary: false, truncated: false, redacted: false, lossy: false })
    renderPanel()
    act(() => {
      panelController.openFile('/tmp/gone.md', 'saved contents')  // clean: content === savedContent
      panelController.openView('browser')
    })
    fireEvent.contextMenu(screen.getByRole('tab', { name: /Preview/ }))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Close all tabs' }))
    // The batch does not close the clean tab silently — it names it as a last copy.
    expect(await screen.findByText('Discard unsaved changes?')).toBeTruthy()
    expect(within(screen.getByRole('dialog')).getByText('gone.md')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(screen.getByRole('tab', { name: /gone.md/ })).toBeTruthy()
  })

  it('names an edited file whose disk copy is gone as a last copy, not only as unsaved edits', async () => {
    // The buffer holds the whole file once its disk copy is gone, so the batch
    // warns that the file itself is lost, as the single × does.
    fileReadMock.mockResolvedValue({ ok: false, status: 404, text: '', binary: false, truncated: false, redacted: false, lossy: false })
    renderPanel()
    act(() => {
      panelController.openFile('/tmp/gone-draft.md', 'saved')
      panelController.patchTab('file:/tmp/gone-draft.md', { content: 'unsaved' })
      panelController.openView('browser')
    })
    fireEvent.contextMenu(screen.getByRole('tab', { name: /Preview/ }))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Close all tabs' }))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText('These files are not on disk; closing them discards their only remaining copy.')).toBeTruthy()
    expect(within(dialog).queryByText('These files have unsaved edits that will be lost.')).toBeNull()
    expect(within(dialog).getByText('gone-draft.md')).toBeTruthy()
    expect(within(dialog).getByRole('button', { name: 'Discard and close' })).toBeTruthy()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    expect(screen.getByRole('tab', { name: /gone-draft.md/ })).toBeTruthy()
  })

  it('names an edited file whose disk read failed as unread, not only as unsaved edits', async () => {
    // A failed read cannot confirm the disk copy, so the buffer may be the only
    // copy of the whole file, edited or not.
    fileReadMock.mockResolvedValue({ ok: false, status: 500, text: '', binary: false, truncated: false, redacted: false, lossy: false })
    renderPanel()
    act(() => {
      panelController.openFile('/tmp/unread-draft.md', 'saved')
      panelController.patchTab('file:/tmp/unread-draft.md', { content: 'unsaved' })
      panelController.openView('browser')
    })
    fireEvent.contextMenu(screen.getByRole('tab', { name: /Preview/ }))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Close all tabs' }))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText("Couldn't read these files from disk, so their open tabs may hold the only copy.")).toBeTruthy()
    expect(within(dialog).queryByText('These files have unsaved edits that will be lost.')).toBeNull()
    expect(within(dialog).getByText('unread-draft.md')).toBeTruthy()
    expect(within(dialog).getByRole('button', { name: 'Discard and close' })).toBeTruthy()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    expect(screen.getByRole('tab', { name: /unread-draft.md/ })).toBeTruthy()
  })

  it('closes a tab holding only the seeded "file not found" placeholder without asking', async () => {
    // The placeholder is no copy of the file, so its gone disk copy leaves nothing to keep.
    fileReadMock.mockResolvedValue({ ok: false, status: 404, text: '', binary: false, truncated: false, redacted: false, lossy: false })
    renderPanel()
    act(() => {
      panelController.openFile('/tmp/missing.md', 'File not found on disk.', null, { placeholder: true })
      panelController.openView('browser')
    })
    fireEvent.contextMenu(screen.getByRole('tab', { name: /Preview/ }))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Close all tabs' }))
    await waitFor(() => expect(screen.queryByRole('tab', { name: /missing.md/ })).toBeNull())
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('asks before a bulk close discards a working-tree diff whose disk copy is gone', async () => {
    // A working-tree diff tab holds the file's full text, so once the disk copy
    // is gone it is the last copy just like a clean file tab.
    fileReadMock.mockResolvedValue({ ok: false, status: 404, text: '', binary: false, truncated: false, redacted: false, lossy: false })
    renderPanel()
    act(() => {
      panelController.openWorkingTreeDiff('/tmp/deleted.ts', 'working tree contents')
      panelController.openView('browser')
    })
    fireEvent.contextMenu(screen.getByRole('tab', { name: /Preview/ }))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Close all tabs' }))
    expect(await screen.findByText('Discard unsaved changes?')).toBeTruthy()
    expect(within(screen.getByRole('dialog')).getByText('deleted.ts (working tree)')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(screen.getByRole('tab', { name: /deleted\.ts \(working tree\)/ })).toBeTruthy()
  })

  it('reports a failed disk read as an error, not as a missing file, and still asks', async () => {
    // A 500 says nothing about whether the file exists: the buffer may still be
    // the only copy, so the batch asks, but through the error surface.
    fileReadMock.mockResolvedValue({ ok: false, status: 500, text: '', binary: false, truncated: false, redacted: false, lossy: false })
    renderPanel()
    act(() => {
      panelController.openFile('/tmp/locked.md', 'saved contents')
      panelController.openView('browser')
    })
    fireEvent.contextMenu(screen.getByRole('tab', { name: /Preview/ }))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Close all tabs' }))
    expect(await screen.findByText('Discard unsaved changes?')).toBeTruthy()
    const dialog = screen.getByRole('dialog')
    expect(within(dialog).getByRole('alert').textContent).toContain("Couldn't read these files from disk")
    expect(within(dialog).queryByText(/not on disk/)).toBeNull()
    expect(within(dialog).getByText('locked.md')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(screen.getByRole('tab', { name: /locked.md/ })).toBeTruthy()
  })

  it('says in the menu that the fixed views stay open', () => {
    renderPanel()
    act(() => { panelController.openView('browser') })
    fireEvent.contextMenu(screen.getByRole('tab', { name: /Preview/ }))
    expect(within(screen.getByRole('menu')).getByText('The Changes, Artifacts and Files views stay open')).toBeTruthy()
  })

  it('confirms a partial (truncated) file whose disk copy is gone before closing', async () => {
    // A truncated buffer is still the only surviving prefix once the disk copy
    // is gone, so the preflight must not skip it.
    fileReadMock.mockResolvedValue({ ok: false, status: 404, text: '', binary: false, truncated: false, redacted: false, lossy: false })
    renderPanel()
    act(() => {
      panelController.openFile('/tmp/truncated.log', 'first 10k bytes', null, { partial: 'truncated' })
      panelController.openView('browser')
    })
    fireEvent.contextMenu(screen.getByRole('tab', { name: /Preview/ }))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Close all tabs' }))
    expect(await screen.findByText('Discard unsaved changes?')).toBeTruthy()
    expect(within(screen.getByRole('dialog')).getByText('truncated.log')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(screen.getByRole('tab', { name: /truncated.log/ })).toBeTruthy()
  })

  it('re-evaluates a file edited during the disk preflight instead of closing a stale snapshot', async () => {
    // The preflight reads the disk asynchronously; a buffer the user edits
    // during that round trip must be named as unsaved, not closed on the clean
    // pre-read snapshot.
    let release: (v: { ok: boolean; status: number; text: string; binary: boolean; truncated: boolean; redacted: boolean; lossy: boolean }) => void
    fileReadMock.mockImplementation(() => new Promise(res => { release = res }))
    renderPanel()
    act(() => {
      panelController.openFile('/tmp/edited.md', 'saved contents')  // clean at snapshot time
      panelController.openView('browser')
    })
    fireEvent.contextMenu(screen.getByRole('tab', { name: /Preview/ }))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Close all tabs' }))
    // While the read is pending, the user edits the file — it is now dirty.
    act(() => { panelController.patchTab('file:/tmp/edited.md', { content: 'edited while closing' }) })
    // Let the (present-on-disk) read resolve; the batch must now see the edit.
    act(() => { release!({ ok: true, status: 200, text: '', binary: false, truncated: false, redacted: false, lossy: false }) })
    expect(await screen.findByText('Discard unsaved changes?')).toBeTruthy()
    expect(within(screen.getByRole('dialog')).getByText('edited.md')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(screen.getByRole('tab', { name: /edited.md/ })).toBeTruthy()
  })

  it('closes a clean file silently when its disk copy is still present', async () => {
    // Default mock: the file is on disk, so its clean buffer is not a last copy.
    renderPanel()
    act(() => {
      panelController.openFile('/tmp/present.md', 'saved contents')
      panelController.openView('browser')
    })
    fireEvent.contextMenu(screen.getByRole('tab', { name: /Preview/ }))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Close all tabs' }))
    // No confirmation: nothing unsaved and the file is safe on disk.
    await waitFor(() => expect(screen.queryByRole('tab', { name: /present.md/ })).toBeNull())
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('names the combined action when a bulk close both discards edits and stops shells', async () => {
    renderPanel()
    act(() => {
      panelController.openFile('/tmp/draft.md', 'saved')
      panelController.patchTab('file:/tmp/draft.md', { content: 'unsaved' })
      panelController.openTerminal()
      panelController.openTerminal()
      panelController.openView('browser')
    })
    fireEvent.contextMenu(screen.getByRole('tab', { name: /Preview/ }))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Close all tabs' }))
    // One dialog states both losses, in its title as well as its body...
    expect(await screen.findByText('Discard edits and close terminals?')).toBeTruthy()
    expect(within(screen.getByRole('dialog')).getByText('draft.md')).toBeTruthy()
    expect(within(screen.getByRole('dialog')).getByText('2 terminals will close and their running shells will stop.')).toBeTruthy()
    // ...and the confirm button names BOTH, not just the discard, since clicking
    // it also stops the shells and that cannot be undone.
    expect(screen.getByRole('button', { name: 'Discard and close terminals' })).toBeTruthy()
    expect(screen.queryByRole('button', { name: 'Discard changes' })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Discard and close terminals' }))
    await waitFor(() => expect(screen.queryByRole('tab', { name: /draft.md/ })).toBeNull())
    expect(screen.queryByRole('tab', { name: /Terminal/ })).toBeNull()
  })

  it('counts the shells a bulk close would stop before closing them', async () => {
    renderPanel()
    act(() => { panelController.openTerminal() })
    act(() => { panelController.openTerminal() })
    act(() => { panelController.openView('browser') })
    expect(screen.getAllByRole('tab', { name: /Terminal/ })).toHaveLength(2)
    fireEvent.contextMenu(screen.getByRole('tab', { name: /Preview/ }))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Close all tabs' }))
    expect(await screen.findByText('2 terminals will close and their running shells will stop.')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Close terminals' }))
    await waitFor(() => expect(screen.queryByRole('tab', { name: /Terminal/ })).toBeNull())
    expect(screen.queryByRole('tab', { name: /Preview/ })).toBeNull()
  })

  // Same hold as the terminal strip: lifting in place opens the menu, and the
  // Radix trigger's own 700ms touch timer stays silent in between.
  it('opens on a touch hold that lifts in place', () => {
    renderPanel()
    act(() => {
      panelController.openView('issues')
      panelController.openView('browser')
    })
    vi.useFakeTimers()
    try {
      fireEvent.pointerDown(screen.getByRole('tab', { name: /Preview/ }), { pointerType: 'touch', button: 0, clientX: 50, clientY: 50 })
      act(() => { vi.advanceTimersByTime(LONG_PRESS_MS + 700) })
      expect(screen.queryByRole('menu')).toBeNull()
      fireEvent.pointerUp(window, { clientX: 50, clientY: 50 })
      expect(screen.getByRole('menuitem', { name: 'Close other tabs' })).toBeTruthy()
    } finally {
      vi.useRealTimers()
    }
  })
})

describe('side panel all-tabs menu close', () => {
  beforeEach(() => { localStorage.clear(); __resetPanelTabs(); fileReadMock.mockResolvedValue({ ok: true, status: 200, text: '', binary: false, truncated: false, redacted: false, lossy: false }) })
  const openAllTabs = () => {
    act(() => { fireEvent.pointerDown(screen.getByTestId('all-tabs-trigger'), { button: 0, ctrlKey: false, pointerType: 'mouse' }) })
  }

  it('offers Close all tabs only once two tabs are open', () => {
    renderPanel()
    act(() => { panelController.openView('issues') })
    openAllTabs()
    expect(screen.queryByTestId('side-panel-tabs-close-all')).toBeNull()
    fireEvent.keyDown(screen.getByRole('menu'), { key: 'Escape' })
    act(() => { panelController.openView('browser') })
    openAllTabs()
    expect(screen.getByRole('menuitem', { name: 'Close all tabs' })).toBeTruthy()
  })

  it('closes every tab but the fixed views', async () => {
    renderPanel()
    act(() => {
      panelController.openView('issues')
      panelController.openView('browser')
    })
    openAllTabs()
    fireEvent.click(screen.getByRole('menuitem', { name: 'Close all tabs' }))
    await waitFor(() => expect(screen.queryByRole('tab', { name: /Preview/ })).toBeNull())
    expect(screen.queryByRole('tab', { name: /Issues/ })).toBeNull()
    expect(screen.getByRole('tab', { name: 'Files' })).toBeTruthy()
  })

  it('asks before it discards file edits, as the chip menu does', async () => {
    renderPanel()
    act(() => {
      panelController.openFile('/tmp/draft.md', 'saved')
      panelController.patchTab('file:/tmp/draft.md', { content: 'unsaved' })
      panelController.openView('browser')
    })
    openAllTabs()
    fireEvent.click(screen.getByRole('menuitem', { name: 'Close all tabs' }))
    expect(await screen.findByText('Discard unsaved changes?')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(screen.getByRole('tab', { name: /draft.md/ })).toBeTruthy()
    expect(screen.getByRole('tab', { name: /Preview/ })).toBeTruthy()
  })
})
