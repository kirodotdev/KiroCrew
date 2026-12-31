/**
 * Settings > Agent Harness > Strands > Your providers.
 *
 * The claims under test are the list's write contract: a typed key goes to the
 * vault first and only its `secret://` reference into the entry; each save or
 * remove sends one keyed patch; a removed entry's key is offered for deletion only
 * when nothing else uses it; a preset fills wire, base URL and models; Test
 * connection shows a remedy for each reason code; Fetch models adds the vendor's
 * ids to the draft, only for the saved base URL and key.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

import { api } from '../../api/client'
import { mergeFetchedModels, StrandsProvidersCard, strandsModelsRemedy, strandsTestRemedy } from './StrandsProvidersCard'
import type { StrandsProviderEntry } from './strandsProviders'

vi.mock('./strandsPresets', async importOriginal => {
  const real = await importOriginal<typeof import('./strandsPresets')>()
  const presets = [
    ...real.STRANDS_PRESETS,
    {
      id: 'acme',
      name: 'Acme AI',
      wire: 'openai-responses',
      baseUrls: ['https://api.acme.example/v1', 'https://intl.acme.example/v1'],
      models: ['acme-large', 'acme-small'],
      lastVerified: { date: '2026-12-14', crewVersion: '1.0.0', strandsVersion: '0.7.0' },
    },
  ]
  return {
    ...real,
    STRANDS_PRESETS: presets,
    findStrandsPreset: (id: string) => presets.find(p => p.id === id) ?? presets[0],
  }
})

const serial = <T,>(write: () => Promise<T>) => write()

function renderCard() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <StrandsProvidersCard serial={serial} />
    </QueryClientProvider>,
  )
}

let config: { agent: { strands_providers?: StrandsProviderEntry[] } }
let vault: string[]
let usage: Record<string, unknown[]>
const calls: string[] = []

const entry = (over: Partial<StrandsProviderEntry>): StrandsProviderEntry => ({
  id: 'relay',
  preset: 'custom',
  wire: 'openai-chat',
  base_url: 'https://relay.example/v1',
  key: 'secret://STRANDS_P_relay_KEY',
  models: ['m1'],
  region: '',
  headers: {},
  ...over,
})

beforeEach(() => {
  config = { agent: {} }
  vault = []
  usage = {}
  calls.length = 0
  vi.spyOn(api, 'kirocrewConfig').mockImplementation(async () => structuredClone(config) as never)
  vi.spyOn(api, 'secretsList').mockImplementation(async () => ({ names: [...vault], managed: [] }) as never)
  vi.spyOn(api, 'secretsUsage').mockImplementation(async () => ({ usage, incomplete: [] }) as never)
  vi.spyOn(api, 'secretsSave').mockImplementation(async (name: string) => {
    calls.push(`vault+${name}`)
    if (!vault.includes(name)) vault.push(name)
    return {} as never
  })
  vi.spyOn(api, 'secretsDelete').mockImplementation(async (name: string) => {
    calls.push(`vault-${name}`)
    vault = vault.filter(n => n !== name)
    return {} as never
  })
  vi.spyOn(api, 'patchConfig').mockImplementation(async (path: string, value: unknown) => {
    calls.push(`patch ${path}`)
    // The gateway's keyed merge: set each named entry, drop each null one.
    let list = [...(config.agent.strands_providers ?? [])]
    for (const [id, next] of Object.entries(value as Record<string, StrandsProviderEntry | null>)) {
      const at = list.findIndex(e => e.id === id)
      if (next === null) list = list.filter(e => e.id !== id)
      else if (at >= 0) list[at] = next
      else list.push(next)
    }
    config.agent.strands_providers = list
    return {} as never
  })
})

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

/** Opens the row's menu and picks *item* (Edit, Remove). */
async function rowMenu(row: HTMLElement, item: string) {
  const trigger = within(row).getByRole('button', { name: /More actions/ })
  fireEvent.pointerDown(trigger, { button: 0, ctrlKey: false, pointerType: 'mouse' })
  fireEvent.click(await screen.findByRole('menuitem', { name: item }))
}

