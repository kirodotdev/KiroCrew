/**
 * The model picker shows the list this browser saved last time while
 * `GET /api/models` loads, instead of `auto` alone, and the live answer then
 * replaces it. On a slow network that answer can take seconds. The saved list
 * is keyed by account and by the harness and engine the config names, so a
 * switch never shows another route's models.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import type { ReactNode } from 'react'
import { renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

vi.mock('../api/client', () => ({
  api: { models: vi.fn(), kirocrewConfig: vi.fn() },
}))

import { api } from '../api/client'
import { AcpAdapter, rereadModelsAfterSwitch } from '../providers/adapters/acp'
import { markModelsCold, markModelsDegraded } from '../providers/modelListHealth'
import { useAvailableModelsQuery } from '../hooks/useAvailableModels'

const models = api.models as unknown as ReturnType<typeof vi.fn>
const kirocrewConfig = api.kirocrewConfig as unknown as ReturnType<typeof vi.fn>
const NOW = new Date('2026-11-28T12:00:00Z')
const CACHE_KEY = 'kc.acp.models.v1'
const RELAY = { agent: { acp_backend: 'kas', kas_bundle: false } }
const BUNDLE = { agent: { acp_backend: 'kas', kas_bundle: true } }
const RELAY_ROUTE = 'kas|false'

function save(names: string[], extra: Record<string, unknown> = { route: RELAY_ROUTE }): void {
  localStorage.setItem(
    CACHE_KEY,
    JSON.stringify({ ts: NOW.getTime(), models: names.map(name => ({ name, description: '' })), ...extra }),
  )
}

function savedEntry(): { route?: string; models: { name: string }[] } | null {
  const raw = localStorage.getItem(CACHE_KEY)
  return raw ? JSON.parse(raw) : null
}

function renderModels(backend?: string) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>
  const view = renderHook(() => useAvailableModelsQuery(backend === undefined ? {} : { backend }), { wrapper })
  return { ...view, qc }
}

const names = (list: { name: string }[]) => list.map(m => m.name)

/** `api.models` held open until the test answers it. */
function holdModels(): (rows: { model_name: string }[]) => void {
  let answer: (rows: { model_name: string }[]) => void = () => {}
  models.mockImplementation(() => new Promise(resolve => { answer = resolve }))
  return rows => answer(rows)
}

beforeEach(async () => {
  vi.clearAllMocks()
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(NOW)
  localStorage.clear()
  markModelsDegraded('acp', false)
  markModelsCold('acp', false)
  kirocrewConfig.mockResolvedValue(RELAY)
  // Each test starts with the page knowing the relay route, as a page that read its config does.
  new AcpAdapter().noteModelsConfig(RELAY)
})

afterEach(() => {
  vi.useRealTimers()
})

