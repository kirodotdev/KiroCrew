// The decision-model picker: hosted Jev or a local model on this machine.
//
// Pinned here: the numbers each local option states (share of Jev's accuracy,
// memory, speed), the recommendation derived from the machine's total memory, and
// the write -- a preset id, never an address or a port -- and how the card follows
// the gateway while it downloads, installs and runs a local model.
import { describe, it, expect, afterEach, vi } from 'vitest'
import { act, render, screen, cleanup, fireEvent, waitFor, within } from '@testing-library/react'
import { defaultScheduler, notifyManager, QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { namedCeiling } from '../../test/namedCeiling'

import { api } from '../../api/client'
import type {
  DecisionsLocalModel,
  DecisionsLocalRuntimeData,
  DecisionsProviderData,
  DecisionsRuntimeStatus,
} from '../../api/client/decisions'
import {
  DECISIONS_PROVIDER_QUERY_KEY,
  DecisionsProviderPicker,
  recommendedPreset,
  RUNTIME_POLL_MS,
} from './DecisionsProviderPicker'

const PLUMB: DecisionsLocalModel = {
  id: 'plumb-4b',
  name: 'Plumb-4B',
  model: 'plumb-4b',
  default_port: 8102,
  jev_relative_pct: 103,
  hard_relative_pct: 109,
  peak_ram_gb: 14.8,
  recommended_total_ram_gb: 60,
  p50_secs: 2.4,
  p95_secs: 32,
  timeout_ms: 5000,
  download_bytes: 8_431_584_407,
  installed: false,
}
const LAYA: DecisionsLocalModel = {
  ...PLUMB,
  id: 'laya',
  name: 'Laya',
  model: 'english',
  default_port: 8104,
  jev_relative_pct: 67,
  hard_relative_pct: 47,
  peak_ram_gb: 6,
  recommended_total_ram_gb: 24,
  p50_secs: 0.17,
  p95_secs: 0.51,
  download_bytes: 846_207_419,
}
const STRANDS: DecisionsLocalModel = {
  ...PLUMB,
  id: 'strands-decider-2b',
  name: 'Strands Decider 2B',
  model: 'strands-decider-2b',
  default_port: 8106,
  jev_relative_pct: 84,
  hard_relative_pct: 69,
  peak_ram_gb: 12,
  recommended_total_ram_gb: 48,
  p50_secs: 0.64,
  p95_secs: 11.7,
  download_bytes: 4_639_855_040,
}

const IDLE: DecisionsRuntimeStatus = {
  preset: '',
  state: 'idle',
  port: 0,
  bytes_done: 0,
  bytes_total: 0,
  error: '',
}

function providerOf(
  active: string,
  runtime: Partial<DecisionsRuntimeStatus> = {},
  presets = [PLUMB, LAYA],
): DecisionsProviderData {
  return {
    presets,
    active,
    configured_endpoint: 'https://api.typesafe.ai/v1/systemone',
    runtime: { ...IDLE, ...runtime },
  }
}

async function renderPicker({
  active = 'jev',
  memGb = 32 as number | null,
  frozen = false,
  data = undefined as DecisionsProviderData | undefined,
  consentOn = true,
} = {}) {
  // `null` stands for "the gateway reported no memory figure": an `undefined` here
  // would take the default instead.
  vi.spyOn(api, 'getDecisionsProvider').mockResolvedValue(data ?? providerOf(active))
  vi.spyOn(api, 'system').mockResolvedValue({
    mem_total_gb: memGb ?? undefined,
  } as never)
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  const view = render(
    <QueryClientProvider client={client}>
      <DecisionsProviderPicker frozen={frozen} consentOn={consentOn} />
    </QueryClientProvider>,
  )
  // The machine's memory is a SEPARATE read from the preset list, so a frame that
  // shows the presets says nothing about the recommendation badge, which needs
  // both. Both reads start on mount; wait until neither is still in flight.
  await waitFor(() => expect(client.isFetching()).toBe(0))
  return view
}

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason: unknown) => void
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej })
  return { promise, resolve, reject }
}

/**
 * Ceiling for the status poll's first read. It sits behind a chain: the provider
 * read resolves, the card renders it as busy, and that render turns the status
 * query's `enabled` on, so the read goes out in the commit after it.
 */
const STATUS_POLL_STARTS = namedCeiling('STATUS_POLL_STARTS', 5000)
/** Ceiling for the hosted key field to answer: the provider read (or a re-read after an
 *  invalidation), then the vault index read (`secretsList`) the field waits on, then its
 *  draw inside the hosted entry. Each step is a separate async hop. */
const HOSTED_KEY_FIELD_DRAWS = namedCeiling('HOSTED_KEY_FIELD_DRAWS', 5000)

/**
 * Mount a card whose model is being prepared, with the status poll on a FAKE
 * clock. React Query arms the poll's interval when a status read settles, on
 * whatever setInterval is global at that moment, so the first read is held open
 * until fake timers are on: one armed on the real clock would fire on its own.
 * After this returns, use `settle` and `stepPoll`, never waitFor or findBy:
 * Testing Library's waits do not advance vitest's fake clock.
 */
async function mountPreparing(
  provider: DecisionsProviderData,
  later: () => Promise<DecisionsLocalRuntimeData>,
  observer: ReactNode = null,
) {
  const first = deferred<DecisionsLocalRuntimeData>()
  const providerRead = vi.spyOn(api, 'getDecisionsProvider').mockResolvedValue(provider)
  const status = vi
    .spyOn(api, 'getDecisionsLocalRuntime')
    .mockImplementationOnce(() => first.promise)
    .mockImplementation(later)
  vi.spyOn(api, 'system').mockResolvedValue({ mem_total_gb: 32 } as never)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={client}>
      {observer}
      <DecisionsProviderPicker frozen={false} />
    </QueryClientProvider>,
  )
  // The poll starts in an effect after the frame that shows the provider read.
  await waitFor(() => expect(status).toHaveBeenCalledTimes(1), STATUS_POLL_STARTS)
  vi.useFakeTimers()
  // React Query hands results to React on a setTimeout(0); on the fake clock one
  // queued mid-step lands a millisecond past the step, so run them as microtasks.
  notifyManager.setScheduler(queueMicrotask)
  return { client, providerRead, status, first }
}

