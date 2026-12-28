/**
 * The side panel draws its session's sub-agent map and tool log only in its
 * activity views, and two counts on its launcher. Both slices move on every
 * streamed sub-agent frame and tool row, so such a frame must not re-render the
 * panel, or a tab it shows that reads neither; an activity view still gets every
 * frame, and the launcher's counts still follow.
 */
import { Profiler, useEffect } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { act, render, screen } from '@testing-library/react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

import { createTestStore } from './helpers'
import chatReducer, { sseSubagentBatchChunks, sseSubagentDone, sseSubagentSpawn, sseToolActivity } from '../store/chatSlice'
import type { ViewKind } from '../hooks/usePanelTabs'

const seen = vi.hoisted(() => ({ dashboard: 0, viewer: 0, viewerSubagents: null as unknown, viewerToolLog: null as unknown }))
vi.mock('../pages/chat/ActivityViewer', () => ({
  default: (props: Record<string, unknown>) => {
    seen.viewer++
    seen.viewerSubagents = props.subagents
    seen.viewerToolLog = props.toolLog
    return <div data-testid="activity-viewer" />
  },
}))
vi.mock('../pages/chat/command-center/CommandCenterPanel', () => ({
  default: () => {
    seen.dashboard++
    return <div data-testid="dashboard-body" />
  },
}))
vi.mock('../pages/chat/FilesHomePanel', () => ({ default: () => null }))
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
vi.mock('../utils/terminalRegistry', () => ({
  useTerminalEnabled: () => false,
  useTerminalTitle: () => 'Terminal',
}))
vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => false }))
vi.mock('../components/sessionEnvironmentHooks', () => ({
  useSlotEnvironmentPlacement: () => ({ remote: null, error: null }),
}))

globalThis.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} } as never

import SidePanel from '../pages/chat/SidePanel'
import { NEW_MENU_LABEL_KEY } from '../pages/chat/SidePanelAddMenu'
import { PINNED_VIEWS, __resetPanelTabs, usePanelTabs } from '../hooks/usePanelTabs'
import { i18nT } from '../i18n/t'

const SLOT = 'slot-a'
const FRAMES = 20

// The launcher shows only while no tab is on the strip, so its test withholds the pinned views.
const PINNED_HIDDEN = new Set<ViewKind>(PINNED_VIEWS)
// The Dashboard tab body sits behind SidePanel's `lazyRetry` import of CommandCenterPanel.
const LAZY_TAB_TIMEOUT_MS = 5000

function Harness({ view }: { view?: ViewKind }) {
  const tabsCtl = usePanelTabs(SLOT)
  const openView = tabsCtl.openView
  useEffect(() => { if (view) openView(view) }, [openView, view])
  return <SidePanel tabsCtl={tabsCtl} slot={SLOT} projectDir="/repo" onFileOpen={vi.fn()} onFileSave={async () => {}} onClose={() => {}} hiddenViews={view ? undefined : PINNED_HIDDEN} />
}

function renderPanel(view?: ViewKind) {
  const store = createTestStore({ chat: { ...chatReducer(undefined, { type: '@@init' }), activeSlot: SLOT } } as never)
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  let commits = 0
  render(
    <QueryClientProvider client={queryClient}>
      <Provider store={store}>
        <Profiler id="side-panel" onRender={() => { commits++ }}>
          <Harness view={view} />
        </Profiler>
      </Provider>
    </QueryClientProvider>,
  )
  return { store, commits: () => commits }
}

const spawn = (store: ReturnType<typeof createTestStore>) => {
  act(() => { store.dispatch(sseSubagentSpawn({ slot: SLOT, id: 'agent-1', task: 'look around', agent: 'kirocrew' })) })
}
const textFrame = (store: ReturnType<typeof createTestStore>, f: number) => {
  act(() => { store.dispatch(sseSubagentBatchChunks({ chunks: [{ id: 'agent-1', slot: SLOT, text: `chunk ${f} ` }] })) })
}
const toolRow = (store: ReturnType<typeof createTestStore>, f: number) => {
  act(() => { store.dispatch(sseToolActivity({ slot: SLOT, tool: `Read f${f}.ts`, kind: 'read', purpose: '', input_preview: '', tool_call_id: `call-${f}` })) })
}

beforeEach(() => {
  localStorage.clear()
  __resetPanelTabs()
  seen.dashboard = 0
  seen.viewer = 0
  seen.viewerSubagents = null
  seen.viewerToolLog = null
})

describe('the side panel and its session\'s streamed frames', () => {
  it.each<[string, (store: ReturnType<typeof createTestStore>, f: number) => void]>([
    ['sub-agent text frames', textFrame],
    ['tool rows', toolRow],
  ])('%s re-render neither the panel nor its Dashboard tab', async (_name, frame) => {
    const { store, commits } = renderPanel('command-center')
    await screen.findByTestId('dashboard-body', undefined, { timeout: LAZY_TAB_TIMEOUT_MS })
    spawn(store)
    const c0 = commits()
    const d0 = seen.dashboard
    for (let f = 0; f < FRAMES; f++) frame(store, f)
    expect({ panelCommits: commits() - c0, dashboardRenders: seen.dashboard - d0 }).toEqual({ panelCommits: 0, dashboardRenders: 0 })
  })

  it('hands the Sub-agents view every frame of the store\'s map and tool log', async () => {
    const { store } = renderPanel('subagents')
    await screen.findByTestId('activity-viewer')
    spawn(store)
    for (let f = 0; f < FRAMES; f++) {
      textFrame(store, f)
      expect(seen.viewerSubagents).toBe(store.getState().chat.subagents)
    }
    toolRow(store, 0)
    expect(seen.viewerToolLog).toBe(store.getState().chat.toolLog)
  })

  it('keeps the launcher\'s running and calls counts', async () => {
    const { store } = renderPanel()
    await screen.findByText(i18nT(NEW_MENU_LABEL_KEY.subagents))
    expect(screen.queryByText('1 running')).toBeNull()
    spawn(store)
    act(() => { store.dispatch(sseSubagentBatchChunks({ chunks: [{ id: 'agent-1', slot: SLOT, text: 'working' }] })) })
    expect(screen.getByText('1 running')).toBeTruthy()
    toolRow(store, 1)
    toolRow(store, 2)
    expect(screen.getByText('2 calls')).toBeTruthy()
    act(() => { store.dispatch(sseSubagentDone({ slot: SLOT, id: 'agent-1', elapsed: 1 })) })
    expect(screen.queryByText('1 running')).toBeNull()
  })
})
