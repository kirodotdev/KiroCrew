import { forwardRef, useImperativeHandle, type ReactNode, type Ref } from 'react'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

import { createTestStore } from '../../test/helpers'
import { sseMcpAppRender } from '../../store/chatSlice'
import { sseDisconnected } from '../../store/dashboardSlice'
import { i18nT } from '../../i18n/t'
import type { PanelTab } from '../../hooks/usePanelTabs'
import { api } from '../../api/client'

/* ── The kept-mounted tab bodies, rendered from their own module with the viewers
 *    stubbed: the cases the panel specs do not reach through `SidePanel` (an MCP
 *    app tab, the turn-diff toolbar, the file rail's in-place navigation, a
 *    restored file whose read throws, a kind with no body). ── */

const rail = vi.hoisted(() => ({ navigated: 0 }))
const read = vi.hoisted(() => ({ fail: null as Error | null }))

vi.mock('../../components/McpAppFrame', () => ({
  default: ({ payload }: { payload: { tool_call_id: string } }) => <div data-testid="mcp-app-frame">{payload.tool_call_id}</div>,
}))
vi.mock('../../components/DiffPanel', () => ({
  default: ({ lineNumbers, sideBySide }: { lineNumbers: boolean; sideBySide: boolean }) => (
    <div data-testid="diff-panel" data-line-numbers={String(lineNumbers)} data-side-by-side={String(sideBySide)} />
  ),
}))
// The gateway's paged diff; its own reads and drawing are pinned in PagedFileDiff.test.tsx.
vi.mock('../../components/largeDiff/PagedFileDiff', () => ({
  default: (p: { path: string; slot?: string | null; initialBase?: string; options?: { diffStyle?: string; disableLineNumbers?: boolean } }) => (
    <div data-testid="paged-diff" data-path={p.path} data-slot={p.slot ?? ''} data-base={p.initialBase ?? ''}
      data-style={p.options?.diffStyle ?? ''} data-no-line-numbers={String(!!p.options?.disableLineNumbers)} />
  ),
}))
vi.mock('../../components/DetailPanel', () => ({
  default: ({ customHeader, children }: { customHeader: ReactNode; children: ReactNode }) => (
    <div data-testid="detail-panel">{customHeader}{children}</div>
  ),
}))
vi.mock('../../components/MarkdownPanel', () => ({
  default: forwardRef(function MockMarkdownPanel(
    { browserRail, onPopout, connecting }: { browserRail?: ReactNode; onPopout?: () => void; connecting?: boolean },
    ref: Ref<{ requestNavigate: (go: (stillClean?: () => boolean) => void) => void }>,
  ) {
    useImperativeHandle(ref, () => ({
      requestNavigate: (go) => { rail.navigated += 1; go(() => true) },
    }))
    return <div data-testid="markdown-panel" data-connecting={String(connecting)}>{browserRail}{onPopout && <button type="button" onClick={onPopout}>pop out</button>}</div>
  }),
}))
vi.mock('../../components/ArtifactPanel', () => ({
  default: forwardRef(function MockArtifactPanel({ connecting }: { connecting?: boolean }, _ref: Ref<unknown>) {
    return <div data-testid="artifact-panel" data-connecting={String(connecting)} />
  }),
}))
vi.mock('./FileBrowserRail', async (importOriginal) => ({
  ...(await importOriginal<typeof import('./FileBrowserRail')>()),
  default: ({ onFileOpen }: { onFileOpen: (abs: string, diff: boolean, opts?: { line?: number }) => void }) => (
    <button type="button" onClick={() => onFileOpen('/repo/b.ts', false, { line: 3 })}>rail row</button>
  ),
}))
vi.mock('../../utils/fileReadQuery', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../utils/fileReadQuery')>()),
  fetchFileRead: () => (read.fail ? Promise.reject(read.fail) : Promise.resolve({ ok: true, status: 200, text: 'x' })),
}))

import { McpAppTabBody, TabBody } from './SidePanelTabBodies'

const noop = () => {}