/** Run `action` and let everything it settles render. */
const settle = (action: () => void) =>
  act(async () => { action(); await vi.advanceTimersByTimeAsync(0) })
/** Move the fake clock on by whole poll periods. */
const stepPoll = (periods = 1) =>
  act(async () => { await vi.advanceTimersByTimeAsync(RUNTIME_POLL_MS * periods) })

afterEach(() => {
  cleanup()
  vi.useRealTimers()
  notifyManager.setScheduler(defaultScheduler)
  vi.restoreAllMocks()
})

describe('recommendedPreset', () => {
  it('picks the first preset whose memory threshold the machine meets', () => {
    expect(recommendedPreset([PLUMB, LAYA], 64)).toBe('plumb-4b')
    expect(recommendedPreset([PLUMB, LAYA], 60)).toBe('plumb-4b')
    // A 64 GB / 24 GB machine as the gateway reports it, in GiB after reserve.
    expect(recommendedPreset([PLUMB, LAYA], 59.4)).toBe('plumb-4b')
    expect(recommendedPreset([PLUMB, LAYA], 23.4)).toBe('laya')
    expect(recommendedPreset([PLUMB, LAYA], 32)).toBe('laya')
  })

  it('steps down through three presets as memory shrinks, each at four times its peak', () => {
    const all = [PLUMB, STRANDS, LAYA]
    expect(recommendedPreset(all, 64)).toBe('plumb-4b')
    expect(recommendedPreset(all, 59.4)).toBe('plumb-4b')
    expect(recommendedPreset(all, 48)).toBe('strands-decider-2b')
    expect(recommendedPreset(all, 47.0)).toBe('strands-decider-2b')
    expect(recommendedPreset(all, 32)).toBe('laya')
    expect(recommendedPreset(all, 16)).toBe('jev')
  })

  it('falls back to hosted Jev below every threshold or when memory is unknown', () => {
    expect(recommendedPreset([PLUMB, LAYA], 16)).toBe('jev')
    expect(recommendedPreset([PLUMB, LAYA], undefined)).toBe('jev')
    expect(recommendedPreset([PLUMB, LAYA], Number.NaN)).toBe('jev')
    expect(recommendedPreset([PLUMB, LAYA], 0)).toBe('jev')
  })
})

