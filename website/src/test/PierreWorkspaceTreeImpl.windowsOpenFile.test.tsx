/**
 * One file, one tab, on a Windows gateway. A chat chip names a file in the
 * gateway's native spelling (`C:\p\src\a.ts`), the Files tree joins its native
 * root with `/` (`C:\p/src/a.ts`) and git prints `C:/p/src/a.ts`: the panel must
 * open ONE tab for the three, a save from any spelling must land on that tab,
 * and the tree must find the open file whatever its spelling.
 *
 * Tree conventions and fixtures: `PierreWorkspaceTreeImpl.test.tsx` and
 * `PierreWorkspaceTreeImplTestUtils.tsx`.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import { QueryClient } from '@tanstack/react-query'

vi.mock('@pierre/trees/react', async () => await import('./__mocks__/pierreTreesReact'))

vi.mock('../api/client', () => ({
  api: {
    projectTree: vi.fn(),
    projectGitStatus: vi.fn(),
    listApps: vi.fn(),
    invokeFileMenuItem: vi.fn(async () => ({})),
  },
}))
vi.mock('../api/apiTransport', () => ({
  apiTransport: { request: vi.fn(async () => new Response('{"ok":true}', { status: 200 })) },
}))
vi.mock('../components/AppIcon', () => ({ default: () => null }))
import { api } from '../api/client'
import { usePanelDocumentActions } from '../hooks/usePanelDocumentActions'
import { fileTabId, usePanelTabs, __resetPanelTabs } from '../hooks/usePanelTabs'
import { treeMock } from './__mocks__/pierreTreesReact'
import { mkTree, mkStatus, renderTree, waitForTree } from './PierreWorkspaceTreeImplTestUtils'

const WIN_ROOT = 'C:\\Users\\José Smith\\project'
const CHIP = `${WIN_ROOT}\\src\\a\\b.ts`
const TREE = `${WIN_ROOT}/src/a/b.ts`
const GIT = 'C:/Users/José Smith/project/src/a/b.ts'

beforeEach(() => {
  vi.resetAllMocks()
  __resetPanelTabs()
  treeMock.reset()
  vi.mocked(api.projectTree).mockResolvedValue(mkTree({ root: WIN_ROOT }))
  vi.mocked(api.projectGitStatus).mockResolvedValue(mkStatus([]))
})

type FileTab = { id: string; kind: string; path?: string; content?: string; savedContent?: string }
const fileTabs = (tabs: FileTab[]) => tabs.filter(t => t.kind === 'file')

function renderPanel() {
  return renderHook(() => {
    const tabs = usePanelTabs('slot-a', [])
    const docs = usePanelDocumentActions({
      tabsCtl: tabs,
      slotRef: { current: 'slot-a' },
      queryClient: new QueryClient(),
      showActionError: () => {},
    })
    return { tabs, docs }
  })
}

describe('one tab per file on a Windows gateway', () => {
  it('opens one tab for one file whatever separators its path is spelled with', () => {
    const { result } = renderHook(() => usePanelTabs('slot-a', []))
    act(() => result.current.openFile(CHIP, 'disk', 'slot-a'))
    act(() => result.current.openFile(TREE, 'disk', 'slot-a'))
    act(() => result.current.openFile(GIT, 'disk', 'slot-a'))

    const tabs = fileTabs(result.current.tabs)
    expect(tabs).toHaveLength(1)
    // The tab keeps the spelling it was opened with: the panel keys its unsent
    // comment drafts by `tab.path`.
    expect(tabs[0].path).toBe(CHIP)
  })

  it('opens one tab for a UNC file whatever separators its path is spelled with', () => {
    const { result } = renderHook(() => usePanelTabs('slot-a', []))
    act(() => result.current.openFile('\\\\srv\\share\\p\\a.ts', 'disk', 'slot-a'))
    act(() => result.current.openFile('\\\\srv\\share/p/a.ts', 'disk', 'slot-a'))
    act(() => result.current.openFile('//srv/share/p/a.ts', 'disk', 'slot-a'))

    expect(fileTabs(result.current.tabs)).toHaveLength(1)
  })

  it('keeps the unsaved edits of the open tab when the file is opened again in another spelling', () => {
    const { result } = renderHook(() => usePanelTabs('slot-a', []))
    act(() => result.current.openFile(CHIP, 'disk', 'slot-a'))
    const [tab] = fileTabs(result.current.tabs)
    act(() => result.current.patchTab(tab.id, { content: 'edited, not saved' }))
    act(() => result.current.openFile(TREE, 'disk', 'slot-a'))

    const tabs = fileTabs(result.current.tabs)
    expect(tabs).toHaveLength(1)
    expect(tabs[0].content).toBe('edited, not saved')
  })

  it('a save named by another spelling restamps the one open tab', async () => {
    const { result } = renderPanel()
    act(() => result.current.tabs.openFile(CHIP, 'disk', 'slot-a'))
    const [tab] = fileTabs(result.current.tabs.tabs)
    act(() => result.current.tabs.patchTab(tab.id, { content: 'edited' }))

    await act(() => result.current.docs.saveFile(GIT, 'edited'))

    const tabs = fileTabs(result.current.tabs.tabs)
    expect(tabs).toHaveLength(1)
    expect(tabs[0].id).toBe(tab.id)
    expect(tabs[0].savedContent).toBe('edited')
  })

  it('keeps POSIX names that differ only by a backslash apart', () => {
    const { result } = renderHook(() => usePanelTabs('slot-a', []))
    act(() => result.current.openFile('/srv/p/weird\\name.ts', 'a', 'slot-a'))
    act(() => result.current.openFile('/srv/p/weird/name.ts', 'b', 'slot-a'))

    expect(fileTabs(result.current.tabs)).toHaveLength(2)
  })

  it('selects the row of a file the host opened by its native backslash path', async () => {
    renderTree({ projectDir: WIN_ROOT, selectedPath: CHIP })
    await waitForTree()

    expect(treeMock.last().calls.select).toEqual(['src/a/b.ts'])
  })

  it('finds and reports the open file of a drive-root project', async () => {
    vi.mocked(api.projectTree).mockResolvedValue(mkTree({ root: 'D:\\' }))
    const onFileOpen = vi.fn()
    renderTree({ projectDir: 'D:\\', onFileOpen, selectedPath: 'D:\\README.md' })
    await waitForTree()

    expect(treeMock.last().calls.select).toEqual(['README.md'])
    act(() => { treeMock.last().simulateSelection('README.md') })
    expect(onFileOpen).not.toHaveBeenCalled()
    act(() => { treeMock.last().simulateSelection('src/a/b.ts') })
    expect(onFileOpen.mock.calls.map(([p]) => fileTabId(p as string))).toEqual([fileTabId('D:\\src\\a\\b.ts')])
  })

  it('does not re-report a click on the row of the file the host already has open', async () => {
    const onFileOpen = vi.fn()
    renderTree({ projectDir: WIN_ROOT, onFileOpen, selectedPath: `${WIN_ROOT}\\README.md` })
    await waitForTree()

    act(() => { treeMock.last().simulateSelection('README.md') })

    expect(onFileOpen).not.toHaveBeenCalled()
  })
})

describe('a strip stored with raw Windows file-tab ids', () => {
  it('comes back as one tab per file that later opens and saves reach', async () => {
    localStorage.setItem('mc-panel-tabs:slot-a', JSON.stringify({
      tabs: [
        { id: `file:${CHIP}`, kind: 'file', title: 'b.ts', path: CHIP, slot: 'slot-a' },
        { id: `file:${GIT}`, kind: 'file', title: 'b.ts', path: GIT, slot: 'slot-a' },
      ],
      activeId: `file:${CHIP}`,
      recent: [`file:${CHIP}`, `file:${GIT}`],
    }))
    vi.resetModules()
    const fresh = await import('../hooks/usePanelTabs')
    const { result, unmount } = renderHook(() => fresh.usePanelTabs('slot-a', []))
    try {
      const [tab, ...twins] = fileTabs(result.current.tabs)
      expect(twins).toHaveLength(0)
      expect(tab.id).toBe(fresh.fileTabId(TREE))
      expect(result.current.activeId).toBe(tab.id)

      act(() => result.current.openFile(TREE, 'disk', 'slot-a'))
      act(() => result.current.patchTab(fresh.fileTabId(CHIP), { savedContent: 'saved' }))

      const tabs = fileTabs(result.current.tabs)
      expect(tabs).toHaveLength(1)
      expect(tabs[0].savedContent).toBe('saved')
    } finally {
      unmount()
      fresh.__resetPanelTabs()
    }
  })
})
