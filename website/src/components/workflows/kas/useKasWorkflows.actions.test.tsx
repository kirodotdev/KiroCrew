/**
 * The run and step writes of the Kiro Workflows client, each reading the
 * Kiro Workflows queries again once settled; the dock layout shared across tabs;
 * the Kiro Workflows switch read from the engine probe; and a step reply that
 * reads its step's chat again.
 */
import { act, renderHook, waitFor } from '@testing-library/react'
import { createElement, type ReactNode } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { api } from '../../../api/client'
import {
  KAS_DOCK_MODE_KEY,
  KAS_ENGINE_KEY,
  KAS_QUERY_PREFIX,
  KAS_WORKFLOWS_CONFIG_KEY,
  kasStepTranscriptKey,
  readKasDockMode,
  useKasDockMode,
  useKasParityActions,
  useKasReplyToStep,
  useKasRunActions,
  useKasWorkflowsSetting,
} from './useKasWorkflows'

vi.mock('../../../api/client', () => ({
  api: {
    kasRunControl: vi.fn(),
    kasAnswerApproval: vi.fn(),
    kasReconnectSlot: vi.fn(),
    kasRetryRun: vi.fn(),
    kasRestartRun: vi.fn(),
    kasStepAction: vi.fn(),
    kasAnswerQuestion: vi.fn(),
    kasReplyToStep: vi.fn(),
    workflowEngine: vi.fn(),
    patchConfig: vi.fn(),
  },
}))

const mocked = vi.mocked(api)

/** How many times the Kiro Workflows queries were marked to be read again. */
function prefixReads(invalidate: ReturnType<typeof vi.spyOn>): number {
  return invalidate.mock.calls.filter(([arg]) => JSON.stringify((arg as { queryKey?: unknown })?.queryKey) === JSON.stringify(KAS_QUERY_PREFIX)).length
}