describe('DecisionsProviderPicker', () => {
  it('states each local model against Jev: accuracy, memory and speed', async () => {
    await renderPicker()
    expect(await screen.findByText(/About 103% of Jev's accuracy, 109% on hard decisions/)).toBeTruthy()
    expect(screen.getByText(/About 67% of Jev's accuracy, 47% on hard decisions/)).toBeTruthy()
    expect(screen.getByText(/recommended with 24\s*GB or more/)).toBeTruthy()
  })

  it('marks the model this machine is suited to, and the one in use', async () => {
    await renderPicker({ active: 'jev', memGb: 32 })
    const laya = (await screen.findByText('Laya')).closest('label') as HTMLElement
    expect(laya.textContent).toMatch(/Recommended for this machine's 32\s*GB of memory/)
    const plumb = screen.getByText('Plumb-4B').closest('label') as HTMLElement
    expect(plumb.textContent).not.toMatch(/Recommended/)
    const jev = screen.getByText('Jev, hosted by TypeSafe').closest('label') as HTMLElement
    expect(jev.textContent).toMatch(/In use/)
  })

  it('recommends nothing when the machine memory is unknown', async () => {
    await renderPicker({ memGb: null })
    await screen.findByText('Plumb-4B')
    expect(screen.queryByText(/Recommended for this machine/)).toBeNull()
  })

  it('says what the first use downloads before the reader commits', async () => {
    await renderPicker()
    fireEvent.click(await screen.findByRole('radio', { name: /Plumb-4B/ }))
    expect(screen.getByText(/downloads 8\.4\s*GB of model files and about 1 GB of software/)).toBeTruthy()
    expect(screen.queryByRole('textbox')).toBeNull()
  })

  it('warns what the model costs the rest of the machine, and only for a local model', async () => {
    await renderPicker()
    fireEvent.click(await screen.findByRole('radio', { name: /Plumb-4B/ }))
    expect(
      screen.getByText(/Plumb-4B keeps about 15\s*GB of memory in use.*fewer subagents.*Pick No model to free it/),
    ).toBeTruthy()
    fireEvent.click(screen.getByRole('radio', { name: /Jev, hosted/ }))
    expect(screen.queryByText(/of memory in use/)).toBeNull()
  })

  it('says a downloaded model only needs starting', async () => {
    await renderPicker({
      data: providerOf('jev', {}, [PLUMB, { ...LAYA, installed: true }]),
    })
    fireEvent.click(await screen.findByRole('radio', { name: /Laya/ }))
    // Names the button that is drawn, not one the picker no longer has.
    expect(screen.getByTestId('decisions-preset-note').textContent).toMatch(/starts it when you press the button below/)
    expect(screen.getByRole('button', { name: 'Use Laya' })).toBeInTheDocument()
  })

  it('gives no step for a downloaded model that is already the configured one', async () => {
    await renderPicker({ data: providerOf('laya', {}, [PLUMB, { ...LAYA, installed: true }]) })
    await screen.findByRole('radio', { name: /Laya/ })
    expect(screen.getByTestId('decisions-preset-note').textContent).toBe('Downloaded.')
    expect(screen.queryByRole('button', { name: /^Use / })).toBeNull()
  })

  it('says the administrator does not allow a refused model instead of giving steps', async () => {
    await renderPicker({
      data: {
        ...providerOf('laya', {}, [PLUMB, { ...LAYA, installed: true }]),
        provider_permitted: { jev: true, 'plumb-4b': true, laya: false },
      },
    })
    await screen.findByRole('radio', { name: /Laya/ })
    expect(screen.getByTestId('decisions-preset-note').textContent).toBe(
      'Your administrator does not allow the decision model saved in your settings.',
    )
  })

  it('says the administrator does not allow a refused model while it is prepared', async () => {
    await renderPicker({
      data: {
        ...providerOf('plumb-4b', { preset: 'plumb-4b', state: 'downloading', bytes_done: 1e9, bytes_total: 8.4e9 }),
        provider_permitted: { jev: true, 'plumb-4b': false, laya: true },
      },
    })
    expect(await screen.findByText('Your administrator does not allow the decision model saved in your settings.')).toBeTruthy()
    expect(screen.queryByText(/Decisions are skipped until it is ready/)).toBeNull()
  })

  it('writes a preset id, never an address or a port', async () => {
    const save = vi.spyOn(api, 'saveDecisionsProvider').mockResolvedValue(providerOf('laya'))
    await renderPicker()
    fireEvent.click(await screen.findByRole('radio', { name: /Laya/ }))
    fireEvent.click(screen.getByRole('button', { name: /^Use / }))
    await waitFor(() => expect(save).toHaveBeenCalledWith('laya'))
  })

  it('switches back to hosted Jev', async () => {
    const save = vi.spyOn(api, 'saveDecisionsProvider').mockResolvedValue(providerOf('jev'))
    await renderPicker({ active: 'laya' })
    fireEvent.click(await screen.findByRole('radio', { name: /Jev, hosted by TypeSafe/ }))
    fireEvent.click(screen.getByRole('button', { name: /^Use / }))
    await waitFor(() => expect(save).toHaveBeenCalledWith('jev'))
  })

  it('stops the local model by choosing no model', async () => {
    const save = vi.spyOn(api, 'saveDecisionsProvider').mockResolvedValue(providerOf('none'))
    await renderPicker({ active: 'laya' })
    fireEvent.click(await screen.findByRole('radio', { name: 'No model' }))
    fireEvent.click(screen.getByRole('button', { name: /^Use / }))
    await waitFor(() => expect(save).toHaveBeenCalledWith('none'))
  })

  it('shows download progress for the model being prepared', async () => {
    await renderPicker({
      data: providerOf('plumb-4b', {
        preset: 'plumb-4b',
        state: 'downloading',
        bytes_done: 2.1e9,
        bytes_total: 8.4e9,
      }),
    })
    expect(await screen.findByText(/Downloading the model: 2\.1\s*GB of 8\.4\s*GB/)).toBeTruthy()
    const bar = screen.getByRole('progressbar', {
      name: 'Model download progress',
    }) as HTMLProgressElement
    expect(bar.value).toBe(2.1e9)
  })

  it('says decisions are skipped while preparing, how to stop, and claims no "In use" yet', async () => {
    await renderPicker({
      data: providerOf('plumb-4b', { preset: 'plumb-4b', state: 'downloading', bytes_done: 1e9, bytes_total: 8.4e9 }),
    })
    expect(
      await screen.findByText('Decisions are skipped until it is ready. To stop, pick another model and press the button below.'),
    ).toBeTruthy()
    const plumb = screen.getByText('Plumb-4B').closest('label') as HTMLElement
    expect(plumb.textContent).not.toMatch(/In use/)
  })

  it('claims no "In use" while the Decisions switch is off, and says so under a running model', async () => {
    await renderPicker({ consentOn: false, data: providerOf('laya', { preset: 'laya', state: 'running', port: 8104 }) })
    expect(await screen.findByText(/nothing is sent to it while the Decisions switch above is off/)).toBeTruthy()
    const laya = screen.getByText('Laya').closest('label') as HTMLElement
    expect(laya.textContent).not.toMatch(/In use/)
    expect(screen.queryByText('Running on this machine.')).toBeNull()
  })

  it('never recommends hosted Jev for the machine memory', async () => {
    await renderPicker({ memGb: 4 })
    const jev = (await screen.findByText(/Jev, hosted by TypeSafe/)).closest('label') as HTMLElement
    expect(jev.textContent).not.toMatch(/Recommended/)
  })

  it('marks a local model "In use" once its server runs', async () => {
    await renderPicker({ data: providerOf('laya', { preset: 'laya', state: 'running', port: 8104 }) })
    const laya = (await screen.findByText('Laya')).closest('label') as HTMLElement
    expect(laya.textContent).toMatch(/In use/)
  })

  it('does not recommend a model that just failed to start here', async () => {
    await renderPicker({ memGb: 32, data: providerOf('plumb-4b', { preset: 'plumb-4b', state: 'error', error: 'OOM' }) })
    const plumb = (await screen.findByText('Plumb-4B')).closest('label') as HTMLElement
    expect(plumb.textContent).not.toMatch(/Recommended/)
  })

  it('says so when the progress poll fails, with the hand-off', async () => {
    vi.spyOn(api, 'getDecisionsProvider').mockResolvedValue(
      providerOf('laya', { preset: 'laya', state: 'downloading', bytes_done: 1e8, bytes_total: 8e8 }),
    )
    vi.spyOn(api, 'getDecisionsLocalRuntime').mockRejectedValue(Object.assign(new Error('502'), { status: 502 }))
    vi.spyOn(api, 'system').mockResolvedValue({ mem_total_gb: 32 } as never)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={client}>
        <DecisionsProviderPicker frozen={false} />
      </QueryClientProvider>,
    )
    expect(await screen.findByText(/this progress may be out of date/)).toBeTruthy()
    expect(screen.getByRole('button', { name: /Ask the agent/i })).toBeTruthy()
  })

  it('keeps polling after a failed progress poll, so a download does not freeze', async () => {
    const { status, first } = await mountPreparing(
      providerOf('laya', { preset: 'laya', state: 'downloading', bytes_done: 1e8, bytes_total: 8e8 }),
      () => Promise.resolve({
        runtime: { ...IDLE, preset: 'laya', state: 'downloading', bytes_done: 4e8, bytes_total: 8e8 },
        installed: [],
      }),
    )
    await settle(() => first.reject(Object.assign(new Error('502'), { status: 502 })))
    expect(screen.getByText(/this progress may be out of date/)).toBeTruthy()
    await stepPoll()
    expect(status).toHaveBeenCalledTimes(2)
    expect(screen.queryByText(/this progress may be out of date/)).toBeNull()
    // The second read is what rendered: the provider read said 0.1 GB.
    expect(screen.getByText(/Downloading the model: 0\.4\s*GB of 0\.8\s*GB/)).toBeTruthy()
  })

  it('polls the audit-free status route while the model is being prepared, then stops', async () => {
    const { providerRead, status, first } = await mountPreparing(
      providerOf('laya', { preset: 'laya', state: 'starting', port: 8104 }),
      () => Promise.resolve({ runtime: { ...IDLE, preset: 'laya', state: 'running', port: 8104 }, installed: ['laya'] }),
    )
    expect(screen.getByText(/Starting the model/)).toBeTruthy()
    await settle(() => first.resolve({ runtime: { ...IDLE, preset: 'laya', state: 'starting', port: 8104 }, installed: [] }))
    await stepPoll()
    expect(status).toHaveBeenCalledTimes(2)
    expect(screen.getByText('Running on this machine.')).toBeTruthy()
    // The provider route, which audits and evaluates governance, is read once only.
    expect(providerRead).toHaveBeenCalledTimes(1)
    // Running is settled, so the poll stops however long the card stays open.
    await stepPoll(3)
    expect(status).toHaveBeenCalledTimes(2)
  })

  it('re-reads consent once when a local preset becomes ready, including after a restart', async () => {
    const consent = vi.fn().mockResolvedValue({ enabled: true })
    const ConsentReader = () => {
      useQuery({ queryKey: ['decisionsConsent'], queryFn: consent, staleTime: Infinity })
      return null
    }
    const answers: DecisionsLocalRuntimeData[] = [
      { runtime: { ...IDLE, preset: 'laya', state: 'running', port: 8104 }, installed: ['laya'] },
      { runtime: { ...IDLE, preset: 'laya', state: 'starting', port: 8104 }, installed: ['laya'] },
      { runtime: { ...IDLE, preset: 'laya', state: 'running', port: 8104 }, installed: ['laya'] },
    ]
    const { client, status, first } = await mountPreparing(
      providerOf('laya', { preset: 'laya', state: 'starting', port: 8104 }),
      () => Promise.resolve(answers.shift()!),
      <ConsentReader />,
    )
    expect(consent).toHaveBeenCalledTimes(1)
    await settle(() => first.resolve({ runtime: { ...IDLE, preset: 'laya', state: 'starting', port: 8104 }, installed: [] }))
    await stepPoll()
    expect(consent).toHaveBeenCalledTimes(2)
    await stepPoll(3)
    expect(consent).toHaveBeenCalledTimes(2)

    await act(async () => {
      await client.refetchQueries({ queryKey: [...DECISIONS_PROVIDER_QUERY_KEY, 'runtime'] })
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(status).toHaveBeenCalledTimes(3)
    await stepPoll()
    expect(consent).toHaveBeenCalledTimes(3)
  })

  it('keeps the provider read when the status route answers something malformed', async () => {
    const { first } = await mountPreparing(
      providerOf('plumb-4b', { preset: 'plumb-4b', state: 'downloading', bytes_done: 1e9, bytes_total: 8.4e9 }),
      () => Promise.resolve([] as never),
    )
    // The malformed answer lands and renders inside `settle`, before the card is read.
    await settle(() => first.resolve([] as never))
    expect(screen.getByText(/Downloading the model: 1\s*GB of 8\.4\s*GB/)).toBeTruthy()
  })

  it('reports a model that could not start, with its log and a retry', async () => {
    const save = vi.spyOn(api, 'saveDecisionsProvider').mockResolvedValue(providerOf('laya'))
    await renderPicker({
      data: providerOf('laya', {
        preset: 'laya',
        state: 'error',
        port: 8104,
        error: 'MemoryError: out of memory',
      }),
    })
    expect(await screen.findByText('The model could not be started.')).toBeTruthy()
    expect(screen.getByRole('button', { name: /Ask the agent/i })).toBeTruthy()
    expect(screen.getByText('MemoryError: out of memory')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }))
    await waitFor(() => expect(save).toHaveBeenCalledWith('laya'))
  })

  it('offers to remove a download that is not in use, and only that one', async () => {
    const remove = vi.spyOn(api, 'removeDecisionsLocalModel').mockResolvedValue(providerOf('laya'))
    await renderPicker({
      data: providerOf('laya', { preset: 'laya', state: 'running', port: 8104 }, [
        { ...PLUMB, installed: true },
        { ...LAYA, installed: true },
      ]),
    })
    const button = await screen.findByRole('button', {
      name: /Remove Plumb-4B download \(8\.4\s*GB\)/,
    })
    expect(screen.queryByRole('button', { name: /Remove Laya download/ })).toBeNull()
    fireEvent.click(button)
    await waitFor(() => expect(remove).toHaveBeenCalledWith('plumb-4b'))
  })

  it('offers to remove weights whose environment never built', async () => {
    const remove = vi.spyOn(api, 'removeDecisionsLocalModel').mockResolvedValue(providerOf('jev'))
    await renderPicker({ data: providerOf('jev', {}, [PLUMB, { ...LAYA, downloaded: true }]) })
    fireEvent.click(await screen.findByRole('button', { name: /Remove Laya download/ }))
    await waitFor(() => expect(remove).toHaveBeenCalledWith('laya'))
    expect(screen.queryByRole('button', { name: /Remove Plumb-4B download/ })).toBeNull()
  })

  it('draws every local model not available on a host whose glibc is too old, and recommends none', async () => {
    await renderPicker({
      memGb: 32,
      data: { ...providerOf('jev'), host_glibc: { found: '2.26', required: '2.28' } },
    })
    expect(await screen.findByRole('radio', { name: 'Laya' })).toBeDisabled()
    expect(screen.getByRole('radio', { name: 'Plumb-4B' })).toBeDisabled()
    expect(screen.getAllByText('Needs glibc 2.28 or newer. This machine has 2.26.')).toHaveLength(2)
    expect(screen.queryByText(/Recommended for this machine/)).toBeNull()
    expect(screen.getByRole('radio', { name: /Jev, hosted by TypeSafe/i })).not.toBeDisabled()
  })

  it('offers no retry of a local model on a host whose glibc is too old', async () => {
    await renderPicker({
      data: {
        ...providerOf('laya', { preset: 'laya', state: 'error', port: 8104, error: 'glibc too old' }),
        host_glibc: { found: '2.26', required: '2.28' },
      },
    })
    expect(await screen.findByText('The model could not be started.')).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Try again' })).toBeDisabled()
  })

  it('names the glibc floor, not a download, for a local model saved on a host whose glibc is too old', async () => {
    await renderPicker({ data: { ...providerOf('laya'), host_glibc: { found: '2.26', required: '2.28' } } })
    expect(await screen.findByTestId('decisions-preset-note')).toHaveTextContent(
      'Needs glibc 2.28 or newer. This machine has 2.26.',
    )
  })

  it('offers no save while nothing differs from what is configured', async () => {
    await renderPicker({ active: 'laya' })
    await screen.findByText('Laya')
    expect(screen.queryByRole('button', { name: /^Use / })).toBeNull()
  })

  it('holds every control while the card is frozen', async () => {
    await renderPicker({ frozen: true })
    const radios = await screen.findAllByRole('radio')
    expect(radios.every(r => (r as HTMLInputElement).disabled)).toBe(true)
  })

  it('draws nothing when the gateway has no provider route', async () => {
    vi.spyOn(api, 'getDecisionsProvider').mockRejectedValue(Object.assign(new Error('404'), { status: 404 }))
    vi.spyOn(api, 'system').mockResolvedValue({ mem_total_gb: 32 } as never)
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    })
    const { container } = render(
      <QueryClientProvider client={client}>
        <DecisionsProviderPicker frozen={false} />
      </QueryClientProvider>,
    )
    // On the answer, not the request: before any answer the picker draws nothing too.
    await waitFor(() => expect(client.getQueryState(DECISIONS_PROVIDER_QUERY_KEY)?.status).toBe('error'))
    expect(container.textContent).toBe('')
  })

  it('says a failed read out loud, with the hand-off', async () => {
    vi.spyOn(api, 'getDecisionsProvider').mockRejectedValue(Object.assign(new Error('boom'), { status: 500 }))
    vi.spyOn(api, 'system').mockResolvedValue({ mem_total_gb: 32 } as never)
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    })
    render(
      <QueryClientProvider client={client}>
        <DecisionsProviderPicker frozen={false} />
      </QueryClientProvider>,
    )
    expect(await screen.findByText('Could not read which decision model is configured.')).toBeTruthy()
    expect(screen.getByRole('button', { name: /Ask the agent/i })).toBeTruthy()
  })

  it('says so when the machine memory cannot be read, and still offers the models', async () => {
    vi.spyOn(api, 'getDecisionsProvider').mockResolvedValue(providerOf('jev'))
    vi.spyOn(api, 'system').mockRejectedValue(Object.assign(new Error('boom'), { status: 500 }))
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    })
    render(
      <QueryClientProvider client={client}>
        <DecisionsProviderPicker frozen={false} />
      </QueryClientProvider>,
    )
    expect(
      await screen.findByText("Could not read this machine's memory, so no model is marked as recommended."),
    ).toBeTruthy()
    expect(screen.getByRole('button', { name: /Ask the agent/i })).toBeTruthy()
    expect(screen.getByRole('radio', { name: 'Plumb-4B' })).toBeTruthy()
  })
})