describe('saved model list while /api/models loads', () => {
  it('shows the saved list once the config names its route, then the live answer', async () => {
    save(['auto', 'model-a', 'model-b'])
    const answer = holdModels()
    const { result } = renderModels()

    await waitFor(() => expect(names(result.current.data)).toEqual(['auto', 'model-a', 'model-b']))
    expect(models).toHaveBeenCalledTimes(1)
    // A writer gated on isSuccess (Settings > Chat's select all) waits for the live list.
    expect(result.current.isSuccess).toBe(false)

    answer([{ model_name: 'auto' }, { model_name: 'model-c' }])
    await waitFor(() => expect(names(result.current.data)).toEqual(['auto', 'model-c']))
    expect(result.current.isSuccess).toBe(true)
    expect(savedEntry()?.route).toBe(RELAY_ROUTE)
  })

  it('never shows the saved list after an engine switch in this browser (F4)', async () => {
    save(['auto', 'relay-model'])
    new AcpAdapter().noteModelsConfig(BUNDLE)
    kirocrewConfig.mockResolvedValue(BUNDLE)
    holdModels()
    const { result, qc } = renderModels()
    expect(names(result.current.data)).toEqual(['auto'])

    await waitFor(() => expect(qc.getQueryData(['kirocrewConfig'])).toEqual(BUNDLE))
    expect(names(result.current.data)).toEqual(['auto'])
  })

  it('drops the guessed list once the config names another route', async () => {
    save(['auto', 'relay-model'])
    kirocrewConfig.mockResolvedValue({ agent: { acp_backend: 'claude' } })
    holdModels()
    const { result } = renderModels()
    expect(names(result.current.data)).toEqual(['auto', 'relay-model'])

    await waitFor(() => expect(names(result.current.data)).toEqual(['auto']))
  })

  it('shows the saved list before the config answers, for the route last read', () => {
    save(['auto', 'model-a'])
    kirocrewConfig.mockImplementation(() => new Promise(() => {}))
    holdModels()
    const { result } = renderModels()
    expect(names(result.current.data)).toEqual(['auto', 'model-a'])
  })

  it('shows nothing saved before the config answers when no route was ever read', () => {
    save(['auto', 'model-a'])
    localStorage.removeItem('kc.acp.route.v1')
    kirocrewConfig.mockImplementation(() => new Promise(() => {}))
    holdModels()
    const { result } = renderModels()
    expect(names(result.current.data)).toEqual(['auto'])
  })

  it('never shows an unstamped list up front, since nothing says its route', () => {
    save(['auto', 'model-a'], {})
    expect(new AcpAdapter().savedAvailableModels(RELAY)).toBeNull()
  })

  it('does not save a list whose route changed while it was in flight', async () => {
    const answer = holdModels()
    const adapter = new AcpAdapter()
    const pending = adapter.fetchAvailableModels()
    adapter.noteModelsConfig(BUNDLE)
    answer([{ model_name: 'auto' }, { model_name: 'relay-model' }])
    await pending
    expect(savedEntry()).toBeNull()
  })

  it('a failed read after an engine switch never falls back to the old engine\'s list', async () => {
    save(['auto', 'relay-model'])
    const adapter = new AcpAdapter()
    adapter.noteModelsConfig(BUNDLE)
    models.mockRejectedValue(new Error('503'))
    expect(names(await adapter.fetchAvailableModels())).toEqual(['auto'])
  })

  it('a failed read still falls back to a list saved before lists carried a route', async () => {
    save(['auto', 'model-a'], {})
    models.mockRejectedValue(new Error('503'))
    expect(names(await new AcpAdapter().fetchAvailableModels())).toEqual(['auto', 'model-a'])
  })

  it('never shows the configured list for another backend', async () => {
    save(['auto', 'model-a'])
    holdModels()
    const { result } = renderModels('claude')
    expect(names(result.current.data)).toEqual(['auto'])
    expect(kirocrewConfig).not.toHaveBeenCalled()
  })

  it('never shows another account\'s saved list', () => {
    save(['auto', 'model-a'], { route: RELAY_ROUTE, account: 'other' })
    localStorage.setItem('kc.acp.account.v1', 'me')
    expect(new AcpAdapter().savedAvailableModels(RELAY)).toBeNull()
  })

  it('never shows a list past its time limit', () => {
    save(['auto', 'model-a'])
    vi.setSystemTime(NOW.getTime() + 25 * 60 * 60 * 1000)
    expect(new AcpAdapter().savedAvailableModels(RELAY)).toBeNull()
  })
})

describe('a saved switch (rereadModelsAfterSwitch)', () => {
  it('drops the old list at once, saves nothing until the config answers, then records and saves the new route', async () => {
    models.mockResolvedValue([{ model_name: 'auto' }, { model_name: 'relay-model' }])
    const { result, qc } = renderModels()
    await waitFor(() => expect(names(result.current.data)).toEqual(['auto', 'relay-model']))
    await waitFor(() => expect(savedEntry()?.route).toBe(RELAY_ROUTE))

    const pendingConfig: ((c: unknown) => void)[] = []
    const answerConfig = (c: unknown) => {
      kirocrewConfig.mockResolvedValue(c)
      pendingConfig.splice(0).forEach(resolve => resolve(c))
    }
    kirocrewConfig.mockImplementation(() => new Promise(resolve => { pendingConfig.push(resolve) }))
    models.mockResolvedValue([{ model_name: 'auto' }, { model_name: 'bundle-model' }])
    const switched = rereadModelsAfterSwitch(qc)

    await waitFor(() => expect(names(result.current.data)).not.toContain('relay-model'))
    await waitFor(() => expect(names(result.current.data)).toEqual(['auto', 'bundle-model']))
    expect(savedEntry()).toBeNull()

    answerConfig(BUNDLE)
    await switched
    expect(localStorage.getItem('kc.acp.route.v1')).toBe('kas|true')
    await waitFor(() => expect(savedEntry()?.route).toBe('kas|true'))
  })
})

