/**
 * ActivityViewer — coverage for the interactive paths the existing
 * ActivityViewer.test.tsx / ActivityViewer.issues.test.tsx files render but
 * never drive: the subagent card's lazy disk loader, its approval and
 * cancel/collapse controls, the spawn-approval entry, the changed-file row's
 * keyboard and hover controls, and the panel-level batch actions
 * (retry-failed / dismiss-done / show-all) plus the workflows tab.
 *
 * Conventions follow ActivityViewer.test.tsx (locally-built Provider +
 * QueryClientProvider wrapper, an `api` module mock, a stubbed MarkdownPanel)
 * and ArtifactsPageCoverage.test.tsx (small fixture makers, `within` for
 * anything that appears more than once).
 */
import { describe, it, expect, vi, beforeEach, afterEach, onTestFinished } from 'vitest'
import { render, screen, fireEvent, waitFor, within, act } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter, useLocation } from 'react-router-dom'
import type { ReactNode } from 'react'

/** The coordinator request a pending fixture was raised for. */
const tgt = (id: string) => ({ origin: 'coordinator' as const, id, slot: 'chat-1', instance: `inst-${id}` })

vi.mock('../api/client', () => ({
  api: {
    spawnStatus: vi.fn().mockResolvedValue({ result: '' }),
    spawnDelete: vi.fn().mockResolvedValue({}),
    spawnRetry: vi.fn().mockResolvedValue({}),
    spawnList: vi.fn().mockResolvedValue({ agents: [] }),
    resolveApproval: vi.fn().mockResolvedValue({}),
    decideApproval: vi.fn().mockResolvedValue({}),
    approveChatSlot: vi.fn().mockResolvedValue({}),
    fileDiff: vi.fn().mockResolvedValue({ diff: '' }),
    artifacts: vi.fn().mockResolvedValue({ artifacts: [] }),
    createArtifact: vi.fn().mockResolvedValue({ slug: 'new-slug', version: 1 }),
    setArtifactPinned: vi.fn().mockResolvedValue({}),
    workflowRuns: vi.fn().mockResolvedValue({ runs: [] }),
  },
}))

// MarkdownPanel drags in Pierre; stub it with the same imperative handle the
// real panel exposes so the inline preview's guarded close still works.
vi.mock('../components/MarkdownPanel', async () => {
  const { forwardRef, useImperativeHandle } = await import('react')
  return {
    default: forwardRef<{ requestClose: () => void }, { filePath: string; content: string; onClose: () => void }>(
      ({ filePath, content, onClose }, ref) => {
        useImperativeHandle(ref, () => ({ requestClose: onClose }), [onClose])
        return <div data-testid="md-panel">{filePath}::{content}</div>
      },
    ),
  }
})

import ActivityViewer from '../pages/chat/ActivityViewer'
import { countDiffStats } from '../utils/diffLineCounts'
import { api } from '../api/client'
import { ApiError } from '../api/apiError'
import { createTestStore } from './helpers'
import { openActivityToTab, selectSubagent, selectSlotPendingSpawnApprovals, markSubagentApprovalGone, sseSubagentSpawn, setActiveSlot } from '../store/chatSlice'
import { __resetPanelTabs } from '../hooks/usePanelTabs'
import type { SubagentActivity, ToolActivity, Artifact } from '../types'
import type { ExtractedLink } from '../utils/extractChatLinks'
import { i18nT } from '../i18n/t'
import { consumeChatHandoff, setGatewayConnected } from '../utils/errorReport'

const SLOT = 'test-slot'

type Store = ReturnType<typeof createTestStore>

/** Wrapper mirroring ActivityViewer.test.tsx: real store, isolated query cache. */
function renderPanel(ui: React.ReactElement, store: Store = createTestStore()) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  function Wrapper({ children }: { children: ReactNode }) {
    return (
      <Provider store={store}>
        <QueryClientProvider client={qc}>
          <MemoryRouter>{children}</MemoryRouter>
        </QueryClientProvider>
      </Provider>
    )
  }
  return { store, ...render(ui, { wrapper: Wrapper }) }
}

const baseProps = {
  subagents: {} as Record<string, SubagentActivity>,
  toolLog: [] as ToolActivity[],
  open: true,
  onToggle: vi.fn(),
  slot: SLOT,
}

const mkAgent = (id: string, over: Partial<SubagentActivity> = {}): SubagentActivity => ({
  id,
  task: `task for ${id}`,
  agent: `ag-${id}`,
  status: 'done',
  streaming: '',
  lastTool: '',
  startedAt: 1_700_000_000_000,
  elapsed: 4,
  ...over,
})


const mkArtifact = (slug: string, over: Partial<Artifact> = {}): Artifact => ({
  slug,
  name: slug.replace(/-/g, ' '),
  kind: 'markdown',
  source: 'chat',
  description: '',
  tags: [],
  version: 1,
  created_at: '2026-08-01T00:00:00+00:00',
  updated_at: '2026-08-01T00:00:00+00:00',
  ...over,
})

const mkLink = (url: string, label: string, type: ExtractedLink['type'] = 'other'): ExtractedLink =>
  ({ url, label, type, msgIdx: 0 })

/** Store whose chat slice already tracks `agent` for SLOT, so the reducers the
 *  card dispatches into (markSubagentApproving / sseSubagentDone) have a record
 *  to mutate. Defaults are spread first: RTK REPLACES a slice with
 *  preloadedState rather than merging, so a partial would drop every other key
 *  and the reducers would then throw. */
function storeTracking(agent: SubagentActivity) {
  const d = createTestStore().getState()
  return createTestStore({
    chat: { ...d.chat, activeSlot: SLOT, subagents: { [agent.id]: agent } },
  })
}

/** A fetch stub that answers the two endpoints this component reaches for.
 *  The workflow-runs list goes through the api client now (so a non-OK
 *  response rejects), so the stub feeds `api.workflowRuns` the same `runs`. */
function stubFetch(opts: { runs?: unknown[]; fileText?: string; fileOk?: boolean } = {}) {
  const { runs = [], fileText = 'file body', fileOk = true } = opts
  vi.mocked(api.workflowRuns).mockResolvedValue({ runs } as Awaited<ReturnType<typeof api.workflowRuns>>)
  const impl = vi.fn().mockImplementation((input: RequestInfo | URL) => {
    const url = String(input)
    if (url.includes('/api/workflows/runs')) {
      return Promise.resolve({ ok: true, status: 200, json: async () => ({ runs }) })
    }
    return Promise.resolve({
      ok: fileOk,
      status: fileOk ? 200 : 500,
      text: async () => fileText,
      headers: { get: () => null },
      json: async () => ({}),
    })
  })
  global.fetch = impl as unknown as typeof fetch
  return impl
}

/** The done-card header carries the only aria-expanded in a subagent card. */
function cardHeader(container: HTMLElement) {
  const el = container.querySelector('[aria-expanded]')
  if (!el) throw new Error('no collapsible card header rendered')
  return el as HTMLElement
}

let prevFetch: typeof fetch

beforeEach(() => {
  prevFetch = global.fetch
  localStorage.clear()
  __resetPanelTabs()
  vi.clearAllMocks()
  vi.mocked(api.spawnStatus).mockResolvedValue({ result: 'the transcript' })
  vi.mocked(api.spawnDelete).mockResolvedValue({})
  vi.mocked(api.spawnRetry).mockResolvedValue({})
  vi.mocked(api.decideApproval).mockResolvedValue({})
  vi.mocked(api.fileDiff).mockResolvedValue({ diff: '' })
  vi.mocked(api.artifacts).mockResolvedValue({ artifacts: [] })
  stubFetch()
})

afterEach(() => { global.fetch = prevFetch })

/* ── Subagent card: lazy transcript loading ─────────────────────────────────*/

