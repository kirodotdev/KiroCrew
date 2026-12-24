/**
 * The step composer's model and effort change: one post naming the step
 * instance, and the step's transcript read again however it ends, so the chip
 * names what the step runs on.
 */
import { act, renderHook, waitFor } from '@testing-library/react'
import { createElement, type ReactNode } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { api } from '../../../api/client'
import { kasStepTranscriptKey, useKasSetStepModel } from './useKasWorkflows'

vi.mock('../../../api/client', () => ({
  api: { kasSetStepModel: vi.fn() },
}))

const kasSetStepModel = vi.mocked(api.kasSetStepModel)

describe('useKasSetStepModel', () => {
  let qc: QueryClient
  beforeEach(() => {
    kasSetStepModel.mockReset()
    qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  })
  const wrapper = ({ children }: { children: ReactNode }) => createElement(QueryClientProvider, { client: qc }, children)

  it('posts the change for the step instance and reads its transcript again', async () => {
    // Given: a step inside a loop's second pass
    kasSetStepModel.mockResolvedValue({ model: 'claude-opus-5.5', effort: 'high' })
    const invalidate = vi.spyOn(qc, 'invalidateQueries')
    const { result } = renderHook(() => useKasSetStepModel('wf_1', 'code', 'loop/iter-1/code'), { wrapper })

    // When: the person picks a model
    await act(async () => { await result.current.mutateAsync({ model: 'claude-opus-5.5' }) })

    // Then: the route got the model and the path, and that instance's transcript is read again
    expect(kasSetStepModel).toHaveBeenCalledWith('wf_1', 'code', { model: 'claude-opus-5.5', path: 'loop/iter-1/code' })
    expect(invalidate).toHaveBeenCalledWith({ queryKey: kasStepTranscriptKey('wf_1', 'code', 'loop/iter-1/code') })
  })

  it('reads the transcript again after a refusal too', async () => {
    // Given: a gateway that refuses the level
    kasSetStepModel.mockRejectedValue(new Error('Kiro Agent does not offer that effort level for this model.'))
    const invalidate = vi.spyOn(qc, 'invalidateQueries')
    const { result } = renderHook(() => useKasSetStepModel('wf_1', 'ask', null), { wrapper })

    // When: the person picks a level
    await act(async () => { await result.current.mutateAsync({ effort: 'max' }).catch(() => undefined) })

    // Then: the error is the hook's, and the chip's source is read again
    await waitFor(() => expect(result.current.isError).toBe(true))
    expect(invalidate).toHaveBeenCalledWith({ queryKey: kasStepTranscriptKey('wf_1', 'ask', null) })
  })
})
