/**
 * Gap 8 (frontend): the side panel surfaces a Kiro Agent workflow that needs
 * the user — on the Workflows TAB CHIP and on the pick-a-panel GRID entry, both
 * of which previously carried no such signal.
 *
 * `useKasSidebarActivity` is mocked to return an attention summary, so the test
 * drives the badge decision directly without an engine probe / state read.
 */
import { describe, it, expect, vi, beforeEach, afterEach, onTestFinished } from 'vitest'
import { render, screen, act, waitFor } from '@testing-library/react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createTestStore } from './helpers'

vi.mock('../pages/chat/ActivityViewer', () => ({ default: () => null }))
vi.mock('../components/DiffPanel', () => ({ default: () => null }))
vi.mock('../components/DetailPanel', () => ({ default: () => null }))
vi.mock('../components/MarkdownPanel', () => ({ default: () => null }))
vi.mock('../components/ArtifactPanel', () => ({ default: () => null }))
vi.mock('../pages/chat/FolderPanel', () => ({ default: () => null }))
vi.mock('../components/WebPreviewPanel', () => ({ default: () => null }))
vi.mock('../components/McpAppFrame', () => ({ default: () => null }))
vi.mock('../components/CliPanel', () => ({
  default: () => null,
  disposeTerminalSession: vi.fn(),
  useDeleteTerminalSession: () => ({ mutate: vi.fn() }),
}))
vi.mock('../utils/terminalRegistry', () => ({
  useTerminalEnabled: () => false,
  useTerminalTitle: () => 'Terminal',
}))
vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => false }))

// The one thing under test: this chat's workflow needs a person.
vi.mock('../components/workflows/kas/useKasWorkflows', async (orig) => ({
  ...(await orig<typeof import('../components/workflows/kas/useKasWorkflows')>()),
  useKasSidebarActivity: vi.fn(() => ({ count: 1, name: 'My Run', phase: '', attention: true })),
  useKasChatHasRuns: vi.fn(() => false),
}))

globalThis.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} } as never

import SidePanel from '../pages/chat/SidePanel'
import { usePanelTabs, __resetPanelTabs } from '../hooks/usePanelTabs'
import { api } from '../api/client'
import { useKasChatHasRuns } from '../components/workflows/kas/useKasWorkflows'

let panelController: ReturnType<typeof usePanelTabs>

function Harness({ hiddenViews }: { hiddenViews?: ReadonlySet<string> }) {
  const tabsCtl = usePanelTabs('slot-a')
  panelController = tabsCtl
  return (
    <SidePanel
      tabsCtl={tabsCtl}
      slot="slot-a"
      hiddenViews={hiddenViews as never}
      onFileSave={async () => {}}
      onClose={() => {}}
    />
  )
}

function renderPanel(hiddenViews?: ReadonlySet<string>) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  return render(
    <QueryClientProvider client={queryClient}>
      <Provider store={createTestStore()}>
        <Harness hiddenViews={hiddenViews} />
      </Provider>
    </QueryClientProvider>,
  )
}

beforeEach(() => {
  localStorage.clear()
  __resetPanelTabs()
  // Back to the mock's own answer (no runs), so no test's answer reaches the next.
  vi.mocked(useKasChatHasRuns).mockReset()
  // Off, not failed: the launcher grid offers a view whose read failed.
  vi.spyOn(api, 'backgroundTasks').mockResolvedValue({ enabled: false } as never)
})
afterEach(() => vi.clearAllMocks())

describe('side panel — a workflow needs you (gap 8)', () => {
  it('badges the Workflows tab chip when a run needs attention', async () => {
    renderPanel()
    act(() => { panelController.openView('workflows') })
    expect(screen.getByTestId('side-tab-workflow-needs-you')).toBeTruthy()
    await act(async () => { await new Promise(r => setTimeout(r, 0)) })
  })

  it('puts the Workflows tab on the strip of a chat whose only runs are Kiro Workflows runs', async () => {
    // Given: a chat with no Crew-scripts run, read, and every view but Workflows withheld
    const crewRuns = vi.spyOn(api, 'workflowRuns').mockResolvedValue({ runs: [] } as never)
    onTestFinished(() => {
      crewRuns.mockRestore()
      vi.mocked(useKasChatHasRuns).mockReturnValue(false)
    })
    vi.mocked(useKasChatHasRuns).mockReturnValue(false)
    const allButWorkflows = new Set([
      'command-center', 'changes', 'issues', 'links', 'pins', 'files', 'artifacts',
      'subagents', 'logs', 'crewlog', 'context', 'side', 'browser', 'git', 'summary',
      'terminal', 'app',
    ])
    const { unmount } = renderPanel(allButWorkflows)
    await waitFor(() => expect(crewRuns).toHaveBeenCalled())
    expect(screen.queryByRole('tab', { name: /Workflows/ })).toBeNull()
    unmount()
    // When: the shared Kiro Workflows state holds a run of this chat
    vi.mocked(useKasChatHasRuns).mockReturnValue(true)
    renderPanel(allButWorkflows)
    // Then: the strip holds the Workflows tab, with the run's needs-you badge on its chip
    expect(await screen.findByRole('tab', { name: /Workflows/ })).toBeTruthy()
    expect(screen.getByTestId('side-tab-workflow-needs-you')).toBeTruthy()
    expect(vi.mocked(useKasChatHasRuns)).toHaveBeenCalledWith('slot-a')
  })

  it('badges the Workflows entry on the pick-a-panel grid', async () => {
    // Withhold every view EXCEPT Workflows, so the panel has no visible tab and
    // shows its empty-state launcher grid — while the Workflows entry itself
    // stays in the grid (it is not withheld).
    const allButWorkflows = [
      'command-center', 'changes', 'issues', 'links', 'pins', 'files', 'artifacts',
      'subagents', 'logs', 'crewlog', 'context', 'side', 'browser', 'git', 'summary',
      'terminal', 'app',
    ]
    renderPanel(new Set(allButWorkflows))
    expect(screen.getByTestId('side-grid-workflow-badge')).toBeTruthy()
    await act(async () => { await new Promise(r => setTimeout(r, 0)) })
  })
})