describe('refused hosted default (round-14 repro)', () => {
  it('clears a refused hosted default from the settings, from inside its entry', async () => {
    const save = vi.spyOn(api, 'saveDecisionsProvider').mockResolvedValue(providerOf('none'))
    await renderPicker({ data: { ...providerOf('none'), hosted_permitted: false } })
    // Labelled for what pressing it does, beside the sentence saying the model is saved.
    const button = await screen.findByRole('button', { name: 'Clear from settings' })
    expect(screen.getByTestId('decisions-provider-hosted-entry').contains(button)).toBe(true)
    fireEvent.click(button)
    await waitFor(() => expect(save).toHaveBeenCalledWith('none'))
  })

  it('says the refused model is still saved and what clearing it does', async () => {
    await renderPicker({ data: { ...providerOf('none'), hosted_permitted: false } })
    const line = await screen.findByText(/Jev, hosted by TypeSafe is still saved in your settings, but your administrator does not allow it/)
    expect(line.textContent).toContain('Clear it to stop using decision models')
  })

  it('names the surfaces that still send to the refused model under the recorded consent', async () => {
    await renderPicker({
      data: { ...providerOf('none'), hosted_permitted: false, still_sending: { surfaces: ['slack', 'cron'], unbound: true } },
    })
    const block = await screen.findByTestId('decisions-saved-refused')
    expect(within(block).getByTestId('decisions-still-sending').textContent).toBe(
      'Your messages are still sent to this model from Slack, scheduled jobs, and anywhere else your administrator set no separate rules for. Turn off Decisions to stop.',
    )
  })

  it('says nothing about other surfaces when none still sends', async () => {
    await renderPicker({ data: { ...providerOf('none'), hosted_permitted: false, still_sending: null } })
    await screen.findByTestId('decisions-saved-refused')
    expect(screen.queryByTestId('decisions-still-sending')).toBeNull()
  })

  it('names SageMaker, not Jev, when only the SageMaker host is refused', async () => {
    await renderPicker({
      data: {
        ...providerOf('none'),
        configured_endpoint: 'sagemaker://research/us-west-2/ep',
        hosted_permitted: true,
        sagemaker_permitted: false,
        configured_refused: true,
      },
    })
    expect(await screen.findByText(/Your SageMaker endpoint is still saved in your settings, but your administrator does not allow it/)).toBeTruthy()
    expect(screen.queryByText(/Jev, hosted by TypeSafe is still saved in your settings, but your administrator does not allow it/)).toBeNull()
    expect(screen.getAllByRole('button', { name: 'Clear from settings' })).toHaveLength(1)
  })
})

