/**
 * Tests for usePanelTabs — the tabbed side panel state model. Pins the
 * tab-strip contracts: singleton view tabs, document dedupe/focus,
 * replace-in-place opens, patch-without-focus, return-to-last-viewed refocus
 * on close, and reordering.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import { QueryClient } from '@tanstack/react-query'
import { usePanelTabs, openPanelView, __resetPanelTabs, useAnyLiveAppTab, useAllAppTabs, evictDocumentBodies, purgeDocumentBodiesForRedactionChange, documentBodyEpochNow, takePlainPanelShow, notePanelStoppedShowing, notePanelShown, type ViewKind } from '../hooks/usePanelTabs'
import * as panelTabsModule from '../hooks/usePanelTabs'
import { shouldMountSidePanel, isSidePanelHidden } from '../pages/chat/sidePanelMount'

// App-contributed tab descriptors are an ARGUMENT to `usePanelTabs`, not something
// it fetches, so this suite needs no QueryClient and no module mock — it just hands
// the hook a set. `descriptors` is mutable so a test can simulate an app being
// enabled or removed mid-session; `[]` is a known-empty set, which is what makes an
// orphaned app tab hide (passing `undefined` would mean "unknown, leave it alone").
const mock = vi.hoisted(() => ({ descriptors: [] as { kind: string; appName: string; tabId: string; title: string; menuLabel: string; icon: string; entry: string }[] }))

const demoTab = { kind: 'app:pippin:browser', appName: 'pippin', tabId: 'browser', title: 'Pippin', menuLabel: 'Pippin', icon: 'BookOpen', entry: 'panel.mjs' }

// The panel-tab store is module-level + localStorage-persisted (so the
// strip survives ChatPage route unmounts and reloads). Reset it before each
// test so state doesn't leak across the renderHook calls in this suite.
beforeEach(() => { __resetPanelTabs(); mock.descriptors = [] })

describe('usePanelTabs', () => {
  it('starts empty with no active tab', () => {
    const { result } = renderHook(() => usePanelTabs(null, mock.descriptors))
    expect(result.current.tabs).toEqual([])
    expect(result.current.activeId).toBeNull()
    expect(result.current.activeTab).toBeNull()
    expect(result.current.hasTabs).toBe(false)
  })

  it('openView creates a singleton tab and focuses it; reopening focuses instead of duplicating', () => {
    const { result } = renderHook(() => usePanelTabs(null, mock.descriptors))
    act(() => result.current.openView('files'))
    act(() => result.current.openView('logs'))
    expect(result.current.tabs.map(t => t.id)).toEqual(['files', 'logs'])
    expect(result.current.activeId).toBe('logs')

    // Reopen files: no duplicate, focus moves back.
    act(() => result.current.openView('files'))
    expect(result.current.tabs.map(t => t.id)).toEqual(['files', 'logs'])
    expect(result.current.activeId).toBe('files')
    expect(result.current.activeTab?.title).toBe('Files')
  })

  it('opens Changes as a singleton source view', () => {
    const { result } = renderHook(() => usePanelTabs(null, mock.descriptors))
    act(() => result.current.openView('changes'))
    act(() => result.current.openView('changes'))
    expect(result.current.tabs).toHaveLength(1)
    expect(result.current.activeTab).toMatchObject({
      id: 'changes', kind: 'changes', title: 'Changes',
    })
  })

  it('opens Web Preview as a singleton, closable view tab', () => {
    const { result } = renderHook(() => usePanelTabs(null, mock.descriptors))
    act(() => result.current.openView('browser'))
    act(() => result.current.openView('browser'))
    expect(result.current.tabs).toHaveLength(1)
    expect(result.current.activeTab).toMatchObject({
      id: 'browser', kind: 'browser', title: 'Preview',
    })
    // Not a pinned view — closes like any dynamic tab.
    act(() => result.current.closeTab('browser'))
    expect(result.current.tabs).toHaveLength(0)
    expect(result.current.activeId).toBeNull()
  })

  it('openFile dedupes on path, titles by basename, and carries the origin slot', () => {
    const { result } = renderHook(() => usePanelTabs('slot-a', mock.descriptors))
    act(() => result.current.openFile('/src/pages/ChatPage.tsx', 'body-1', 'slot-a'))
    expect(result.current.tabs).toHaveLength(1)
    expect(result.current.activeTab).toMatchObject({
      id: 'file:/src/pages/ChatPage.tsx', kind: 'file', title: 'ChatPage.tsx', slot: 'slot-a', content: 'body-1',
    })

    // Same path again: merges (fresh content), still one tab.
    act(() => result.current.openFile('/src/pages/ChatPage.tsx', 'body-2', 'slot-a'))
    expect(result.current.tabs).toHaveLength(1)
    expect(result.current.activeTab?.content).toBe('body-2')
  })

  it('routes the file tab into the NAMED slot bucket, not the bound one (#9921 split panes)', () => {
    // Split view shares ONE opener across panes but each pane owns its own
    // slot. A file opened from pane B must land in B's bucket AND be stamped B,
    // or the tab vanishes when B becomes active (it would sit in the bound
    // active slot A's bucket, keyed elsewhere). Same contract openView holds.
    const { result, rerender } = renderHook(({ slot }: { slot: string | null }) => usePanelTabs(slot, mock.descriptors), {
      initialProps: { slot: 'pane-a' as string | null },
    })
    // Bound to A; open a file for pane B (the shared-opener situation).
    act(() => result.current.openFile('/x/spec.md', 'body', 'pane-b'))
    expect(result.current.tabs).toEqual([]) // A's bucket is untouched

    rerender({ slot: 'pane-b' })
    expect(result.current.tabs.map(t => t.id)).toEqual(['file:/x/spec.md'])
    expect(result.current.activeTab).toMatchObject({ slot: 'pane-b', content: 'body' })
  })

  it('routes the folder tab into the NAMED slot bucket, not the bound one (split panes, side chat)', () => {
    // The folder twin of the #9921 file case: a folder chip in split pane B
    // goes through the opener bound to the active slot A.
    const { result, rerender } = renderHook(({ slot }: { slot: string | null }) => usePanelTabs(slot, mock.descriptors), {
      initialProps: { slot: 'pane-a' as string | null },
    })
    act(() => result.current.openFolder('/x/dir', 'pane-b'))
    expect(result.current.tabs).toEqual([]) // A's bucket is untouched
    act(() => result.current.openFolder('/x/own')) // a null slot keeps the bound bucket
    expect(result.current.tabs.map(t => t.id)).toEqual(['folder:/x/own'])

    rerender({ slot: 'pane-b' })
    expect(result.current.tabs.map(t => t.id)).toEqual(['folder:/x/dir'])
    expect(result.current.activeTab).toMatchObject({ kind: 'folder', title: 'dir', slot: 'pane-b' })
  })

  it('a folder opened held in another slot keeps the focus against that slot\'s discovery open', () => {
    // A split pane's folder chip opens in its own chat's strip, held, then the
    // panel switches to that chat, whose history (and PR link) loads after.
    const { result, rerender } = renderHook(({ slot }: { slot: string | null }) => usePanelTabs(slot, mock.descriptors), {
      initialProps: { slot: 'pane-a' as string | null },
    })
    act(() => result.current.openFolder('/x/dir', 'pane-b', { hold: true }))
    act(() => result.current.openFolder('/x/plain', 'pane-c'))
    rerender({ slot: 'pane-b' })
    act(() => result.current.openView('changes', { automatic: true }))
    expect(result.current.tabs.map(t => t.id)).toEqual(['folder:/x/dir', 'changes'])
    expect(result.current.activeId).toBe('folder:/x/dir')
    // Without the hold, the same discovery open takes the focus.
    rerender({ slot: 'pane-c' })
    act(() => result.current.openView('changes', { automatic: true }))
    expect(result.current.activeId).toBe('changes')
  })

  it('a file opened held in another slot keeps the focus against that slot\'s discovery open', () => {
    // The file twin of the held folder: a split pane's file chip or diff Open.
    const { result, rerender } = renderHook(({ slot }: { slot: string | null }) => usePanelTabs(slot, mock.descriptors), {
      initialProps: { slot: 'pane-a' as string | null },
    })
    act(() => result.current.openFile('/x/held.md', 'body', 'pane-b', { hold: true }))
    rerender({ slot: 'pane-b' })
    act(() => result.current.openView('changes', { automatic: true }))
    expect(result.current.activeId).toBe('file:/x/held.md')
  })

  it('evictDocumentBodies drops clean file bodies and diff tabs, keeps dirty buffers, in every slot', () => {
    const a = renderHook(() => usePanelTabs('slot-a', mock.descriptors))
    const b = renderHook(() => usePanelTabs('slot-b', mock.descriptors))
    act(() => a.result.current.openFile('/clean.md', 'AKIA-raw-while-off', 'slot-a'))
    act(() => a.result.current.openFile('/dirty.md', 'on-disk', 'slot-a'))
    act(() => a.result.current.patchTab('file:/dirty.md', { content: 'user edits' }))
    act(() => a.result.current.openDiff('/clean.md', 'AKIA-raw-while-off', 'AKIA-raw-while-off'))
    act(() => b.result.current.openFile('/other.md', 'raw-too', 'slot-b'))
    let touched = 0
    act(() => { touched = evictDocumentBodies() })
    expect(touched).toBe(3)
    const clean = a.result.current.tabs.find(t => t.id === 'file:/clean.md')
    expect(clean).toBeTruthy()
    expect(clean?.content).toBeUndefined() // rehydrates through /api/file-read
    expect(clean?.savedContent).toBeUndefined()
    const dirty = a.result.current.tabs.find(t => t.id === 'file:/dirty.md')
    expect(dirty?.content).toBe('user edits') // unsaved work is never discarded
    expect(a.result.current.tabs.some(t => t.kind === 'diff')).toBe(false)
    expect(b.result.current.tabs.find(t => t.id === 'file:/other.md')?.content).toBeUndefined()
    // Focus survives on a still-present tab.
    expect(a.result.current.tabs.some(t => t.id === a.result.current.activeId)).toBe(true)
  })

  it('evictDocumentBodies leaves a host leading-tab focus alone (it lives outside the bucket)', () => {
    const a = renderHook(() => usePanelTabs('slot-a', mock.descriptors, { leadingIds: ['notes'] }))
    act(() => a.result.current.openFile('/clean.md', 'raw', 'slot-a'))
    act(() => a.result.current.openDiff('/clean.md', 'raw', 'raw'))
    act(() => a.result.current.setActive('notes'))
    expect(a.result.current.activeId).toBe('notes')
    act(() => { evictDocumentBodies() })
    // The diff tab is gone, the file body is gone, and the focus is still the host's tab.
    expect(a.result.current.tabs.some(t => t.kind === 'diff')).toBe(false)
    expect(a.result.current.activeId).toBe('notes')
  })

  it('evictDocumentBodies refocuses only when the focused tab was a dropped diff', () => {
    const a = renderHook(() => usePanelTabs('slot-a', mock.descriptors))
    act(() => a.result.current.openFile('/clean.md', 'raw', 'slot-a'))
    act(() => a.result.current.openDiff('/clean.md', 'raw', 'raw'))
    expect(a.result.current.activeId).toBe('diff:/clean.md')
    act(() => { evictDocumentBodies() })
    expect(a.result.current.activeId).toBe('file:/clean.md')
  })

  it('every eviction moves the document-body epoch, so a read that straddles it can tell', () => {
    const before = documentBodyEpochNow()
    act(() => { evictDocumentBodies() })
    expect(documentBodyEpochNow()).toBe(before + 1)
    act(() => { evictDocumentBodies() })
    expect(documentBodyEpochNow()).toBe(before + 2)
  })

  it('purgeDocumentBodiesForRedactionChange resets the file caches, the peek windows included, and evicts the tab bodies', () => {
    const a = renderHook(() => usePanelTabs('slot-a', mock.descriptors))
    act(() => a.result.current.openFile('/clean.md', 'AKIA-raw-while-off', 'slot-a'))
    const reset: unknown[][] = []
    // RESET, not remove: a mounted observer must drop its result and refetch.
    act(() => purgeDocumentBodiesForRedactionChange({ resetQueries: f => { reset.push(f.queryKey) } }))
    expect(reset).toEqual([['file-read'], ['file-diff'], ['file-diff-summary'], ['file-diff-hunks'], ['file-diff-lines'], ['notifications', 'inbox'], ['file-peek']])
    expect(a.result.current.tabs.find(t => t.id === 'file:/clean.md')?.content).toBeUndefined()
  })

  it("purgeDocumentBodiesForRedactionChange empties the paged diff's pages and drops a page still in flight", async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const summaryKey = ['file-diff-summary', '/repo/big.ts', 'head', '', '']
    const linesKey = ['file-diff-lines', 'd1', 'new', 11, 20]
    qc.setQueryData(summaryKey, { diff_id: 'd1', small: { original: 'AKIA-raw-while-off', current: '' } })
    qc.setQueryData(['file-diff-hunks', 'd1'], { pages: [{ hunks: [{ patch: '+AKIA-raw-while-off\n' }], total: 1 }], pageParams: [0] })
    // A lines page read while redaction was off, still out when the switch flips.
    let release!: (v: unknown) => void
    const inFlight = qc.fetchQuery({ queryKey: linesKey, queryFn: () => new Promise(r => { release = r }) }).catch((e: unknown) => e)
    act(() => purgeDocumentBodiesForRedactionChange(qc))
    release({ start: 11, lines: ['AKIA-raw-while-off'], total_lines: 100 })
    await inFlight
    expect(qc.getQueryData(summaryKey)).toBeUndefined()
    expect(qc.getQueryData(['file-diff-hunks', 'd1'])).toBeUndefined()
    expect(qc.getQueryData(linesKey)).toBeUndefined()
  })

  it('re-opening a file with unsaved edits focuses it and keeps the edited buffer', () => {
    const { result } = renderHook(() => usePanelTabs('slot-a', mock.descriptors))
    act(() => result.current.openFile('/notes.md', 'on-disk', 'slot-a'))
    // The user types into the editor (MarkdownPanel patches content per edit).
    act(() => result.current.patchTab('file:/notes.md', { content: 'user edits' }))
    // Something re-opens the same path — another chip, the Files tab row.
    act(() => result.current.openFile('/notes.md', 'on-disk', 'slot-a'))
    expect(result.current.tabs).toHaveLength(1)
    expect(result.current.activeId).toBe('file:/notes.md')
    // The buffer survives; the on-disk bytes do not revert it silently.
    expect(result.current.activeTab?.content).toBe('user edits')
    expect(result.current.activeTab?.savedContent).toBe('on-disk')
  })

  it('re-opening a dirty text tab keeps its edits reachable: the disk binary verdict is not applied to the preserved buffer', () => {
    const { result } = renderHook(() => usePanelTabs('slot', mock.descriptors))
    act(() => result.current.openFile('/a.bin', 'x', 'slot', { binary: false }))
    act(() => result.current.patchTab('file:/a.bin', { content: 'x edited' }))

    // The file was replaced on disk by bytes that sniff binary; the user
    // re-clicks the chip. The dirty buffer still holds the user's text, so the
    // tab must stay text (editor reachable) — the incoming binary verdict is
    // NOT stamped onto the preserved edits, else MarkdownPanel would render
    // only <BinaryFileCard> and the unsaved work would be unreachable.
    act(() => result.current.openFile('/a.bin', '', 'slot', { binary: true }))

    expect(result.current.activeTab?.content).toBe('x edited')
    expect(result.current.activeTab?.savedContent).toBe('x')
    expect(result.current.activeTab?.binary).toBeFalsy()
  })

  it('re-opening a CLEAN tab does apply the incoming disk binary verdict', () => {
    const { result } = renderHook(() => usePanelTabs('slot', mock.descriptors))
    act(() => result.current.openFile('/a.bin', 'x', 'slot', { binary: false }))
    // No unsaved edits (buffer === baseline): the disk read replaces both the
    // buffer and its verdict, so the sibling branch does stamp binary: true.
    act(() => result.current.openFile('/a.bin', '', 'slot', { binary: true }))

    expect(result.current.activeTab?.binary).toBe(true)
  })

  it('re-opening a clean file refreshes it from disk', () => {
    const { result } = renderHook(() => usePanelTabs(null, mock.descriptors))
    act(() => result.current.openFile('/notes.md', 'version-1'))
    act(() => result.current.openFile('/notes.md', 'version-2'))
    expect(result.current.activeTab?.content).toBe('version-2')
    expect(result.current.activeTab?.savedContent).toBe('version-2')
  })

  it('a completed save re-arms the baseline so later opens refresh again', () => {
    const { result } = renderHook(() => usePanelTabs(null, mock.descriptors))
    act(() => result.current.openFile('/notes.md', 'v1'))
    act(() => result.current.patchTab('file:/notes.md', { content: 'typed' }))
    // The save handler stamps the written bytes as the new baseline.
    act(() => result.current.patchTab('file:/notes.md', { savedContent: 'typed' }))
    // Buffer matches baseline now: an external change may flow in.
    act(() => result.current.openFile('/notes.md', 'external-edit'))
    expect(result.current.activeTab?.content).toBe('external-edit')
  })

  it('a buffered tab with no baseline yet is treated as dirty, not reverted', () => {
    const { result } = renderHook(() => usePanelTabs(null, mock.descriptors))
    act(() => result.current.openFile('/notes.md', 'v1'))
    // Simulate a legacy/restored tab whose baseline was never established.
    act(() => result.current.patchTab('file:/notes.md', { savedContent: undefined }))
    act(() => result.current.openFile('/notes.md', 'v2'))
    expect(result.current.activeTab?.content).toBe('v1')
  })

  it('a disk-originated refresh restamps the baseline so later opens refresh', () => {
    const { result } = renderHook(() => usePanelTabs(null, mock.descriptors))
    act(() => result.current.openFile('/notes.md', 'v1'))
    // What SidePanel's onDiskContent wiring does when the file watch or the
    // panel's Refresh lands new disk bytes in the buffer.
    act(() => result.current.patchTab('file:/notes.md', { content: 'disk-new', savedContent: 'disk-new' }))
    act(() => result.current.openFile('/notes.md', 'disk-newer'))
    expect(result.current.activeTab?.content).toBe('disk-newer')
  })

  it('persists metadata only: the saved baseline never reaches localStorage', () => {
    // savedContent mirrors a file body ("can be MBs"), so persisting it would
    // defeat the same quota protection that strips content itself.
    vi.useFakeTimers()
    try {
      const { result } = renderHook(() => usePanelTabs(null, mock.descriptors))
      act(() => result.current.openFile('/big.md', 'body'))
      act(() => result.current.patchTab('file:/big.md', { content: 'edited' }))
      act(() => { vi.advanceTimersByTime(500) })
      const raw = localStorage.getItem('mc-panel-tabs:__no_slot__')
      expect(raw).toBeTruthy()
      const bucket = JSON.parse(raw!)
      const tab = bucket.tabs.find((t: { id: string }) => t.id === 'file:/big.md')
      expect(tab.content).toBeUndefined()
      expect(tab.savedContent).toBeUndefined()
      expect(tab.path).toBe('/big.md')
    } finally {
      vi.useRealTimers()
    }
  })

  it('openFile with replaceId swaps the new tab into the replaced tab\'s strip position', () => {
    const { result } = renderHook(() => usePanelTabs(null, mock.descriptors))
    act(() => result.current.openView('files'))
    act(() => result.current.openView('logs'))
    // A file opened FROM the Files view replaces the Files tab in-place.
    act(() => result.current.openFile('/a.ts', 'x', null, { replaceId: 'files' }))
    expect(result.current.tabs.map(t => t.id)).toEqual(['file:/a.ts', 'logs'])
    expect(result.current.activeId).toBe('file:/a.ts')
  })

  it('openFile with replaceId closes the replaced tab when the file is already open elsewhere', () => {
    const { result } = renderHook(() => usePanelTabs(null, mock.descriptors))
    act(() => result.current.openFile('/a.ts', 'x'))
    act(() => result.current.openView('files'))
    expect(result.current.tabs.map(t => t.id)).toEqual(['file:/a.ts', 'files'])
    // Opening /a.ts from the Files tab: existing tab wins, Files tab closes.
    act(() => result.current.openFile('/a.ts', 'y', null, { replaceId: 'files' }))
    expect(result.current.tabs.map(t => t.id)).toEqual(['file:/a.ts'])
    expect(result.current.activeId).toBe('file:/a.ts')
  })

  it('openDiff titles as "name - Diff" and dedupes per path', () => {
    const { result } = renderHook(() => usePanelTabs(null, mock.descriptors))
    act(() => result.current.openDiff('/src/App.tsx', 'mod', 'orig'))
    expect(result.current.activeTab).toMatchObject({
      id: 'diff:/src/App.tsx', kind: 'diff', title: 'App.tsx - Diff', modified: 'mod', original: 'orig',
    })
    act(() => result.current.openDiff('/src/App.tsx', 'mod-2'))
    expect(result.current.tabs).toHaveLength(1)
    expect(result.current.activeTab?.modified).toBe('mod-2')
  })

  it("openSnapshotDiff opens the path's diff tab against a chat's snapshot, and either opener replaces the other", () => {
    const { result } = renderHook(() => usePanelTabs(null, mock.descriptors))
    act(() => result.current.openDiff('/src/App.tsx', 'mod', 'orig'))
    act(() => result.current.openSnapshotDiff('/src/App.tsx', 'chat-7', 'edit-1'))
    expect(result.current.tabs).toHaveLength(1)
    expect(result.current.activeTab).toMatchObject({ id: 'diff:/src/App.tsx', kind: 'diff', title: 'App.tsx - Diff', snapshotSlot: 'chat-7', snapshotChange: 'edit-1' })
    // No stale pair rides along under the snapshot body.
    expect(result.current.activeTab?.modified).toBeUndefined()
    expect(result.current.activeTab?.original).toBeUndefined()
    act(() => result.current.openDiff('/src/App.tsx', 'mod-2', 'orig-2'))
    expect(result.current.activeTab?.snapshotSlot).toBeUndefined()
    expect(result.current.activeTab?.snapshotChange).toBeUndefined()
    expect(result.current.activeTab?.modified).toBe('mod-2')
  })

  it('re-opening the snapshot diff for a newer recorded edit carries that edit into the same tab', () => {
    const { result } = renderHook(() => usePanelTabs(null, mock.descriptors))
    act(() => result.current.openSnapshotDiff('/src/App.tsx', 'chat-7', 'edit-1'))
    act(() => result.current.openSnapshotDiff('/src/App.tsx', 'chat-7', 'edit-2'))
    expect(result.current.tabs).toHaveLength(1)
    expect(result.current.activeTab).toMatchObject({ id: 'diff:/src/App.tsx', snapshotSlot: 'chat-7', snapshotChange: 'edit-2' })
  })

  describe('openWorkingTreeDiff (#9695 — coexisting diff tab)', () => {
    it('opens a wtdiff tab keyed wtdiff:<path>, in diff mode, titled "name (working tree)"', () => {
      const { result } = renderHook(() => usePanelTabs('slot-a', mock.descriptors))
      act(() => result.current.openWorkingTreeDiff('/src/App.tsx', 'body', 'slot-a'))
      expect(result.current.activeTab).toMatchObject({
        id: 'wtdiff:/src/App.tsx', kind: 'wtdiff', title: 'App.tsx (working tree)',
        path: '/src/App.tsx', content: 'body', savedContent: 'body', diffMode: true, slot: 'slot-a',
      })
    })

    it('titles the working-tree diff distinctly from the turn-snapshot diff tab', () => {
      const { result } = renderHook(() => usePanelTabs('slot-a', mock.descriptors))
      act(() => result.current.openDiff('/src/App.tsx', 'mod', 'orig'))
      act(() => result.current.openWorkingTreeDiff('/src/App.tsx', 'body', 'slot-a'))
      const snapshot = result.current.tabs.find(t => t.id === 'diff:/src/App.tsx')
      const wt = result.current.tabs.find(t => t.id === 'wtdiff:/src/App.tsx')
      // Both diff tabs for one path must NOT share a title (#9695 UX): the
      // snapshot reads "- Diff", the working-tree view reads "(working tree)".
      expect(snapshot?.title).toBe('App.tsx - Diff')
      expect(wt?.title).toBe('App.tsx (working tree)')
      expect(snapshot?.title).not.toBe(wt?.title)
    })

    it('coexists with the plain file tab for the same path instead of replacing it', () => {
      const { result } = renderHook(() => usePanelTabs('slot-a', mock.descriptors))
      act(() => result.current.openFile('/src/App.tsx', 'file-body', 'slot-a'))
      act(() => result.current.openWorkingTreeDiff('/src/App.tsx', 'wt-body', 'slot-a'))
      // Both tabs are present — this is the whole point of #9695.
      expect(result.current.tabs.map(t => t.id)).toEqual(['file:/src/App.tsx', 'wtdiff:/src/App.tsx'])
      expect(result.current.activeId).toBe('wtdiff:/src/App.tsx')
      // Opening the file again does NOT touch the wtdiff tab, and vice versa.
      act(() => result.current.openFile('/src/App.tsx', 'file-body-2', 'slot-a'))
      expect(result.current.tabs.map(t => t.id)).toEqual(['file:/src/App.tsx', 'wtdiff:/src/App.tsx'])
      expect(result.current.activeId).toBe('file:/src/App.tsx')
    })

    it('dedupes per path: re-opening the diff focuses the existing wtdiff tab', () => {
      const { result } = renderHook(() => usePanelTabs('slot-a', mock.descriptors))
      act(() => result.current.openWorkingTreeDiff('/src/App.tsx', 'v1', 'slot-a'))
      act(() => result.current.openView('files'))
      act(() => result.current.openWorkingTreeDiff('/src/App.tsx', 'v2', 'slot-a'))
      expect(result.current.tabs.filter(t => t.kind === 'wtdiff')).toHaveLength(1)
      expect(result.current.activeId).toBe('wtdiff:/src/App.tsx')
      expect(result.current.tabs.find(t => t.id === 'wtdiff:/src/App.tsx')?.content).toBe('v2')
    })

    it('is read-only: re-opening refreshes to the latest disk content (no editable buffer to preserve)', () => {
      // A wtdiff tab is a read-only diff (SidePanel renders it with readOnly), so
      // it never holds unsaved edits. Re-opening therefore adopts the newer disk
      // read rather than preserving a buffer — there is no editable second buffer
      // whose save could race the file tab's (#9695).
      const { result } = renderHook(() => usePanelTabs('slot-a', mock.descriptors))
      act(() => result.current.openWorkingTreeDiff('/notes.md', 'disk', 'slot-a'))
      act(() => result.current.openView('files'))
      act(() => result.current.openWorkingTreeDiff('/notes.md', 'disk-newer', 'slot-a'))
      const wt = result.current.tabs.find(t => t.id === 'wtdiff:/notes.md')
      expect(wt?.content).toBe('disk-newer')
      expect(wt?.savedContent).toBe('disk-newer') // clean: content === savedContent
      expect(result.current.activeId).toBe('wtdiff:/notes.md')
    })

    it('is persisted (not dropped like a snapshot diff) and self-hydrates with its body stripped', () => {
      vi.useFakeTimers()
      try {
        const { result } = renderHook(() => usePanelTabs('slot-wt', mock.descriptors))
        act(() => result.current.openWorkingTreeDiff('/src/App.tsx', 'big-body', 'slot-wt'))
        act(() => { vi.advanceTimersByTime(500) })
        const stored = JSON.parse(localStorage.getItem('mc-panel-tabs:slot-wt') || 'null')
        const tab = stored.tabs.find((t: { id: string }) => t.id === 'wtdiff:/src/App.tsx')
        expect(tab).toBeTruthy() // persisted, unlike a `diff:` tab
        expect(tab.kind).toBe('wtdiff')
        expect(tab.diffMode).toBe(true)
        expect(tab.content).toBeUndefined() // heavy body stripped, re-fetched on reload
        expect(tab.savedContent).toBeUndefined()
      } finally {
        vi.useRealTimers()
      }
    })

    it('evictDocumentBodies treats a clean wtdiff like a file (strips body, keeps the tab)', () => {
      const a = renderHook(() => usePanelTabs('slot-a', mock.descriptors))
      act(() => a.result.current.openWorkingTreeDiff('/clean.md', 'raw', 'slot-a'))
      act(() => { evictDocumentBodies() })
      const wt = a.result.current.tabs.find(t => t.id === 'wtdiff:/clean.md')
      expect(wt).toBeTruthy() // NOT closed like a snapshot diff
      expect(wt?.content).toBeUndefined()
      expect(wt?.savedContent).toBeUndefined()
    })

    it('evictDocumentBodies drops a wtdiff body (read-only: nothing user-authored to preserve)', () => {
      const a = renderHook(() => usePanelTabs('slot-a', mock.descriptors))
      act(() => a.result.current.openWorkingTreeDiff('/disk.md', 'disk', 'slot-a'))
      act(() => { evictDocumentBodies() })
      // A wtdiff tab is read-only, so its body is never dirty and eviction can clear it
      // like any other reloadable buffer; the tab stays open and refetches on reopen.
      const wt = a.result.current.tabs.find(t => t.id === 'wtdiff:/disk.md')
      expect(wt).toBeTruthy()
      expect(wt?.content).toBeUndefined()
      expect(wt?.savedContent).toBeUndefined()
    })
  })

  it('keeps a folder tab while files open in separate de-duplicated tabs', () => {
    const { result } = renderHook(() => usePanelTabs('chat-a', mock.descriptors))
    act(() => result.current.openFolder('/Users/me/workspace/KiroCrew', 'chat-a'))
    expect(result.current.activeTab).toMatchObject({
      id: 'folder:/Users/me/workspace/KiroCrew', kind: 'folder', title: 'KiroCrew', slot: 'chat-a',
    })
    // Re-opening the same directory focuses the existing tab, not a duplicate.
    act(() => result.current.openFolder('/Users/me/workspace/KiroCrew'))
    expect(result.current.tabs).toHaveLength(1)

    // A file opens beside the tree instead of replacing it, and becomes active.
    act(() => result.current.openFile('/Users/me/workspace/KiroCrew/README.md', 'v1'))
    expect(result.current.tabs.map(t => t.id)).toEqual([
      'folder:/Users/me/workspace/KiroCrew',
      'file:/Users/me/workspace/KiroCrew/README.md',
    ])
    expect(result.current.activeId).toBe('file:/Users/me/workspace/KiroCrew/README.md')

    // Opening the same path again activates and refreshes the existing tab.
    act(() => result.current.openFile('/Users/me/workspace/KiroCrew/README.md', 'v2'))
    expect(result.current.tabs).toHaveLength(2)
    expect(result.current.activeTab?.content).toBe('v2')
  })

  it('titles a folder tab by its own name even with a trailing slash', () => {
    const { result } = renderHook(() => usePanelTabs(null, mock.descriptors))
    act(() => result.current.openFolder('/a/b/'))
    // Naive split('/').pop() yields '' here and would fall back to the full path.
    expect(result.current.activeTab?.title).toBe('b')
  })

  it('patchTab updates fields WITHOUT stealing focus', () => {
    const { result } = renderHook(() => usePanelTabs(null, mock.descriptors))
    act(() => result.current.openFile('/a.ts', 'x'))
    act(() => result.current.openView('logs'))
    expect(result.current.activeId).toBe('logs')
    act(() => result.current.patchTab('file:/a.ts', { content: 'edited' }))
    expect(result.current.activeId).toBe('logs') // focus unchanged
    expect(result.current.tabs.find(t => t.id === 'file:/a.ts')?.content).toBe('edited')
    // Patching a missing id is a no-op.
    act(() => result.current.patchTab('nope', { content: 'z' }))
    expect(result.current.tabs).toHaveLength(2)
  })

  it('closeTab returns focus to the tab viewed before the closed one, not to its neighbour', () => {
    const { result } = renderHook(() => usePanelTabs(null, mock.descriptors))
    act(() => result.current.openView('files'))
    act(() => result.current.openView('logs'))
    act(() => result.current.openView('side'))
    act(() => result.current.setActive('files'))
    act(() => result.current.openView('git'))
    // Strip: files, logs, side, git. Viewed last to first: git, files, side, logs.
    expect(result.current.tabs.map(t => t.id)).toEqual(['files', 'logs', 'side', 'git'])

    // Back to Files, which was viewed before Git; Side is only Git's neighbour.
    act(() => result.current.closeTab('git'))
    expect(result.current.activeId).toBe('files')
    // Closing again keeps walking back: Side, not Files' neighbour Logs.
    act(() => result.current.closeTab('files'))
    expect(result.current.activeId).toBe('side')

    // Close a NON-active tab -> focus untouched.
    act(() => result.current.closeTab('logs'))
    expect(result.current.activeId).toBe('side')

    // Close the last tab -> nothing focused.
    act(() => result.current.closeTab('side'))
    expect(result.current.tabs).toEqual([])
    expect(result.current.activeId).toBeNull()
  })

  it('closeTab falls back to the left neighbour, then the right, when no other tab was viewed', () => {
    const { result } = renderHook(() => usePanelTabs(null, mock.descriptors))
    act(() => result.current.openView('logs'))
    // `syncPinned` adds Changes and Files without focusing them: Logs alone was viewed.
    act(() => result.current.syncPinned(['changes', 'files']))
    const [changes, files, logs] = result.current.tabs
    act(() => result.current.setOrder([changes, logs, files]))
    expect(result.current.activeId).toBe('logs')
    act(() => result.current.closeTab('logs'))
    expect(result.current.activeId).toBe('changes')
    act(() => result.current.closeTab('changes'))
    expect(result.current.activeId).toBe('files')
  })

  it('the focus history survives a reload, without the tabs storage drops', async () => {
    const stored = (): { recent?: unknown[] } => JSON.parse(localStorage.getItem('mc-panel-tabs:chat-h')!)
    vi.useFakeTimers()
    try {
      const { result } = renderHook(() => usePanelTabs('chat-h', mock.descriptors))
      act(() => result.current.openView('files'))
      act(() => result.current.openView('logs'))
      act(() => result.current.openDiff('/a.ts', 'new', 'old'))
      act(() => result.current.setActive('files'))
      act(() => result.current.openView('git'))
      act(() => { vi.advanceTimersByTime(500) })
      // A diff tab is not persisted, so its id leaves the stored history too.
      expect(stored().recent).toEqual(['logs', 'files', 'git'])
    } finally {
      vi.useRealTimers()
    }
    // A history written by another build is read as ids only.
    localStorage.setItem('mc-panel-tabs:chat-h', JSON.stringify({ ...stored(), recent: ['logs', 7, 'files', 'git'] }))
    vi.resetModules()
    const fresh = await import('../hooks/usePanelTabs')
    vi.useFakeTimers()
    try {
      const { result } = renderHook(() => fresh.usePanelTabs('chat-h', mock.descriptors))
      expect(result.current.activeId).toBe('git')
      act(() => result.current.closeTab('git'))
      expect(result.current.activeId).toBe('files')
      act(() => result.current.closeTab('files'))
      expect(result.current.activeId).toBe('logs')
      act(() => { vi.advanceTimersByTime(500) })
      expect(stored().recent).toEqual(['logs'])
    } finally {
      vi.useRealTimers()
      fresh.__resetPanelTabs()
    }
  })

  it('never persists a focus on an on-demand tab (keepFocusIds), so a reload cannot bring it back', async () => {
    const SEARCH = 'on-demand-search'
    const ON_DEMAND = [SEARCH]
    const stored = (): { activeId: string | null; recent?: unknown[] } => JSON.parse(localStorage.getItem('mc-panel-tabs:chat-od')!)
    vi.useFakeTimers()
    try {
      const { result } = renderHook(() => usePanelTabs('chat-od', mock.descriptors, { keepFocusIds: ON_DEMAND }))
      act(() => result.current.openView('files'))
      act(() => result.current.openView('logs'))
      act(() => result.current.setActive(SEARCH))
      // In memory the strip keeps the focus while the search is open.
      expect(result.current.activeId).toBe(SEARCH)
      // A pinned-view sync keeps it too.
      act(() => result.current.syncPinned(['files']))
      expect(result.current.activeId).toBe(SEARCH)
      act(() => { vi.advanceTimersByTime(500) })
      expect(stored().activeId).toBe('logs')
      expect(stored().recent).not.toContain(SEARCH)
    } finally {
      vi.useRealTimers()
    }
    vi.resetModules()
    const fresh = await import('../hooks/usePanelTabs')
    try {
      const { result } = renderHook(() => fresh.usePanelTabs('chat-od', mock.descriptors, { keepFocusIds: ON_DEMAND }))
      expect(result.current.activeId).toBe('logs')
    } finally {
      fresh.__resetPanelTabs()
    }
  })

  it('closeAll clears tabs and focus; setOrder replaces the strip order wholesale', () => {
    const { result } = renderHook(() => usePanelTabs(null, mock.descriptors))
    act(() => result.current.openView('files'))
    act(() => result.current.openView('logs'))
    const reversed = [...result.current.tabs].reverse()
    act(() => result.current.setOrder(reversed))
    expect(result.current.tabs.map(t => t.id)).toEqual(['logs', 'files'])
    act(() => result.current.closeAll())
    expect(result.current.tabs).toEqual([])
    expect(result.current.activeId).toBeNull()
    expect(result.current.hasTabs).toBe(false)
  })
})

describe('usePanelTabs — per-slot isolation', () => {
  it('each chat slot gets its own strip; switching slots swaps and restores it', () => {
    const { result, rerender } = renderHook(({ slot }: { slot: string | null }) => usePanelTabs(slot, mock.descriptors), {
      initialProps: { slot: 'chat-a' as string | null },
    })
    act(() => result.current.openFile('/a.ts', 'body-a'))
    act(() => result.current.openView('logs'))
    expect(result.current.tabs.map(t => t.id)).toEqual(['file:/a.ts', 'logs'])

    // Switch to chat B: fresh empty strip.
    rerender({ slot: 'chat-b' })
    expect(result.current.tabs).toEqual([])
    expect(result.current.activeId).toBeNull()
    expect(result.current.hasTabs).toBe(false)

    // B builds its own strip; A's is untouched.
    act(() => result.current.openDiff('/b.ts', 'mod'))
    expect(result.current.tabs.map(t => t.id)).toEqual(['diff:/b.ts'])

    // Back to A: strip and focus restored exactly.
    rerender({ slot: 'chat-a' })
    expect(result.current.tabs.map(t => t.id)).toEqual(['file:/a.ts', 'logs'])
    expect(result.current.activeId).toBe('logs')

    // And B's again.
    rerender({ slot: 'chat-b' })
    expect(result.current.tabs.map(t => t.id)).toEqual(['diff:/b.ts'])
    expect(result.current.activeId).toBe('diff:/b.ts')
  })

  it('restores a file tab\'s selected diff view after leaving and returning to a chat', () => {
    const { result, rerender } = renderHook(({ slot }: { slot: string | null }) => usePanelTabs(slot, mock.descriptors), {
      initialProps: { slot: 'chat-a' as string | null },
    })
    act(() => result.current.openFile('/README.md', '# current'))
    act(() => result.current.patchTab('file:/README.md', { diffMode: false }))

    rerender({ slot: 'chat-b' })
    expect(result.current.tabs).toEqual([])
    rerender({ slot: 'chat-a' })

    expect(result.current.activeTab).toMatchObject({
      id: 'file:/README.md', diffMode: false,
    })
  })

  /* ── `file.py:447` reveal targets ──────────────────────────────────────
   * A chip carrying a line puts it on the tab, where the panel picks it up.
   * The nonce and the non-persistence are the two contracts worth pinning:
   * without the nonce a repeat click is a no-op, and with persistence the jump
   * re-fires on every reload at a line the file may have outgrown. */
  it('openFile carries a line as a nonce\'d reveal target', () => {
    const { result } = renderHook(() => usePanelTabs(null, mock.descriptors))
    act(() => result.current.openFile('/a.py', 'x', null, { line: 447 }))
    expect(result.current.activeTab?.revealLine).toMatchObject({ line: 447 })
    expect(typeof result.current.activeTab?.revealLine?.nonce).toBe('number')
  })

  it('re-opening the same file at the same line issues a NEW nonce', () => {
    // Re-clicking a chip after scrolling away must jump again; a bare `line`
    // would be === to the previous value and re-trigger nothing.
    const { result } = renderHook(() => usePanelTabs(null, mock.descriptors))
    act(() => result.current.openFile('/a.py', 'x', null, { line: 447 }))
    const first = result.current.activeTab?.revealLine?.nonce
    act(() => result.current.openFile('/a.py', 'x', null, { line: 447 }))
    const second = result.current.activeTab?.revealLine?.nonce
    expect(result.current.tabs).toHaveLength(1)
    expect(second).not.toBe(first)
  })

  it('a plain open CLEARS a previous reveal target instead of inheriting it', () => {
    // upsert merges with a spread, so an omitted key would leave the old line in
    // place and a later plain click would jump somewhere unasked-for.
    const { result } = renderHook(() => usePanelTabs(null, mock.descriptors))
    act(() => result.current.openFile('/a.py', 'x', null, { line: 447 }))
    act(() => result.current.openFile('/a.py', 'x'))
    expect(result.current.activeTab?.revealLine).toBeUndefined()
  })

  it('never writes a reveal target to localStorage', () => {
    // A slot switch keeps the bucket in memory (same as tab `content` does), so
    // the boundary that matters is the RELOAD: a persisted line would re-fire
    // the jump days later at a line the file may have long since outgrown.
    // Belt-and-braces with the panel consuming the target on use — a tab opened
    // while the panel is collapsed never mounts an editor, so nothing consumes
    // it and only this strip stops it surviving.
    vi.useFakeTimers()
    try {
      const { result } = renderHook(() => usePanelTabs('chat-a', mock.descriptors))
      act(() => result.current.openFile('/a.py', 'x', 'chat-a', { line: 447 }))
      expect(result.current.activeTab?.revealLine).toMatchObject({ line: 447 })
      // Writes are debounced, so nothing has hit storage yet.
      act(() => { vi.advanceTimersByTime(500) })
      const persisted = localStorage.getItem('mc-panel-tabs:chat-a')
      expect(persisted).not.toBeNull()
      expect(persisted).not.toContain('revealLine')
      // The tab reference itself still persists — only the one-shot jump is dropped.
      expect(persisted).toContain('file:/a.py')
    } finally {
      vi.useRealTimers()
    }
  })

  it('operations only touch the active slot\'s bucket (closeAll in B leaves A intact)', () => {
    const { result, rerender } = renderHook(({ slot }: { slot: string | null }) => usePanelTabs(slot, mock.descriptors), {
      initialProps: { slot: 'chat-a' as string | null },
    })
    act(() => result.current.openView('files'))
    rerender({ slot: 'chat-b' })
    act(() => result.current.openView('subagents'))
    act(() => result.current.closeAll())
    expect(result.current.tabs).toEqual([])
    rerender({ slot: 'chat-a' })
    expect(result.current.tabs.map(t => t.id)).toEqual(['files'])
  })

  it('a null slot uses a stable fallback bucket', () => {
    const { result, rerender } = renderHook(({ slot }: { slot: string | null }) => usePanelTabs(slot, mock.descriptors), {
      initialProps: { slot: null as string | null },
    })
    let sid = ''
    act(() => { sid = result.current.openTerminal() })
    rerender({ slot: 'chat-a' })
    expect(result.current.tabs).toEqual([])
    rerender({ slot: null })
    expect(result.current.tabs.map(t => t.id)).toEqual([`terminal:${sid}`])
    expect(result.current.tabs[0].kind).toBe('terminal')
  })

  /* ── A terminal is bound to the chat it was opened in ──────────────────
   * `openTerminal`'s contract is that "the per-slot bucketing makes those
   * sessions chat-specific automatically", so selecting a chat surfaces that
   * chat's own shell. The sibling case above covers the null fallback bucket
   * only; this covers named slot -> named slot, which is the pairing a user
   * actually switches between.
   *
   * THREE slots, each asserted against ITS OWN session id: with fewer, every
   * candidate key expression coincides, so a bucketing slip that resolved every
   * slot to the FIRST chat's terminal would still pass. The complement
   * assertion (a foreign id appears in NO other strip) is what makes the
   * isolation claim, rather than merely observing that some terminal is
   * present. */
  it('binds a terminal to the chat that opened it, and restores that same session on return', () => {
    const { result, rerender } = renderHook(({ slot }: { slot: string | null }) => usePanelTabs(slot), {
      initialProps: { slot: 'chat-a' as string | null },
    })

    const sid: Record<string, string> = {}
    for (const slot of ['chat-a', 'chat-b', 'chat-c']) {
      rerender({ slot })
      act(() => { sid[slot] = result.current.openTerminal({ cwd: `/srv/${slot}` }) })
    }

    // Every chat minted its own distinct session.
    expect(new Set(Object.values(sid)).size).toBe(3)

    // Per-item pairing: each chat restores ITS OWN terminal, addressed by the
    // stable tab identity rather than by the value under assertion.
    for (const slot of ['chat-a', 'chat-b', 'chat-c']) {
      rerender({ slot })
      expect(result.current.tabs.map(t => t.id)).toEqual([`terminal:${sid[slot]}`])
      expect(result.current.activeTab).toMatchObject({
        kind: 'terminal', sessionId: sid[slot], cwd: `/srv/${slot}`,
      })
      // Complement: no OTHER chat's shell is reachable from this strip.
      const foreign = Object.entries(sid).filter(([s]) => s !== slot).map(([, v]) => v)
      for (const other of foreign) {
        expect(result.current.tabs.some(t => t.sessionId === other)).toBe(false)
      }
    }
  })

  it('syncPinned adds content-gated views at the front, in the order it is handed', () => {
    const { result } = renderHook(() => usePanelTabs(null, mock.descriptors))
    act(() => result.current.openView('logs'))
    act(() => result.current.syncPinned(['files', 'changes']))
    // The caller's order is the person's dragged order (pinnedViewOrder.ts),
    // always ahead of dynamic tabs.
    expect(result.current.tabs.map(t => t.id)).toEqual(['files', 'changes', 'logs'])
    // A later order moves the block and leaves the dynamic tabs alone.
    act(() => result.current.syncPinned(['changes', 'files']))
    expect(result.current.tabs.map(t => t.id)).toEqual(['changes', 'files', 'logs'])
  })

  it('syncPinned ignores ids outside the pinned block and repeated ones', () => {
    const { result } = renderHook(() => usePanelTabs(null, mock.descriptors))
    act(() => result.current.syncPinned(['files', 'logs' as ViewKind, 'files', 'changes']))
    expect(result.current.tabs.map(t => t.id)).toEqual(['files', 'changes'])
  })

  it('syncPinned removes a pinned view when its content goes away, refocusing if needed', () => {
    const { result } = renderHook(() => usePanelTabs(null, mock.descriptors))
    act(() => result.current.syncPinned(['files', 'artifacts']))
    act(() => result.current.setActive('artifacts'))
    expect(result.current.activeId).toBe('artifacts')
    // Artifacts empties out: its tab is dropped and focus falls back.
    act(() => result.current.syncPinned(['files']))
    expect(result.current.tabs.map(t => t.id)).toEqual(['files'])
    expect(result.current.activeId).toBe('files')
  })

  it('syncPinned preserves dynamic tabs and their order after the pinned block', () => {
    const { result } = renderHook(() => usePanelTabs(null, mock.descriptors))
    act(() => result.current.openView('logs'))
    act(() => result.current.openView('side'))
    act(() => result.current.syncPinned(['changes']))
    expect(result.current.tabs.map(t => t.id)).toEqual(['changes', 'logs', 'side'])
    // Emptying content removes only the pinned view; dynamic tabs untouched.
    act(() => result.current.syncPinned([]))
    expect(result.current.tabs.map(t => t.id)).toEqual(['logs', 'side'])
  })

  it('syncPinned pins leading views ahead of the block, and keeps one that leaves as an ordinary tab', () => {
    const { result } = renderHook(() => usePanelTabs(null, mock.descriptors))
    act(() => result.current.openView('logs'))
    act(() => result.current.syncPinned(['changes', 'artifacts', 'files'], ['summary']))
    expect(result.current.tabs.map(t => t.id)).toEqual(['summary', 'changes', 'artifacts', 'files', 'logs'])
    act(() => result.current.syncPinned(['changes', 'artifacts', 'files']))
    expect(result.current.tabs.map(t => t.id)).toEqual(['changes', 'artifacts', 'files', 'summary', 'logs'])
  })

  it('takes a plain show once, and a stop re-arms it', () => {
    renderHook(() => usePanelTabs('plain-slot', mock.descriptors))
    // Never shown in this page session: a plain open (a reload).
    expect(takePlainPanelShow('plain-slot')).toBe(true)
    // Once per show: a remount of the same show lands nothing.
    expect(takePlainPanelShow('plain-slot')).toBe(false)
    notePanelStoppedShowing('plain-slot')
    expect(takePlainPanelShow('plain-slot')).toBe(true)
  })

  it('ends a show when the panel reports another chat\'s strip', () => {
    notePanelShown('plain-slot')
    expect(takePlainPanelShow('plain-slot')).toBe(true)
    notePanelShown('other-slot')
    expect(takePlainPanelShow('plain-slot')).toBe(true)
  })

  it('ends nothing when the panel reports the same strip again', () => {
    notePanelShown('plain-slot')
    expect(takePlainPanelShow('plain-slot')).toBe(true)
    notePanelShown('plain-slot')
    expect(takePlainPanelShow('plain-slot')).toBe(false)
  })

  it('ends a show when the panel reports no strip, as when it closes', () => {
    notePanelShown('plain-slot')
    expect(takePlainPanelShow('plain-slot')).toBe(true)
    notePanelShown(null)
    expect(takePlainPanelShow('plain-slot')).toBe(true)
  })

  it('ends a show when the first report after the chat page was away names another chat', () => {
    // The page's last report before it unmounted.
    notePanelShown('plain-slot')
    expect(takePlainPanelShow('plain-slot')).toBe(true)
    // The chat changed with no page mounted, so nothing reported in between:
    // the page mounts again on the other chat and reports it first.
    notePanelShown('other-slot')
    expect(takePlainPanelShow('other-slot')).toBe(true)
    // Back to the first chat on the page: a new show, so it lands.
    notePanelShown('plain-slot')
    expect(takePlainPanelShow('plain-slot')).toBe(true)
  })

  it('forgets the shown strip on reset', () => {
    notePanelShown('plain-slot')
    __resetPanelTabs()
    expect(takePlainPanelShow('plain-slot')).toBe(true)
    // Nothing is shown after the reset, so this report ends no show.
    notePanelShown('other-slot')
    expect(takePlainPanelShow('plain-slot')).toBe(false)
  })

  it('a held view keeps the focus against a discovery open until the next tab choice', () => {
    // The conductor mode board opens a worker with Workers held in front; the
    // worker's history then loads and its PR link opens Changes for discovery.
    act(() => openPanelView('worker-slot', 'workers', { hold: true }))
    const { result } = renderHook(() => usePanelTabs('worker-slot', mock.descriptors))
    act(() => result.current.syncPinned(['changes', 'artifacts', 'files']))
    act(() => result.current.openView('changes', { automatic: true }))
    expect(result.current.activeId).toBe('workers')
    expect(result.current.tabs.map(t => t.id)).toContain('changes')
    // A tab the person picks ends the hold: discovery focuses again.
    act(() => result.current.setActive('files'))
    act(() => result.current.setActive('workers'))
    act(() => result.current.openView('issues', { automatic: true }))
    expect(result.current.activeId).toBe('issues')
  })

  it('a held view is released when its show ends, and an unheld open does not hold', () => {
    act(() => openPanelView('worker-slot', 'workers', { hold: true }))
    notePanelShown('worker-slot')
    notePanelShown('other-slot')
    const { result } = renderHook(() => usePanelTabs('worker-slot', mock.descriptors))
    act(() => result.current.openView('changes', { automatic: true }))
    expect(result.current.activeId).toBe('changes')
    act(() => openPanelView('plain-slot', 'workers'))
    const plain = renderHook(() => usePanelTabs('plain-slot', mock.descriptors))
    act(() => plain.result.current.openView('changes', { automatic: true }))
    expect(plain.result.current.activeId).toBe('changes')
  })

  it('counts asked-for tabs, the one already shown included, but not store writes or automatic opens', () => {
    const { result } = renderHook(() => usePanelTabs('plain-slot', mock.descriptors))
    // syncPinned writes a fresh strip's focus on its own: that is no choice.
    act(() => result.current.syncPinned(['changes', 'artifacts', 'files']))
    expect(result.current.activeId).toBe('changes')
    // A discovery tab (Git, Changes or Issues for a new link) is not a choice either.
    act(() => result.current.openView('git', { automatic: true }))
    act(() => result.current.openView('issues', { automatic: true }))
    expect(takePlainPanelShow('plain-slot')).toBe(true)
    // Asking again for the tab already shown still decides the tab.
    notePanelStoppedShowing('plain-slot')
    act(() => result.current.setActive('issues'))
    expect(result.current.activeId).toBe('issues')
    expect(takePlainPanelShow('plain-slot')).toBe(false)
    notePanelStoppedShowing('plain-slot')
    act(() => result.current.openView('logs'))
    expect(takePlainPanelShow('plain-slot')).toBe(false)
    // A view opened by slot (a session row's chip, a first pin) is a choice too.
    notePanelStoppedShowing('plain-slot')
    act(() => openPanelView('plain-slot', 'changes'))
    expect(takePlainPanelShow('plain-slot')).toBe(false)
  })

  /** One call of each tab opener on 'choice-slot': the hook's `open*` callbacks
   *  and the module's `open*` exports. Every one opens a tab someone asked for,
   *  so it must count as a tab choice (see `takePlainPanelShow`). */
  const OPENER_CALLS: Record<string, (tabs: ReturnType<typeof usePanelTabs>) => unknown> = {
    openView: t => t.openView('logs'),
    openPanelTab: t => t.openPanelTab(demoTab),
    openTerminal: t => t.openTerminal(),
    openFile: t => t.openFile('/repo/a.md', '# a'),
    openWorkingTreeDiff: t => t.openWorkingTreeDiff('/repo/a.md', '# a'),
    openDiff: t => t.openDiff('/repo/a.md', '# b', '# a'),
    openSnapshotDiff: t => t.openSnapshotDiff('/repo/big.md', 'choice-slot', 'edit-1'),
    openArtifact: t => t.openArtifact({ slug: 'doc', kind: 'markdown' }, '# doc'),
    openFolder: t => t.openFolder('/repo/src'),
    openApp: t => t.openApp('tool-call-1', 'App'),
    openPanelView: () => openPanelView('choice-slot', 'issues'),
  }

  it('counts every exported tab opener as a tab choice', () => {
    const { result } = renderHook(() => usePanelTabs('choice-slot', mock.descriptors))
    const names = [...Object.entries(result.current), ...Object.entries(panelTabsModule)]
      .filter(([name, value]) => name.startsWith('open') && typeof value === 'function')
      .map(([name]) => name)
    expect(names.filter(name => !(name in OPENER_CALLS)),
      'usePanelTabs exports tab openers this test does not classify. Add each one to OPENER_CALLS, '
      + 'so this test checks that it counts as a tab choice. An opener that must not count needs its own case here.',
    ).toEqual([])
    expect(Object.keys(OPENER_CALLS).filter(name => !names.includes(name)),
      'OPENER_CALLS lists openers that usePanelTabs no longer exports: remove them.',
    ).toEqual([])
    // An automatic open (a tab created for discovery) is not a choice, so a
    // stopped show stays plain.
    notePanelStoppedShowing('choice-slot')
    act(() => result.current.openView('git', { automatic: true }))
    expect(result.current.activeId).toBe('git')
    expect(takePlainPanelShow('choice-slot')).toBe(true)
    for (const name of names) {
      notePanelStoppedShowing('choice-slot')
      act(() => { OPENER_CALLS[name](result.current) })
      expect.soft(takePlainPanelShow('choice-slot'), `${name} must count as a tab choice`).toBe(false)
    }
  })

  it('openView("git") creates a singleton tab titled "Git"', () => {
    const { result } = renderHook(() => usePanelTabs(null, mock.descriptors))
    act(() => result.current.openView('git'))
    expect(result.current.tabs).toHaveLength(1)
    expect(result.current.activeTab).toMatchObject({
      id: 'git', kind: 'git', title: 'Git',
    })
    // Reopen: no duplicate, still one tab.
    act(() => result.current.openView('git'))
    expect(result.current.tabs).toHaveLength(1)
    expect(result.current.activeId).toBe('git')
  })

  it('git view is closable (not a pinned view)', () => {
    const { result } = renderHook(() => usePanelTabs(null, mock.descriptors))
    act(() => result.current.openView('git'))
    act(() => result.current.closeTab('git'))
    expect(result.current.tabs).toHaveLength(0)
    expect(result.current.activeId).toBeNull()
  })
})

