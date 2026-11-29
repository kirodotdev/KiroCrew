/**
 * The model picker offers the provider's saved list until the first live answer
 * replaces it, so a slow `/api/models` no longer leaves it on Auto alone.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import type { ReactNode } from 'react'
import { renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

import type { ModelInfo } from '../providers/types'

const provider = {
  id: 'acp',
  fetchAvailableModels: vi.fn<(backend?: string) => Promise<ModelInfo[]>>(),
  cachedAvailableModels: vi.fn<(backend?: string) => ModelInfo[] | null>(),
}

vi.mock('../providers', () => ({ useProvider: () => provider }))

import { useAvailableModelsQuery } from '../hooks/useAvailableModels'

const SAVED: ModelInfo[] = [{ name: 'claude-opus-5', description: 'saved' }, { name: 'auto', description: '' }]
const LIVE: ModelInfo[] = [{ name: 'auto', description: '' }, { name: 'gpt-5.6-sol', description: 'live' }]

function render(backend?: string) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>
  return renderHook(() => useAvailableModelsQuery({ backend }), { wrapper })
}

const names = (rows: ModelInfo[]) => rows.map(m => m.name)

describe('useAvailableModelsQuery before the first answer', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    provider.cachedAvailableModels.mockReturnValue(SAVED)
  })

  it('offers the saved list, Auto first, and swaps in the live list when it arrives', async () => {
    let answer: (rows: ModelInfo[]) => void = () => {}
    provider.fetchAvailableModels.mockReturnValue(new Promise(r => { answer = r }))
    const { result } = render()

    expect(names(result.current.data)).toEqual(['auto', 'claude-opus-5'])
    // Not a live answer: the surfaces that wait for one still wait.
    expect(result.current.isSuccess).toBe(false)

    answer(LIVE)
    await waitFor(() => expect(names(result.current.data)).toEqual(['auto', 'gpt-5.6-sol']))
    expect(result.current.isSuccess).toBe(true)
  })

  it('offers Auto alone when nothing is saved, as before', () => {
    provider.cachedAvailableModels.mockReturnValue(null)
    provider.fetchAvailableModels.mockReturnValue(new Promise(() => {}))
    const { result } = render()

    expect(names(result.current.data)).toEqual(['auto'])
  })

  it('asks the provider for the picker\'s own backend, so another harness never gets the configured list', () => {
    provider.cachedAvailableModels.mockImplementation(backend => (backend === undefined ? SAVED : null))
    provider.fetchAvailableModels.mockReturnValue(new Promise(() => {}))
    const { result } = render('claude')

    expect(provider.cachedAvailableModels).toHaveBeenCalledWith('claude')
    expect(names(result.current.data)).toEqual(['auto'])
  })
})
