/**
 * The side panel's activity views (Logs, Crew log, Changes, Context and the rest)
 * are fed the slot's sub-agent map, but only the Sub-agents view draws the text a
 * sub-agent streams. Every streamed sub-agent frame replaces that map, so a view
 * that selects it whole re-renders with its whole tab body on each frame while a
 * Bot's workers stream. A frame of streamed text must leave every other view
 * still; the Sub-agents view and an agent that ends still re-render it.
 */
import { useEffect } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, render, screen, waitFor } from '@testing-library/react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

import { createTestStore } from './helpers'
import { sseSubagentDone, sseSubagentSpawn } from '../store/chatSlice'
import { streamFlush } from '../store/streamFlush'

const viewerRenders = vi.fn()
vi.mock('../pages/chat/ActivityViewer', () => ({
  default: (props: Record<string, unknown>) => {
    viewerRenders(props.view)
    return <div data-testid="activity-viewer" />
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

import SidePanel from '../pages/chat/SidePanel'
import { __resetPanelTabs, usePanelTabs } from '../hooks/usePanelTabs'

const SLOT = 'slot-a'
const IDS = Array.from({ length: 8 }, (_, i) => `a${i}`)
const FRAMES = 60
let client: QueryClient

function Harness({ view }: { view: 'logs' | 'subagents' }) {
  const tabsCtl = usePanelTabs(SLOT)
  const openView = tabsCtl.openView
  useEffect(() => { openView(view) }, [openView, view])
  return <SidePanel tabsCtl={tabsCtl} slot={SLOT} projectDir="/repo" onFileOpen={vi.fn()} onFileSave={async () => {}} onClose={() => {}} />
}

async function streamThrough(view: 'logs' | 'subagents') {
  const store = createTestStore()
  for (const id of IDS) store.dispatch(sseSubagentSpawn({ slot: SLOT, id, task: `task ${id}`, agent: 'kirocrew-helper' }))
  render(
    <QueryClientProvider client={client}>
      <Provider store={store}>
        <Harness view={view} />
      </Provider>
    </QueryClientProvider>,
  )
  await screen.findByTestId('activity-viewer')
  // The panel's own reads (the summary flag and the rest) settle before any frame is counted.
  await waitFor(() => expect(client.isFetching()).toBe(0))
  const frame = (f: number) => act(() => {
    store.dispatch(streamFlush({
      slots: [],
      subagents: IDS.slice(0, 3).map(id => ({ id, slot: SLOT, text: `chunk ${f} ` })),
      recency: [],
    }))
  })
  // The first chunk also settles each streaming agent's `retrying` flag, which the views may draw.
  frame(0)
  const renders = () => viewerRenders.mock.calls.filter(([v]) => v === view).length
  const settled = renders()
  for (let f = 1; f <= FRAMES; f++) frame(f)
  const afterFrames = renders() - settled
  act(() => { store.dispatch(sseSubagentDone({ slot: SLOT, id: 'a0', elapsed: 3 })) })
  return { afterFrames, afterDone: renders() - settled - afterFrames }
}

describe('side panel activity views and streamed sub-agent text', () => {
  beforeEach(() => {
    localStorage.clear()
    __resetPanelTabs()
    viewerRenders.mockReset()
    client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} })
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date('2026-12-07T08:00:00Z'))
  })
  afterEach(() => {
    client.clear()
    vi.unstubAllGlobals()
    vi.useRealTimers()
  })

  it(`${FRAMES} frames of text from 3 of 8 running agents leave the Logs view still`, async () => {
    const { afterFrames, afterDone } = await streamThrough('logs')
    expect({ logsRendersAfterFrames: afterFrames }).toEqual({ logsRendersAfterFrames: 0 })
    // An agent that ends changes what the view reads, so it re-renders at once.
    expect(afterDone).toBeGreaterThan(0)
  })

  it('the Sub-agents view, which draws the streamed text, still follows every frame', async () => {
    const { afterFrames } = await streamThrough('subagents')
    expect(afterFrames).toBeGreaterThanOrEqual(FRAMES)
  })
})
