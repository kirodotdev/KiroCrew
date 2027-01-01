/**
 * SettingsTab — Knowledge page ingestion settings.
 *
 * Covers: render, commit-on-blur validation, the extraction-effort select,
 * error banner. The extraction model / effort / pool-size rows live HERE
 * (this tab is the single home for the Knowledge LLM-pool knobs); ChatPanel
 * carries no Knowledge controls.
 */

// SimpleSelect wraps Radix Select, whose portalled listbox jsdom cannot open;
// the repo's mock (shared with SettingsSelect.test.tsx) makes every picker
// here driveable as real role="option" nodes.
vi.mock('@radix-ui/react-select', async () => await import('./__mocks__/@radix-ui/react-select'))

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import React from 'react'

const { patchConfigMock, kirocrewConfigMock, modelListBackends, modelListHealth } = vi.hoisted(() => ({
  modelListBackends: [] as (string | undefined)[],
  // Per requested backend (undefined = the configured list); absent = healthy.
  modelListHealth: new Map<string | undefined, { isError?: boolean; isDegraded?: boolean }>(),
  patchConfigMock: vi.fn(() => Promise.resolve({})),
  kirocrewConfigMock: vi.fn(() => Promise.resolve({
    agent: { model: 'claude-opus-4.8' },
    knowledge: {
      embed_rate_limit: 120,
      extraction_model: '',
      extraction_effort: '',
      extraction_pool_size: 3,
    },
  })),
}))

vi.mock('../api/client', () => ({
  api: {
    kirocrewConfig: kirocrewConfigMock,
    patchConfig: patchConfigMock,
  },
}))

vi.mock('../hooks/useAvailableModels', () => {
  const list = (opts: { backend?: string }) => {
    modelListBackends.push(opts.backend)
    const health = modelListHealth.get(opts.backend) ?? {}
    // A failed or degraded read serves the auto-only fallback, as the adapter does.
    return health.isError || health.isDegraded
      ? [{ name: 'auto', description: '' }]
      : [
          { name: 'auto', description: 'Default' },
          { name: 'claude-opus-4.8', description: 'Opus' },
          { name: 'claude-haiku-4.5', description: 'Haiku' },
        ]
  }
  return {
    useAvailableModels: (opts: { backend?: string } = {}) => list(opts),
    useAvailableModelsQuery: (opts: { backend?: string } = {}) => {
      const health = modelListHealth.get(opts.backend) ?? {}
      return {
        data: list(opts),
        isError: !!health.isError,
        isDegraded: !!health.isDegraded,
        error: health.isError ? new Error('fail') : null,
        isSuccess: !health.isError,
        isFetching: false,
        refetch: () => Promise.resolve(),
      }
    },
  }
})

import { SettingsTab } from '../pages/knowledge/SettingsTab'

function wrap(opts: { onCommit?: () => void } = {}) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={qc}>
      {/* `onRender` runs in the commit phase, after the DOM is written and before
          passive effects, so a probe there sees exactly what one commit shows. */}
      <React.Profiler id="knowledge-settings" onRender={() => opts.onCommit?.()}>
        <SettingsTab />
      </React.Profiler>
    </QueryClientProvider>,
  )
}

/** Seed the config query with a deep-merged override of the default fixture. */
function seedCfg(knowledge: Record<string, unknown>, agentModel = 'claude-opus-4.8') {
  kirocrewConfigMock.mockImplementation(() =>
    Promise.resolve({
      agent: { model: agentModel },
      knowledge: {
        embed_rate_limit: 120,
        extraction_model: '',
        extraction_effort: '',
        extraction_pool_size: 3,
        ...knowledge,
      },
    }) as never,
  )
}

function rejectOnce(mock: ReturnType<typeof vi.fn>) {
  mock.mockRejectedValueOnce(new Error('fail'))
}

beforeEach(() => {
  // Reset, not clear: seedCfg() sets an answer that would otherwise reach the next test.
  patchConfigMock.mockReset()
  kirocrewConfigMock.mockReset()
  modelListBackends.length = 0
  modelListHealth.clear()
  // The effort row's shared SchemaRestartBadge fetches GET /api/config/schema;
  // without a schema response the badge would honestly render an error notice
  // instead of the pill. Serve the knowledge fields as the backend's config
  // schema declares them: none of them is restart-marked.
  vi.stubGlobal(
    'fetch',
    vi.fn(async () => ({
      ok: true,
      json: async () => ({
        entries: [
          { path: 'knowledge.extraction_effort', type: 'string' },
          { path: 'knowledge.extraction_pool_size', type: 'integer' },
          // The live values the gateway offers: Default, then what the pool can run now,
          // and the harness Default runs now.
          {
            path: 'knowledge.extraction_backend',
            type: 'string',
            enumValues: ['', 'claude', 'kiro'],
            defaultChoice: 'kiro',
          },
        ],
      }),
    })) as unknown as typeof fetch,
  )
})