/* ── openPanelView: address a strip by slot, with no hook binding ──────────
 * A sidebar chip switches sessions and opens a panel view in ONE gesture, so at
 * call time the mounted `usePanelTabs` is still bound to the chat being LEFT.
 * These pin that the slot argument — not the binding — decides the strip. */
describe('openPanelView', () => {
  it('opens the view on the NAMED slot, not the one the hook is bound to', () => {
    const { result, rerender } = renderHook(({ slot }: { slot: string | null }) => usePanelTabs(slot, mock.descriptors), {
      initialProps: { slot: 'chat-a' as string | null },
    })
    // Bound to A; ask for B. This is the sidebar's exact situation.
    act(() => openPanelView('chat-b', 'changes'))
    expect(result.current.tabs).toEqual([])

    rerender({ slot: 'chat-b' })
    expect(result.current.tabs.map(t => t.id)).toEqual(['changes'])
    expect(result.current.activeId).toBe('changes')
  })

  it('focuses an existing view instead of duplicating it', () => {
    const { result } = renderHook(() => usePanelTabs('chat-a', mock.descriptors))
    act(() => result.current.openView('files'))
    act(() => openPanelView('chat-a', 'issues'))
    act(() => openPanelView('chat-a', 'files'))
    expect(result.current.tabs.map(t => t.id)).toEqual(['files', 'issues'])
    expect(result.current.activeId).toBe('files')
  })

  it('routes a null slot to the same fallback bucket the hook uses', () => {
    const { result } = renderHook(() => usePanelTabs(null, mock.descriptors))
    act(() => openPanelView(null, 'issues'))
    expect(result.current.tabs.map(t => t.id)).toEqual(['issues'])
  })

  describe('app-contributed panel tabs', () => {
    it('openPanelTab opens one instance per kind, then focuses on reopen', () => {
      mock.descriptors = [demoTab]
      const { result } = renderHook(() => usePanelTabs(null, mock.descriptors))
      act(() => result.current.openPanelTab(demoTab))
      act(() => result.current.openPanelTab(demoTab))
      expect(result.current.tabs.filter(t => t.kind === demoTab.kind)).toHaveLength(1)
      expect(result.current.activeId).toBe(demoTab.kind)
      // Metadata needed to re-mount the bundle is persisted on the tab.
      expect(result.current.activeTab).toMatchObject({ appName: 'pippin', appTabId: 'browser' })
    })

    it('hides an app tab whose descriptor is gone (prune at READ) and restores it when the app returns', () => {
      mock.descriptors = [demoTab]
      const { result, rerender } = renderHook(() => usePanelTabs(null, mock.descriptors))
      act(() => result.current.openPanelTab(demoTab))
      expect(result.current.tabs.map(t => t.kind)).toEqual([demoTab.kind])

      // App disabled / uninstalled mid-session: descriptor gone. The tab is
      // hidden and the active id falls back — but the bucket is NOT rewritten.
      mock.descriptors = []
      rerender()
      expect(result.current.tabs).toEqual([])
      expect(result.current.activeId).toBeNull()

      // Re-enabled: the persisted tab reappears rather than being lost.
      mock.descriptors = [demoTab]
      rerender()
      expect(result.current.tabs.map(t => t.kind)).toEqual([demoTab.kind])
    })

    it('falls back to the last visible tab ONLY when the prune hid the active one', () => {
      mock.descriptors = [demoTab]
      const { result, rerender } = renderHook(() => usePanelTabs(null, mock.descriptors))
      act(() => openPanelView(null, 'files'))
      act(() => result.current.openPanelTab(demoTab))
      expect(result.current.activeId).toBe(demoTab.kind)

      // The app goes away: its tab was active, so focus moves to what is left.
      mock.descriptors = []
      rerender()
      expect(result.current.tabs.map(t => t.kind)).toEqual(['files'])
      expect(result.current.activeId).toBe('files')
    })

    it('closeTab skips a tab whose app is gone and keeps it stored for when the app returns', () => {
      mock.descriptors = [demoTab]
      const { result, rerender } = renderHook(() => usePanelTabs('slot-skip', mock.descriptors))
      act(() => result.current.openView('files'))
      act(() => result.current.openView('logs'))
      act(() => result.current.setActive('files'))
      act(() => result.current.openPanelTab(demoTab))
      act(() => result.current.openView('git'))
      // Viewed last to first: Git, the app tab, Files, Logs. Then the app goes away.
      mock.descriptors = []
      rerender()
      expect(result.current.tabs.map(t => t.id)).toEqual(['files', 'logs', 'git'])

      // Back to Files, the last viewed tab the strip can show. Returning to the
      // hidden app tab would show Logs, the last visible tab, instead.
      act(() => result.current.closeTab('git'))
      expect(result.current.activeId).toBe('files')

      // The app comes back: its tab is still stored, and focus stays on Files.
      mock.descriptors = [demoTab]
      rerender()
      expect(result.current.tabs.map(t => t.id)).toEqual(['files', 'logs', demoTab.kind])
      expect(result.current.activeId).toBe('files')
    })

    it('does not "repair" a drifted activeId when nothing was pruned', () => {
      // A bucket whose stored activeId names no tab (hand-edited or written by a
      // different version) is core's business, and core answers with NO active tab.
      // Focusing the last tab instead would silently change every strip, not just
      // one holding a contributed tab.
      mock.descriptors = []
      const { result } = renderHook(() => usePanelTabs('slot-drift', mock.descriptors))
      act(() => openPanelView('slot-drift', 'files'))
      act(() => result.current.setActive('nope-not-a-tab'))
      expect(result.current.tabs.map(t => t.kind)).toEqual(['files'])
      expect(result.current.activeId).toBe('nope-not-a-tab')
      expect(result.current.activeTab).toBeNull()
    })

    it('re-projects the tab title from the live descriptor (a renamed tab needs no bucket rewrite)', () => {
      mock.descriptors = [demoTab]
      const { result, rerender } = renderHook(() => usePanelTabs(null, mock.descriptors))
      act(() => result.current.openPanelTab(demoTab))
      mock.descriptors = [{ ...demoTab, title: 'Pippin Docs' }]
      rerender()
      expect(result.current.activeTab?.title).toBe('Pippin Docs')
    })

    /**
     * The mount guard has to see a contributed tab, or closing the panel
     * UNMOUNTS the whole subtree and takes the tab's `AppHost` — and the app
     * component's in-body state — with it. An exact `kind === 'app'` test
     * covers only the MCP render, so it answered false for the one kind that
     * cannot be restored from anywhere.
     */
    it('counts a contributed tab as a live app tab, so a closed panel stays mounted', () => {
      mock.descriptors = [demoTab]
      const { result } = renderHook(() => usePanelTabs(null, mock.descriptors))
      const guard = renderHook(() => useAnyLiveAppTab())
      expect(guard.result.current).toBe(false)

      act(() => result.current.openPanelTab(demoTab))
      guard.rerender()
      expect(guard.result.current).toBe(true)

      // …and that is what keeps the subtree alive with the panel closed: mounted,
      // and hidden rather than shown, so closing still looks closed.
      const closed = { activityOpen: false, hasLiveAppTab: guard.result.current, hasBrowserTab: false, searchOpen: false }
      expect(shouldMountSidePanel(closed)).toBe(true)
      expect(isSidePanelHidden(closed)).toBe(true)

      // Closing the tab releases the guard, so the panel unmounts again.
      act(() => result.current.closeTab(demoTab.kind))
      guard.rerender()
      expect(guard.result.current).toBe(false)
      expect(shouldMountSidePanel({ ...closed, hasLiveAppTab: false })).toBe(false)
    })

    it('holds the guard for a contributed tab in ANOTHER slot', () => {
      // Cross-slot: the tab lives in slot-a's bucket while slot-b is active, and
      // its host is still in the panel subtree — so slot-b's empty strip must not
      // be the reason it is unmounted.
      mock.descriptors = [demoTab]
      const a = renderHook(() => usePanelTabs('slot-a', mock.descriptors))
      act(() => a.result.current.openPanelTab(demoTab))
      const b = renderHook(() => usePanelTabs('slot-b', mock.descriptors))
      expect(b.result.current.tabs).toEqual([])
      expect(renderHook(() => useAnyLiveAppTab()).result.current).toBe(true)
    })

    it('is hosted from the cross-slot list, so a chat switch cannot remount it', () => {
      // Keeping the panel MOUNTED is only half the guarantee. SidePanel renders the
      // active slot's tab loop, so a body reached only from there is removed from the
      // tree the moment another chat becomes active — the loss this list exists to
      // prevent, and the one the MCP `app` kind already learned (see the hook's own
      // note about the `bg:`-prefixed second loop that changed a frame's key).
      // `useAllAppTabs` must therefore carry the contributed tab too, from whichever
      // slot owns it, so its React key is `slot + id` and never changes.
      mock.descriptors = [demoTab]
      const a = renderHook(() => usePanelTabs('slot-a', mock.descriptors))
      act(() => a.result.current.openPanelTab(demoTab))

      // Rendered from slot-b — the "another chat is active" case.
      renderHook(() => usePanelTabs('slot-b', mock.descriptors))
      const hosted = renderHook(() => useAllAppTabs()).result.current
      const mine = hosted.filter(t => t.kind === demoTab.kind)
      expect(mine).toHaveLength(1)
      expect(mine[0].slot).toBe('slot-a')

      // And exactly once: a body rendered from BOTH this list and the active slot's
      // loop would mount twice, which is why that loop returns null for this kind.
      act(() => a.result.current.openPanelTab(demoTab))
      expect(renderHook(() => useAllAppTabs()).result.current.filter(t => t.kind === demoTab.kind)).toHaveLength(1)
    })

    it('the prune fallback moves focus ONLY when the active tab is the pruned one', () => {
      // The fallback exists so hiding the ACTIVE contributed tab still shows something.
      // Keyed on "anything was pruned" it also silently repaired an unrelated stale
      // `activeId` — a bucket drifted by a hand-edited or downgrade-written
      // localStorage — whenever some orphan happened to be pruned in the same pass.
      // Core answers a stale id with NO active tab, so focusing the last tab there is a
      // behaviour change for every strip, not just one holding a contributed tab.
      mock.descriptors = [demoTab]
      const live = renderHook(() => usePanelTabs('slot-prune', mock.descriptors))
      act(() => live.result.current.openPanelTab(demoTab))
      act(() => live.result.current.openView('files'))
      act(() => live.result.current.openView('logs'))
      // Focus the contributed tab, then remove its app: the pruned tab IS the active
      // one, so the fallback applies.
      act(() => live.result.current.setActive(demoTab.kind))
      expect(live.result.current.activeId).toBe(demoTab.kind)
      mock.descriptors = []
      const pruned = renderHook(() => usePanelTabs('slot-prune', mock.descriptors))
      expect(pruned.result.current.tabs.map(t => t.id)).toEqual(['files', 'logs'])
      expect(pruned.result.current.activeId).toBe('logs')

      // Now the other case: an orphan is still pruned, but the active id names a tab
      // that never existed. Focus must stay exactly where it was stored.
      act(() => pruned.result.current.setActive('file:/gone.md'))
      const stale = renderHook(() => usePanelTabs('slot-prune', mock.descriptors))
      // The orphan is still pruned (it is absent from the visible list)...
      expect(stale.result.current.tabs.map(t => t.id)).toEqual(['files', 'logs'])
      // ...yet focus stays exactly where it was stored.
      expect(stale.result.current.activeId).toBe('file:/gone.md')
      expect(stale.result.current.activeTab).toBeNull()
    })

    it('a reorder does not delete a hidden orphan from the stored bucket', () => {
      // The prune above hides an orphaned contributed tab rather than deleting it, so
      // re-enabling the app restores it. `setOrder` receives the VISIBLE list, so
      // writing it over the bucket would delete the orphan — making that contract hold
      // only until the user next dragged a tab.
      mock.descriptors = [demoTab]
      const first = renderHook(() => usePanelTabs('slot-a', mock.descriptors))
      act(() => first.result.current.openPanelTab(demoTab))
      act(() => first.result.current.openView('files'))
      act(() => first.result.current.openView('logs'))

      // The app goes away mid-session: its tab is hidden, the two views remain.
      mock.descriptors = []
      const hidden = renderHook(() => usePanelTabs('slot-a', mock.descriptors))
      expect(hidden.result.current.tabs.map(t => t.kind)).toEqual(['files', 'logs'])

      // Drag the two VISIBLE tabs into the other order.
      const visible = hidden.result.current.tabs
      act(() => hidden.result.current.setOrder([visible[1], visible[0]]))
      expect(hidden.result.current.tabs.map(t => t.kind)).toEqual(['logs', 'files'])

      // The app comes back: its tab must still be there.
      mock.descriptors = [demoTab]
      const restored = renderHook(() => usePanelTabs('slot-a', mock.descriptors))
      expect(restored.result.current.tabs.map(t => t.kind)).toContain(demoTab.kind)
    })
  })

  /* No per-chat cap: every request mints its own shell on the machine it
   * names, past the old cap of four. The gateway's ceiling is the only limit. */
  it.each([
    ['remote', { remoteSlot: 'chat-r' }],
    ['local', {}],
  ])('opens a fresh %s terminal on every request', (_name, ask) => {
    const { result } = renderHook(() => usePanelTabs('chat-r', mock.descriptors))
    const ids: string[] = []
    for (let i = 0; i < 6; i++) act(() => { ids.push(result.current.openTerminal(ask)) })
    expect(new Set(ids).size).toBe(6)
    expect(ids.every(Boolean)).toBe(true)
    const terms = result.current.tabs.filter(t => t.kind === 'terminal')
    expect(terms).toHaveLength(6)
    expect(terms.every(t => (t.remoteSlot ?? '') === ((ask as { remoteSlot?: string }).remoteSlot ?? ''))).toBe(true)
    expect(result.current.activeId).toBe(`terminal:${ids.at(-1)}`)
  })
})