describe('fleet policy', () => {
  it('draws a refused hosted provider greyed with the administrator wording, and keeps local models choosable', async () => {
    vi.spyOn(api, 'getDecisionsProvider').mockResolvedValue({
      ...providerOf('plumb-4b'),
      hosted_permitted: false,
      local_permitted: true,
    })
    vi.spyOn(api, 'system').mockResolvedValue({ mem_total_gb: 32 } as never)
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    })
    render(
      <QueryClientProvider client={client}>
        <DecisionsProviderPicker frozen={false} />
      </QueryClientProvider>,
    )
    expect(await screen.findByRole('radio', { name: 'Laya' })).not.toBeDisabled()
    // Shown, not hidden: a model that vanished would read as one this build lacks.
    expect(screen.getByRole('radio', { name: /Jev, hosted by TypeSafe/i })).toBeDisabled()
    const hosted = screen.getByTestId('decisions-provider-hosted-entry')
    expect(hosted.textContent).toContain('Not allowed by your administrator')
  })

  it('keeps "No model" choosable when policy withdraws both sides', async () => {
    vi.spyOn(api, 'getDecisionsProvider').mockResolvedValue({
      ...providerOf('laya'),
      hosted_permitted: false,
      local_permitted: false,
    })
    vi.spyOn(api, 'system').mockResolvedValue({ mem_total_gb: 32 } as never)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={client}>
        <DecisionsProviderPicker frozen={false} />
      </QueryClientProvider>,
    )
    expect(await screen.findByRole('radio', { name: 'No model' })).not.toBeDisabled()
    expect(screen.getByRole('radio', { name: 'Plumb-4B' })).toBeDisabled()
  })

  it('recommends no local model when policy withdraws local models', async () => {
    vi.spyOn(api, 'getDecisionsProvider').mockResolvedValue({
      ...providerOf('jev'),
      local_permitted: false,
    })
    vi.spyOn(api, 'system').mockResolvedValue({ mem_total_gb: 32 } as never)
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    })
    render(
      <QueryClientProvider client={client}>
        <DecisionsProviderPicker frozen={false} />
      </QueryClientProvider>,
    )
    expect(await screen.findByRole('radio', { name: 'Laya' })).toBeDisabled()
    expect(screen.getByRole('radio', { name: 'Plumb-4B' })).toBeDisabled()
    expect(screen.getAllByText(/Not allowed by your administrator/i)).toHaveLength(2)
  })
})

