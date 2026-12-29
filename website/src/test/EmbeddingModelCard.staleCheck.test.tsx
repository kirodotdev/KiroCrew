import { screen, within, fireEvent, act } from '@testing-library/react'
import EmbeddingModelCard from '../pages/overview/EmbeddingModelCard'
import { renderWithProviders } from './helpers'
import { api } from '../api/client'

// The blur check answers for the path it was started with. An answer that
// lands after the field was edited again must not become the verdict on the
// new text, and must not end the "Checking" state of a newer check.

vi.mock('../api/client', () => ({
  api: {
    vectorEmbeddingStatus: vi.fn(),
    vectorValidateEmbedModel: vi.fn(),
    vectorApplyEmbedModel: vi.fn(),
  },
}))

const CUSTOM_OK = {
  provider: 'llama_cpp', setup_step: 'done', model_available: true,
  model_source: 'custom', model_path: '/models/model.gguf', model_id: 'custom-model', model_dim: 2, model_active: true,
  reembed: { step: 'idle' },
}

type Settle = { resolve: (v: unknown) => void; reject: (e: unknown) => void }

function deferred(): { promise: Promise<unknown> } & Settle {
  let resolve!: (v: unknown) => void
  let reject!: (e: unknown) => void
  const promise = new Promise<unknown>((res, rej) => { resolve = res; reject = rej })
  return { promise, resolve, reject }
}

function applyButton() {
  const labels = ['Apply model', 'Rebuild memory vectors', 'Applying…']
  const found = within(screen.getByTestId('embed-model-card')).getAllByRole('button')
    .filter((b) => labels.includes(b.textContent ?? ''))
  expect(found).toHaveLength(1)
  return found[0]
}

const notFound = () => Object.assign(new Error('bad'), {
  name: 'ApiError', status: 400, body: JSON.stringify({ ok: false, error: 'x', code: 'model_path_not_found' }),
})

describe('EmbeddingModelCard: a late check answer is not the verdict on a newer edit', () => {
  beforeEach(() => {
    vi.mocked(api.vectorValidateEmbedModel).mockReset()
    vi.mocked(api.vectorEmbeddingStatus).mockResolvedValue(CUSTOM_OK as never)
    vi.mocked(api.vectorApplyEmbedModel).mockResolvedValue({ ok: true } as never)
  })

  it('does not show path A\'s "readable" verdict, with Apply on, beside an edited path B nobody checked', async () => {
    const a = deferred()
    vi.mocked(api.vectorValidateEmbedModel).mockImplementationOnce(() => a.promise as never)
    renderWithProviders(<EmbeddingModelCard />)
    const input = await screen.findByDisplayValue('/models/model.gguf')
    fireEvent.change(input, { target: { value: '/models/a.gguf' } })
    fireEvent.blur(input)
    await screen.findByText('Checking the file…')
    // The user keeps typing before the answer for A arrives.
    fireEvent.change(input, { target: { value: '/models/b.gguf' } })
    await act(async () => { a.resolve({ ok: true, size_bytes: 2 * 1024 * 1024 }) })
    expect(vi.mocked(api.vectorValidateEmbedModel)).toHaveBeenCalledTimes(1)
    expect(screen.getByDisplayValue('/models/b.gguf')).toBeInTheDocument()
    // B was never checked: no "Readable GGUF" line for it.
    expect(screen.queryByText('Readable GGUF', { exact: false })).toBeNull()
  })

  it('does not show path A\'s refusal beside a corrected path B', async () => {
    const a = deferred()
    vi.mocked(api.vectorValidateEmbedModel).mockImplementationOnce(() => a.promise as never)
    renderWithProviders(<EmbeddingModelCard />)
    const input = await screen.findByDisplayValue('/models/model.gguf')
    fireEvent.change(input, { target: { value: '/models/typo.gguf' } })
    fireEvent.blur(input)
    await screen.findByText('Checking the file…')
    fireEvent.change(input, { target: { value: '/models/fixed.gguf' } })
    await act(async () => { a.reject(notFound()) })
    expect(screen.getByDisplayValue('/models/fixed.gguf')).toBeInTheDocument()
    // The refusal belongs to /models/typo.gguf, which is no longer in the field.
    expect(screen.queryByTestId('embed-model-check-error')).toBeNull()
  })

  it('keeps "Checking" and Apply off while the newer check is still running', async () => {
    const a = deferred()
    const b = deferred()
    vi.mocked(api.vectorValidateEmbedModel)
      .mockImplementationOnce(() => a.promise as never)
      .mockImplementationOnce(() => b.promise as never)
    renderWithProviders(<EmbeddingModelCard />)
    const input = await screen.findByDisplayValue('/models/model.gguf')
    fireEvent.change(input, { target: { value: '/models/a.gguf' } })
    fireEvent.blur(input)
    await screen.findByText('Checking the file…')
    fireEvent.change(input, { target: { value: '/models/b.gguf' } })
    fireEvent.blur(input)
    expect(vi.mocked(api.vectorValidateEmbedModel)).toHaveBeenCalledTimes(2)
    // The older answer lands while the check for the field's text is pending.
    await act(async () => { a.resolve({ ok: true, size_bytes: 2 * 1024 * 1024 }) })
    expect(screen.getByText('Checking the file…')).toBeInTheDocument()
    expect(applyButton()).toBeDisabled()
    await act(async () => { b.reject(notFound()) })
    expect(await screen.findByTestId('embed-model-check-error')).toHaveTextContent('No file at that path.')
    expect(applyButton()).toBeDisabled()
  })

  it('guard: the answer for the path still in the field is shown', async () => {
    vi.mocked(api.vectorValidateEmbedModel).mockResolvedValue({ ok: true, size_bytes: 2 * 1024 * 1024 } as never)
    renderWithProviders(<EmbeddingModelCard />)
    const input = await screen.findByDisplayValue('/models/model.gguf')
    fireEvent.change(input, { target: { value: '/models/a.gguf' } })
    fireEvent.blur(input)
    await screen.findByText('Readable GGUF', { exact: false })
    expect(applyButton()).toBeEnabled()
  })
})