describe('the Kiro Workflows client hooks', () => {
  let qc: QueryClient
  beforeEach(() => {
    vi.resetAllMocks()
    qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  })
  afterEach(() => {
    window.localStorage.removeItem(KAS_DOCK_MODE_KEY)
  })
  const wrapper = ({ children }: { children: ReactNode }) => createElement(QueryClientProvider, { client: qc }, children)

  it('sends a run control, an approval answer and a reconnect, reading the runs again after each', async () => {
    // Given: the run controls of the dashboard, and a gateway that refuses the reconnect
    mocked.kasRunControl.mockResolvedValue({ workflowId: 'wf_1', row: null })
    mocked.kasAnswerApproval.mockResolvedValue({ answered: true })
    mocked.kasReconnectSlot.mockRejectedValue(new Error('slot must name an open chat'))
    const invalidate = vi.spyOn(qc, 'invalidateQueries')
    const { result } = renderHook(() => useKasRunActions(), { wrapper })

    // When: the person pauses a run, allows a step, and reconnects a chat
    await act(async () => {
      await result.current.control.mutateAsync({ workflowId: 'wf_1', action: 'pause' })
      await result.current.answer.mutateAsync({ key: 'k-1', optionId: 'yes' })
      await result.current.reconnect.mutateAsync('chat-1').catch(() => undefined)
    })

    // Then: each reached its route, and the runs are read again after each, the refusal too
    expect(mocked.kasRunControl).toHaveBeenCalledWith('wf_1', 'pause')
    expect(mocked.kasAnswerApproval).toHaveBeenCalledWith('k-1', 'yes')
    expect(mocked.kasReconnectSlot).toHaveBeenCalledWith('chat-1')
    expect(prefixReads(invalidate)).toBe(3)
  })

  it('retries a whole run or one step, runs a run again, and sends the step writes', async () => {
    // Given: the run and step writes of the dashboard
    for (const fn of [mocked.kasRetryRun, mocked.kasRestartRun, mocked.kasStepAction, mocked.kasAnswerQuestion]) fn.mockResolvedValue({})
    const invalidate = vi.spyOn(qc, 'invalidateQueries')
    const { result } = renderHook(() => useKasParityActions(), { wrapper })

    // When: the person retries every failed step, one step in a loop, runs it again,
    // grants a loop two passes, marks a step failed, and dismisses and answers questions
    await act(async () => {
      await result.current.retry.mutateAsync({ workflowId: 'wf_1' })
      await result.current.retry.mutateAsync({ workflowId: 'wf_1', nodeId: 'code', path: 'loop/iter-1/code' })
      await result.current.restart.mutateAsync({ workflowId: 'wf_1' })
      await result.current.step.mutateAsync({ workflowId: 'wf_1', nodeId: 'loop', verb: 'grant', iterations: 2 })
      await result.current.step.mutateAsync({ workflowId: 'wf_1', nodeId: 'code', verb: 'complete', status: 'failed', reason: 'flaky', path: 'code' })
      await result.current.question.mutateAsync({ key: 'q-1', dismiss: true })
      await result.current.question.mutateAsync({ key: 'q-2', answers: { 'tc-9': 'Postgres' } })
    })

    // Then: each write reached its route with only the fields it was given
    expect(mocked.kasRetryRun.mock.calls).toEqual([['wf_1', undefined], ['wf_1', { nodeId: 'code', path: 'loop/iter-1/code' }]])
    expect(mocked.kasRestartRun).toHaveBeenCalledWith('wf_1')
    expect(mocked.kasStepAction.mock.calls).toEqual([
      ['wf_1', 'loop', 'grant', { path: undefined, iterations: 2 }],
      ['wf_1', 'code', 'complete', { path: 'code', status: 'failed', reason: 'flaky' }],
    ])
    expect(mocked.kasAnswerQuestion.mock.calls).toEqual([['q-1', { dismiss: true }], ['q-2', { answers: { 'tc-9': 'Postgres' } }]])
    expect(prefixReads(invalidate)).toBe(7)
  })

  it('shares the dock layout between views and with another tab', () => {
    // Given: two views of the dock, on the default stacked layout
    const first = renderHook(() => useKasDockMode())
    const second = renderHook(() => useKasDockMode())
    expect(first.result.current[0]).toBe('stack')

    // When: one view picks the combined card
    act(() => first.result.current[1]('combined'))

    // Then: the other view shows it, and it is what the device keeps
    expect(second.result.current[0]).toBe('combined')
    expect(readKasDockMode()).toBe('combined')

    // When: another tab stores the stacked layout
    act(() => {
      window.localStorage.setItem(KAS_DOCK_MODE_KEY, 'stack')
      window.dispatchEvent(new StorageEvent('storage', { key: KAS_DOCK_MODE_KEY }))
    })

    // Then: this tab's views follow it
    expect(first.result.current[0]).toBe('stack')
    expect(second.result.current[0]).toBe('stack')
    first.unmount()
    second.unmount()
  })

  it('reads the Kiro Workflows switch from the engine probe and shows a save on its way', async () => {
    // Given: a Kiro Agent backend with the switch off, and a save that waits
    mocked.workflowEngine.mockResolvedValue({ engine: 'crew', kas_backend: true, kas_workflows: false } as unknown as Awaited<ReturnType<typeof api.workflowEngine>>)
    let finishSave: (value: unknown) => void = () => undefined
    mocked.patchConfig.mockReturnValue(new Promise(resolve => { finishSave = resolve }) as ReturnType<typeof api.patchConfig>)
    const invalidate = vi.spyOn(qc, 'invalidateQueries')
    const { result } = renderHook(() => useKasWorkflowsSetting(), { wrapper })
    await waitFor(() => expect(result.current.loaded).toBe(true))
    expect(result.current).toMatchObject({ on: false, kasBackend: true })

    // When: the person turns the switch on
    act(() => result.current.save.mutate(true))

    // Then: the switch reads on while the save is on its way, which writes the one
    // setting and reads the probe again once it settles
    await waitFor(() => expect(result.current.on).toBe(true))
    expect(mocked.patchConfig).toHaveBeenCalledWith(KAS_WORKFLOWS_CONFIG_KEY, true)
    await act(async () => { finishSave({}) })
    await waitFor(() => expect(invalidate).toHaveBeenCalledWith({ queryKey: KAS_ENGINE_KEY }))
  })

  it('sends a step reply for its loop pass and reads that step\'s chat again', async () => {
    // Given: a step parked in a loop's second pass
    mocked.kasReplyToStep.mockResolvedValue({ sent: true })
    const invalidate = vi.spyOn(qc, 'invalidateQueries')
    const { result } = renderHook(() => useKasReplyToStep('wf_1', 'code', 'loop/iter-1/code'), { wrapper })

    // When: the person replies
    await act(async () => { await result.current.mutateAsync('Use the v2 schema.') })

    // Then: the reply names that pass, and that pass's chat is read again
    expect(mocked.kasReplyToStep).toHaveBeenCalledWith('wf_1', 'code', 'Use the v2 schema.', 'loop/iter-1/code')
    expect(invalidate).toHaveBeenCalledWith({ queryKey: kasStepTranscriptKey('wf_1', 'code', 'loop/iter-1/code') })
  })
})