describe('SageMaker endpoint', () => {
  const withSageMaker = (
    active: string,
    sagemaker: DecisionsProviderData['sagemaker'] = null,
    available = true,
  ): DecisionsProviderData => ({ ...providerOf(active), sagemaker, sagemaker_available: available })

  it('is offered next to the other models, without fields until chosen', async () => {
    await renderPicker({ data: withSageMaker('jev') })
    expect(await screen.findByRole('radio', { name: 'Your SageMaker endpoint' })).not.toBeChecked()
    expect(screen.queryByLabelText('Endpoint name')).toBeNull()
  })

  it('is not offered by a gateway that reports no SageMaker support', async () => {
    await renderPicker({ data: providerOf('jev') })
    await screen.findByText('Plumb-4B')
    expect(screen.queryByRole('radio', { name: 'Your SageMaker endpoint' })).toBeNull()
  })

  it('shows a configured endpoint selected, with its parts', async () => {
    await renderPicker({
      data: withSageMaker('sagemaker', { endpoint_name: 'decision-model-a', region: 'us-west-2', profile: 'research' }),
    })
    expect(await screen.findByRole('radio', { name: 'Your SageMaker endpoint' })).toBeChecked()
    expect(screen.getByLabelText('Endpoint name')).toHaveValue('decision-model-a')
    expect(screen.getByLabelText('AWS region')).toHaveValue('us-west-2')
    expect(screen.getByLabelText('AWS profile (optional)')).toHaveValue('research')
    expect(screen.queryByRole('button', { name: /^Use / })).toBeNull()
  })

  it('writes the parts, never an address, and leaves an empty profile out', async () => {
    const save = vi.spyOn(api, 'saveDecisionsSageMaker').mockResolvedValue(withSageMaker('sagemaker'))
    await renderPicker({ data: withSageMaker('jev') })
    fireEvent.click(await screen.findByRole('radio', { name: 'Your SageMaker endpoint' }))
    const use = screen.getByRole('button', { name: /^Use / })
    expect(use).toBeDisabled()
    fireEvent.change(screen.getByLabelText('Endpoint name'), { target: { value: ' decision-model-a ' } })
    fireEvent.change(screen.getByLabelText('AWS region'), { target: { value: 'us-west-2' } })
    fireEvent.click(use)
    await waitFor(() => expect(save).toHaveBeenCalledWith({ endpoint_name: 'decision-model-a', region: 'us-west-2', profile: '' }))
  })

  it('sends the body the gateway checks', async () => {
    const put = vi.fn().mockImplementation(async () => new Response('{}'))
    const { createDecisionsEndpoints } = await import('../../api/client/decisions')
    const endpoints = createDecisionsEndpoints({
      get: vi.fn(),
      post: put,
      put,
      del: vi.fn(),
      j: (r: Response) => r.json(),
    } as never)
    await endpoints.scopesAndFeedback.saveDecisionsSageMaker({ endpoint_name: 'a', region: 'us-west-2', profile: '' })
    await endpoints.scopesAndFeedback.saveDecisionsSageMaker({ endpoint_name: 'a', region: 'us-west-2', profile: 'research' })
    expect(put.mock.calls[0]).toEqual([
      '/api/decisions/provider',
      { preset: 'sagemaker', endpoint_name: 'a', region: 'us-west-2' },
    ])
    expect(put.mock.calls[1][1]).toEqual({ preset: 'sagemaker', endpoint_name: 'a', region: 'us-west-2', profile: 'research' })
  })

  it('says a saved endpoint without consent is not sent to yet, and how to start', async () => {
    const saved = { endpoint_name: 'decision-model-a', region: 'us-west-2', profile: '' }
    await renderPicker({ consentOn: false, data: withSageMaker('sagemaker', saved) })
    const line = await screen.findByText(/Not sending decisions to this endpoint yet/)
    expect(line).toHaveTextContent('“Decisions” switch at the top of this card')
    expect(line).toHaveTextContent("“Also send screenshots of the agent's browser tab” under Browser steps: pick and check")
    expect(screen.queryByText('In use')).toBeNull()
    // An edited draft is not the saved endpoint, so the line no longer describes it.
    fireEvent.change(screen.getByLabelText('Endpoint name'), { target: { value: 'decision-model-b' } })
    expect(screen.queryByText(/Not sending decisions/)).toBeNull()
  })

  it('says nothing about sending before the endpoint is saved, or once consent stands', async () => {
    const view = await renderPicker({ consentOn: false, data: withSageMaker('jev') })
    fireEvent.click(await screen.findByRole('radio', { name: 'Your SageMaker endpoint' }))
    expect(screen.getByLabelText('Endpoint name')).toBeInTheDocument()
    expect(screen.queryByText(/Not sending decisions/)).toBeNull()
    view.unmount()
    await renderPicker({
      data: withSageMaker('sagemaker', { endpoint_name: 'decision-model-a', region: 'us-west-2', profile: '' }),
    })
    expect(await screen.findByText('In use')).toBeInTheDocument()
    expect(screen.queryByText(/Not sending decisions/)).toBeNull()
  })

  it('offers a save when the configured endpoint is edited', async () => {
    await renderPicker({
      data: withSageMaker('sagemaker', { endpoint_name: 'decision-model-a', region: 'us-west-2', profile: '' }),
    })
    fireEvent.change(await screen.findByLabelText('Endpoint name'), { target: { value: 'decision-model-b' } })
    expect(screen.getByRole('button', { name: /^Use / })).not.toBeDisabled()
  })

  it('says which field the gateway refused', async () => {
    const { ApiError } = await import('../../api/apiError')
    vi.spyOn(api, 'saveDecisionsSageMaker').mockRejectedValue(
      new ApiError('bad', 400, JSON.stringify({ code: 'decisions_provider_sagemaker_invalid', field: 'region' })),
    )
    await renderPicker({ data: withSageMaker('jev') })
    fireEvent.click(await screen.findByRole('radio', { name: 'Your SageMaker endpoint' }))
    fireEvent.change(screen.getByLabelText('Endpoint name'), { target: { value: 'model' } })
    fireEvent.change(screen.getByLabelText('AWS region'), { target: { value: 'nowhere' } })
    fireEvent.click(screen.getByRole('button', { name: /^Use / }))
    expect(await screen.findByText('Use an AWS region code, such as us-west-2.')).toBeTruthy()
  })

  it('tests the connection and reports the answer time or the reason', async () => {
    const test = vi
      .spyOn(api, 'testDecisionsSageMaker')
      .mockResolvedValueOnce({ ok: true, latency_ms: 1234, error: '', message: '' })
      .mockResolvedValueOnce({ ok: false, latency_ms: 40, error: 'credentials', message: 'AWS refused the credentials (ExpiredTokenException)' })
    await renderPicker({
      data: withSageMaker('sagemaker', { endpoint_name: 'decision-model-a', region: 'us-west-2', profile: '' }),
    })
    fireEvent.click(await screen.findByRole('button', { name: 'Test connection' }))
    expect(await screen.findByText(/Connected\. The endpoint answered in 1\.2\s*s/)).toBeTruthy()
    expect(test).toHaveBeenCalledWith({ endpoint_name: 'decision-model-a', region: 'us-west-2', profile: '' })
    fireEvent.click(screen.getByRole('button', { name: 'Test connection' }))
    expect(await screen.findByText("AWS credentials were missing or refused. Refresh this machine's AWS credentials, then test again.")).toBeTruthy()
    expect(screen.getByText(/ExpiredTokenException/)).toBeTruthy()
  })

  it('says what to install when the gateway has no boto3, and holds the fields', async () => {
    await renderPicker({ data: withSageMaker('jev', null, false) })
    fireEvent.click(await screen.findByRole('radio', { name: 'Your SageMaker endpoint' }))
    expect(screen.getByText(/pip install "boto3>=1\.34,<2"/)).toBeTruthy()
    expect(screen.getByLabelText('Endpoint name')).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Test connection' })).toBeDisabled()
  })

  it('is refused with the hosted provider when a gateway without its own answer withdraws the hosted side', async () => {
    await renderPicker({ data: { ...withSageMaker('none'), hosted_permitted: false } })
    await screen.findByText('Plumb-4B')
    expect(screen.getByRole('radio', { name: 'Your SageMaker endpoint' })).toBeDisabled()
  })

  it('is refused when the ceiling permits no SageMaker runtime host, while the hosted provider stays', async () => {
    await renderPicker({ data: { ...withSageMaker('none'), sagemaker_permitted: false } })
    await screen.findByText('Plumb-4B')
    expect(screen.getByRole('radio', { name: 'Your SageMaker endpoint' })).toBeDisabled()
    expect(screen.getByRole('radio', { name: /Jev, hosted by TypeSafe/i })).not.toBeDisabled()
  })

  it('on a ceiling that allows only SageMaker and loopback, offers SageMaker and local models and no hosted default', async () => {
    await renderPicker({
      data: {
        ...withSageMaker('sagemaker', { endpoint_name: 'decision-model-a', region: 'us-west-2', profile: '' }),
        hosted_permitted: false,
        sagemaker_permitted: true,
      },
    })
    // SageMaker has its own answer, apart from the hosted default's.
    const sagemaker = await screen.findByRole('radio', { name: 'Your SageMaker endpoint' })
    expect(sagemaker).toBeChecked()
    expect(sagemaker).not.toBeDisabled()
    expect(screen.getByLabelText('Endpoint name')).toHaveValue('decision-model-a')
    expect(screen.getByLabelText('AWS region')).toHaveValue('us-west-2')
    expect(screen.getByRole('radio', { name: /Jev, hosted by TypeSafe/i })).toBeDisabled()
    expect(screen.getByRole('radio', { name: 'Laya' })).not.toBeDisabled()
  })
})