describe('a list saved before the page knows its route', () => {
  it('is stamped with the first route the config names', async () => {
    vi.resetModules()
    const { AcpAdapter: FreshAdapter } = await import('../providers/adapters/acp')
    const { api: freshApi } = await import('../api/client')
    ;(freshApi.models as unknown as ReturnType<typeof vi.fn>).mockResolvedValue([{ model_name: 'auto' }, { model_name: 'model-a' }])
    const adapter = new FreshAdapter()

    await adapter.fetchAvailableModels()
    expect(savedEntry()?.route).toBeUndefined()

    adapter.noteModelsConfig(RELAY)
    expect(savedEntry()?.route).toBe(RELAY_ROUTE)
    expect(names(adapter.savedAvailableModels(RELAY) ?? [])).toEqual(['auto', 'model-a'])
  })

  it('is stamped when the config is read while it is in flight', async () => {
    vi.resetModules()
    const { AcpAdapter: FreshAdapter } = await import('../providers/adapters/acp')
    const { api: freshApi } = await import('../api/client')
    let answer: (rows: { model_name: string }[]) => void = () => {}
    ;(freshApi.models as unknown as ReturnType<typeof vi.fn>).mockImplementation(() => new Promise(resolve => { answer = resolve }))
    const adapter = new FreshAdapter()

    const pending = adapter.fetchAvailableModels()
    adapter.noteModelsConfig(RELAY)
    answer([{ model_name: 'auto' }, { model_name: 'model-a' }])
    await pending

    expect(savedEntry()?.route).toBe(RELAY_ROUTE)
    expect(names(adapter.savedAvailableModels(RELAY) ?? [])).toEqual(['auto', 'model-a'])
  })

  it('is not saved when the route moved while it was in flight', async () => {
    vi.resetModules()
    const { AcpAdapter: FreshAdapter } = await import('../providers/adapters/acp')
    const { api: freshApi } = await import('../api/client')
    let answer: (rows: { model_name: string }[]) => void = () => {}
    ;(freshApi.models as unknown as ReturnType<typeof vi.fn>).mockImplementation(() => new Promise(resolve => { answer = resolve }))
    const adapter = new FreshAdapter()

    const pending = adapter.fetchAvailableModels()
    adapter.noteModelsConfig(RELAY)
    adapter.noteModelsConfig(BUNDLE)
    answer([{ model_name: 'auto' }, { model_name: 'relay-model' }])
    await pending

    expect(savedEntry()).toBeNull()
  })
})

describe('a saved list found at load is unconfirmed until the first live answer', () => {
  it('reads as unconfirmed (so a pin keeps its name), then clears on the live answer', async () => {
    save(['auto', 'model-a'])
    vi.resetModules()
    const health = await import('../providers/modelListHealth')
    const { AcpAdapter: FreshAdapter } = await import('../providers/adapters/acp')
    const { api: freshApi } = await import('../api/client')

    expect(health.modelListRefetchInterval({ queryKey: ['available-models', 'acp'] })).toBe(8_000)

    ;(freshApi.models as unknown as ReturnType<typeof vi.fn>).mockResolvedValue([{ model_name: 'auto' }, { model_name: 'model-a' }])
    await new FreshAdapter().fetchAvailableModels()
    expect(health.modelListRefetchInterval({ queryKey: ['available-models', 'acp'] })).toBe(false)
  })
})
