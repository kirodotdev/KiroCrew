import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { createConnectedTestStore } from './helpers'
import RegistryManager from '../components/RegistryManager'

const mockListRegistries = vi.fn()
const mockUpdateRegistries = vi.fn()

vi.mock('../api/client', () => ({
  api: {
    listRegistries: (...args: unknown[]) => mockListRegistries(...args),
    updateRegistries: (...args: unknown[]) => mockUpdateRegistries(...args),
    refreshRegistries: vi.fn(),
  },
}))

const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
const Wrapper = ({ children }: { children: React.ReactNode }) => (
  <Provider store={createConnectedTestStore()}><QueryClientProvider client={qc}>{children}</QueryClientProvider></Provider>
)

const saved = [
  { name: 'Team apps', repo: 'team-apps', branch: 'main' },
  { name: 'Data apps', repo: 'data-apps', branch: 'main' },
]

function deferred<T>() {
  let resolve!: (v: T) => void
  const promise = new Promise<T>((r) => { resolve = r })
  return { promise, resolve }
}

/** Opens the form, types a repo and clicks Add; `pressEnter` also submits from the field. */
async function tryToAdd(repo: string, { pressEnter = false } = {}) {
  fireEvent.click(await screen.findByText('Add Registry'))
  const input = screen.getByPlaceholderText(/app-registry/)
  fireEvent.change(input, { target: { value: repo } })
  fireEvent.click(screen.getAllByText('Add Registry').at(-1)!)
  if (pressEnter) fireEvent.keyDown(input, { key: 'Enter' })
}

const submitButton = () => screen.getAllByRole('button', { name: 'Add Registry' }).at(-1)!

describe('RegistryManager: adding a registry never replaces a list it could not read', () => {
  beforeEach(() => {
    mockListRegistries.mockReset()
    mockUpdateRegistries.mockReset()
    mockUpdateRegistries.mockResolvedValue({ ok: true, registries: [] })
    qc.clear()
  })

  it('sends no PUT after the read failed, and sends the saved rows once Retry reads them', async () => {
    mockListRegistries.mockRejectedValue(new Error('registry list unavailable'))
    render(<RegistryManager />, { wrapper: Wrapper })
    await screen.findByText(/registry list unavailable/)
    await tryToAdd('new-apps', { pressEnter: true })
    expect(submitButton()).toBeDisabled()

    mockListRegistries.mockResolvedValue({ registries: saved })
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    await screen.findByText('Team apps')
    expect(mockUpdateRegistries).not.toHaveBeenCalled()

    fireEvent.click(submitButton())
    await waitFor(() => expect(mockUpdateRegistries).toHaveBeenCalledTimes(1))
    expect(mockUpdateRegistries.mock.calls[0][0]).toEqual([
      ...saved,
      { name: '', repo: 'new-apps', branch: '' },
    ])
  })

  it('says the list could not be read, with no dismiss, instead of reporting none configured', async () => {
    mockListRegistries.mockRejectedValue(new Error('registry list unavailable'))
    render(<RegistryManager />, { wrapper: Wrapper })
    expect(await screen.findByText("Couldn't load your registries.")).toBeInTheDocument()
    expect(screen.getByText(/registry list unavailable/)).toBeInTheDocument()
    expect(screen.queryByText('No external registries')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /dismiss/i })).not.toBeInTheDocument()
  })

  it('sends no PUT while the read is still in flight', async () => {
    const pending = deferred<{ registries: typeof saved }>()
    mockListRegistries.mockReturnValue(pending.promise)
    render(<RegistryManager />, { wrapper: Wrapper })
    await tryToAdd('new-apps', { pressEnter: true })
    expect(submitButton()).toBeDisabled()

    pending.resolve({ registries: saved })
    await screen.findByText('Team apps')
    expect(mockUpdateRegistries).not.toHaveBeenCalled()
  })

  it('keeps the saved rows in the PUT when the list loaded (unchanged path)', async () => {
    mockListRegistries.mockResolvedValue({ registries: saved })
    render(<RegistryManager />, { wrapper: Wrapper })
    await screen.findByText('Team apps')
    await tryToAdd('new-apps')
    await waitFor(() => expect(mockUpdateRegistries).toHaveBeenCalledTimes(1))
    expect(mockUpdateRegistries.mock.calls[0][0]).toEqual([
      ...saved,
      { name: '', repo: 'new-apps', branch: '' },
    ])
  })

  it('sends a one-row PUT when the list loaded and was empty (unchanged path)', async () => {
    mockListRegistries.mockResolvedValue({ registries: [] })
    render(<RegistryManager />, { wrapper: Wrapper })
    await screen.findByText('No external registries')
    await tryToAdd('new-apps')
    await waitFor(() => expect(mockUpdateRegistries).toHaveBeenCalledTimes(1))
    expect(mockUpdateRegistries.mock.calls[0][0]).toEqual([{ name: '', repo: 'new-apps', branch: '' }])
  })
})