describe('a failed re-read of the provider', () => {
  it('keeps a typed key, holds its save, and says the read failed', async () => {
    vi.spyOn(api, 'secretsList').mockResolvedValue({ names: [] } as never)
    const read = vi.spyOn(api, 'getDecisionsProvider').mockResolvedValue(providerOf('jev'))
    vi.spyOn(api, 'system').mockResolvedValue({ mem_total_gb: 32 } as never)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={client}>
        <DecisionsProviderPicker frozen={false} />
      </QueryClientProvider>,
    )
    const field = await screen.findByLabelText('Jev API key', {}, HOSTED_KEY_FIELD_DRAWS)
    fireEvent.change(field, { target: { value: 'sk-draft-not-saved' } })
    expect(screen.getByRole('button', { name: 'Save key' })).not.toBeDisabled()
    // A policy change re-reads the provider, and that read fails.
    read.mockRejectedValue(new Error('gateway busy'))
    await act(async () => {
      await client.invalidateQueries({ queryKey: DECISIONS_PROVIDER_QUERY_KEY })
    })
    await waitFor(() => {
      expect(screen.getByText('Could not read which decision model is configured.')).toBeInTheDocument()
    }, HOSTED_KEY_FIELD_DRAWS)
    // The editor is the same one, draft intact, and nothing can be written meanwhile.
    expect(screen.getByLabelText('Jev API key')).toHaveValue('sk-draft-not-saved')
    expect(screen.getByRole('button', { name: 'Save key' })).toBeDisabled()
  })
})

