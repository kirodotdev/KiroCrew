/**
 * Settings > Agent Harness > Strands > Your providers: an entry's extra headers.
 *
 * The claims under test: a new header's value goes to the vault first and only
 * its `secret://` reference into the entry; a saved header shows its name and
 * never a value; a name the key or the client owns blocks the save before any
 * write; removing an entry offers to delete its unused key and header values.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

import { api, ApiError } from '../../api/client'
import { StrandsProvidersCard } from './StrandsProvidersCard'
import type { StrandsProviderEntry } from './strandsProviders'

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
  calls.length = 0
  vi.spyOn(api, 'kirocrewConfig').mockImplementation(async () => structuredClone(config) as never)
  vi.spyOn(api, 'secretsList').mockImplementation(async () => ({ names: [...vault], managed: [] }) as never)
  vi.spyOn(api, 'secretsUsage').mockImplementation(async () => ({ usage: {}, incomplete: [] }) as never)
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
  vi.spyOn(api, 'patchConfig').mockImplementation(async (_path: string, value: unknown) => {
    calls.push('patch')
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

async function rowMenu(row: HTMLElement, item: string) {
  const trigger = within(row).getByRole('button', { name: /More actions/ })
  fireEvent.pointerDown(trigger, { button: 0, ctrlKey: false, pointerType: 'mouse' })
  fireEvent.click(await screen.findByRole('menuitem', { name: item }))
}

async function editRelay() {
  renderCard()
  const row = await screen.findByTestId('strands-provider-relay')
  await rowMenu(row, 'Edit')
  return screen.getByTestId('strands-provider-editor')
}

describe('StrandsProvidersCard extra headers', () => {
  it('explains extra headers in the label info tip, not in the body copy', async () => {
    config.agent.strands_providers = [entry({})]
    vault = ['STRANDS_P_relay_KEY']
    const editor = await editRelay()
    const group = within(editor).getByTestId('strands-provider-headers')
    const hint = 'Sent with every request to the base URL, for relays that need more than the key.'
    expect(within(group).getByRole('button', { name: 'More information' }).getAttribute('title')).toBe(hint)
    expect(within(group).queryByText(hint)).toBeNull()
  })

  it('saves a new header value to the vault first, then only its reference', async () => {
    config.agent.strands_providers = [entry({})]
    vault = ['STRANDS_P_relay_KEY', 'STRANDS_P_relay_HEADER_1']
    const editor = await editRelay()
    fireEvent.click(within(editor).getByRole('button', { name: 'Add header' }))
    fireEvent.change(within(editor).getByLabelText('Header name'), { target: { value: 'X-Tenant' } })
    fireEvent.change(within(editor).getByLabelText('Header value'), { target: { value: 'tenant-secret-1' } })
    fireEvent.click(within(editor).getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(calls).toEqual(['vault+STRANDS_P_relay_HEADER_2', 'patch']))
    expect(api.secretsSave).toHaveBeenCalledWith('STRANDS_P_relay_HEADER_2', 'tenant-secret-1')
    expect(config.agent.strands_providers![0].headers).toEqual({ 'X-Tenant': 'secret://STRANDS_P_relay_HEADER_2' })
    const names = await screen.findByTestId('strands-provider-header-names')
    expect(names.textContent).toBe('Headers: X-Tenant')
    expect(document.body.textContent).not.toContain('tenant-secret-1')
  })

  it('a saved header shows its name and never a value, and an edit keeps its reference', async () => {
    config.agent.strands_providers = [entry({ headers: { 'X-Tenant': 'secret://STRANDS_P_relay_HEADER_1' } })]
    vault = ['STRANDS_P_relay_KEY', 'STRANDS_P_relay_HEADER_1']
    const editor = await editRelay()
    const headers = within(editor).getByTestId('strands-provider-headers')
    expect(headers.textContent).toContain('X-Tenant')
    expect(headers.textContent).toContain('Value saved')
    fireEvent.change(within(editor).getByLabelText('Models'), { target: { value: 'm2' } })
    fireEvent.click(within(editor).getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(calls).toEqual(['patch']))
    expect(config.agent.strands_providers![0].headers).toEqual({ 'X-Tenant': 'secret://STRANDS_P_relay_HEADER_1' })
  })

  describe.each(['header', 'key'] as const)('%s field references', source => {
    const login = 'STRANDS_P_relay_LOGIN'
    const whole = `${login}#password`

    it.each([{ names: [login] }, { names: [whole] }, { names: [login, whole] }])('shows the value as saved with vault names $names', async ({ names }) => {
      const ref = `secret://${whole}`
      config.agent.strands_providers = [entry(source === 'header'
        ? { key: '', headers: { 'X-Tenant': ref } }
        : { key: ref })]
      vault = names
      const editor = await editRelay()
      if (source === 'header') {
        const headers = within(editor).getByTestId('strands-provider-headers')
        await within(headers).findByText('Value saved')
        expect(headers.textContent).not.toContain('Value missing from Secrets')
      } else {
        await within(editor).findByRole('button', { name: /Replace/ })
      }
    })

    it.each([
      { names: [login], expected: login },
      { names: [whole], expected: whole },
      { names: [login, whole], expected: whole },
    ])('offers the resolved vault item for deletion: $names', async ({ names, expected }) => {
      const ref = `secret://${whole}`
      config.agent.strands_providers = [entry(source === 'header'
        ? { key: '', headers: { 'X-Tenant': ref } }
        : { key: ref })]
      vault = [...names]
      renderCard()
      const row = await screen.findByTestId('strands-provider-relay')
      await rowMenu(row, 'Remove')
      fireEvent.click(await within(row).findByRole('button', { name: 'Remove' }))
      const offer = await screen.findByTestId('strands-provider-orphan-key')
      // A keyless entry's offer names its header values, never a key.
      fireEvent.click(within(offer).getByRole('button', { name: source === 'header' ? 'Delete them' : 'Delete key' }))
      await waitFor(() => expect(screen.queryByTestId('strands-provider-orphan-key')).toBeNull())
      expect(api.secretsDelete).toHaveBeenCalledExactlyOnceWith(expected)
      expect(vault).toEqual(names.filter(name => name !== expected))
    })
  })

  it('deduplicates a login item referenced directly and through a header field', async () => {
    const login = 'STRANDS_P_relay_LOGIN'
    config.agent.strands_providers = [entry({
      key: `secret://${login}`,
      headers: { 'X-Tenant': `secret://${login}#password` },
    })]
    vault = [login]
    renderCard()
    const row = await screen.findByTestId('strands-provider-relay')
    await rowMenu(row, 'Remove')
    fireEvent.click(await within(row).findByRole('button', { name: 'Remove' }))
    const offer = await screen.findByTestId('strands-provider-orphan-key')
    fireEvent.click(within(offer).getByRole('button', { name: 'Delete key' }))
    await waitFor(() => expect(screen.queryByTestId('strands-provider-orphan-key')).toBeNull())
    expect(api.secretsDelete).toHaveBeenCalledExactlyOnceWith(login)
  })

  it('a new header never takes the vault name a saved header still names, even when its value is gone', async () => {
    config.agent.strands_providers = [entry({ headers: { 'X-A': 'secret://STRANDS_P_relay_HEADER_1' } })]
    vault = ['STRANDS_P_relay_KEY']
    const editor = await editRelay()
    fireEvent.click(within(editor).getByRole('button', { name: 'Add header' }))
    fireEvent.change(within(editor).getByLabelText('Header name'), { target: { value: 'X-B' } })
    fireEvent.change(within(editor).getByLabelText('Header value'), { target: { value: 'b-secret' } })
    fireEvent.click(within(editor).getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(calls).toEqual(['vault+STRANDS_P_relay_HEADER_2', 'patch']))
    expect(config.agent.strands_providers![0].headers).toEqual({
      'X-A': 'secret://STRANDS_P_relay_HEADER_1',
      'X-B': 'secret://STRANDS_P_relay_HEADER_2',
    })
  })

  it('a new header never takes the vault item a saved NAME#field header reads, even when it is gone', async () => {
    config.agent.strands_providers = [entry({ headers: { 'X-A': 'secret://STRANDS_P_relay_HEADER_1#password' } })]
    vault = ['STRANDS_P_relay_KEY']
    const editor = await editRelay()
    fireEvent.click(within(editor).getByRole('button', { name: 'Add header' }))
    fireEvent.change(within(editor).getByLabelText('Header name'), { target: { value: 'X-B' } })
    fireEvent.change(within(editor).getByLabelText('Header value'), { target: { value: 'b-secret' } })
    fireEvent.click(within(editor).getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(calls).toEqual(['vault+STRANDS_P_relay_HEADER_2', 'patch']))
    expect(config.agent.strands_providers![0].headers).toEqual({
      'X-A': 'secret://STRANDS_P_relay_HEADER_1#password',
      'X-B': 'secret://STRANDS_P_relay_HEADER_2',
    })
  })

  it.each([
    {
      case: 'a keyless entry with one header',
      over: { key: '', base_url: 'http://127.0.0.1:8080/v1' },
      usedElsewhere: [] as string[],
      message: 'Nothing else uses the header values for “relay”.',
      button: 'Delete them',
      deleted: ['STRANDS_P_relay_HEADER_1'],
    },
    {
      case: 'a key another setting still reads',
      over: {},
      usedElsewhere: ['STRANDS_P_relay_KEY'],
      message: 'Nothing else uses the header values for “relay”.',
      button: 'Delete them',
      deleted: ['STRANDS_P_relay_HEADER_1'],
    },
    {
      case: 'header values another setting still reads',
      over: {},
      usedElsewhere: ['STRANDS_P_relay_HEADER_1'],
      message: 'Nothing else uses the API key for “relay”.',
      button: 'Delete key',
      deleted: ['STRANDS_P_relay_KEY'],
    },
  ])('the offer names only what it deletes: $case', async ({ over, usedElsewhere, message, button, deleted }) => {
    config.agent.strands_providers = [entry({ ...over, headers: { 'X-Tenant': 'secret://STRANDS_P_relay_HEADER_1' } })]
    vault = ['STRANDS_P_relay_KEY', 'STRANDS_P_relay_HEADER_1']
    vi.spyOn(api, 'secretsUsage').mockImplementation(async () => ({
      usage: Object.fromEntries(usedElsewhere.map(name => [name, ['mcp.other']])),
      incomplete: [],
    }) as never)
    renderCard()
    const row = await screen.findByTestId('strands-provider-relay')
    await rowMenu(row, 'Remove')
    fireEvent.click(await within(row).findByRole('button', { name: 'Remove' }))
    const offer = await screen.findByTestId('strands-provider-orphan-key')
    expect(offer.textContent).toContain(message)
    fireEvent.click(within(offer).getByRole('button', { name: button }))
    await waitFor(() => expect(screen.queryByTestId('strands-provider-orphan-key')).toBeNull())
    expect(vi.mocked(api.secretsDelete).mock.calls).toEqual(deleted.map(name => [name]))
  })

  it('a header the key or the client sets blocks the save before any write', async () => {
    config.agent.strands_providers = [entry({})]
    vault = ['STRANDS_P_relay_KEY']
    const editor = await editRelay()
    fireEvent.click(within(editor).getByRole('button', { name: 'Add header' }))
    fireEvent.change(within(editor).getByLabelText('Header name'), { target: { value: 'Authorization' } })
    fireEvent.change(within(editor).getByLabelText('Header value'), { target: { value: 'v' } })
    expect(within(editor).getByText('The key or the client sets this header, so it cannot be added here.')).toBeTruthy()
    const save = within(editor).getByRole('button', { name: 'Save' }) as HTMLButtonElement
    expect(save.disabled).toBe(true)
    fireEvent.click(save)
    expect(calls).toEqual([])
  })

  it('a value the gateway would refuse blocks the save before any write', async () => {
    config.agent.strands_providers = [entry({})]
    vault = ['STRANDS_P_relay_KEY']
    const editor = await editRelay()
    fireEvent.click(within(editor).getByRole('button', { name: 'Add header' }))
    fireEvent.change(within(editor).getByLabelText('Header name'), { target: { value: 'X-Tenant' } })
    fireEvent.change(within(editor).getByLabelText('Header value'), { target: { value: 'naïve value' } })
    expect(within(editor).getByText('One line of printable ASCII, up to 4096 characters, with no space at either end.')).toBeTruthy()
    expect((within(editor).getByRole('button', { name: 'Save' }) as HTMLButtonElement).disabled).toBe(true)
    expect(calls).toEqual([])
  })

  it('a vault entry two fields share is offered and deleted once', async () => {
    config.agent.strands_providers = [entry({ headers: { 'X-Tenant': 'secret://STRANDS_P_relay_KEY' } })]
    vault = ['STRANDS_P_relay_KEY']
    renderCard()
    const row = await screen.findByTestId('strands-provider-relay')
    await rowMenu(row, 'Remove')
    fireEvent.click(await within(row).findByRole('button', { name: 'Remove' }))
    const offer = await screen.findByTestId('strands-provider-orphan-key')
    fireEvent.click(within(offer).getByRole('button', { name: 'Delete key' }))
    await waitFor(() => expect(calls).toContain('vault-STRANDS_P_relay_KEY'))
    expect(calls.filter(c => c === 'vault-STRANDS_P_relay_KEY')).toHaveLength(1)
  })

  it('removing a header drops it from the entry', async () => {
    config.agent.strands_providers = [entry({ headers: { 'X-Tenant': 'secret://STRANDS_P_relay_HEADER_1' } })]
    vault = ['STRANDS_P_relay_KEY', 'STRANDS_P_relay_HEADER_1']
    const editor = await editRelay()
    fireEvent.click(within(editor).getByRole('button', { name: 'Remove header X-Tenant' }))
    fireEvent.click(within(editor).getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(calls).toEqual(['patch']))
    expect(config.agent.strands_providers![0].headers).toEqual({})
  })

  it('retries only the remaining secret after a partial deletion failure', async () => {
    const key = 'STRANDS_P_relay_KEY'
    const header = 'STRANDS_P_relay_HEADER_1'
    config.agent.strands_providers = [entry({ headers: { 'X-Tenant': `secret://${header}` } })]
    vault = [key, header]
    let failHeader = true
    vi.spyOn(api, 'secretsDelete').mockImplementation(async (name: string) => {
      if (!vault.includes(name)) throw new ApiError(404, 'Secret not found')
      if (name === header && failHeader) {
        failHeader = false
        throw new ApiError(503, 'Temporary deletion failure')
      }
      vault = vault.filter(n => n !== name)
      return {} as never
    })
    renderCard()
    const row = await screen.findByTestId('strands-provider-relay')
    await rowMenu(row, 'Remove')
    fireEvent.click(await within(row).findByRole('button', { name: 'Remove' }))
    const offer = await screen.findByTestId('strands-provider-orphan-key')
    fireEvent.click(within(offer).getByRole('button', { name: 'Delete them' }))
    // The error and enabled button establish that deletion and its refetch settled.
    await screen.findByText('Temporary deletion failure')
    const retry = await screen.findByRole('button', { name: 'Delete them' })
    await waitFor(() => expect(retry.getAttribute('aria-disabled')).toBeNull())
    expect(vault).toEqual([header])
    expect(vi.mocked(api.secretsDelete).mock.calls).toEqual([[key], [header]])

    fireEvent.click(retry)
    await waitFor(() => expect(vi.mocked(api.secretsDelete).mock.calls).toEqual([[key], [header], [header]]))
    await waitFor(() => expect(screen.queryByTestId('strands-provider-orphan-key')).toBeNull())
    expect(vault).toEqual([])
    expect(screen.queryByText('Temporary deletion failure')).toBeNull()
  })

  it('a removed entry offers to delete its unused key and header values', async () => {
    config.agent.strands_providers = [entry({ headers: { 'X-Tenant': 'secret://STRANDS_P_relay_HEADER_1' } })]
    vault = ['STRANDS_P_relay_KEY', 'STRANDS_P_relay_HEADER_1']
    renderCard()
    const row = await screen.findByTestId('strands-provider-relay')
    await rowMenu(row, 'Remove')
    fireEvent.click(await within(row).findByRole('button', { name: 'Remove' }))
    const offer = await screen.findByTestId('strands-provider-orphan-key')
    expect(offer.textContent).toContain('Nothing else uses the API key or header values for “relay”.')
    fireEvent.click(within(offer).getByRole('button', { name: 'Delete them' }))
    await waitFor(() => expect(calls).toContain('vault-STRANDS_P_relay_HEADER_1'))
    expect(calls).toContain('vault-STRANDS_P_relay_KEY')
  })
})