describe('ActivityViewer — subagent transcript loading', () => {
  const doneAgent = () => ({ s1: mkAgent('s1', { status: 'done' }) })

  it('loads a finished agent transcript from disk only when asked', async () => {
    const { container } = renderPanel(
      <ActivityViewer {...baseProps} view="subagents" subagents={doneAgent()} />,
    )
    // A finished card mounts collapsed, so nothing is fetched up front.
    expect(api.spawnStatus).not.toHaveBeenCalled()

    fireEvent.click(cardHeader(container))
    fireEvent.click(screen.getByRole('button', { name: 'Load output from disk' }))

    expect(await screen.findByText('the transcript')).toBeInTheDocument()
    expect(api.spawnStatus).toHaveBeenCalledWith('s1', expect.objectContaining({ signal: expect.anything() }))
  })

  it('leaves the steering note out of a transcript read from disk', async () => {
    vi.mocked(api.spawnStatus).mockResolvedValue({ result: 'All sorted.\n\n[STEERING steer-1a: I left it.]' })
    const { container } = renderPanel(
      <ActivityViewer {...baseProps} view="subagents" subagents={doneAgent()} />,
    )
    fireEvent.click(cardHeader(container))
    fireEvent.click(screen.getByRole('button', { name: 'Load output from disk' }))

    expect(await screen.findByText('All sorted.')).toBeInTheDocument()
    expect(container).not.toHaveTextContent('STEERING')
  })

  it('covers a credential that a steering note stood inside, in a transcript read from disk', async () => {
    vi.mocked(api.spawnStatus).mockResolvedValue({ result: 'Key: AKIAIOSF[STEERING steer-1a: ok]ODNN7EXAMPLE.' })
    const { container } = renderPanel(
      <ActivityViewer {...baseProps} view="subagents" subagents={doneAgent()} />,
    )
    fireEvent.click(cardHeader(container))
    fireEvent.click(screen.getByRole('button', { name: 'Load output from disk' }))

    expect(await screen.findByText('Key: [REDACTED].')).toBeInTheDocument()
  })

  it.each(['', '[STEERING steer-1a: I left it.]'])('says so rather than showing a blank body when the transcript says nothing: %s', async result => {
    vi.mocked(api.spawnStatus).mockResolvedValue({ result })
    const { container } = renderPanel(
      <ActivityViewer {...baseProps} view="subagents" subagents={doneAgent()} />,
    )
    fireEvent.click(cardHeader(container))
    fireEvent.click(screen.getByRole('button', { name: 'Load output from disk' }))

    expect(await screen.findByText('(no output)')).toBeInTheDocument()
  })

  it('leaves a failed transcript read retryable', async () => {
    vi.mocked(api.spawnStatus).mockRejectedValueOnce(new Error('gone'))
    const { container } = renderPanel(
      <ActivityViewer {...baseProps} view="subagents" subagents={doneAgent()} />,
    )
    fireEvent.click(cardHeader(container))
    fireEvent.click(screen.getByRole('button', { name: 'Load output from disk' }))

    // The failure is a notice with the agent hand-off; the retry is its own
    // button beside it, no longer folded into the error text.
    expect(await screen.findByRole('alert')).toHaveTextContent("Couldn't load the output")
    const retry = screen.getByRole('button', { name: 'Retry' })
    vi.mocked(api.spawnStatus).mockResolvedValue({ result: 'second time lucky' })
    fireEvent.click(retry)

    expect(await screen.findByText('second time lucky')).toBeInTheDocument()
  })

  it('expands and auto-loads the agent selected from a chip, then clears the selection', async () => {
    const store = createTestStore()
    store.dispatch(selectSubagent('s1'))
    renderPanel(
      <ActivityViewer {...baseProps} view="subagents" subagents={doneAgent()} />,
      store,
    )
    // Selection expands the card AND pulls the output without a button press.
    expect(await screen.findByText('the transcript')).toBeInTheDocument()
    // …then releases the selection so a later re-click re-triggers it.
    await waitFor(() => expect(store.getState().chat.selectedSubagentId).toBeNull(), { timeout: 2000 })
  })

  it.each([undefined, '[STEERING steer-1a: I left it.]'])('keeps a native card inline instead of offering a disk read it cannot serve: %s', result => {
    const { container } = renderPanel(
      <ActivityViewer
        {...baseProps}
        view="subagents"
        subagents={{ 'native:1': mkAgent('native:1', { status: 'done', result }) }}
      />,
    )
    fireEvent.click(cardHeader(container))
    expect(screen.getByText('(output shown in chat)')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Load output from disk' })).not.toBeInTheDocument()
  })

  it('offers no disk read on a card whose run never started', () => {
    const { container } = renderPanel(
      <ActivityViewer
        {...baseProps}
        view="subagents"
        subagents={{ s1: mkAgent('s1', { status: 'error', error: 'never started: waiting for memory (not enough memory freed up in time); retry once memory frees up' }) }}
      />,
    )
    fireEvent.click(cardHeader(container))
    expect(screen.getByText('(no output: it never started)')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Load output from disk' })).not.toBeInTheDocument()
    expect(api.spawnStatus).not.toHaveBeenCalled()
  })

  it('says a low-memory expiry never started and names the Retry failed control', () => {
    const { container } = renderPanel(
      <ActivityViewer
        {...baseProps}
        view="subagents"
        subagents={{ s1: mkAgent('s1', { status: 'error', error: 'never started: waiting for memory (not enough memory freed up in time); retry once memory frees up' }) }}
      />,
    )
    fireEvent.click(cardHeader(container))
    expect(screen.getByText('Never started')).toBeInTheDocument()
    expect(screen.queryByText('Error')).not.toBeInTheDocument()
    expect(screen.getByText('Not enough memory freed up in time; free up memory, then use “Retry failed”')).toBeInTheDocument()
    expect(screen.queryByText(/retry once memory frees up/)).not.toBeInTheDocument()
    // Still retryable: the control the notice names is the one that does it.
    expect(screen.getByText(/Retry failed \(1\)/)).toBeInTheDocument()
  })

  it('names the macOS pressure reason only for a run the pressure hold ended', () => {
    const { container } = renderPanel(
      <ActivityViewer
        {...baseProps}
        view="subagents"
        subagents={{ s1: mkAgent('s1', { status: 'error', error: 'never started: waiting for memory (macOS memory pressure did not ease in time); retry once it eases or a running agent finishes' }) }}
      />,
    )
    fireEvent.click(cardHeader(container))
    expect(screen.getByText('Never started')).toBeInTheDocument()
    expect(screen.getByText('macOS memory pressure did not ease in time; once it eases or a running agent finishes, use “Retry failed”')).toBeInTheDocument()
  })

  it('names the per-lane share, not memory, for a run the share held past the bound', () => {
    const { container } = renderPanel(
      <ActivityViewer
        {...baseProps}
        view="subagents"
        subagents={{ s1: mkAgent('s1', { status: 'error', error: 'never started: waiting for its turn (subagents in another lane kept waiting to start and this lane already ran its share); retry once a running agent finishes' }) }}
      />,
    )
    fireEvent.click(cardHeader(container))
    expect(screen.getByText('Never started')).toBeInTheDocument()
    expect(screen.queryByText('Error')).not.toBeInTheDocument()
    expect(screen.getByText('Waited too long for its turn: subagents in another lane kept waiting to start; once a running agent finishes, use “Retry failed”')).toBeInTheDocument()
    expect(screen.queryByText(/memory/)).not.toBeInTheDocument()
    expect(screen.getByText(/Retry failed \(1\)/)).toBeInTheDocument()
  })

  it('hands the agent the backend terminal, not the reworded notice', () => {
    const terminal = 'never started: waiting for memory (not enough memory freed up in time); retry once memory frees up'
    setGatewayConnected(true)
    const { container } = renderPanel(
      <ActivityViewer
        {...baseProps}
        view="subagents"
        subagents={{ s1: mkAgent('s1', { status: 'error', error: terminal }) }}
      />,
    )
    fireEvent.click(cardHeader(container))
    const notice = screen.getByText('Not enough memory freed up in time; free up memory, then use “Retry failed”').closest('[role="alert"]') as HTMLElement
    fireEvent.click(within(notice).getByRole('button', { name: /Ask the agent/ }))
    const prompt = consumeChatHandoff() ?? ''
    expect(prompt).toContain(`- Message: ${terminal}`)
    expect(prompt).not.toContain('then use “Retry failed”')
  })

  it('waits for output on a running agent instead of reading from disk', () => {
    renderPanel(
      <ActivityViewer
        {...baseProps}
        view="subagents"
        subagents={{ s1: mkAgent('s1', { status: 'running', lastTool: 'fs_read' }) }}
      />,
    )
    expect(screen.getByText('Waiting for output…')).toBeInTheDocument()
    expect(screen.getByText('fs_read')).toBeInTheDocument()
    expect(api.spawnStatus).not.toHaveBeenCalled()
  })
})

/* ── Subagent card: controls ────────────────────────────────────────────────*/

describe('ActivityViewer — subagent card controls', () => {
  it('approves a pending agent through the card', async () => {
    renderPanel(
      <ActivityViewer
        {...baseProps}
        view="subagents"
        subagents={{ p1: mkAgent('p1', { status: 'pending', approval_id: 'ap-1', approval_target: tgt('ap-1') }) }}
      />,
    )
    expect(screen.getByText('Pending Approval')).toBeInTheDocument()
    // Exact name: the card itself is a Clickable (role=button) whose accessible
    // name contains every label inside it, including this one.
    fireEvent.click(screen.getByRole('button', { name: 'Approve' }))

    await waitFor(() => expect(api.decideApproval).toHaveBeenCalledWith(tgt('ap-1'), 'approve'))
  })

  it('terminates the card locally when a pending agent is rejected', async () => {
    const pending = mkAgent('p1', { status: 'pending', approval_id: 'ap-1', approval_target: tgt('ap-1') })
    const { store } = renderPanel(
      <ActivityViewer {...baseProps} view="subagents" subagents={{ p1: pending }} />,
      storeTracking(pending),
    )
    fireEvent.click(screen.getByRole('button', { name: 'Reject' }))

    await waitFor(() => expect(api.decideApproval).toHaveBeenCalledWith(tgt('ap-1'), 'reject'))
    // A rejected spawn emits nothing further, so the card is finished locally.
    await waitFor(() => {
      expect(store.getState().chat.subagents.p1?.status).toBe('stopped')
    })
    expect(store.getState().chat.subagents.p1?.startRejected).toBe(true)
  })

  it('says a rejected start was rejected, with no output and no error notice', () => {
    const { container } = renderPanel(
      <ActivityViewer
        {...baseProps}
        view="subagents"
        subagents={{ p1: mkAgent('p1', { status: 'stopped', startRejected: true }) }}
      />,
    )
    expect(screen.getByText('Rejected')).toBeInTheDocument()
    // The slashed circle, not the stop sign of a run that was cut off.
    expect(container.querySelector('.lucide-ban')).not.toBeNull()
    expect(container.querySelector('.lucide-circle-stop')).toBeNull()
    fireEvent.click(cardHeader(container))
    // Open, or the missing output would prove nothing.
    expect(screen.getByText('Input')).toBeInTheDocument()
    expect(screen.queryByTestId('subagent-output-body')).not.toBeInTheDocument()
    expect(api.spawnStatus).not.toHaveBeenCalled()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('releases the approving flag when the approval call fails', async () => {
    vi.mocked(api.decideApproval).mockRejectedValue(new Error('nope'))
    const pending = mkAgent('p1', { status: 'pending', approval_id: 'ap-1', approval_target: tgt('ap-1') })
    const { store } = renderPanel(
      <ActivityViewer {...baseProps} view="subagents" subagents={{ p1: pending }} />,
      storeTracking(pending),
    )
    fireEvent.click(screen.getByRole('button', { name: 'Approve' }))

    await waitFor(() => expect(store.getState().chat.subagents.p1?.approving).toBe(false))
  })

  it('withdraws the buttons and names a terminal refusal (#11180)', async () => {
    // Duck-typed 404 (api/apiError.ts): the mocked client is not ApiError.
    vi.mocked(api.decideApproval).mockRejectedValue(Object.assign(new Error('not found or expired'), { status: 404 }))
    const pending = mkAgent('p1', { status: 'pending', approval_id: 'ap-1', approval_target: tgt('ap-1') })
    const { store, rerender } = renderPanel(
      <ActivityViewer {...baseProps} view="subagents" subagents={{ p1: pending }} />,
      storeTracking(pending),
    )
    fireEvent.click(screen.getByRole('button', { name: 'Approve' }))

    await waitFor(() => {
      expect(screen.queryByRole('button', { name: 'Approve' })).not.toBeInTheDocument()
    })
    expect(screen.queryByRole('button', { name: 'Reject' })).not.toBeInTheDocument()
    // Status, not an error: nothing the user did failed (#18203).
    const gone = i18nT('components.approvalCard.approval_no_longer_pending')
    expect(screen.getByText(gone).closest('[role]')).toHaveAttribute('role', 'status')
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    // This card sent the refused request, so it keeps reporting it once the
    // store carries the verdict too: the one surface that owns the sentence.
    await waitFor(() => expect(store.getState().chat.subagents.p1?.approvalGone).toBe('ap-1'))
    rerender(<ActivityViewer {...baseProps} view="subagents" subagents={{ p1: store.getState().chat.subagents.p1! }} />)
    expect(screen.getAllByText(gone)).toHaveLength(1)
    expect(screen.getByText(gone).closest('[role]')).toHaveAttribute('role', 'status')
  })

  it('a terminal refusal here withdraws the composer banner copy of the same approval', async () => {
    // The composer's spawn banner resolves the same id from the store, not
    // from this pane, so the verdict must land where that banner reads it.
    vi.mocked(api.decideApproval).mockRejectedValue(Object.assign(new Error('not found or expired'), { status: 404 }))
    const pending = mkAgent('p1', { status: 'pending', approval_id: 'ap-1', approval_target: tgt('ap-1') })
    const { store } = renderPanel(
      <ActivityViewer {...baseProps} view="subagents" subagents={{ p1: pending }} />,
      storeTracking(pending),
    )
    expect(selectSlotPendingSpawnApprovals(store.getState(), SLOT)).toHaveLength(1)
    fireEvent.click(screen.getByRole('button', { name: 'Approve' }))

    await waitFor(() => {
      expect(selectSlotPendingSpawnApprovals(store.getState(), SLOT)).toEqual([])
    })
    // The authoritative list is empty, so the unresolved card retires.
    await waitFor(() => expect(store.getState().chat.subagents.p1?.status).toBe('stopped'))
  })

  it('withholds the buttons for an approval the composer found gone', () => {
    const gone = mkAgent('p1', { status: 'pending', approval_id: 'ap-1', approvalGone: 'ap-1' })
    renderPanel(
      <ActivityViewer {...baseProps} view="subagents" subagents={{ p1: gone }} />,
      storeTracking(gone),
    )
    expect(screen.queryByRole('button', { name: 'Approve' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Reject' })).not.toBeInTheDocument()
    // Still open: whether it started. "No record" is reserved for a retired card.
    expect(screen.getByText('Checking whether it started…')).toBeInTheDocument()
    expect(screen.queryByText('No record')).not.toBeInTheDocument()
    // The composer that sent the refused request already said why; this card
    // repeats no red copy of it, only its neutral status.
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(screen.queryByText(i18nT('components.approvalCard.approval_no_longer_pending'))).not.toBeInTheDocument()
  })

  it('renders an absent reconciled approval as resolved without fake runtime output', () => {
    const retired = mkAgent('p1', {
      status: 'stopped', approval_id: 'ap-1', approvalGone: 'ap-1', approvalRetired: true,
    })
    renderPanel(
      <ActivityViewer {...baseProps} view="subagents" subagents={{ p1: retired }} />,
      storeTracking(retired),
    )
    // The inventory holds no row for it. That is all the card claims: an absent
    // row can also be a finished run the gateway no longer retains.
    expect(screen.getByText('No record')).toBeInTheDocument()
    expect(screen.queryByText('Never started')).not.toBeInTheDocument()
    expect(screen.queryByText('Pending Approval')).not.toBeInTheDocument()
    expect(screen.queryByText('Load output from disk')).not.toBeInTheDocument()
    expect(screen.queryByText('0s')).not.toBeInTheDocument()
    // Expanded too: a never-launched card shows no run usage either.
    fireEvent.click(screen.getByText('No record').closest('[aria-expanded]')!)
    expect(screen.queryByTestId('subagent-credit-usage')).not.toBeInTheDocument()
  })

  it('a terminal verdict from the store supersedes an older transient failure here', async () => {
    // First press fails transiently: the card keeps its buttons and says retry.
    vi.mocked(api.decideApproval).mockRejectedValue(new Error('boom'))
    const pending = mkAgent('p1', { status: 'pending', approval_id: 'ap-1', approval_target: tgt('ap-1') })
    const { store, rerender } = renderPanel(
      <ActivityViewer {...baseProps} view="subagents" subagents={{ p1: pending }} />,
      storeTracking(pending),
    )
    fireEvent.click(screen.getByRole('button', { name: 'Approve' }))
    const retry = i18nT('components.approvalCard.decision_not_recorded_error', { error: 'boom' })
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent(retry))

    // Then the composer finds the SAME approval gone and records it in the
    // store; SidePanel feeds the pane from that store (selectSlotSubagents).
    act(() => { store.dispatch(markSubagentApprovalGone({ id: 'p1', approval_id: 'ap-1' })) })
    const fromStore = store.getState().chat.subagents.p1!
    expect(fromStore.approvalGone).toBe('ap-1')
    rerender(<ActivityViewer {...baseProps} view="subagents" subagents={{ p1: fromStore }} />)

    expect(screen.queryByRole('button', { name: 'Approve' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Reject' })).not.toBeInTheDocument()
    // Its retry advice is false now, and the refusal is the composer's to
    // report: the card drops the stale notice and adds no copy of its own.
    expect(screen.queryByText(retry)).not.toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(screen.getByText('Checking whether it started…')).toBeInTheDocument()
  })

  it('keeps re-reading liveness while the progress bar is hidden, and reports a failed read', async () => {
    // With this tab open SubagentProgressBar is unmounted, so its 30s
    // reconciliation cannot settle a gone approval; the card must, and a
    // failed inventory read must not leave the composer silently busy.
    // Restored by onTestFinished, not a finally: this section awaits waitFor,
    // and a test that times out never reaches its finally, which would leave
    // every later test in the file on the fake clock.
    vi.useFakeTimers({ shouldAdvanceTime: true })
    onTestFinished(() => { vi.useRealTimers() })
    vi.mocked(api.decideApproval).mockRejectedValue(Object.assign(new Error('not found or expired'), { status: 404 }))
    vi.mocked(api.spawnList).mockResolvedValue({ agents: [] })
    vi.mocked(api.spawnList).mockRejectedValueOnce(new Error('offline'))
    const pending = mkAgent('p1', { status: 'pending', approval_id: 'ap-1', approval_target: tgt('ap-1') })
    const { store, rerender } = renderPanel(
      <ActivityViewer {...baseProps} view="subagents" subagents={{ p1: pending }} />,
      storeTracking(pending),
    )
    fireEvent.click(screen.getByRole('button', { name: 'Approve' }))
    await waitFor(() => expect(store.getState().chat.subagents.p1?.approvalGone).toBe('ap-1'))
    rerender(<ActivityViewer {...baseProps} view="subagents" subagents={{ p1: store.getState().chat.subagents.p1! }} />)

    const failed = i18nT('pages.chat.subagentProgressBar.liveness_check_failed')
    await waitFor(() => expect(screen.getByText(failed)).toBeInTheDocument())
    expect(store.getState().chat.subagents.p1?.status).toBe('pending')

    await act(async () => { await vi.advanceTimersByTimeAsync(30_000) })
    await waitFor(() => expect(store.getState().chat.subagents.p1?.status).toBe('stopped'))
    rerender(<ActivityViewer {...baseProps} view="subagents" subagents={{ p1: store.getState().chat.subagents.p1! }} />)
    expect(screen.queryByText(failed)).not.toBeInTheDocument()
  })

  it('re-offers the buttons when the pane gets a NEW approval id (#11180)', async () => {
    // Duck-typed 404 (api/apiError.ts): the mocked client is not ApiError.
    vi.mocked(api.decideApproval).mockRejectedValue(Object.assign(new Error('not found or expired'), { status: 404 }))
    const pending = mkAgent('p1', { status: 'pending', approval_id: 'ap-1', approval_target: tgt('ap-1') })
    const { rerender } = renderPanel(
      <ActivityViewer {...baseProps} view="subagents" subagents={{ p1: pending }} />,
      storeTracking(pending),
    )
    fireEvent.click(screen.getByRole('button', { name: 'Approve' }))
    await waitFor(() => {
      expect(screen.queryByRole('button', { name: 'Approve' })).not.toBeInTheDocument()
    })

    // Same sub-agent id, so the pane stays mounted and keeps its state; the
    // backend has issued it a fresh approval, which IS decidable.
    rerender(
      <ActivityViewer
        {...baseProps}
        view="subagents"
        subagents={{ p1: { ...pending, approval_id: 'ap-2', approval_target: tgt('ap-2') } }}
      />,
    )
    expect(screen.getByRole('button', { name: 'Approve' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Reject' })).toBeInTheDocument()
  })

  it('re-offers the buttons when a replacement request reuses the same approval id', async () => {
    // Duck-typed 404 (api/apiError.ts): the mocked client is not ApiError.
    vi.mocked(api.decideApproval).mockRejectedValue(Object.assign(new Error('not found or expired'), { status: 404 }))
    const pending = mkAgent('p1', { status: 'pending', approval_id: 'ap-1', approval_target: tgt('ap-1') })
    const { rerender } = renderPanel(
      <ActivityViewer {...baseProps} view="subagents" subagents={{ p1: pending }} />,
      storeTracking(pending),
    )
    fireEvent.click(screen.getByRole('button', { name: 'Approve' }))
    await waitFor(() => {
      expect(screen.queryByRole('button', { name: 'Approve' })).not.toBeInTheDocument()
    })
    // Request A was refused; request B reuses its recurring id with a new instance.
    rerender(
      <ActivityViewer
        {...baseProps}
        view="subagents"
        subagents={{ p1: { ...pending, approval_target: { ...tgt('ap-1'), instance: 'inst-replacement' } } }}
      />,
    )
    expect(screen.getByRole('button', { name: 'Approve' })).toBeInTheDocument()
  })

  it('does nothing for a pending agent with no approval id', () => {
    renderPanel(
      <ActivityViewer
        {...baseProps}
        view="subagents"
        subagents={{ p1: mkAgent('p1', { status: 'pending' }) }}
      />,
    )
    fireEvent.click(screen.getByRole('button', { name: 'Approve' }))
    expect(api.decideApproval).not.toHaveBeenCalled()
  })

  it('collapses a finished card from the keyboard, ignoring other keys', () => {
    const { container } = renderPanel(
      <ActivityViewer {...baseProps} view="subagents" subagents={{ s1: mkAgent('s1') }} />,
    )
    const header = cardHeader(container)
    expect(header).toHaveAttribute('aria-expanded', 'false')

    fireEvent.keyDown(header, { key: 'Enter' })
    expect(header).toHaveAttribute('aria-expanded', 'true')

    fireEvent.keyDown(header, { key: ' ' })
    expect(header).toHaveAttribute('aria-expanded', 'false')

    fireEvent.keyDown(header, { key: 'a' })
    expect(header).toHaveAttribute('aria-expanded', 'false')
  })

  it('auto-collapses a card that finishes while it is open', async () => {
    const { container, rerender } = renderPanel(
      <ActivityViewer
        {...baseProps}
        view="subagents"
        subagents={{ s1: mkAgent('s1', { status: 'running', streaming: 'working' }) }}
      />,
    )
    // Running cards have no collapse control at all.
    expect(container.querySelector('[aria-expanded]')).toBeNull()

    rerender(
      <ActivityViewer
        {...baseProps}
        view="subagents"
        subagents={{ s1: mkAgent('s1', { status: 'done', streaming: 'working' }) }}
      />,
    )
    expect(cardHeader(container)).toHaveAttribute('aria-expanded', 'true')
    await waitFor(
      () => expect(cardHeader(container)).toHaveAttribute('aria-expanded', 'false'),
      { timeout: 4000 },
    )
  })

  it('unfolds a card whose agent works again, and folds it at the next end', () => {
    vi.useFakeTimers()
    try {
      const panel = (status: SubagentActivity['status'], streaming = '') => (
        <ActivityViewer {...baseProps} view="subagents" subagents={{ s1: mkAgent('s1', { status, streaming }) }} />
      )
      const { container, rerender } = renderPanel(panel('done'))
      expect(cardHeader(container)).toHaveAttribute('aria-expanded', 'false')

      // A running card has no control to unfold it.
      rerender(panel('running', 'second run'))
      expect(screen.getByTestId('subagent-output-body')).toHaveTextContent('second run')

      rerender(panel('done'))
      expect(cardHeader(container)).toHaveAttribute('aria-expanded', 'true')
      act(() => { vi.advanceTimersByTime(2000) })
      expect(cardHeader(container)).toHaveAttribute('aria-expanded', 'false')
    } finally {
      vi.useRealTimers()
    }
  })

  it('cancels a running agent without selecting the card', () => {
    renderPanel(
      <ActivityViewer
        {...baseProps}
        view="subagents"
        subagents={{ s1: mkAgent('s1', { status: 'running', streaming: 'x' }) }}
      />,
    )
    fireEvent.click(screen.getByTestId('subagent-cancel-btn'))
    expect(api.spawnDelete).toHaveBeenCalledWith('s1')
  })

  it('stops following the output once the user scrolls up, and resumes at the bottom', () => {
    const props = (streaming: string) => (
      <ActivityViewer
        {...baseProps}
        view="subagents"
        subagents={{ s1: mkAgent('s1', { status: 'running', streaming }) }}
      />
    )
    const { rerender } = renderPanel(props('line one'))
    const body = screen.getByTestId('subagent-output-body')
    // jsdom reports zero metrics, so give the body a real scrollable geometry.
    Object.defineProperty(body, 'clientHeight', { configurable: true, value: 100 })
    Object.defineProperty(body, 'scrollHeight', { configurable: true, value: 500 })

    body.scrollTop = 0
    fireEvent.scroll(body)
    rerender(props('line one\nline two'))
    expect(body.scrollTop).toBe(0)

    body.scrollTop = 490
    fireEvent.scroll(body)
    rerender(props('line one\nline two\nline three'))
    expect(body.scrollTop).toBe(500)
  })

  it('selects the card when its body is clicked', () => {
    const { container } = renderPanel(
      <ActivityViewer
        {...baseProps}
        view="subagents"
        subagents={{ s1: mkAgent('s1', { status: 'running', streaming: 'x' }) }}
      />,
    )
    const card = container.querySelector('[role="button"].bg-card') as HTMLElement
    expect(card).toBeTruthy()
    fireEvent.click(card)
    // No observable side effect beyond the card surviving the click; the
    // panel's own selection index is internal.
    expect(screen.getByText('Running')).toBeInTheDocument()
  })

  it('labels a cancelled error differently from a plain failure', () => {
    renderPanel(
      <ActivityViewer
        {...baseProps}
        view="subagents"
        subagents={{
          e1: mkAgent('e1', { status: 'error', error: 'Cancelled by user' }),
          e2: mkAgent('e2', { status: 'stopped' }),
        }}
      />,
    )
    expect(screen.getByText('Cancelled')).toBeInTheDocument()
    expect(screen.getByText('Stopped')).toBeInTheDocument()
  })

  it('shows the failure and the last tool on an expanded error card', () => {
    const { container } = renderPanel(
      <ActivityViewer
        {...baseProps}
        view="subagents"
        subagents={{ e1: mkAgent('e1', { status: 'error', error: 'boom', lastTool: 'bash', result: 'trace' }) }}
      />,
    )
    fireEvent.click(cardHeader(container))
    expect(screen.getByText('boom')).toBeInTheDocument()
    expect(screen.getByText(/Last tool:\s*bash/)).toBeInTheDocument()
  })
})

/* ── Spawn approval entries ─────────────────────────────────────────────────*/

describe('ActivityViewer — spawn approval entries', () => {
  const pending: ToolActivity = {
    type: 'approval',
    text: 'Running: git push origin feature',
    ts: 1_700_000_000_000,
    approval_id: 'ap-9',
    approval_target: tgt('ap-9'),
    approval_type: 'spawn',
  }

  it('renders a pending spawn approval with its time and resolves it', async () => {
    renderPanel(<ActivityViewer {...baseProps} view="subagents" toolLog={[pending]} />)

    expect(screen.getByText('Approval Needed')).toBeInTheDocument()
    expect(screen.getByText('Running: git push origin feature')).toBeInTheDocument()
    expect(screen.getByText(/\d\d:\d\d:\d\d/)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /Approve/ }))

    await waitFor(() => expect(api.decideApproval).toHaveBeenCalledWith(tgt('ap-9'), 'approve'))
    expect(await screen.findByText('Approved')).toBeInTheDocument()
  })

  it('records a rejection as the decision on the entry', async () => {
    renderPanel(<ActivityViewer {...baseProps} view="subagents" toolLog={[pending]} />)
    fireEvent.click(screen.getByRole('button', { name: /Reject/ }))

    await waitFor(() => expect(api.decideApproval).toHaveBeenCalledWith(tgt('ap-9'), 'reject'))
    expect(await screen.findByText('Rejected')).toBeInTheDocument()
  })

  it('restores the buttons when resolving the approval fails', async () => {
    vi.mocked(api.decideApproval).mockRejectedValue(new Error('offline'))
    renderPanel(<ActivityViewer {...baseProps} view="subagents" toolLog={[pending]} />)
    fireEvent.click(screen.getByRole('button', { name: /Approve/ }))

    await waitFor(() => expect(screen.getByText('Approval Needed')).toBeInTheDocument())
    expect(screen.getByRole('button', { name: /Reject/ })).toBeInTheDocument()
  })

  it('withdraws the buttons and names a terminal refusal (#11180)', async () => {
    // Duck-typed 404 (api/apiError.ts): the mocked client is not ApiError.
    vi.mocked(api.decideApproval).mockRejectedValue(Object.assign(new Error('not found or expired'), { status: 404 }))
    renderPanel(<ActivityViewer {...baseProps} view="subagents" toolLog={[pending]} />)
    fireEvent.click(screen.getByRole('button', { name: /Approve/ }))

    await waitFor(() => {
      expect(screen.queryByRole('button', { name: /Approve/ })).not.toBeInTheDocument()
    })
    expect(screen.queryByRole('button', { name: /Reject/ })).not.toBeInTheDocument()
    // The gone approval is status, not an error (#18203): the refusal sentence
    // renders under the header, so the header's "No longer pending" says why
    // on screen, not only to assistive tech.
    expect(screen.getByText(i18nT('components.approvalCard.approval_no_longer_pending')).closest('[role]')).toHaveAttribute('role', 'status')
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(screen.queryByText(i18nT('pages.chat.activityViewer.approval_needed'))).not.toBeInTheDocument()
    expect(screen.getByText(i18nT('pages.chat.activityViewer.no_longer_pending'))).toBeInTheDocument()
    expect(screen.queryByText(i18nT('pages.chat.activityViewer.resolved'))).not.toBeInTheDocument()
  })

  it('offers only Approve / Reject and never reports a trust grant (#5400)', async () => {
    renderPanel(<ActivityViewer {...baseProps} view="subagents" toolLog={[pending]} />)

    // Spawn approvals resolve through the one-shot resolveApproval endpoint,
    // which has no trust verb — offering trust tiers here would overstate the
    // grant, because the next identical call prompts again (#5400).
    const actionButtons = screen.getAllByRole('button', { name: /Approve|Reject|Trust/ })
    expect(actionButtons.map(b => b.textContent)).toEqual([expect.stringContaining('Approve'), expect.stringContaining('Reject')])
    expect(screen.queryByText('Trust')).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /Approve/ }))
    await waitFor(() => expect(api.decideApproval).toHaveBeenCalledWith(tgt('ap-9'), 'approve'))
    expect(await screen.findByText('Approved')).toBeInTheDocument()
    expect(screen.queryByText(/Trusted/)).not.toBeInTheDocument()
  })

  it('shows an already-resolved approval with no actions left', () => {
    renderPanel(
      <ActivityViewer
        {...baseProps}
        view="subagents"
        toolLog={[{ ...pending, type: 'approval_resolved' }]}
      />,
    )
    expect(screen.getByText('Resolved')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Approve/ })).not.toBeInTheDocument()
  })

  it('ignores chat approvals and reasoning entries in the subagents tab', () => {
    renderPanel(
      <ActivityViewer
        {...baseProps}
        view="subagents"
        toolLog={[
          { type: 'reasoning', text: 'thinking out loud', ts: 1 },
          { type: 'approval', text: 'chat question', ts: 2, approval_type: 'chat', approval_id: 'c1' },
        ]}
      />,
    )
    expect(screen.queryByText('Approval Needed')).not.toBeInTheDocument()
    expect(screen.getByText('No subagents running')).toBeInTheDocument()
  })
})

/* ── Changed-file rows ──────────────────────────────────────────────────────*/

describe('ActivityViewer — changed-file rows', () => {
  it('counts added and removed lines, ignoring diff headers', () => {
    expect(countDiffStats('--- a\n+++ b\n@@ -1 +1 @@\n+one\n+two\n-old')).toEqual({ added: 2, removed: 1 })
    expect(countDiffStats('')).toEqual({ added: 0, removed: 0 })
    expect(countDiffStats(' context only')).toEqual({ added: 0, removed: 0 })
  })





})

/* ── Resource rows ──────────────────────────────────────────────────────────*/

describe('ActivityViewer — resource rows', () => {
  it('falls back to the raw string when a link is not a parseable URL', () => {
    renderPanel(
      <ActivityViewer
        {...baseProps}
        view="links"
        navLinks={[mkLink('not a url at all', 'Broken reference')]}
      />,
    )
    const row = screen.getByTitle('not a url at all')
    expect(within(row).getByText('Broken reference')).toBeInTheDocument()
    expect(within(row).getByText('not a url at all')).toBeInTheDocument()
    expect(within(row).getByText('Link')).toBeInTheDocument()
  })

  it('encodes the link type as a screen-reader label per row', () => {
    renderPanel(
      <ActivityViewer
        {...baseProps}
        view="links"
        navLinks={[
          mkLink('https://github.com/o/r/pull/1', 'PR one', 'cr'),
          mkLink('https://github.com/o/r/issues/2', 'Issue two', 'issue'),
        ]}
      />,
    )
    expect(within(screen.getByTitle('https://github.com/o/r/pull/1')).getByText('PR')).toBeInTheDocument()
    expect(within(screen.getByTitle('https://github.com/o/r/issues/2')).getByText('Issue')).toBeInTheDocument()
    // The host is the dimmed subtitle on both rows.
    expect(screen.getAllByText('github.com')).toHaveLength(2)
  })

  it('clears an active link search from the inline control', () => {
    renderPanel(
      <ActivityViewer
        {...baseProps}
        view="links"
        navLinks={['a', 'b', 'c', 'd', 'e', 'f'].map(n => ({
          url: `https://example.com/${n}`, type: 'other' as const, label: `${n} link`, msgIdx: 0,
        }))}
      />,
    )
    const box = screen.getByLabelText('Search by label or URL…') as HTMLInputElement
    fireEvent.change(box, { target: { value: 'c link' } })
    expect(screen.queryByTitle('https://example.com/a')).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Clear' }))
    expect(box.value).toBe('')
    expect(screen.getByTitle('https://example.com/a')).toBeInTheDocument()
  })
})

/* ── Panel-level behaviour ──────────────────────────────────────────────────*/

describe('ActivityViewer — panel behaviour', () => {
  it('renders nothing at all while collapsed', () => {
    renderPanel(<ActivityViewer {...baseProps} open={false} view="subagents" />)
    expect(screen.queryByRole('region', { name: 'Activity' })).not.toBeInTheDocument()
    expect(global.fetch).not.toHaveBeenCalled()
  })

  it('leaves keys other than Escape to the focused control', () => {
    const onToggle = vi.fn()
    renderPanel(<ActivityViewer {...baseProps} view="subagents" onToggle={onToggle} />)
    const region = screen.getByRole('region', { name: 'Activity' })
    fireEvent.keyDown(region, { key: 'ArrowDown' })
    expect(onToggle).not.toHaveBeenCalled()
    fireEvent.keyDown(region, { key: 'Escape' })
    expect(onToggle).toHaveBeenCalledTimes(1)
  })

  it('sorts agents needing attention above the finished pile', () => {
    const { container } = renderPanel(
      <ActivityViewer
        {...baseProps}
        view="subagents"
        subagents={{
          done: mkAgent('done', { status: 'done', agent: 'six-done' }),
          stopped: mkAgent('stopped', { status: 'stopped', agent: 'five-stopped' }),
          running: mkAgent('running', { status: 'running', agent: 'four-running' }),
          pending: mkAgent('pending', { status: 'pending', agent: 'three-pending' }),
          stalled: mkAgent('stalled', { status: 'running', stalled: true, agent: 'two-stalled' }),
          retrying: mkAgent('retrying', { status: 'running', retrying: true, agent: 'one-retrying' }),
          failed: mkAgent('failed', { status: 'error', agent: 'zero-error' }),
        }}
      />,
    )
    const order = [...container.querySelectorAll('code')].map(c => c.textContent)
    expect(order).toEqual([
      'zero-error', 'one-retrying', 'two-stalled', 'three-pending',
      'four-running', 'five-stopped', 'six-done',
    ])
  })

  it('retries every failed agent from one control', async () => {
    renderPanel(
      <ActivityViewer
        {...baseProps}
        view="subagents"
        subagents={{
          e1: mkAgent('e1', { status: 'error' }),
          e2: mkAgent('e2', { status: 'error' }),
          // Native cards have no manager record, so they are not retryable.
          'native:x': mkAgent('native:x', { status: 'error' }),
        }}
      />,
    )
    const btn = screen.getByTestId('retry-failed-btn')
    expect(btn).toHaveTextContent('Retry failed (2)')
    fireEvent.click(btn)

    await waitFor(() => expect(api.spawnRetry).toHaveBeenCalledTimes(2))
    await waitFor(() => expect(screen.getByTestId('retry-failed-btn')).not.toBeDisabled())
  })

  /** The gateway's refusal to retry a run that already has a successor. */
  const superseded = () =>
    new ApiError(409, 'already picked up', JSON.stringify({ error: 'run e1 was retried as run b1', code: 'retry_superseded' }))

  /** Click Retry failed and wait until the batch has settled: the button is
   *  re-enabled only after the settled results were counted. */
  async function clickRetryAndSettle(calls: number) {
    fireEvent.click(screen.getByTestId('retry-failed-btn'))
    await waitFor(() => expect(api.spawnRetry).toHaveBeenCalledTimes(calls))
    await waitFor(() => expect(screen.getByTestId('retry-failed-btn')).not.toBeDisabled())
  }

  it('shows no error when every retry was refused as already superseded', async () => {
    vi.mocked(api.spawnRetry).mockImplementation(() => Promise.reject(superseded()))
    renderPanel(
      <ActivityViewer
        {...baseProps}
        view="subagents"
        subagents={{ e1: mkAgent('e1', { status: 'error' }), e2: mkAgent('e2', { status: 'error' }) }}
      />,
    )
    await clickRetryAndSettle(2)
    expect(screen.queryByText(/Couldn.t retry/)).not.toBeInTheDocument()
  })

  it('counts only the genuine failures in a mixed retry batch', async () => {
    vi.mocked(api.spawnRetry).mockImplementation((id: string) =>
      Promise.reject(id === 'e1' ? superseded() : new ApiError(500, 'boom', JSON.stringify({ error: 'boom' }))))
    renderPanel(
      <ActivityViewer
        {...baseProps}
        view="subagents"
        subagents={{ e1: mkAgent('e1', { status: 'error' }), e2: mkAgent('e2', { status: 'error' }) }}
      />,
    )
    await clickRetryAndSettle(2)
    expect(screen.getByText(i18nT('pages.chat.activityViewer.retry_failed_error', { count: 1 }))).toBeInTheDocument()
  })

  it('dismisses only this slot terminal cards', async () => {
    const { store } = renderPanel(
      <ActivityViewer
        {...baseProps}
        view="subagents"
        subagents={{
          d1: mkAgent('d1', { status: 'done' }),
          s1: mkAgent('s1', { status: 'stopped' }),
          r1: mkAgent('r1', { status: 'running', streaming: 'x' }),
        }}
      />,
    )
    const btn = screen.getByTestId('dismiss-done-btn')
    expect(btn).toHaveTextContent('Dismiss done (2)')
    fireEvent.click(btn)

    await waitFor(() => expect(api.spawnDelete).toHaveBeenCalledTimes(2))
    expect(api.spawnDelete).toHaveBeenCalledWith('d1')
    expect(api.spawnDelete).toHaveBeenCalledWith('s1')
    expect(store.getState().chat.selectedSubagentId).toBeNull()
  })

  it('clears a retired never-launched card locally, with no DELETE', async () => {
    const { store } = renderPanel(
      <ActivityViewer
        {...baseProps}
        view="subagents"
        subagents={{
          d1: mkAgent('d1', { status: 'done' }),
          gone: mkAgent('gone', { status: 'stopped', approvalRetired: true, approval_id: 'spawn:gone', approvalGone: 'spawn:gone' }),
        }}
      />,
    )
    const btn = screen.getByTestId('dismiss-done-btn')
    expect(btn).toHaveTextContent('Dismiss done (2)')
    fireEvent.click(btn)

    await waitFor(() => expect(api.spawnDelete).toHaveBeenCalledTimes(1))
    expect(api.spawnDelete).toHaveBeenCalledWith('d1')
    expect(api.spawnDelete).not.toHaveBeenCalledWith('gone')
    expect(screen.queryByText(i18nT('pages.chat.activityViewer.dismiss_failed'))).not.toBeInTheDocument()
    expect(store.getState().chat.selectedSubagentId).toBeNull()
  })

  /** The gateway's answer for a card it holds no record of. */
  const notFound = () => new ApiError(404, 'not found', JSON.stringify({ error: 'not found' }))

  /** Click Dismiss done and wait until its DELETEs have settled. The panel reads
   *  the same promises in a `Promise.allSettled` it created at the click, before
   *  this one, so its result handler has run by the time this one resolves. */
  async function clickDismissAndSettle(calls: number) {
    fireEvent.click(screen.getByTestId('dismiss-done-btn'))
    await waitFor(() => expect(api.spawnDelete).toHaveBeenCalledTimes(calls))
    await act(async () => {
      await Promise.allSettled(vi.mocked(api.spawnDelete).mock.results.map(r => r.value))
    })
  }

  const finishedNativeAndManaged = () => ({
    'native:n1': mkAgent('native:n1', { status: 'done' }),
    d1: mkAgent('d1', { status: 'done' }),
  })

  it('reports no failure when the gateway already holds no record of the dismissed cards', async () => {
    vi.mocked(api.spawnDelete).mockImplementation(() => Promise.reject(notFound()))
    renderPanel(<ActivityViewer {...baseProps} view="subagents" subagents={finishedNativeAndManaged()} />)

    await clickDismissAndSettle(2)

    expect(screen.queryByText(i18nT('pages.chat.activityViewer.dismiss_failed'))).not.toBeInTheDocument()
  })

  it('still reports a dismissal the gateway could not record', async () => {
    vi.mocked(api.spawnDelete).mockImplementation((id: string) => Promise.reject(id === 'd1'
      ? new ApiError(503, 'dismissal not recorded', JSON.stringify({ error: 'dismissal not recorded', code: 'dismissal_unwritable' }))
      : notFound()))
    renderPanel(<ActivityViewer {...baseProps} view="subagents" subagents={finishedNativeAndManaged()} />)

    await clickDismissAndSettle(2)

    expect(await screen.findByText(i18nT('pages.chat.activityViewer.dismiss_failed'))).toBeInTheDocument()
  })

  it('caps the rendered pile and reveals the rest on request', () => {
    const many: Record<string, SubagentActivity> = {}
    for (let i = 0; i < 31; i++) {
      const id = `a${String(i).padStart(2, '0')}`
      many[id] = mkAgent(id, { status: 'done', result: 'inline', agent: `chip-${id}` })
    }
    renderPanel(<ActivityViewer {...baseProps} view="subagents" subagents={many} />)

    expect(screen.queryByText('chip-a30')).not.toBeInTheDocument()
    fireEvent.click(screen.getByTestId('show-all-subagents'))

    expect(screen.getByText('chip-a30')).toBeInTheDocument()
    expect(screen.queryByTestId('show-all-subagents')).not.toBeInTheDocument()
  })

  it('lifts the cap by itself for an agent selected from past it', async () => {
    const many: Record<string, SubagentActivity> = {}
    for (let i = 0; i < 31; i++) {
      const id = `a${String(i).padStart(2, '0')}`
      many[id] = mkAgent(id, { status: 'done', result: 'inline', agent: `chip-${id}` })
    }
    const store = createTestStore()
    store.dispatch(selectSubagent('a30'))
    renderPanel(<ActivityViewer {...baseProps} view="subagents" subagents={many} />, store)

    expect(await screen.findByText('chip-a30')).toBeInTheDocument()
    await waitFor(() => expect(store.getState().chat.selectedSubagentId).toBeNull(), { timeout: 2000 })
  })

  it('lists only the workflow runs belonging to this chat', async () => {
    stubFetch({
      runs: [
        { run_id: 'r1', name: 'ship report', status: 'running', session_key: `dashboard:${SLOT}` },
        { run_id: 'r2', name: 'other chat run', status: 'finished', session_key: 'dashboard:elsewhere' },
      ],
    })
    renderPanel(<ActivityViewer {...baseProps} view="workflows" />)

    expect(await screen.findByText('ship report')).toBeInTheDocument()
    expect(screen.queryByText('other chat run')).not.toBeInTheDocument()
  })

  it('shows the workflows empty state when this chat started none', async () => {
    stubFetch({ runs: [{ run_id: 'r2', name: 'other run', status: 'running', session_key: 'dashboard:elsewhere' }] })
    renderPanel(<ActivityViewer {...baseProps} view="workflows" />)

    expect(await screen.findByText('No workflow runs')).toBeInTheDocument()
  })

  it('switches tabs through the internal segmented control', async () => {
    const store = createTestStore()
    renderPanel(<ActivityViewer {...baseProps} />, store)
    // jsdom reports a zero-width parent, so the control collapses to a dropdown.
    // The trigger carries the ACTIVE label (Links) and is a plain button; the
    // options in the open popup are radios.
    fireEvent.click(screen.getByRole('button', { name: /Links/ }))
    fireEvent.click(screen.getByRole('radio', { name: /Artifacts/ }))

    await waitFor(() => expect(store.getState().chat.activityTab).toBe('artifacts'))
  })

  it('auto-switches to the subagents tab when a spawn approval arrives', async () => {
    const { rerender } = renderPanel(<ActivityViewer {...baseProps} />)
    expect(screen.queryByText('Approval Needed')).not.toBeInTheDocument()

    rerender(
      <ActivityViewer
        {...baseProps}
        toolLog={[
          { type: 'reasoning', text: 'thinking', ts: 1 },
          { type: 'approval', text: 'Reading /etc/hosts', ts: 2, approval_id: 'ap-3', approval_type: 'spawn' },
        ]}
      />,
    )
    expect(await screen.findByText('Approval Needed')).toBeInTheDocument()
  })

  it('follows a tab request made from elsewhere in the app', async () => {
    const store = createTestStore()
    renderPanel(<ActivityViewer {...baseProps} subagents={{ s1: mkAgent('s1') }} />, store)
    await act(async () => { store.dispatch(openActivityToTab('subagents')) })

    expect(screen.getByText('Complete')).toBeInTheDocument()
  })

  it('opens the full library from the Artifacts tab', async () => {
    vi.mocked(api.artifacts).mockResolvedValue({ artifacts: [mkArtifact('design-doc')] })
    function LocationProbe() {
      return <span data-testid="path">{useLocation().pathname}</span>
    }
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const store = createTestStore()
    render(
      <Provider store={store}>
        <QueryClientProvider client={qc}>
          <MemoryRouter>
            <ActivityViewer {...baseProps} view="artifacts" />
            <LocationProbe />
          </MemoryRouter>
        </QueryClientProvider>
      </Provider>,
    )
    fireEvent.click(await screen.findByRole('button', { name: /Browse all/ }))

    await waitFor(() => expect(screen.getByTestId('path')).toHaveTextContent('/artifacts'))
  })
})

// ---------------------------------------------------------------------------
// Live model-downgrade flag (#5326)
// ---------------------------------------------------------------------------
describe('ActivityViewer — live model downgrade flag (#5326)', () => {
  it('shows normal accent chip when requested model matches resolved', () => {
    renderPanel(
      <ActivityViewer
        {...baseProps}
        view="subagents"
        subagents={{
          s1: mkAgent('s1', {
            status: 'running',
            model: 'claude-opus-4.8',
            requestedModel: 'claude-opus-4.8',
          }),
        }}
      />,
    )
    const chip = screen.getByTestId('subagent-model')
    // No amber classes when there is no downgrade.
    expect(chip.className).not.toContain('text-warn')
    expect(chip.className).toContain('text-accent')
  })

  it('renders amber chip when resolved model differs from requested', () => {
    renderPanel(
      <ActivityViewer
        {...baseProps}
        view="subagents"
        subagents={{
          s1: mkAgent('s1', {
            status: 'running',
            model: 'claude-opus-4.7',
            requestedModel: 'claude-opus-4.8',
          }),
        }}
      />,
    )
    const chip = screen.getByTestId('subagent-model')
    expect(chip.className).toContain('text-warn')
    expect(chip.className).not.toContain('text-accent')
  })

  it('chip title contains requested and resolved when downgraded', () => {
    renderPanel(
      <ActivityViewer
        {...baseProps}
        view="subagents"
        subagents={{
          s1: mkAgent('s1', {
            status: 'running',
            model: 'claude-opus-4.7',
            requestedModel: 'claude-opus-4.8',
          }),
        }}
      />,
    )
    const chip = screen.getByTestId('subagent-model')
    expect(chip.title).toContain('claude-opus-4.8')
    expect(chip.title).toContain('claude-opus-4.7')
  })

  it('exposes the downgrade fact via aria-label (not icon/colour only)', () => {
    // The downgrade cue is an aria-hidden AlertCircle + amber colour + a title;
    // assistive tech gets none of those, so the chip must carry an aria-label
    // naming both the requested and the served model.
    renderPanel(
      <ActivityViewer
        {...baseProps}
        view="subagents"
        subagents={{
          s1: mkAgent('s1', {
            status: 'running',
            model: 'claude-opus-4.7',
            requestedModel: 'claude-opus-4.8',
          }),
        }}
      />,
    )
    const chip = screen.getByTestId('subagent-model')
    const label = chip.getAttribute('aria-label') || ''
    expect(label).toContain('claude-opus-4.8')
    expect(label).toContain('claude-opus-4.7')
  })

  it('shows no amber chip for a bare opus pin served 5.6 on the Claude backend with no picked id', () => {
    renderPanel(
      <ActivityViewer
        {...baseProps}
        view="subagents"
        subagents={{
          s1: mkAgent('s1', {
            status: 'running',
            model: 'claude-opus-5.6',
            requestedModel: 'opus',
            backend: 'claude',
          }),
        }}
      />,
    )
    const chip = screen.getByTestId('subagent-model')
    expect(chip.className).not.toContain('text-warn')
    expect(chip.className).toContain('text-accent')
  })

  it('still shows the amber chip for the same bare opus pin on Kiro (empty backend)', () => {
    renderPanel(
      <ActivityViewer
        {...baseProps}
        view="subagents"
        subagents={{
          s1: mkAgent('s1', {
            status: 'running',
            model: 'claude-opus-5.6',
            requestedModel: 'opus',
            backend: '',
          }),
        }}
      />,
    )
    expect(screen.getByTestId('subagent-model').className).toContain('text-warn')
  })

  it('shows the amber chip for a bare opus pin on Claude when the served id names another family', () => {
    renderPanel(
      <ActivityViewer
        {...baseProps}
        view="subagents"
        subagents={{
          s1: mkAgent('s1', {
            status: 'running',
            model: 'claude-sonnet-5-5',
            requestedModel: 'opus',
            backend: 'claude',
          }),
        }}
      />,
    )
    expect(screen.getByTestId('subagent-model').className).toContain('text-warn')
  })

  it('shows the amber chip for a bare sonnet pin on Claude served Haiku 4.5', () => {
    renderPanel(
      <ActivityViewer
        {...baseProps}
        view="subagents"
        subagents={{
          s1: mkAgent('s1', {
            status: 'running',
            model: 'claude-haiku-4.5',
            requestedModel: 'sonnet',
            backend: 'claude',
          }),
        }}
      />,
    )
    expect(screen.getByTestId('subagent-model').className).toContain('text-warn')
  })

  it('judges the live row by the picked id the frame carried', () => {
    renderPanel(
      <ActivityViewer
        {...baseProps}
        view="subagents"
        subagents={{
          s1: mkAgent('s1', {
            status: 'running',
            model: 'claude-opus-4.8',
            requestedModel: 'opus',
            backend: 'claude',
            pickedModel: 'claude-opus-5.5',
          }),
        }}
      />,
    )
    expect(screen.getByTestId('subagent-model').className).toContain('text-warn')
  })

  it('hides the note when the picked id matches the served version', () => {
    renderPanel(
      <ActivityViewer
        {...baseProps}
        view="subagents"
        subagents={{
          s1: mkAgent('s1', {
            status: 'running',
            model: 'claude-opus-5.5',
            requestedModel: 'opus',
            backend: 'claude',
            pickedModel: 'claude-opus-5.5',
          }),
        }}
      />,
    )
    const chip = screen.getByTestId('subagent-model')
    expect(chip.className).not.toContain('text-warn')
    expect(chip.className).toContain('text-accent')
  })

  it('carries the spawn frame picked_model onto the live row', () => {
    const store = createTestStore()
    store.dispatch(setActiveSlot(SLOT))
    store.dispatch(
      sseSubagentSpawn({
        slot: SLOT, id: 's1', task: 'review the diff', agent: 'ag-s1',
        requested_model: 'opus', backend: 'claude', model: 'claude-opus-4.8',
        picked_model: 'claude-opus-5.5',
      }),
    )
    renderPanel(
      <ActivityViewer {...baseProps} view="subagents" subagents={store.getState().chat.subagents} />,
      store,
    )
    expect(screen.getByTestId('subagent-model').className).toContain('text-warn')
  })

  it('shows normal chip when requestedModel is absent', () => {
    renderPanel(
      <ActivityViewer
        {...baseProps}
        view="subagents"
        subagents={{ s1: mkAgent('s1', { status: 'running', model: 'gpt-5.6' }) }}
      />,
    )
    const chip = screen.getByTestId('subagent-model')
    expect(chip.className).toContain('text-accent')
    expect(chip.className).not.toContain('text-warn')
  })

  it('shows a neutral muted chip when only requestedModel is set (no resolved yet)', () => {
    // Unpinned spawn: backend sets requested_model="auto", resolved="" — the
    // frontend should show a neutral chip (not accent, not amber) using requestedModel.
    renderPanel(
      <ActivityViewer
        {...baseProps}
        view="subagents"
        subagents={{
          s1: mkAgent('s1', { status: 'running', model: undefined, requestedModel: 'auto' }),
        }}
      />,
    )
    const chip = screen.getByTestId('subagent-model')
    expect(chip.textContent).toContain('auto')
    expect(chip.className).not.toContain('text-accent')
    expect(chip.className).not.toContain('text-warn')
    expect(chip.className).toContain('text-muted')
    // Tooltip uses model_effective ("backend selects the model") for the auto sentinel.
    expect(chip.title).toContain('backend selects')
  })

  it('uses model_label tooltip for a concrete requested-only chip (pinned, pre-resolve)', () => {
    // A pinned spawn before the session resolves: requestedModel is a concrete id,
    // resolved is still "". No chip should render — showing an unconfirmed pin as
    // fact is misleading. The chip appears once the model actually resolves.
    renderPanel(
      <ActivityViewer
        {...baseProps}
        view="subagents"
        subagents={{
          s1: mkAgent('s1', {
            status: 'running',
            model: undefined,
            requestedModel: 'gpt-5.6-sol',
          }),
        }}
      />,
    )
    // Concrete requested-only id must NOT render a chip.
    expect(screen.queryByTestId('subagent-model')).toBeNull()
  })

  it('hides the chip when both model and requestedModel are absent', () => {
    renderPanel(
      <ActivityViewer
        {...baseProps}
        view="subagents"
        subagents={{ s1: mkAgent('s1', { status: 'running' }) }}
      />,
    )
    expect(screen.queryByTestId('subagent-model')).toBeNull()
  })
})

/* ── Subagent card: wave membership chip (#759 item 4) ──────────────────────*/

describe('ActivityViewer — wave membership chip (#759)', () => {
  it('renders a batch chip carrying the wave id when the run is part of a wave', () => {
    renderPanel(
      <ActivityViewer
        {...baseProps}
        view="subagents"
        subagents={{ s1: mkAgent('s1', { status: 'running', batchId: 'wave-abc123' }) }}
      />,
    )
    const chip = screen.getByTestId('subagent-batch')
    expect(chip.getAttribute('data-batch')).toBe('wave-abc123')
    // Short, stable tag — the last 6 chars, not the full id, so a card never
    // implies the whole id is addressable.
    expect(chip.textContent).toContain('abc123')
  })

  it('renders no batch chip for a solo spawn', () => {
    renderPanel(
      <ActivityViewer
        {...baseProps}
        view="subagents"
        subagents={{ s1: mkAgent('s1', { status: 'running' }) }}
      />,
    )
    expect(screen.queryByTestId('subagent-batch')).toBeNull()
  })

  it('two siblings of one wave carry the same batch id, so the card can group them', () => {
    renderPanel(
      <ActivityViewer
        {...baseProps}
        view="subagents"
        subagents={{
          s1: mkAgent('s1', { status: 'running', batchId: 'wave-xyz789' }),
          s2: mkAgent('s2', { status: 'tool', batchId: 'wave-xyz789' }),
        }}
      />,
    )
    const chips = screen.getAllByTestId('subagent-batch')
    expect(chips).toHaveLength(2)
    expect(new Set(chips.map(c => c.getAttribute('data-batch')))).toEqual(new Set(['wave-xyz789']))
  })
})



describe('ActivityViewer — subagent panes render markdown', () => {
  const md = '- one\n- two\n\n```py\nprint(1)\n```\n\n| a | b |\n|---|---|\n| 1 | 2 |\n'

  it('renders lists, fences and tables in the input and output panes', () => {
    renderPanel(
      <ActivityViewer {...baseProps} view="subagents" subagents={{ s1: mkAgent('s1', { status: 'running', task: md, streaming: md }) }} />,
    )
    const out = screen.getByTestId('subagent-output-body')
    expect(out.querySelector('.code-block')).not.toBeNull()
    expect(out.querySelector('table')).not.toBeNull()
    expect(out.querySelectorAll('li')).toHaveLength(2)
    const input = screen.getByText('Input').nextElementSibling as HTMLElement
    expect(input.querySelector('.code-block')).not.toBeNull()
    expect(input.querySelector('table')).not.toBeNull()
  })

  it('does not crash on a half-typed fence while the output streams', () => {
    renderPanel(
      <ActivityViewer {...baseProps} view="subagents" subagents={{ s1: mkAgent('s1', { status: 'running', streaming: 'Result:\n```ts\nconst x =' }) }} />,
    )
    expect(screen.getByTestId('subagent-output-body').textContent).toContain('Result:')
  })
})

/* ── Subagent card: tool-call timeline (#13628) ─────────────────────────────*/

describe('ActivityViewer — subagent tool-call timeline', () => {
  it('lists each tool call and says how many it leaves out', () => {
    renderPanel(
      <ActivityViewer
        {...baseProps}
        view="subagents"
        subagents={{ s1: mkAgent('s1', {
          status: 'tool', streaming: 'x', lastTool: 'Running: npm test', toolCount: 5,
          toolCalls: [{ tool: 'Reading src/a.ts' }, { tool: 'Running: npm test' }],
        }) }}
      />,
    )
    const list = screen.getByTestId('subagent-tool-calls')
    // The count (5 counted, 2 listed) sits in the heading, outside the
    // scrolling list, so following the newest call never scrolls it away.
    const unlisted = within(list).getByTestId('subagent-tool-calls-unlisted')
    expect(unlisted).toHaveTextContent('3 earlier calls not shown')
    expect(unlisted.closest('ol')).toBeNull()
    // Same tone as the rows, not the heading's faint label tone.
    expect(unlisted).toHaveClass('text-muted/70')
    const items = within(list).getAllByRole('listitem')
    expect(items).toHaveLength(2)
    expect(items[0]).toHaveTextContent('Reading src/a.ts')
    expect(items[1].textContent?.trim()).toBe(i18nT('utils.toolCallTitle.run_tests'))
    expect(items[1]).toHaveAttribute('aria-current', 'step')
  })

  it('drops the "Running:" prefix from every row, the live one marked by aria-current instead', () => {
    renderPanel(
      <ActivityViewer
        {...baseProps}
        view="subagents"
        subagents={{ s1: mkAgent('s1', {
          status: 'tool', streaming: 'x', lastTool: 'Running: npm test', toolCount: 2,
          toolCalls: [{ tool: 'Running: git status' }, { tool: 'Running: npm test' }],
        }) }}
      />,
    )
    const items = within(screen.getByTestId('subagent-tool-calls')).getAllByRole('listitem')
    expect(items[0].textContent?.trim()).toBe(i18nT('utils.toolCallTitle.git', { sub: 'status' }))
    expect(items[0]).toHaveAttribute('title', 'git status')
    expect(items[1].textContent?.trim()).toBe(i18nT('utils.toolCallTitle.run_tests'))
    expect(items[1]).toHaveAttribute('aria-current', 'step')
  })

  it('a finished card shows no row as still running', () => {
    renderPanel(
      <ActivityViewer
        {...baseProps}
        view="subagents"
        subagents={{ s1: mkAgent('s1', {
          status: 'done', result: 'ok', toolCount: 1,
          toolCalls: [{ tool: 'Running: npm test' }],
        }) }}
      />,
    )
    // A finished card starts collapsed; open it.
    fireEvent.click(screen.getByRole('button', { expanded: false }))
    const items = within(screen.getByTestId('subagent-tool-calls')).getAllByRole('listitem')
    expect(items[0].textContent?.trim()).toBe(i18nT('utils.toolCallTitle.run_tests'))
    expect(items[0]).not.toHaveAttribute('aria-current')
  })

  it('fades the top edge once rows sit above the scroll box', () => {
    renderPanel(
      <ActivityViewer
        {...baseProps}
        view="subagents"
        subagents={{ s1: mkAgent('s1', {
          status: 'tool', streaming: 'x', toolCount: 2,
          toolCalls: [{ tool: 'a' }, { tool: 'b' }],
        }) }}
      />,
    )
    const ol = within(screen.getByTestId('subagent-tool-calls')).getByRole('list')
    expect(ol).not.toHaveAttribute('data-fade-top')
    // The mask sits on the bare scroller; the solid box around it stays solid.
    expect(ol).not.toHaveClass('bg-bg')
    expect(ol.parentElement).toHaveClass('bg-bg')
    ol.scrollTop = 40
    fireEvent.scroll(ol)
    expect(ol).toHaveAttribute('data-fade-top')
    ol.scrollTop = 0
    fireEvent.scroll(ol)
    expect(ol).not.toHaveAttribute('data-fade-top')
  })

  it('keeps the single last-tool line when no timeline was recorded', () => {
    renderPanel(
      <ActivityViewer
        {...baseProps}
        view="subagents"
        subagents={{ s1: mkAgent('s1', { status: 'tool', streaming: 'x', lastTool: 'Terminal' }) }}
      />,
    )
    expect(screen.queryByTestId('subagent-tool-calls')).toBeNull()
    expect(screen.getByTestId('subagent-output-body')).toHaveTextContent('Terminal')
  })
})
