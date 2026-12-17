/**
 * A tab whose turns run on a linked session (a cron tab `cron-<id>` on
 * `cron:<id>`, a channel tab `slack_<ts>` on `slack:<ts>`) starts workflow runs
 * that record that linked key. Each of the tab's workflow surfaces — the
 * progress bar, the Activity panel's run list and poll, the + menu's Workflows
 * row, the sidebar's live-run lookup — must count those runs as the tab's own,
 * while an ordinary chat and every other tab stay as they are.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import { Provider } from 'react-redux'
import { configureStore } from '@reduxjs/toolkit'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { RootState } from '../store'
import chatReducer, { selectSidebarWorkflowActive, sseWorkflowEvent } from '../store/chatSlice'
import dashboardReducer, { sseSlots } from '../store/dashboardSlice'
import { runBelongsToSlot } from '../components/workflows/runModel'
import { slotHasWorkflowRun, workflowRunsPollInterval, WORKFLOW_RUNS_FAST_POLL_MS, WORKFLOW_RUNS_HEAL_POLL_MS } from '../pages/chat/workflowRunsPoll'
import WorkflowProgressBar from '../pages/chat/WorkflowProgressBar'

const CRON_TAB = { key: 'cron-job1', linked_session_key: 'cron:job1' }
const CHANNEL_TAB = { key: 'slack_1700000000.000100', linked_session_key: 'slack:1700000000.000100' }

describe('runBelongsToSlot with a linked session key', () => {
  it('a cron tab owns a run its linked session started', () => {
    expect(runBelongsToSlot('cron:job1', CRON_TAB.key, CRON_TAB.linked_session_key)).toBe(true)
  })

  it('a channel tab owns a run its linked session started', () => {
    expect(runBelongsToSlot('slack:1700000000.000100', CHANNEL_TAB.key, CHANNEL_TAB.linked_session_key)).toBe(true)
  })

  it('keeps every other answer', () => {
    expect(runBelongsToSlot('dashboard:chat-1', 'chat-1', '')).toBe(true)
    expect(runBelongsToSlot('dashboard:chat-1', 'chat-1')).toBe(true)
    expect(runBelongsToSlot('cron:job2', CRON_TAB.key, CRON_TAB.linked_session_key)).toBe(false)
    expect(runBelongsToSlot('dashboard:chat-1', CRON_TAB.key, CRON_TAB.linked_session_key)).toBe(false)
    expect(runBelongsToSlot(undefined, CRON_TAB.key, CRON_TAB.linked_session_key)).toBe(false)
    expect(runBelongsToSlot('', CRON_TAB.key, CRON_TAB.linked_session_key)).toBe(false)
    // A linked key that names no session matches nothing.
    expect(runBelongsToSlot('dashboard_', CRON_TAB.key, 'dashboard:')).toBe(false)
  })
})

describe('the side panel reads a linked-session run as the tab\'s', () => {
  it('polls fast while the tab\'s linked run is running', () => {
    const runs = [{ status: 'running', session_key: 'cron:job1' }]
    expect(workflowRunsPollInterval('changes', runs, CRON_TAB.key, CRON_TAB.linked_session_key)).toBe(WORKFLOW_RUNS_FAST_POLL_MS)
    expect(workflowRunsPollInterval('changes', runs, 'chat-1', '')).toBe(WORKFLOW_RUNS_HEAL_POLL_MS)
  })

  it('offers the + menu Workflows row once the linked session has a run', () => {
    expect(slotHasWorkflowRun(['cron:job1'], CRON_TAB.key, CRON_TAB.linked_session_key)).toBe(true)
    expect(slotHasWorkflowRun(['cron:job2'], CRON_TAB.key, CRON_TAB.linked_session_key)).toBe(false)
  })
})

describe('selectSidebarWorkflowActive', () => {
  const stateWith = (sessionKey: string, slots: Array<{ key: string; linked_session_key?: string }>): RootState => ({
    chat: { workflowRuns: { r1: { run_id: 'r1', status: 'running', sessionKey, name: 'Digest', phase: 'gather' } } },
    dashboard: { slots },
  } as unknown as RootState)

  it('lists a linked-session run under the tab that links it', () => {
    const active = selectSidebarWorkflowActive(stateWith('cron:job1', [CRON_TAB, { key: 'chat-1' }]))
    expect(active[CRON_TAB.key]).toEqual({ count: 1, name: 'Digest', phase: 'gather' })
    expect(active['cron:job1']).toEqual({ count: 1, name: 'Digest', phase: 'gather' })
    expect(active['chat-1']).toBeUndefined()
  })

  it('gives another tab nothing', () => {
    const active = selectSidebarWorkflowActive(stateWith('cron:job2', [CRON_TAB]))
    expect(active[CRON_TAB.key]).toBeUndefined()
  })

  it('counts an ordinary chat\'s run once, under its own key', () => {
    const active = selectSidebarWorkflowActive(stateWith('dashboard:chat-1', [{ key: 'chat-1', linked_session_key: '' }]))
    expect(Object.keys(active)).toEqual(['chat-1'])
    expect(active['chat-1'].count).toBe(1)
  })
})

describe('WorkflowProgressBar in a cron tab', () => {
  beforeEach(() => {
    vi.stubGlobal('fetch', vi.fn(async () => ({
      ok: true, status: 200, json: async () => ({ run_id: 'wf_000031', status: 'running', events: [], source: 'x = 1\n' }),
    })))
  })
  afterEach(() => {
    vi.unstubAllGlobals()
  })

  function renderBar(slot: string, runSessionKey: string) {
    const store = configureStore({ reducer: { chat: chatReducer, dashboard: dashboardReducer } })
    store.dispatch(sseSlots([{ ...CRON_TAB, messages: 1, running: false }, { key: 'chat-1', messages: 1, running: false }] as never))
    store.dispatch(sseWorkflowEvent({ run_id: 'wf_000031', session_key: runSessionKey, type: 'run_started', data: { name: 'Digest' } }))
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    return render(
      <Provider store={store}>
        <QueryClientProvider client={qc}>
          <WorkflowProgressBar slot={slot} />
        </QueryClientProvider>
      </Provider>,
    )
  }

  it('shows the run its linked session started', () => {
    renderBar(CRON_TAB.key, 'cron:job1')
    expect(screen.getByTestId('workflow-progress-bar').textContent).toContain('Digest')
  })

  it('stays empty in a chat the run does not belong to', () => {
    renderBar('chat-1', 'cron:job1')
    expect(screen.queryByTestId('workflow-progress-bar')).toBeNull()
  })
})