async function openAdd() {
  renderCard()
  const add = (await screen.findByRole('button', { name: 'Add provider' })) as HTMLButtonElement
  await waitFor(() => expect(add.disabled).toBe(false))
  fireEvent.click(add)
  return screen.getByTestId('strands-provider-editor')
}

describe('StrandsProvidersCard', () => {
  it('adds an entry: the key to the vault first, then only its reference', async () => {
    const editor = await openAdd()
    fireEvent.change(within(editor).getByLabelText('Name'), { target: { value: 'relay' } })
    fireEvent.change(within(editor).getByLabelText('Base URL'), { target: { value: 'https://relay.example/v1' } })
    fireEvent.change(within(editor).getByLabelText('API key'), { target: { value: 'sk-not-real' } })
    fireEvent.change(within(editor).getByLabelText('Models'), { target: { value: 'm1\n\n m2 ' } })
    fireEvent.click(within(editor).getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(calls).toEqual(['vault+STRANDS_P_relay_KEY', 'patch agent.strands_providers']))
    expect(api.secretsSave).toHaveBeenCalledWith('STRANDS_P_relay_KEY', 'sk-not-real')
    expect(config.agent.strands_providers).toEqual([entry({ models: ['m1', 'm2'] })])
    await screen.findByTestId('strands-provider-relay')
    expect(document.body.textContent).not.toContain('sk-not-real')
    expect(screen.getByText('relay/m1, relay/m2')).toBeTruthy()
  })

  it('says a chat runs on the default unless it picks an entry, once there is one', async () => {
    renderCard()
    await screen.findByText('No providers yet.')
    expect(screen.queryByTestId('strands-providers-pick-hint')).toBeNull()
    cleanup()
    config.agent.strands_providers = [entry({})]
    renderCard()
    expect((await screen.findByTestId('strands-providers-pick-hint')).textContent)
      .toBe('A chat runs on the default provider above unless you pick name/model in its model picker.')
  })

  it('refuses a built-in provider name before any write', async () => {
    const editor = await openAdd()
    fireEvent.change(within(editor).getByLabelText('Name'), { target: { value: 'openai' } })
    expect(within(editor).getByText('openai is a built-in provider name. Pick another name.')).toBeTruthy()
    const save = within(editor).getByRole('button', { name: 'Save' }) as HTMLButtonElement
    expect(save.disabled).toBe(true)
    fireEvent.click(save)
    expect(calls).toEqual([])
  })

  it('a preset fills wire, base URL, models and the name, and offers its other URL', async () => {
    const editor = await openAdd()
    const trigger = within(editor).getByRole('combobox', { name: 'Preset' })
    fireEvent.click(trigger)
    fireEvent.click(await screen.findByRole('option', { name: 'Acme AI' }))
    await waitFor(() => expect(document.activeElement).toBe(trigger))
    await waitFor(() => expect((within(editor).getByLabelText('Name') as HTMLInputElement).value).toBe('acme'))
    expect((within(editor).getByLabelText('Base URL') as HTMLInputElement).value).toBe('https://api.acme.example/v1')
    expect((within(editor).getByLabelText('Models') as HTMLTextAreaElement).value).toBe('acme-large\nacme-small')
    expect(within(editor).getByRole('combobox', { name: 'API format' }).textContent).toContain('OpenAI Responses')
    expect(within(editor).getByTestId('strands-preset-check').textContent).toBe('Checked on 2026-12-14 with Strands 0.7.0.')
    fireEvent.click(within(editor).getByRole('button', { name: 'Use https://intl.acme.example/v1' }))
    expect((within(editor).getByLabelText('Base URL') as HTMLInputElement).value).toBe('https://intl.acme.example/v1')
  })

  it('a Bedrock wire asks for a region and sends no base URL', async () => {
    const editor = await openAdd()
    fireEvent.change(within(editor).getByLabelText('Name'), { target: { value: 'west' } })
    fireEvent.click(within(editor).getByRole('combobox', { name: 'API format' }))
    fireEvent.click(await screen.findByRole('option', { name: 'Amazon Bedrock' }))
    expect(within(editor).queryByLabelText('Base URL')).toBeNull()
    fireEvent.change(within(editor).getByLabelText('Region'), { target: { value: 'us-west-2' } })
    fireEvent.change(within(editor).getByLabelText('API key'), { target: { value: 'tok' } })
    fireEvent.click(within(editor).getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(config.agent.strands_providers).toHaveLength(1))
    expect(config.agent.strands_providers![0]).toMatchObject({ wire: 'bedrock', base_url: '', region: 'us-west-2' })
    // The test sends to a base URL, which a Bedrock entry has none of.
    const row = await screen.findByTestId('strands-provider-west')
    expect(within(row).queryByRole('button', { name: 'Test connection' })).toBeNull()
  })

  it('edits an entry: the name is fixed and an untouched key keeps its reference', async () => {
    config.agent.strands_providers = [entry({})]
    vault = ['STRANDS_P_relay_KEY']
    renderCard()
    const row = await screen.findByTestId('strands-provider-relay')
    await rowMenu(row, 'Edit')
    const editor = screen.getByTestId('strands-provider-editor')
    expect((within(editor).getByLabelText('Name') as HTMLInputElement).disabled).toBe(true)
    await within(editor).findByRole('button', { name: /Replace/ })
    fireEvent.change(within(editor).getByLabelText('Models'), { target: { value: 'm9' } })
    fireEvent.click(within(editor).getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(calls).toEqual(['patch agent.strands_providers']))
    expect(config.agent.strands_providers).toEqual([entry({ models: ['m9'] })])
  })

  it('a new key never overwrites a vault entry, so a refused save keeps the live key', async () => {
    config.agent.strands_providers = [entry({})]
    vault = ['STRANDS_P_relay_KEY']
    vi.spyOn(api, 'patchConfig').mockRejectedValueOnce(new Error('refused'))
    renderCard()
    const row = await screen.findByTestId('strands-provider-relay')
    await rowMenu(row, 'Edit')
    const editor = screen.getByTestId('strands-provider-editor')
    fireEvent.click(await within(editor).findByRole('button', { name: /Replace/ }))
    fireEvent.change(within(editor).getByLabelText('API key'), { target: { value: 'sk-new' } })
    fireEvent.click(within(editor).getByRole('button', { name: 'Save' }))
    await within(editor).findByText('Could not save this provider. Try again.')
    expect(api.secretsSave).toHaveBeenCalledWith('STRANDS_P_relay_KEY_2', 'sk-new')
    expect(api.secretsSave).not.toHaveBeenCalledWith('STRANDS_P_relay_KEY', expect.anything())
    expect(config.agent.strands_providers![0].key).toBe('secret://STRANDS_P_relay_KEY')
  })

  it('re-adding a provider does not overwrite a key another setting kept', async () => {
    vault = ['STRANDS_P_relay_KEY', 'STRANDS_P_relay_KEY_2']
    const editor = await openAdd()
    fireEvent.change(within(editor).getByLabelText('Name'), { target: { value: 'relay' } })
    fireEvent.change(within(editor).getByLabelText('Base URL'), { target: { value: 'https://relay.example/v1' } })
    fireEvent.change(within(editor).getByLabelText('API key'), { target: { value: 'sk-other' } })
    fireEvent.click(within(editor).getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(config.agent.strands_providers).toHaveLength(1))
    expect(api.secretsSave).toHaveBeenCalledWith('STRANDS_P_relay_KEY_3', 'sk-other')
    expect(config.agent.strands_providers![0].key).toBe('secret://STRANDS_P_relay_KEY_3')
  })

  it('an edit keeps a stored preset this build does not list', async () => {
    config.agent.strands_providers = [entry({ preset: 'minimax', wire: 'anthropic', base_url: 'https://api.minimax.io/anthropic' })]
    vault = ['STRANDS_P_relay_KEY']
    renderCard()
    const row = await screen.findByTestId('strands-provider-relay')
    await rowMenu(row, 'Edit')
    const editor = screen.getByTestId('strands-provider-editor')
    fireEvent.change(within(editor).getByLabelText('Models'), { target: { value: 'MiniMax-M2' } })
    fireEvent.click(within(editor).getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(config.agent.strands_providers![0].models).toEqual(['MiniMax-M2']))
    expect(config.agent.strands_providers![0].preset).toBe('minimax')
  })

  it('removes with one keyed patch, then offers to delete a key nothing else uses', async () => {
    config.agent.strands_providers = [entry({})]
    vault = ['STRANDS_P_relay_KEY']
    renderCard()
    const row = await screen.findByTestId('strands-provider-relay')
    await rowMenu(row, 'Remove')
    fireEvent.click(await within(row).findByRole('button', { name: 'Remove' }))
    await waitFor(() => expect(config.agent.strands_providers).toEqual([]))
    expect(api.patchConfig).toHaveBeenCalledWith('agent.strands_providers', { relay: null })
    const offer = await screen.findByTestId('strands-provider-orphan-key')
    // Named by the entry the user removed, not by the vault entry's internal name.
    expect(offer.textContent).toContain('Nothing else uses the API key for “relay”.')
    expect(offer.textContent).not.toContain('STRANDS_P_relay_KEY')
    fireEvent.click(within(offer).getByRole('button', { name: 'Delete key' }))
    await waitFor(() => expect(calls).toContain('vault-STRANDS_P_relay_KEY'))
  })

  it('does not offer to delete a key another setting still uses', async () => {
    config.agent.strands_providers = [entry({})]
    vault = ['STRANDS_P_relay_KEY']
    usage = { STRANDS_P_relay_KEY: [{ kind: 'setting', name: 'agent.strands_env', key: 'OPENAI_API_KEY' }] }
    renderCard()
    const row = await screen.findByTestId('strands-provider-relay')
    await rowMenu(row, 'Remove')
    fireEvent.click(await within(row).findByRole('button', { name: 'Remove' }))
    await waitFor(() => expect(config.agent.strands_providers).toEqual([]))
    await waitFor(() => expect(api.secretsUsage).toHaveBeenCalled())
    expect(screen.queryByTestId('strands-provider-orphan-key')).toBeNull()
    expect(api.secretsDelete).not.toHaveBeenCalled()
  })

  it('says so when the usage scan fails, and never offers the delete', async () => {
    config.agent.strands_providers = [entry({})]
    vault = ['STRANDS_P_relay_KEY']
    const usage = vi.spyOn(api, 'secretsUsage').mockRejectedValue(new Error('down'))
    renderCard()
    const row = await screen.findByTestId('strands-provider-relay')
    await rowMenu(row, 'Remove')
    fireEvent.click(await within(row).findByRole('button', { name: 'Remove' }))
    await screen.findByText(/Could not check whether anything else uses the key STRANDS_P_relay_KEY/, {}, { timeout: 5000 })
    expect(screen.queryByTestId('strands-provider-orphan-key')).toBeNull()
    // Retry scans again; once nothing else uses the key, the delete is offered.
    const calls = usage.mock.calls.length
    usage.mockResolvedValue({ usage: {}, incomplete: [] } as never)
    fireEvent.click(screen.getByRole('button', { name: 'Check again' }))
    await waitFor(() => expect(usage.mock.calls.length).toBeGreaterThan(calls))
    await screen.findByTestId('strands-provider-orphan-key')
  })

  it('a partial usage scan never offers the delete', async () => {
    config.agent.strands_providers = [entry({})]
    vault = ['STRANDS_P_relay_KEY']
    vi.spyOn(api, 'secretsUsage').mockResolvedValue({ usage: {}, incomplete: ['mcp_server'] } as never)
    renderCard()
    const row = await screen.findByTestId('strands-provider-relay')
    await rowMenu(row, 'Remove')
    fireEvent.click(await within(row).findByRole('button', { name: 'Remove' }))
    await waitFor(() => expect(config.agent.strands_providers).toEqual([]))
    await waitFor(() => expect(api.secretsUsage).toHaveBeenCalled())
    expect(screen.queryByTestId('strands-provider-orphan-key')).toBeNull()
  })

  it('Test connection shows success, or the remedy for the reason code', async () => {
    config.agent.strands_providers = [entry({})]
    const test = vi.spyOn(api, 'strandsProviderTest')
      .mockResolvedValueOnce({ ok: true })
      .mockResolvedValueOnce({ ok: false, code: 'field_rejected', field: 'include' })
    renderCard()
    const row = await screen.findByTestId('strands-provider-relay')
    fireEvent.click(within(row).getByRole('button', { name: 'Test connection' }))
    await within(row).findByTestId('strands-provider-test-ok')
    expect(test).toHaveBeenCalledWith('relay')
    fireEvent.click(within(row).getByRole('button', { name: 'Test connection' }))
    await within(row).findByText(
      'The vendor refused the request field include.',
    )
    expect(within(row).queryByTestId('strands-provider-test-ok')).toBeNull()
  })

  it('offers no agent hand-off: the setup card around it may hold unsaved drafts', async () => {
    config.agent.strands_providers = [entry({})]
    vi.spyOn(api, 'strandsProviderTest').mockRejectedValue(new Error('gateway down'))
    renderCard()
    const row = await screen.findByTestId('strands-provider-relay')
    fireEvent.click(within(row).getByRole('button', { name: 'Test connection' }))
    await within(row).findByText('gateway down')
    expect(within(row).queryByRole('button', { name: /Ask the agent/ })).toBeNull()
  })

  it('words every reason code, and a status for an unknown one', () => {
    for (const code of [
      'unknown_entry', 'no_key', 'url_refused', 'redirect', 'auth', 'model_not_found',
      'field_rejected', 'no_tool_call', 'timeout', 'unreachable',
    ] as const) {
      expect(strandsTestRemedy({ ok: false, code }, 'openai-chat'), code).not.toMatch(/HTTP status/)
    }
    expect(strandsTestRemedy({ ok: false, code: 'vendor_error', status: 502 }, 'openai-chat'))
      .toBe('The vendor answered with HTTP status 502.')
    // Only another wire is pointed at Chat Completions.
    expect(strandsTestRemedy({ ok: false, code: 'field_rejected', field: 'include' }, 'openai-responses'))
      .toBe('The vendor refused the request field include. Try the OpenAI Chat Completions wire.')
  })

  it('Fetch models adds the vendor ids to the draft and saves nothing by itself', async () => {
    config.agent.strands_providers = [entry({ models: ['m1'] })]
    vault = ['STRANDS_P_relay_KEY']
    const fetchModels = vi.spyOn(api, 'strandsProviderModels')
      .mockResolvedValue({ ok: true, status: 200, models: ['m2', 'm1', 'm3'] })
    renderCard()
    await rowMenu(await screen.findByTestId('strands-provider-relay'), 'Edit')
    const editor = screen.getByTestId('strands-provider-editor')
    fireEvent.click(within(editor).getByRole('button', { name: 'Fetch models' }))
    await within(editor).findByText("Added the vendor's models below. Save to keep them.")
    expect(fetchModels).toHaveBeenCalledWith('relay')
    expect((within(editor).getByLabelText('Models') as HTMLTextAreaElement).value).toBe('m1\nm2\nm3')
    expect(calls).toEqual([])
    fireEvent.click(within(editor).getByRole('button', { name: 'Fetch models' }))
    await within(editor).findByText('The list already holds every model the vendor lists.')
    // A hand edit clears the status: it no longer describes the list.
    fireEvent.change(within(editor).getByLabelText('Models'), { target: { value: 'm1\nm2' } })
    expect(within(editor).queryByText('The list already holds every model the vendor lists.')).toBeNull()
    fireEvent.change(within(editor).getByLabelText('Models'), { target: { value: 'm1\nm2\nm3' } })
    fireEvent.click(within(editor).getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(config.agent.strands_providers![0].models).toEqual(['m1', 'm2', 'm3']))
  })

  it('Fetch models waits for a save once the base URL or key is changed', async () => {
    config.agent.strands_providers = [entry({})]
    vault = ['STRANDS_P_relay_KEY']
    const fetchModels = vi.spyOn(api, 'strandsProviderModels')
    renderCard()
    await rowMenu(await screen.findByTestId('strands-provider-relay'), 'Edit')
    const editor = screen.getByTestId('strands-provider-editor')
    const button = within(editor).getByRole('button', { name: 'Fetch models' }) as HTMLButtonElement
    expect(button.disabled).toBe(false)
    fireEvent.change(within(editor).getByLabelText('Base URL'), { target: { value: 'https://other.example/v1' } })
    expect(button.disabled).toBe(true)
    expect(within(editor).getByText('Fetch models reads the saved base URL and key. Save first.')).toBeTruthy()
    fireEvent.click(button)
    expect(fetchModels).not.toHaveBeenCalled()
  })

  it('Fetch models sends the saved headers, so a header edit waits for a save', async () => {
    config.agent.strands_providers = [entry({ headers: { 'X-Tenant': 'secret://STRANDS_P_relay_HEADER_1' } })]
    vault = ['STRANDS_P_relay_KEY', 'STRANDS_P_relay_HEADER_1']
    renderCard()
    await rowMenu(await screen.findByTestId('strands-provider-relay'), 'Edit')
    const editor = screen.getByTestId('strands-provider-editor')
    const button = within(editor).getByRole('button', { name: 'Fetch models' }) as HTMLButtonElement
    expect(button.disabled).toBe(false)
    fireEvent.click(within(editor).getByRole('button', { name: 'Add header' }))
    expect(button.disabled).toBe(true)
  })

  it('the draft is locked while Fetch models runs, so its answer cannot land on another URL', async () => {
    config.agent.strands_providers = [entry({})]
    vault = ['STRANDS_P_relay_KEY']
    let answer: (r: { ok: boolean; status: number; models: string[] }) => void = () => {}
    vi.spyOn(api, 'strandsProviderModels').mockReturnValue(new Promise(r => { answer = r }) as never)
    renderCard()
    await rowMenu(await screen.findByTestId('strands-provider-relay'), 'Edit')
    const editor = screen.getByTestId('strands-provider-editor')
    fireEvent.click(within(editor).getByRole('button', { name: 'Fetch models' }))
    const url = within(editor).getByLabelText('Base URL') as HTMLInputElement
    await waitFor(() => expect(url.disabled).toBe(true))
    expect((within(editor).getByLabelText('Models') as HTMLTextAreaElement).disabled).toBe(true)
    answer({ ok: true, status: 200, models: ['m2'] })
    await within(editor).findByText("Added the vendor's models below. Save to keep them.")
    expect(url.disabled).toBe(false)
  })

  it('Fetch models is not offered on a new entry or a wire with no base URL', async () => {
    const editor = await openAdd()
    expect(within(editor).queryByRole('button', { name: 'Fetch models' })).toBeNull()
    cleanup()
    config.agent.strands_providers = [entry({ wire: 'bedrock', base_url: '', region: 'us-west-2' })]
    renderCard()
    await rowMenu(await screen.findByTestId('strands-provider-relay'), 'Edit')
    expect(within(screen.getByTestId('strands-provider-editor')).queryByRole('button', { name: 'Fetch models' })).toBeNull()
  })

  it('Fetch models shows the remedy for a reason code and keeps the draft', async () => {
    config.agent.strands_providers = [entry({ models: ['m1'] })]
    vault = ['STRANDS_P_relay_KEY']
    vi.spyOn(api, 'strandsProviderModels').mockResolvedValue({ ok: false, code: 'not_listed', status: 404 })
    renderCard()
    await rowMenu(await screen.findByTestId('strands-provider-relay'), 'Edit')
    const editor = screen.getByTestId('strands-provider-editor')
    fireEvent.click(within(editor).getByRole('button', { name: 'Fetch models' }))
    await within(editor).findByText('This vendor does not list its models. Type the model ids in.')
    expect((within(editor).getByLabelText('Models') as HTMLTextAreaElement).value).toBe('m1')
  })

  it('words every Fetch models code, and a status for an unknown one', () => {
    for (const code of [
      'unknown_entry', 'no_key', 'header_unusable', 'url_refused', 'redirect', 'auth', 'not_listed',
      'bad_reply', 'no_models', 'timeout', 'unreachable',
    ] as const) {
      expect(strandsModelsRemedy({ ok: false, code }), code).not.toMatch(/HTTP status/)
    }
    expect(strandsModelsRemedy({ ok: false, code: 'vendor_error', status: 500 }))
      .toBe('The vendor answered with HTTP status 500.')
  })

  it('merging fetched ids keeps the typed ones first and adds each new id once', () => {
    expect(mergeFetchedModels(' a \n\nb', ['b', 'c', 'c'])).toEqual({ text: 'a\nb\nc', added: true, full: false })
    expect(mergeFetchedModels('a', ['a'])).toEqual({ text: 'a', added: false, full: false })
  })

  it('merging stops at the most models a saved entry holds', () => {
    const many = Array.from({ length: 60 }, (_, i) => `m${i}`)
    const merged = mergeFetchedModels('typed', many)
    expect(merged.text.split('\n')).toHaveLength(50)
    expect(merged.text.split('\n')[0]).toBe('typed')
    expect(merged).toMatchObject({ added: true, full: true })
    expect(mergeFetchedModels(merged.text, ['x'])).toMatchObject({ added: false, full: true })
  })

  it('clears saved key and secret-header references when switching a relay to a preset on another origin', async () => {
    config.agent.strands_providers = [
      entry({ headers: { 'X-Relay-Token': 'secret://STRANDS_P_relay_HEADER_1' } }),
    ]
    vault = ['STRANDS_P_relay_KEY', 'STRANDS_P_relay_HEADER_1']
    renderCard()
    await rowMenu(await screen.findByTestId('strands-provider-relay'), 'Edit')
    const editor = screen.getByTestId('strands-provider-editor')
    expect(within(editor).getByText('X-Relay-Token')).toBeTruthy()
    const trigger = within(editor).getByRole('combobox', { name: 'Preset' })
    fireEvent.click(trigger)
    fireEvent.click(await screen.findByRole('option', { name: 'DeepSeek' }))
    await waitFor(() => expect(document.activeElement).toBe(trigger))
    expect(within(editor).queryByText('X-Relay-Token')).toBeNull()
    expect(within(editor).queryByRole('button', { name: /Undo/i })).toBeNull()
    expect((within(editor).getByLabelText('Base URL') as HTMLInputElement).value).toBe('https://api.deepseek.com')
    expect((within(editor).getByLabelText('API key') as HTMLInputElement).value).toBe('')
    expect(within(editor).getByTestId('strands-provider-key-detached-note').textContent).toContain('Your previous key stays saved.')
    fireEvent.change(within(editor).getByLabelText('API key'), { target: { value: 'sk-deepseek-new' } })
    fireEvent.click(within(editor).getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(config.agent.strands_providers![0].base_url).toBe('https://api.deepseek.com'))
    expect(config.agent.strands_providers![0].key).toBe('secret://STRANDS_P_relay_KEY_2')
    expect(config.agent.strands_providers![0].headers).toEqual({})
    // Vault entries belonging to the old relay are never deleted.
    expect(api.secretsDelete).not.toHaveBeenCalled()
    expect(vault).toContain('STRANDS_P_relay_KEY')
    expect(vault).toContain('STRANDS_P_relay_HEADER_1')
  })

  it('clears a typed key when switching an unsaved implicit-endpoint wire to a preset on another origin', async () => {
    const editor = await openAdd()
    const wireTrigger = within(editor).getByRole('combobox', { name: 'API format' })
    fireEvent.click(wireTrigger)
    fireEvent.click(await screen.findByRole('option', { name: 'Google Gemini' }))
    await waitFor(() => expect(document.activeElement).toBe(wireTrigger))
    fireEvent.change(within(editor).getByLabelText('API key'), { target: { value: 'gemini-secret' } })
    const presetTrigger = within(editor).getByRole('combobox', { name: 'Preset' })
    fireEvent.click(presetTrigger)
    fireEvent.click(await screen.findByRole('option', { name: 'DeepSeek' }))
    await waitFor(() => expect(document.activeElement).toBe(presetTrigger))
    expect((within(editor).getByLabelText('API key') as HTMLInputElement).value).toBe('')
  })

  it('clears a typed key when switching an unsaved entry with a malformed URL or after a wire change', async () => {
    const editor = await openAdd()
    // Malformed base URL (no scheme) + key, then preset.
    fireEvent.change(within(editor).getByLabelText('Base URL'), { target: { value: 'api.other.com' } })
    fireEvent.change(within(editor).getByLabelText('API key'), { target: { value: 'other-secret' } })
    const presetTrigger = within(editor).getByRole('combobox', { name: 'Preset' })
    fireEvent.click(presetTrigger)
    fireEvent.click(await screen.findByRole('option', { name: 'DeepSeek' }))
    await waitFor(() => expect(document.activeElement).toBe(presetTrigger))
    expect((within(editor).getByLabelText('API key') as HTMLInputElement).value).toBe('')
    // Two-step wire switch: Google Gemini + key -> OpenAI Chat (empty URL) -> DeepSeek.
    cleanup()
    const editor2 = await openAdd()
    const wireTrigger = within(editor2).getByRole('combobox', { name: 'API format' })
    fireEvent.click(wireTrigger)
    fireEvent.click(await screen.findByRole('option', { name: 'Google Gemini' }))
    await waitFor(() => expect(document.activeElement).toBe(wireTrigger))
    fireEvent.change(within(editor2).getByLabelText('API key'), { target: { value: 'gemini-secret' } })
    fireEvent.click(wireTrigger)
    fireEvent.click(await screen.findByRole('option', { name: 'OpenAI Chat Completions' }))
    await waitFor(() => expect(document.activeElement).toBe(wireTrigger))
    const presetTrigger2 = within(editor2).getByRole('combobox', { name: 'Preset' })
    fireEvent.click(presetTrigger2)
    fireEvent.click(await screen.findByRole('option', { name: 'DeepSeek' }))
    await waitFor(() => expect(document.activeElement).toBe(presetTrigger2))
    expect((within(editor2).getByLabelText('API key') as HTMLInputElement).value).toBe('')
  })

  it('keeps Fetch models disabled after a preset detaches the key, even if the base URL is restored', async () => {
    config.agent.strands_providers = [entry({ wire: 'openai-responses' })]
    vault = ['STRANDS_P_relay_KEY']
    renderCard()
    await rowMenu(await screen.findByTestId('strands-provider-relay'), 'Edit')
    const editor = screen.getByTestId('strands-provider-editor')
    const fetchBtn = () => within(editor).getByRole('button', { name: 'Fetch models' }) as HTMLButtonElement
    expect(fetchBtn().disabled).toBe(false)
    const presetTrigger = within(editor).getByRole('combobox', { name: 'Preset' })
    fireEvent.click(presetTrigger)
    fireEvent.click(await screen.findByRole('option', { name: 'DeepSeek' }))
    await waitFor(() => expect(document.activeElement).toBe(presetTrigger))
    fireEvent.change(within(editor).getByLabelText('Base URL'), { target: { value: 'https://relay.example/v1' } })
    expect(fetchBtn().disabled).toBe(true)
  })

  it('clears a typed key when switching a saved entry from a hidden-URL wire to a preset with the stale origin', async () => {
    config.agent.strands_providers = [
      entry({
        base_url: 'https://api.deepseek.com',
        headers: { 'X-Old-Header': 'secret://STRANDS_P_relay_HEADER_1' },
      }),
    ]
    vault = ['STRANDS_P_relay_KEY', 'STRANDS_P_relay_HEADER_1']
    renderCard()
    await rowMenu(await screen.findByTestId('strands-provider-relay'), 'Edit')
    const editor = screen.getByTestId('strands-provider-editor')
    const wireTrigger = within(editor).getByRole('combobox', { name: 'API format' })
    fireEvent.click(wireTrigger)
    fireEvent.click(await screen.findByRole('option', { name: 'Google Gemini' }))
    await waitFor(() => expect(document.activeElement).toBe(wireTrigger))
    expect(within(editor).queryByLabelText('Base URL')).toBeNull()
    fireEvent.click(await within(editor).findByRole('button', { name: /Replace/ }))
    fireEvent.change(within(editor).getByLabelText('API key'), { target: { value: 'gemini-secret' } })
    const presetTrigger = within(editor).getByRole('combobox', { name: 'Preset' })
    fireEvent.click(presetTrigger)
    fireEvent.click(await screen.findByRole('option', { name: 'DeepSeek' }))
    await waitFor(() => expect(document.activeElement).toBe(presetTrigger))
    expect((within(editor).getByLabelText('API key') as HTMLInputElement).value).toBe('')
    expect(within(editor).queryByText('X-Old-Header')).toBeNull()
    expect(within(editor).queryByRole('button', { name: /Undo/i })).toBeNull()
  })
})