describe('a refused hosted default still configured', () => {
  it('selects nothing, marks the saved model as saved and refused, and offers to clear it', async () => {
    await renderPicker({
      data: {
        ...providerOf('none'),
        configured_endpoint: 'https://api.typesafe.ai/v1/systemone',
        hosted_permitted: false,
        provider_permitted: { jev: false, 'plumb-4b': true, laya: true },
      },
    })
    // "No model" is not what is saved, so it is not drawn selected, and nothing is In use.
    expect(screen.getByRole('radio', { name: 'No model' })).not.toBeChecked()
    expect(screen.getAllByRole('radio').filter(r => (r as HTMLInputElement).checked)).toEqual([])
    expect(screen.queryByText('In use')).toBeNull()
    const hosted = screen.getByRole('radio', { name: /Jev, hosted by TypeSafe/ }).closest('label') as HTMLElement
    expect(hosted.textContent).toContain('Saved, not allowed')
    const clear = screen.getByRole('button', { name: 'Clear from settings' })
    expect(screen.getByTestId('decisions-provider-hosted-entry').contains(clear)).toBe(true)
    // The one button that writes it: none at the foot of the picker as well.
    expect(screen.queryByRole('button', { name: /^Use / })).toBeNull()
    expect(screen.queryByText(/keeps answering until you press/)).toBeNull()
    // Picking No model takes over with the usual button, and the entry's goes.
    fireEvent.click(screen.getByRole('radio', { name: 'No model' }))
    expect(screen.getByRole('button', { name: 'Use no model' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Clear from settings' })).toBeNull()
  })
})

describe('the hosted key under a policy change', () => {
  it('keeps a typed key when the policy starts refusing the hosted provider', async () => {
    vi.spyOn(api, 'secretsList').mockResolvedValue({ names: [] } as never)
    const read = vi.spyOn(api, 'getDecisionsProvider').mockResolvedValue(providerOf('jev'))
    vi.spyOn(api, 'system').mockResolvedValue({ mem_total_gb: 32 } as never)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={client}>
        <DecisionsProviderPicker frozen={false} />
      </QueryClientProvider>,
    )
    fireEvent.change(await screen.findByLabelText('Jev API key', {}, HOSTED_KEY_FIELD_DRAWS), {
      target: { value: 'sk-draft-not-saved' },
    })
    read.mockResolvedValue({ ...providerOf('none'), provider_permitted: { jev: false, 'plumb-4b': true, laya: true } })
    await act(async () => {
      await client.invalidateQueries({ queryKey: DECISIONS_PROVIDER_QUERY_KEY })
    })
    await waitFor(
      () => expect(screen.getByRole('radio', { name: /Jev, hosted by TypeSafe/i })).toBeDisabled(),
      HOSTED_KEY_FIELD_DRAWS,
    )
    // Hidden with its entry refused, not unmounted: the draft is still there.
    expect(screen.getByTestId('decisions-hosted-key')).not.toBeVisible()
    expect(screen.getByLabelText('Jev API key')).toHaveValue('sk-draft-not-saved')
  })
})

describe('the switch button names what it switches to', () => {
  it('names the picked model, and says no model for No model', async () => {
    await renderPicker({ active: 'jev' })
    fireEvent.click(screen.getByRole('radio', { name: 'Laya' }))
    expect(screen.getByRole('button', { name: 'Use Laya' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('radio', { name: 'No model' }))
    expect(screen.getByRole('button', { name: 'Use no model' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Use Laya' })).toBeNull()
  })
})

describe('the hosted provider entry holds its own API key', () => {
  it('draws the key field inside the hosted entry while that entry is chosen, and nowhere else', async () => {
    vi.spyOn(api, 'secretsList').mockResolvedValue({ names: [] } as never)
    await renderPicker({ active: 'jev' })
    const entry = screen.getByTestId('decisions-provider-hosted-entry')
    await waitFor(
      () => expect(entry.querySelector('[data-testid="decisions-hosted-key"]')).not.toBeNull(),
      HOSTED_KEY_FIELD_DRAWS,
    )
    expect(screen.getAllByTestId('decisions-hosted-key')).toHaveLength(1)
    // Choosing another model closes it: the key is not a shared setting.
    fireEvent.click(screen.getByRole('radio', { name: 'Laya' }))
    expect(screen.getByTestId('decisions-hosted-key')).not.toBeVisible()
  })

  it('keeps a typed, unsaved key while another model is looked at', async () => {
    vi.spyOn(api, 'secretsList').mockResolvedValue({ names: [] } as never)
    await renderPicker({ active: 'jev' })
    const field = await screen.findByLabelText('Jev API key', {}, HOSTED_KEY_FIELD_DRAWS)
    fireEvent.change(field, { target: { value: 'sk-draft-not-saved' } })
    fireEvent.click(screen.getByRole('radio', { name: 'Laya' }))
    expect(screen.getByTestId('decisions-hosted-key')).not.toBeVisible()
    fireEvent.click(screen.getByRole('radio', { name: /Jev, hosted by TypeSafe/i }))
    // The same editor, draft intact: unmounting it would have dropped the key.
    expect(screen.getByTestId('decisions-hosted-key')).toBeVisible()
    expect(screen.getByLabelText('Jev API key')).toHaveValue('sk-draft-not-saved')
  })

  it('carries the search anchor for its key on the entry, the one element that does', async () => {
    vi.spyOn(api, 'secretsList').mockResolvedValue({ names: [] } as never)
    await renderPicker({ active: 'jev' })
    await screen.findByTestId('decisions-hosted-key', {}, HOSTED_KEY_FIELD_DRAWS)
    const anchors = document.querySelectorAll('[data-setting-id="developer.jev-api-key"]')
    expect(Array.from(anchors)).toEqual([screen.getByTestId('decisions-provider-hosted-entry')])
    expect(anchors[0].getAttribute('data-setting-flash')).toBe('neutral')
  })

  it('draws no key field for a hosted provider the administrator does not allow', async () => {
    vi.spyOn(api, 'secretsList').mockResolvedValue({ names: [] } as never)
    await renderPicker({
      data: { ...providerOf('none'), provider_permitted: { jev: false, 'plumb-4b': true, laya: true } },
    })
    expect(screen.getByRole('radio', { name: /Jev, hosted by TypeSafe/i })).toBeDisabled()
    expect(screen.queryByTestId('decisions-hosted-key')).toBeNull()
  })
})