function bodyProps(tab: PanelTab, over: Partial<Parameters<typeof TabBody>[0]> = {}): Parameters<typeof TabBody>[0] {
  return {
    tab, active: true, slot: 's1', projectDir: '/repo',
    onClose: noop, onContentChange: noop, onDiskContent: noop, onDiffModeChange: noop,
    onRevealConsumed: noop, onPathChange: noop, onFileSave: async () => {},
    diffLineNumbers: false, setDiffLineNumbers: noop, diffSideBySide: false, setDiffSideBySide: noop,
    ...over,
  }
}

function renderWith(node: ReactNode, store = createTestStore()) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <Provider store={store}>{node}</Provider>
    </QueryClientProvider>,
  )
}

beforeEach(() => {
  localStorage.clear()
  rail.navigated = 0
  read.fail = null
})
afterEach(() => {
  cleanup()
})

describe('McpAppTabBody', () => {
  const tab: PanelTab = { id: 'app:tc-1', kind: 'app', title: 'Chart', appToolCallId: 'tc-1', slot: 's1' }

  it('says the render is gone when the slot no longer holds its payload', () => {
    renderWith(<McpAppTabBody tab={tab} slot="s1" />)
    expect(screen.getByText(i18nT('pages.chat.sidePanel.this_app_render_is_no_longer_available'))).toBeTruthy()
    expect(screen.queryByTestId('mcp-app-frame')).toBeNull()
  })

  it('runs only the render the tab was opened on', () => {
    const store = createTestStore()
    store.dispatch(sseMcpAppRender({ session_key: 's1', tool_call_id: 'tc-1', spool_id: 'first' } as Parameters<typeof sseMcpAppRender>[0]))
    renderWith(<McpAppTabBody tab={{ ...tab, appSpoolId: 'first' }} slot="s1" mayStart />, store)
    expect(screen.getByTestId('mcp-app-frame')).toBeTruthy()
    act(() => { store.dispatch(sseMcpAppRender({ session_key: 's1', tool_call_id: 'tc-1', spool_id: 'later' } as Parameters<typeof sseMcpAppRender>[0])) })
    expect(screen.queryByTestId('mcp-app-frame')).toBeNull()
  })

  it("mounts the frame for the payload stored under the tab's own slot", () => {
    const store = createTestStore()
    store.dispatch(sseMcpAppRender({
      session_key: 's1', tool_call_id: 'tc-1', server: 'srv', tool: 'chart', html: '<p></p>',
      csp: null, permissions: null, spool_id: 'sp-1',
    }))
    // The panel's active slot is another chat: the tab's own slot decides the payload.
    renderWith(<McpAppTabBody tab={tab} slot="s2" />, store)
    expect(screen.getByTestId('mcp-app-frame').textContent).toBe('tc-1')
  })
})