afterEach(() => {
  vi.unstubAllGlobals()
})

/** Open a SimpleSelect by accessible name; returns its OWN listbox element. */
async function openSelect(label: string): Promise<HTMLElement> {
  const trigger = await screen.findByRole('combobox', { name: label })
  await waitFor(() => expect(trigger).not.toBeDisabled())
  fireEvent.click(trigger)
  // A picker's mocked Content stays mounted while the next picker opens, so
  // several role="listbox" nodes can coexist — the LAST one is the fresh one.
  const boxes = screen.getAllByRole('listbox')
  return boxes[boxes.length - 1]
}

describe('KnowledgeSettingsTab', () => {
  it('renders all 5 settings fields and no removed rows', async () => {
    wrap()
    expect(await screen.findByText('Ingestion Settings')).toBeInTheDocument()
    // Check labels exist
    expect(screen.getByText('Embedding rate limit')).toBeInTheDocument()
    expect(screen.getByText('Extraction harness')).toBeInTheDocument()
    expect(screen.getByText('Extraction model')).toBeInTheDocument()
    expect(screen.getByText('Extraction effort')).toBeInTheDocument()
    expect(screen.getByText('Extraction pool size')).toBeInTheDocument()
    // The two auto-registration knobs are gone with the feature.
    expect(screen.queryByText('Per-source chunk limit')).not.toBeInTheDocument()
    expect(screen.queryByText('Max sources')).not.toBeInTheDocument()
    // The scope cut removed the per-workload fetch effort: URL fetching keeps
    // the provider/model default and has no control anywhere.
    expect(screen.queryByText('URL fetch effort')).not.toBeInTheDocument()
  })

  it('shows the stored numbers in the first commit that enables the inputs', async () => {
    // Both rows are seeded from the served config in the render that first has
    // it, not latched by a later effect: a commit with the inputs enabled and
    // empty is a frame a user can see and a test can land on.
    const commits: { enabled: boolean; rate: string; pool: string }[] = []
    wrap({
      onCommit: () => {
        const rate = screen.queryByRole('spinbutton', { name: 'Embedding rate limit' }) as HTMLInputElement | null
        const pool = screen.queryByRole('spinbutton', { name: 'Extraction pool size' }) as HTMLInputElement | null
        if (rate && pool) commits.push({ enabled: !rate.disabled && !pool.disabled, rate: rate.value, pool: pool.value })
      },
    })
    const rate = await screen.findByRole('spinbutton', { name: 'Embedding rate limit' })
    await waitFor(() => expect(rate).not.toBeDisabled())
    const first = commits.find(c => c.enabled)
    expect(first).toEqual({ enabled: true, rate: '120', pool: '3' })
  })

  it('PATCHes the embedding rate limit on blur with a valid value', async () => {
    wrap()
    // Wait for config to load — inputs get seeded from the mock config
    await waitFor(() => {
      const inputs = document.querySelectorAll('input[type="number"]')
      expect(inputs.length).toBeGreaterThanOrEqual(2)
    })
    const inputs = document.querySelectorAll('input[type="number"]')
    const rateInput = inputs[0] as HTMLInputElement
    await waitFor(() => expect(rateInput.value).toBe('120'))
    fireEvent.change(rateInput, { target: { value: '500' } })
    fireEvent.blur(rateInput)
    await waitFor(() =>
      expect(patchConfigMock).toHaveBeenCalledWith('knowledge.embed_rate_limit', 500),
    )
  })

  it('reverts the embedding rate limit when value is out of range', async () => {
    wrap()
    await waitFor(() => {
      const inputs = document.querySelectorAll('input[type="number"]')
      expect(inputs.length).toBeGreaterThanOrEqual(2)
    })
    const inputs = document.querySelectorAll('input[type="number"]')
    const rateInput = inputs[0] as HTMLInputElement
    await waitFor(() => expect(rateInput.value).toBe('120'))
    fireEvent.change(rateInput, { target: { value: '99999' } })
    fireEvent.blur(rateInput)
    expect(patchConfigMock).not.toHaveBeenCalled()
    expect(rateInput.value).toBe('120')
  })

  it('reverts the embedding rate limit when value is NaN', async () => {
    wrap()
    await waitFor(() => {
      const inputs = document.querySelectorAll('input[type="number"]')
      expect(inputs.length).toBeGreaterThanOrEqual(2)
    })
    const inputs = document.querySelectorAll('input[type="number"]')
    const rateInput = inputs[0] as HTMLInputElement
    await waitFor(() => expect(rateInput.value).toBe('120'))
    fireEvent.change(rateInput, { target: { value: 'abc' } })
    fireEvent.blur(rateInput)
    expect(patchConfigMock).not.toHaveBeenCalled()
    await waitFor(() => expect(rateInput.value).toBe('120'))
  })

  it('shows error banner on save failure', async () => {
    rejectOnce(patchConfigMock)
    wrap()
    await waitFor(() => {
      const inputs = document.querySelectorAll('input[type="number"]')
      expect(inputs.length).toBeGreaterThanOrEqual(2)
    })
    const inputs = document.querySelectorAll('input[type="number"]')
    const rateInput = inputs[0] as HTMLInputElement
    await waitFor(() => expect(rateInput.value).toBe('120'))
    fireEvent.change(rateInput, { target: { value: '300' } })
    fireEvent.blur(rateInput)
    expect(await screen.findByText(/Failed to save knowledge setting/)).toBeInTheDocument()
  })

  describe('extraction harness', () => {
    it('reads the harness list fresh on mount, not the page-load schema copy', async () => {
      const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
      qc.setQueryData(['config-schema'], new Map([
        ['knowledge.extraction_backend', { path: 'knowledge.extraction_backend', type: 'string', enum: [''] }],
      ]))
      render(<QueryClientProvider client={qc}><SettingsTab /></QueryClientProvider>)
      const box = await openSelect('Extraction harness')
      await waitFor(() => expect(within(box).getAllByRole('option')).toHaveLength(3))
    })

    it('offers Default first, then only the harnesses the schema lists', async () => {
      wrap()
      const box = await openSelect('Extraction harness')
      await waitFor(() => expect(within(box).getAllByRole('option')).toHaveLength(3))
      // Default is bare, so no row reads as a copy of a harness below it.
      expect(within(box).getAllByRole('option').map(o => o.textContent)).toEqual([
        'Default',
        'Claude Code',
        'Kiro CLI',
      ])
      // The row's description names the harness Default runs now instead.
      expect(screen.getByText(
        "Which AI agent reads your documents. \"Default\" uses Kiro CLI now: it follows your chats' setting in Settings → Agent Harness when that agent can read documents. Your chats don't change.",
      )).toBeInTheDocument()
      // The open list is as wide as its longest label, not the trigger.
      expect(box).toHaveClass('min-w-max')
      // The list loaded, so the row carries no failure notice.
      expect(screen.queryByTestId('knowledge-backend-list-error')).not.toBeInTheDocument()
    })

    it('says the harness list may be incomplete when the schema read fails', async () => {
      // A failed read leaves the select at Default plus any stored pick; the row
      // must say so instead of passing that off as the whole list.
      vi.stubGlobal('fetch', vi.fn(async () => ({ ok: false, status: 500 })) as unknown as typeof fetch)
      wrap()
      expect(await screen.findByTestId('knowledge-backend-list-error')).toHaveTextContent(
        'The harness list did not load and may be incomplete or out of date.',
      )
      // With no schema to name it, Default stays bare and the description names
      // no harness rather than guessing one.
      const box = await openSelect('Extraction harness')
      expect(within(box).getAllByRole('option').map(o => o.textContent)).toEqual(['Default'])
      expect(screen.getByText(
        "Which AI agent reads your documents. \"Default\" follows your chats' setting in Settings → Agent Harness when that agent can read documents. Your chats don't change.",
      )).toBeInTheDocument()
    })

    it('still says what "Default" uses when a harness is picked', async () => {
      // The description says what Default runs in every state, as the accepted
      // design asks, so a user who picked Claude Code still learns that switching
      // back runs Kiro CLI. Quoting the option keeps the sentence from reading as
      // a description of the Claude Code pick beside it.
      seedCfg({ extraction_backend: 'claude' })
      wrap()
      const box = await openSelect('Extraction harness')
      // The schema has loaded too, so defaultChoice is known to the row.
      await waitFor(() => expect(within(box).getAllByRole('option')).toHaveLength(3))
      const desc = await screen.findByText(
        "Which AI agent reads your documents. \"Default\" uses Kiro CLI now: it follows your chats' setting in Settings → Agent Harness when that agent can read documents. Your chats don't change.",
      )
      expect(desc.textContent).toContain('"Default" uses Kiro CLI')
    })

    it('describes the harness row in plain words, naming harness only as the Agent Harness setting', async () => {
      // A first-time reader is told what the control does, not handed "harness" as a
      // bare noun to decode; the word appears only as the Agent Harness setting's name.
      wrap()
      // Default is picked and the schema names Kiro CLI, so the fullest description shows.
      const desc = await screen.findByText(/^Which AI agent reads your documents\. "Default" uses Kiro CLI now:/)
      expect(desc.textContent).toMatch(/^Which AI agent reads your documents\./)
      expect(desc.textContent).toContain('Settings → Agent Harness')
      expect(desc.textContent).not.toMatch(/\bharness\b/)
    })

    it('PATCHes knowledge.extraction_backend, Default as the empty string', async () => {
      seedCfg({ extraction_backend: 'claude' })
      wrap()
      fireEvent.click(
        await within(await openSelect('Extraction harness')).findByRole('option', { name: 'Default' }),
      )
      await waitFor(() =>
        expect(patchConfigMock).toHaveBeenCalledWith('knowledge.extraction_backend', ''),
      )
    })

    it('lists the picked harness models, and auto is that harness default', async () => {
      seedCfg({ extraction_backend: 'claude' })
      wrap()
      const opts = within(await openSelect('Extraction model')).getAllByRole('option')
      expect(opts[0].textContent).toBe('auto (Claude Code default)')
      expect(modelListBackends).toContain('claude')
      expect(screen.getByText(/"Auto" uses the default model of Claude Code, not your chat model/)).toBeInTheDocument()
      // That list loaded, so the row carries no failure notice.
      expect(screen.queryByTestId('knowledge-model-list-error')).not.toBeInTheDocument()
    })

    it.each([
      ['degraded', { isDegraded: true }],
      ['failed', { isError: true }],
    ])('says the picked harness model list may be incomplete when its read is %s', async (_case, health) => {
      // A signed-out harness's /api/models answers 503: the adapter serves the
      // auto-only fallback, and the row must say so instead of passing that off
      // as the whole list.
      modelListHealth.set('kiro', health)
      seedCfg({ extraction_backend: 'kiro' })
      wrap()
      expect(await screen.findByTestId('knowledge-model-list-error')).toHaveTextContent(
        "Couldn't load the model list. What's shown may be incomplete or out of date.",
      )
      const opts = within(await openSelect('Extraction model')).getAllByRole('option')
      expect(opts.map(o => o.textContent)).toEqual(['auto (Kiro CLI default)'])
    })

    it('keeps effort enabled on auto with a pick, whatever the chat model', async () => {
      // agent.model alone would disable it; with a pick the harness default decides.
      seedCfg({ extraction_backend: 'claude' }, 'claude-haiku-4.5')
      wrap()
      const trigger = await screen.findByRole('combobox', { name: 'Extraction effort' })
      // The trigger is disabled until the config loads, so this waits for the loaded state.
      await waitFor(() => expect(trigger).not.toHaveAttribute('data-disabled'))
      expect(screen.getByText(/picked at run time/)).toBeInTheDocument()
    })
  })

  describe('extraction model', () => {
    it('lists auto plus the advertised models', async () => {
      wrap()
      const box = await openSelect('Extraction model')
      const opts = within(box).getAllByRole('option')
      expect(opts.map(o => o.textContent)).toEqual([
        'auto (use chat model)',
        'claude-opus-4.8',
        'claude-haiku-4.5',
      ])
      // The open list is as wide as its longest label, not the trigger.
      expect(box).toHaveClass('min-w-max')
    })

    it('PATCHes the model, translating auto to the empty string', async () => {
      seedCfg({ extraction_model: 'claude-haiku-4.5' })
      wrap()
      await openSelect('Extraction model')
      fireEvent.click(screen.getByRole('option', { name: 'auto (use chat model)' }))
      await waitFor(() =>
        expect(patchConfigMock).toHaveBeenCalledWith('knowledge.extraction_model', ''),
      )
    })

    it('keeps a pinned model selectable when the backend stops listing it', async () => {
      seedCfg({ extraction_model: 'claude-opus-4.7-retired' })
      wrap()
      const opts = within(await openSelect('Extraction model')).getAllByRole('option')
      expect(opts.map(o => o.textContent)).toContain('claude-opus-4.7-retired')
      expect(patchConfigMock).not.toHaveBeenCalled()
    })
  })

  describe('extraction effort', () => {
    it('offers the Default option plus every effort level', async () => {
      wrap()
      const opts = within(await openSelect('Extraction effort')).getAllByRole('option')
      // '' is the Default option: with no explicit level the pool runs High.
      expect(opts.map(o => o.textContent)).toEqual([
        'Default',
        'Low',
        'Medium',
        'High',
        'Extra High',
        'Max',
      ])
    })

    it('PATCHes Extraction effort to its own config path', async () => {
      wrap()
      fireEvent.click(within(await openSelect('Extraction effort')).getByRole('option', { name: 'Low' }))
      await waitFor(() =>
        expect(patchConfigMock).toHaveBeenCalledWith('knowledge.extraction_effort', 'low'),
      )
    })

    it('surfaces a failed effort write', async () => {
      rejectOnce(patchConfigMock)
      wrap()
      fireEvent.click(within(await openSelect('Extraction effort')).getByRole('option', { name: 'Low' }))
      expect(await screen.findByText(/Failed to save knowledge setting/)).toBeInTheDocument()
    })

    it('shows the stored effort value once loaded', async () => {
      seedCfg({ extraction_effort: 'xhigh' })
      wrap()
      const trigger = await screen.findByRole('combobox', { name: 'Extraction effort' })
      await waitFor(() => expect(trigger).toHaveTextContent('Extra High'))
    })

    it('shows the default-High hint and no restart badge', async () => {
      wrap()
      // findBy*: the hint is only correct once the config query has resolved
      // (before that, the effective model is unknown and the row shows the
      // run-time hint instead).
      expect(
        await screen.findByText(/Default runs High effort until you pick a level/),
      ).toBeInTheDocument()
      // The harness row's description names Kiro CLI only once the schema has
      // loaded, so the badge below has its answer too.
      await screen.findByText(/^Which AI agent reads your documents\. "Default" uses Kiro CLI now:/)
      // The pool takes a new level at its next idle boundary: nothing restarts.
      expect(screen.queryAllByTestId('restart-required-badge')).toHaveLength(0)
    })

    it('stays ENABLED with the run-time hint while the effective model is unknown', async () => {
      // Both selectors on 'auto': the model is resolved at run time, so
      // disabling the select would wrongly suggest effort never applies.
      seedCfg({}, 'auto')
      wrap()
      const trigger = await screen.findByRole('combobox', { name: 'Extraction effort' })
      await waitFor(() => expect(trigger).toBeInTheDocument())
      expect(trigger).not.toBeDisabled()
      expect(screen.getByText(/picked at run time/)).toBeInTheDocument()
    })

    it('disables the effort select with the reasoning-model hint on an effort-incapable model', async () => {
      seedCfg({}, 'claude-haiku-4.5')
      wrap()
      const trigger = await screen.findByRole('combobox', { name: 'Extraction effort' })
      await waitFor(() => expect(trigger).toHaveAttribute('data-disabled'))
      expect(screen.getAllByText(/Applies only to reasoning models/)).not.toHaveLength(0)
      expect(patchConfigMock).not.toHaveBeenCalled()
    })
  })

  describe('extraction pool size', () => {
    /** The pool-size input is the second number input on the tab. */
    async function poolInput() {
      wrap()
      await waitFor(() => {
        const inputs = document.querySelectorAll('input[type="number"]')
        expect(inputs.length).toBeGreaterThanOrEqual(2)
      })
      const inputs = document.querySelectorAll('input[type="number"]')
      return inputs[inputs.length - 1] as HTMLInputElement
    }

    it('PATCHes the pool size on blur with an in-range value', async () => {
      const input = await poolInput()
      await waitFor(() => expect(input.value).toBe('3'))
      fireEvent.change(input, { target: { value: '5' } })
      fireEvent.blur(input)
      await waitFor(() =>
        expect(patchConfigMock).toHaveBeenCalledWith('knowledge.extraction_pool_size', 5),
      )
    })

    it.each([
      ['above the ceiling', '11'],
      ['below the floor', '0'],
      ['not a number', 'abc'],
    ])('reverts the pool size and writes nothing when %s', async (_case, typed) => {
      const input = await poolInput()
      await waitFor(() => expect(input.value).toBe('3'))
      fireEvent.change(input, { target: { value: typed } })
      fireEvent.blur(input)
      expect(patchConfigMock).not.toHaveBeenCalled()
      await waitFor(() => expect(input.value).toBe('3'))
    })

    it('reverts the pool size to the server value when the write fails', async () => {
      rejectOnce(patchConfigMock)
      const input = await poolInput()
      await waitFor(() => expect(input.value).toBe('3'))
      fireEvent.change(input, { target: { value: '6' } })
      fireEvent.blur(input)
      expect(await screen.findByText(/Failed to save knowledge setting/)).toBeInTheDocument()
      await waitFor(() => expect(input.value).toBe('3'))
    })
  })
})
