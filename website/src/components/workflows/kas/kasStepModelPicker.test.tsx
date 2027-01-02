/**
 * The step composer's model picker: the main chat's chip and dropdown, offering
 * only what the step session lists and posting a pick to the step's model route.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { ReactNode } from 'react'
import { act, fireEvent, renderHook, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

vi.mock('../../../api/client', () => ({
  api: { kasSetStepModel: vi.fn() },
}))

import { api } from '../../../api/client'
import type { KasStepTranscript } from '../../../api/client'
import { renderWithProviders } from '../../../test/helpers'
import { useKasStepModelPicker } from './kasStepModelPicker'

const setStepModel = vi.mocked(api.kasSetStepModel)

type Fields = Pick<KasStepTranscript, 'model' | 'effort' | 'defaultEffort' | 'modelOptions' | 'effortOptions'>

/** A step on Claude Opus at its default level, offered Auto, Opus and Haiku. */
const OPUS: Fields = {
  model: 'claude-opus-5.5',
  effort: 'medium',
  defaultEffort: 'medium',
  modelOptions: [
    { id: 'auto', name: 'Auto', description: 'Models chosen by task', rateMultiplier: 1 },
    { id: 'claude-opus-5.5', name: 'Claude Opus 5.5', description: 'Claude Opus 5.5 model', rateMultiplier: 2 },
    { id: 'claude-haiku-5.5', name: 'Claude Haiku 5.5', description: 'Claude Haiku 5.5 model', rateMultiplier: 0.06 },
  ],
  effortOptions: ['low', 'medium', 'high', 'xhigh', 'max'],
}
const AUTO: Fields = { ...OPUS, model: 'auto', effort: null, defaultEffort: null, effortOptions: [] }

function wrapper({ children }: { children: ReactNode }) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>
}

function usePicker(fields: Fields | undefined, enabled = true) {
  return useKasStepModelPicker({
    workflowId: 'wf-1',
    nodeId: 'review',
    path: 'loop/iter-1/review',
    slotKey: 'kas-step:["wf-1","loop/iter-1/review"]',
    fields,
    enabled,
  })
}

/** Opens the picker for *fields* and renders its dropdown, as the step composer does. */
function OpenPicker({ fields }: { fields: Fields }) {
  const picker = usePicker(fields)
  return (
    <>
      <button type="button" onClick={e => picker.chipProps?.onModelClick(e.currentTarget.getBoundingClientRect(), e.currentTarget)}>
        model
      </button>
      {picker.portal}
      <p data-testid="picker-error">{picker.error ?? ''}</p>
    </>
  )
}

function renderOpen(fields: Fields) {
  // With the store: the effort slider keeps its pick order in it.
  renderWithProviders(<OpenPicker fields={fields} />)
  fireEvent.click(screen.getByRole('button', { name: 'model' }))
}

describe('useKasStepModelPicker', () => {
  beforeEach(() => { setStepModel.mockReset() })

  it("gives the chip the step's model, its level and whether that is the model's default", () => {
    // Given: a running step on Opus at its default level
    // When: the picker hook runs
    const { result } = renderHook(() => usePicker(OPUS), { wrapper })
    // Then: the chip names them, with the effort shown
    expect(result.current.chipProps).toMatchObject({
      modelName: 'claude-opus-5.5',
      reasoningEffort: 'medium',
      effortIsDefault: true,
      hasEffort: true,
    })
  })

  it.each([
    ['a finished step', OPUS, false],
    ['a step whose models Kiro Agent has not reported', { ...OPUS, modelOptions: [] }, true],
    ['a step with no model reading', undefined, true],
  ] as const)('draws no chip for %s', (_case, fields, enabled) => {
    const { result } = renderHook(() => usePicker(fields, enabled), { wrapper })
    expect(result.current.chipProps).toBeNull()
    expect(result.current.portal).toBeNull()
  })

  it("lists the step session's own models and posts a pick for that step instance", async () => {
    // Given: the open picker of a step on Opus
    setStepModel.mockResolvedValue({ model: 'claude-haiku-5.5', effort: 'high' })
    renderOpen(OPUS)
    // When: the person picks Haiku
    fireEvent.click(await screen.findByText('Claude Haiku 5.5'))
    // Then: the step's model route gets it with the instance's path, and the picker closes
    await waitFor(() => expect(setStepModel).toHaveBeenCalledWith('wf-1', 'review', { model: 'claude-haiku-5.5', path: 'loop/iter-1/review' }))
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('gives the focus back to the chip when Escape closes the picker', async () => {
    renderOpen(OPUS)
    const filter = await screen.findByRole('textbox')
    act(() => filter.focus())
    fireEvent.keyDown(filter, { key: 'Escape' })
    expect(screen.queryByRole('textbox')).toBeNull()
    expect(screen.getByRole('button', { name: 'model' })).toHaveFocus()
  })

  it('picks the one model left by the filter on Enter, and gives the focus back to the chip', async () => {
    setStepModel.mockResolvedValue({ model: 'claude-haiku-5.5', effort: 'high' })
    renderOpen(OPUS)
    const filter = await screen.findByRole('textbox')
    act(() => filter.focus())
    fireEvent.change(filter, { target: { value: 'haiku' } })
    fireEvent.keyDown(filter, { key: 'Enter' })
    await waitFor(() => expect(setStepModel).toHaveBeenCalledWith('wf-1', 'review', { model: 'claude-haiku-5.5', path: 'loop/iter-1/review' }))
    expect(screen.getByRole('button', { name: 'model' })).toHaveFocus()
  })

  it('posts nothing for the model already in force', async () => {
    renderOpen(OPUS)
    fireEvent.click(await screen.findByText('Claude Opus 5.5'))
    await act(async () => { await Promise.resolve() })
    expect(setStepModel).not.toHaveBeenCalled()
  })

  it("shows the gateway's refusal of a pick", async () => {
    // Given: a gateway that refuses the pick
    setStepModel.mockRejectedValue(new Error('Kiro Agent does not offer that model for this step.'))
    renderOpen(OPUS)
    // When: the person picks Haiku
    fireEvent.click(await screen.findByText('Claude Haiku 5.5'))
    // Then: the refusal is the picker's error
    await waitFor(() => expect(screen.getByTestId('picker-error').textContent).toBe('Kiro Agent does not offer that model for this step.'))
  })

  it('offers the effort slider for a model that takes a level', async () => {
    renderOpen(OPUS)
    expect(await screen.findByRole('slider')).toBeTruthy()
    expect(screen.queryByTestId('effort-off-on-auto')).toBeNull()
  })

  it('says effort does not apply on auto, as the main chat does', async () => {
    renderOpen(AUTO)
    expect(await screen.findByTestId('effort-off-on-auto')).toBeTruthy()
    expect(screen.queryByRole('slider')).toBeNull()
  })
})