describe('TabBody', () => {
  it('renders the turn diff toolbar and routes each control', () => {
    const onFileOpen = vi.fn()
    const setDiffSideBySide = vi.fn()
    const setDiffLineNumbers = vi.fn()
    const tab: PanelTab = { id: 'diff:/repo/a.ts', kind: 'diff', title: 'a.ts - Diff', path: '/repo/a.ts', original: 'a\n', modified: 'a\nb\n' }
    renderWith(<TabBody {...bodyProps(tab, { onFileOpen, setDiffSideBySide, setDiffLineNumbers, diffSideBySide: true })} />)
    expect(screen.getByText('a.ts')).toBeTruthy()
    expect(screen.getByText('+1')).toBeTruthy()
    expect(screen.getByTestId('diff-panel').dataset.sideBySide).toBe('true')

    fireEvent.click(screen.getByText('a.ts'))
    fireEvent.click(screen.getByLabelText(i18nT('pages.chat.sidePanel.open_in_editor')))
    expect(onFileOpen.mock.calls).toEqual([['/repo/a.ts'], ['/repo/a.ts']])

    fireEvent.click(screen.getByLabelText(i18nT('pages.chat.sidePanel.switch_to_unified_view')))
    expect(setDiffSideBySide).toHaveBeenCalledTimes(1)
    expect((setDiffSideBySide.mock.calls[0][0] as (v: boolean) => boolean)(true)).toBe(false)

    fireEvent.click(screen.getByLabelText(i18nT('pages.chat.sidePanel.show_line_numbers')))
    expect(setDiffLineNumbers).toHaveBeenCalledTimes(1)
    expect((setDiffLineNumbers.mock.calls[0][0] as (v: boolean) => boolean)(false)).toBe(true)
  })

  it('names the turn-diff toolbar button by the file name on a Windows path, keeping the full path as the click target', () => {
    const onFileOpen = vi.fn()
    // The gateway on Windows reports a native path; a `/`-only split would show
    // the whole `C:\…` string where the file name belongs.
    const tab: PanelTab = { id: 'diff:C:\\proj\\src\\a.ts', kind: 'diff', title: 'a.ts - Diff', path: 'C:\\proj\\src\\a.ts', original: 'a\n', modified: 'a\nb\n' }
    renderWith(<TabBody {...bodyProps(tab, { onFileOpen })} />)
    const btn = screen.getByText('a.ts')
    expect(btn).toBeTruthy()
    fireEvent.click(btn)
    // The click still opens the whole path, not the bare name.
    expect(onFileOpen.mock.calls).toEqual([['C:\\proj\\src\\a.ts']])
  })

  it('keeps a POSIX name that contains a backslash whole in the turn-diff toolbar', () => {
    // On POSIX a backslash is a legal file-name character, so `we\ird.md` is ONE
    // name and must not be split on it.
    const tab: PanelTab = { id: 'diff:/tmp/we\\ird.md', kind: 'diff', title: 'we\\ird.md - Diff', path: '/tmp/we\\ird.md', original: 'a\n', modified: 'a\nb\n' }
    renderWith(<TabBody {...bodyProps(tab)} />)
    expect(screen.getByText('we\\ird.md')).toBeTruthy()
  })

  it("draws a diff tab of stored sides as the paged diff against its chat's snapshot, never as an empty pair", () => {
    const tab: PanelTab = { id: 'diff:/repo/big.ts', kind: 'diff', title: 'big.ts - Diff', path: '/repo/big.ts', snapshotSlot: 'chat-7' }
    renderWith(<TabBody {...bodyProps(tab, { diffSideBySide: true, diffLineNumbers: false })} />)
    const paged = screen.getByTestId('paged-diff')
    expect(paged.dataset).toMatchObject({ path: '/repo/big.ts', slot: 'chat-7', base: 'snapshot', style: 'split', noLineNumbers: 'true' })
    expect(screen.queryByTestId('diff-panel')).toBeNull()
  })

  it('renders nothing for a kind that has no kept-mounted body', () => {
    const tab: PanelTab = { id: 'changes', kind: 'changes', title: 'Changes' }
    const { container } = renderWith(<TabBody {...bodyProps(tab)} />)
    expect(container.innerHTML).toBe('')
  })

  it("re-targets the file tab in place from its rail, through the editor's dirty guard", () => {
    const onFileOpen = vi.fn()
    const tab: PanelTab = { id: 'file:/repo/a.ts', kind: 'file', title: 'a.ts', path: '/repo/a.ts', content: 'x', savedContent: 'x' }
    renderWith(<TabBody {...bodyProps(tab, { onFileOpen })} />)
    fireEvent.click(screen.getByText('rail row'))
    expect(rail.navigated).toBe(1)
    expect(onFileOpen).toHaveBeenCalledTimes(1)
    const [abs, opts] = onFileOpen.mock.calls[0]
    expect(abs).toBe('/repo/b.ts')
    expect(opts).toMatchObject({ diffMode: false, line: 3, replaceId: 'file:/repo/a.ts' })
    expect(opts.canReplace()).toBe(true)
  })

  it("offers a file tab's pop-out for its own chat or else the panel's, and none on a working-tree diff tab", () => {
    const open = vi.spyOn(window, 'open').mockImplementation(() => ({ focus: vi.fn(), closed: false }) as unknown as Window)
    onTestFinished(() => open.mockRestore())
    const file: PanelTab = { id: 'file:/repo/p.ts', kind: 'file', title: 'p.ts', path: '/repo/p.ts', content: 'x', slot: 'chat-9' }
    const { unmount } = renderWith(<TabBody {...bodyProps(file)} />)
    fireEvent.click(screen.getByText('pop out'))
    expect(open.mock.calls.map(c => c[0])).toEqual([`${window.location.origin}/popout/file?path=%2Frepo%2Fp.ts&sid=chat-9`])
    unmount()
    const bare = renderWith(<TabBody {...bodyProps({ ...file, slot: null })} />)
    fireEvent.click(screen.getByText('pop out'))
    expect(open.mock.calls[1][0]).toBe(`${window.location.origin}/popout/file?path=%2Frepo%2Fp.ts&sid=s1`)
    bare.unmount()
    const diff: PanelTab = { ...file, id: 'wtdiff:/repo/p.ts', kind: 'wtdiff' }
    renderWith(<TabBody {...bodyProps(diff)} />)
    expect(screen.queryByText('pop out')).toBeNull()
  })

  it("starts a folder tab's Back list fresh in another chat that has a tab with the same id", async () => {
    vi.spyOn(api, 'browseFiles').mockImplementation(async (p: string) => (
      { path: p, parent: p === '/repo/docs' ? '/repo' : '/', dirs: [], files: [] }
    ))
    onTestFinished(() => vi.restoreAllMocks())
    const tab: PanelTab = { id: 'folder:/repo/docs', kind: 'folder', title: 'docs', path: '/repo/docs' }
    // Same providers across both renders, so only the slot differs. No project dir keeps the listing.
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const store = createTestStore()
    const inChat = (slot: string) => (
      <QueryClientProvider client={client}>
        <Provider store={store}><TabBody {...bodyProps(tab, { slot, projectDir: undefined })} /></Provider>
      </QueryClientProvider>
    )
    const { rerender } = render(inChat('chat-a'))
    fireEvent.click(await screen.findByText(i18nT('pages.chat.folderPanel.parent_folder')))
    const backLabel = i18nT('pages.chat.folderPanel.back')
    expect(screen.getByRole('button', { name: backLabel })).toHaveAttribute('aria-disabled', 'false')

    rerender(inChat('chat-b'))
    expect(screen.getByRole('button', { name: backLabel })).toHaveAttribute('aria-disabled', 'true')
  })

  it("hands the page's first-socket phase to a file tab's and an artifact tab's comment submit (#53269)", () => {
    const store = createTestStore()
    const file: PanelTab = { id: 'file:/repo/a.md', kind: 'file', title: 'a.md', path: '/repo/a.md', content: 'x', savedContent: 'x' }
    const artifact: PanelTab = { id: 'artifact:r1', kind: 'artifact', title: 'Report', artifactSlug: 'r1', artifactKind: 'markdown' }
    renderWith(<><TabBody {...bodyProps(file, { connected: false })} /><TabBody {...bodyProps(artifact, { connected: false })} /></>, store)
    const phase = () => [screen.getByTestId('markdown-panel'), screen.getByTestId('artifact-panel')].map(p => p.dataset.connecting)
    expect(phase()).toEqual(['true', 'true'])
    act(() => { store.dispatch(sseDisconnected()) })
    expect(phase()).toEqual(['false', 'false'])
  })

  it('reports a restored file whose read throws, naming the file and the reason', async () => {
    read.fail = new Error('socket hang up')
    const tab: PanelTab = { id: 'file:/repo/c.ts', kind: 'file', title: 'c.ts', path: '/repo/c.ts' }
    renderWith(<TabBody {...bodyProps(tab)} />)
    const notice = await screen.findByTestId('file-tab-hydration-error')
    expect(notice.textContent).toContain('/repo/c.ts')
    expect(notice.textContent).toContain('socket hang up')
  })
})
