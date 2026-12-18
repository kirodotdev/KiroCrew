// The decision-model picker with models an edition added (`data.entries`).
//
// Pinned here: with no entries the list is the built-in one, in its order; an entry
// is drawn in the place it asks for, with its own name, description and "what is sent
// where" line; the three states (offered, not available and shown with a reason and
// one action, hidden which the gateway never lists); a pick is written only by the
// button, so leaving a pick writes nothing; and a saved entry that nothing is sent to
// is marked as saved and can be cleared.
import { describe, it, expect, afterEach, vi } from 'vitest'
import { render, screen, cleanup, fireEvent, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query'

import { api } from '../../api/client'
import { ApiError } from '../../api/apiError'
import type {
  DecisionsLocalModel,
  DecisionsModelEntry,
  DecisionsProviderData,
} from '../../api/client/decisions'
import { DecisionsProviderPicker } from './DecisionsProviderPicker'
import { allModelsRefused, isRefusedHostedDefault, savedEntryNotAnswering } from './decisionsProviderQuery'

const openSignIn = vi.hoisted(() => vi.fn())
vi.mock('../developer/useOpenKiroSignIn', () => ({ useOpenKiroSignIn: () => openSignIn }))
// Whether this build offers Kiro sign-in: true, false, or undefined while unknown;
// `error` is the schema read's failure while the answer is unknown.
const signIn = vi.hoisted(() => ({ offered: true as boolean | undefined, error: null as Error | null }))
vi.mock('../developer/useKiroSignInOffered', () => ({
  useKiroSignInOffered: () => signIn.offered,
  useKiroSignInOfferedQuery: () => ({ offered: signIn.offered, error: signIn.error }),
}))

const LAYA: DecisionsLocalModel = {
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
  timeout_ms: 2000,
  download_bytes: 846_207_419,
  installed: false,
}

const ACME: DecisionsModelEntry = {
  id: 'acme',
  label: 'Acme decision model',
  description: 'The Acme model, hosted by Acme.',
  consent_text: "Decision text is sent to Acme's service.",
  position: 'first',
  available: true,
  reason: '',
  action: null,
}
const ZETA: DecisionsModelEntry = {
  ...ACME,
  id: 'zeta',
  label: 'Zeta decision model',
  description: 'The Zeta model.',
  consent_text: "Decision text is sent to Zeta's service.",
  position: 'last',
}
const SIGNED_OUT: DecisionsModelEntry = {
  ...ACME,
  available: false,
  reason: 'Sign in to Acme to use this model.',
  action: { kind: 'login', label: 'Sign in to Acme' },
}

function providerOf(active: string, extra: Partial<DecisionsProviderData> = {}): DecisionsProviderData {
  return {
    presets: [LAYA],
    active,
    configured_endpoint: 'https://api.typesafe.ai/v1/systemone',
    runtime: { preset: '', state: 'idle', port: 0, bytes_done: 0, bytes_total: 0, error: '' },
    sagemaker_available: true,
    ...extra,
  }
}

const permitted = (...ids: string[]) =>
  Object.fromEntries([['jev', true], ['laya', true], ['sagemaker', true], ...ids.map(id => [id, true] as const)])

async function renderPicker(data: DecisionsProviderData, { consentOn = true } = {}) {
  const read = vi.spyOn(api, 'getDecisionsProvider').mockResolvedValue(data)
  vi.spyOn(api, 'system').mockResolvedValue({ mem_total_gb: 16 } as never)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={client}>
      <DecisionsProviderPicker frozen={false} consentOn={consentOn} />
    </QueryClientProvider>,
  )
  await waitFor(() => expect(client.isFetching()).toBe(0))
  return { read, client }
}

const radioNames = () => screen.getAllByRole('radio').map(r => r.getAttribute('aria-label'))
const rowOf = (name: string) => screen.getByRole('radio', { name }).closest('label') as HTMLElement

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  openSignIn.mockReset()
  signIn.offered = true
  signIn.error = null
})

describe('the picker with no edition entry', () => {
  it('lists the built-in models in their order, with or without an empty list', async () => {
    await renderPicker(providerOf('jev'))
    const builtIn = ['Jev, hosted by TypeSafe', 'Laya', 'Your SageMaker endpoint', 'No model']
    expect(radioNames()).toEqual(builtIn)
    cleanup()
    await renderPicker(providerOf('jev', { entries: [] }))
    expect(radioNames()).toEqual(builtIn)
  })
})

describe('edition entries in the list', () => {
  it('draws each entry in the place it asks for, with its own text', async () => {
    await renderPicker(providerOf('jev', { entries: [ACME, ZETA], provider_permitted: permitted('acme', 'zeta') }))
    expect(radioNames()).toEqual([
      'Acme decision model',
      'Jev, hosted by TypeSafe',
      'Laya',
      'Your SageMaker endpoint',
      'Zeta decision model',
      'No model',
    ])
    const acme = rowOf('Acme decision model')
    expect(acme.textContent).toContain('The Acme model, hosted by Acme.')
    expect(acme.textContent).toContain("Decision text is sent to Acme's service.")
    expect(screen.getByRole('radio', { name: 'Acme decision model' })).not.toBeDisabled()
    // Listing an entry picks nothing: the model in use keeps its badge.
    expect(rowOf('Jev, hosted by TypeSafe').textContent).toContain('In use')
    expect(acme.textContent).not.toContain('In use')
  })

  it('writes a pick only when the button is pressed, by the entry id alone', async () => {
    const save = vi
      .spyOn(api, 'saveDecisionsProvider')
      .mockResolvedValue(providerOf('acme', { entries: [ACME], saved_entry: 'acme', provider_permitted: permitted('acme') }))
    await renderPicker(providerOf('jev', { entries: [ACME], provider_permitted: permitted('acme') }))
    fireEvent.click(screen.getByRole('radio', { name: 'Acme decision model' }))
    // A pick that is left (another option chosen instead) writes nothing.
    fireEvent.click(screen.getByRole('radio', { name: 'Jev, hosted by TypeSafe' }))
    expect(screen.queryByRole('button', { name: /^Use / })).toBeNull()
    expect(save).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('radio', { name: 'Acme decision model' }))
    expect(save).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: 'Use Acme decision model' }))
    await waitFor(() => expect(save).toHaveBeenCalledWith('acme'))
  })

  it('marks a picked entry In use only while consent stands for it', async () => {
    const data = providerOf('acme', {
      entries: [ACME],
      saved_entry: 'acme',
      configured_endpoint: 'edition://acme',
      provider_permitted: permitted('acme'),
    })
    await renderPicker(data)
    expect(rowOf('Acme decision model').textContent).toContain('In use')
    expect(screen.getByRole('radio', { name: 'Acme decision model' })).toBeChecked()
    cleanup()
    await renderPicker(data, { consentOn: false })
    expect(rowOf('Acme decision model').textContent).not.toContain('In use')
  })
})

describe('an entry that is not available', () => {
  it('shows its reason and its one action, and cannot be chosen', async () => {
    const save = vi.spyOn(api, 'saveDecisionsProvider')
    await renderPicker(providerOf('jev', { entries: [SIGNED_OUT], provider_permitted: permitted('acme') }))
    const radio = screen.getByRole('radio', { name: 'Acme decision model' })
    expect(radio).toBeDisabled()
    expect(rowOf('Acme decision model').getAttribute('data-provider-unavailable')).toBe('true')
    expect(screen.getByTestId('decisions-entry-reason').textContent).toBe('Sign in to Acme to use this model.')
    // The action opens the sign-in page. It picks nothing and writes nothing.
    fireEvent.click(screen.getByRole('button', { name: 'Sign in to Acme' }))
    expect(openSignIn).toHaveBeenCalledTimes(1)
    expect(save).not.toHaveBeenCalled()
    expect(radio).not.toBeChecked()
    expect(screen.queryByRole('button', { name: /^Use / })).toBeNull()
    expect(rowOf('Jev, hosted by TypeSafe').textContent).toContain('In use')
  })

  it('reads the offers again when it mounts with an entry listed, so a sign-in shows on return', async () => {
    // The app's client keeps a read fresh for ever, so a mount alone reads nothing again.
    const read = vi
      .spyOn(api, 'getDecisionsProvider')
      .mockResolvedValueOnce(providerOf('jev', { entries: [SIGNED_OUT], provider_permitted: permitted('acme') }))
      .mockResolvedValue(providerOf('jev', { entries: [ACME], provider_permitted: permitted('acme') }))
    vi.spyOn(api, 'system').mockResolvedValue({ mem_total_gb: 16 } as never)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    const picker = () => (
      <QueryClientProvider client={client}>
        <DecisionsProviderPicker frozen={false} consentOn />
      </QueryClientProvider>
    )
    const first = render(picker())
    await waitFor(() => expect(screen.getByRole('radio', { name: 'Acme decision model' })).toBeDisabled())
    expect(read).toHaveBeenCalledTimes(1)
    // The owner follows the entry's sign-in button to another page, and comes back.
    first.unmount()
    render(picker())
    await waitFor(() => expect(read).toHaveBeenCalledTimes(2))
    await waitFor(() => expect(screen.getByRole('radio', { name: 'Acme decision model' })).not.toBeDisabled())
    expect(screen.queryByTestId('decisions-entry-reason')).toBeNull()
  })

  it('keeps the cached read when it mounts with no entry listed', async () => {
    const read = vi.spyOn(api, 'getDecisionsProvider').mockResolvedValue(providerOf('jev'))
    vi.spyOn(api, 'system').mockResolvedValue({ mem_total_gb: 16 } as never)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    const picker = () => (
      <QueryClientProvider client={client}>
        <DecisionsProviderPicker frozen={false} consentOn />
      </QueryClientProvider>
    )
    const first = render(picker())
    await waitFor(() => expect(screen.getAllByRole('radio').length).toBeGreaterThan(0))
    first.unmount()
    render(picker())
    await waitFor(() => expect(screen.getAllByRole('radio').length).toBeGreaterThan(0))
    await waitFor(() => expect(client.isFetching()).toBe(0))
    expect(read).toHaveBeenCalledTimes(1)
  })

  it('reads again when it mounts with an empty list, so an entry whose check failed comes back', async () => {
    // What the gateway sends while an entry is registered and its check raised, was
    // slow or said "hidden": the field is there and the list is empty.
    const read = vi
      .spyOn(api, 'getDecisionsProvider')
      .mockResolvedValueOnce(providerOf('jev', { entries: [], provider_permitted: permitted() }))
      .mockResolvedValue(providerOf('jev', { entries: [ACME], provider_permitted: permitted('acme') }))
    vi.spyOn(api, 'system').mockResolvedValue({ mem_total_gb: 16 } as never)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    const picker = () => (
      <QueryClientProvider client={client}>
        <DecisionsProviderPicker frozen={false} consentOn />
      </QueryClientProvider>
    )
    const first = render(picker())
    await waitFor(() => expect(screen.getAllByRole('radio').length).toBeGreaterThan(0))
    expect(screen.queryByRole('radio', { name: 'Acme decision model' })).toBeNull()
    first.unmount()
    render(picker())
    await waitFor(() => expect(read).toHaveBeenCalledTimes(2))
    await waitFor(() => expect(screen.getByRole('radio', { name: 'Acme decision model' })).not.toBeDisabled())
  })

  it('asks for the consent again after a re-read at mount, so a stop that the check lifted is not kept', async () => {
    // The card's consent read says `withdrawn` while a saved entry is stopped. The
    // re-read at mount runs the check, which can lift the stop, so the consent that
    // the card holds is asked again and not kept until a reload.
    const read = vi
      .spyOn(api, 'getDecisionsProvider')
      .mockResolvedValueOnce(providerOf('jev', { entries: [SIGNED_OUT], provider_permitted: permitted('acme') }))
      .mockResolvedValue(providerOf('jev', { entries: [ACME], provider_permitted: permitted('acme') }))
    vi.spyOn(api, 'system').mockResolvedValue({ mem_total_gb: 16 } as never)
    const consent = vi.fn().mockResolvedValue({ enabled: true })
    const ConsentReader = () => {
      useQuery({ queryKey: ['decisionsConsent'], queryFn: consent })
      return null
    }
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    const tree = (withPicker: boolean) => (
      <QueryClientProvider client={client}>
        <ConsentReader />
        {withPicker && <DecisionsProviderPicker frozen={false} consentOn />}
      </QueryClientProvider>
    )
    const view = render(tree(true))
    await waitFor(() => expect(screen.getByRole('radio', { name: 'Acme decision model' })).toBeDisabled())
    await waitFor(() => expect(client.isFetching()).toBe(0))
    const before = consent.mock.calls.length
    // The owner leaves the Decisions settings and comes back; the card stays as it is.
    view.rerender(tree(false))
    view.rerender(tree(true))
    await waitFor(() => expect(read).toHaveBeenCalledTimes(2))
    await waitFor(() => expect(consent.mock.calls.length).toBe(before + 1))
  })

  it.each([
    ['offers no Kiro sign-in', false],
    ['has not said yet whether it offers one', undefined],
  ])('draws no sign-in button on a build that %s, and keeps the reason', async (_name, offered) => {
    signIn.offered = offered
    await renderPicker(providerOf('jev', { entries: [SIGNED_OUT], provider_permitted: permitted('acme') }))
    expect(screen.queryByRole('button', { name: 'Sign in to Acme' })).toBeNull()
    expect(screen.getByTestId('decisions-provider-edition-entry-acme').querySelectorAll('button')).toHaveLength(0)
    expect(screen.getByTestId('decisions-entry-reason').textContent).toBe('Sign in to Acme to use this model.')
    expect(screen.getByRole('radio', { name: 'Acme decision model' })).toBeDisabled()
  })

  it('says so when the read of whether the build offers a sign-in failed, in place of the button', async () => {
    signIn.offered = undefined
    signIn.error = new Error('schema read failed')
    await renderPicker(providerOf('jev', { entries: [SIGNED_OUT], provider_permitted: permitted('acme') }))
    const notice = screen.getByTestId('decisions-entry-action-error')
    expect(notice.textContent).toContain('Could not read the dashboard settings')
    expect(notice.textContent).toContain('Reload the page to try again')
    expect(screen.queryByRole('button', { name: 'Sign in to Acme' })).toBeNull()
    // No hand-off: asking the agent would unmount the card, and an unsaved hosted key with it.
    expect(notice.querySelectorAll('button')).toHaveLength(0)
    expect(screen.getByTestId('decisions-entry-reason').textContent).toBe('Sign in to Acme to use this model.')
  })

  it('lists an entry the policy refuses as not allowed, with nothing a check said', async () => {
    // What the gateway sends for a refused entry: its check was not run.
    await renderPicker(
      providerOf('jev', { entries: [ACME], provider_permitted: { ...permitted(), acme: false } }),
    )
    const row = rowOf('Acme decision model')
    expect(row.textContent).toContain('Not allowed by your administrator.')
    expect(row.getAttribute('data-provider-blocked')).toBe('true')
    expect(screen.getByRole('radio', { name: 'Acme decision model' })).toBeDisabled()
    expect(screen.queryByTestId('decisions-entry-reason')).toBeNull()
  })

  it('says so in its own words when the entry gave no reason, and draws no action', async () => {
    await renderPicker(
      providerOf('jev', { entries: [{ ...ACME, available: false }], provider_permitted: permitted('acme') }),
    )
    expect(screen.getByTestId('decisions-entry-reason').textContent).toBe('Not available now.')
    const entry = screen.getByTestId('decisions-provider-edition-entry-acme')
    expect(entry.querySelectorAll('button')).toHaveLength(0)
  })

  it('draws no action of a kind it does not know', async () => {
    await renderPicker(
      providerOf('jev', {
        entries: [{ ...SIGNED_OUT, action: { kind: 'open-url', label: 'Open' } }],
        provider_permitted: permitted('acme'),
      }),
    )
    expect(screen.queryByRole('button', { name: 'Open' })).toBeNull()
  })

  it("gives the administrator's line, not the entry's, when the policy refuses it", async () => {
    await renderPicker(
      providerOf('jev', { entries: [SIGNED_OUT], provider_permitted: { ...permitted(), acme: false } }),
    )
    const row = rowOf('Acme decision model')
    expect(row.textContent).toContain('Not allowed by your administrator.')
    expect(screen.queryByTestId('decisions-entry-reason')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Sign in to Acme' })).toBeNull()
    expect(screen.getByRole('radio', { name: 'Acme decision model' })).toBeDisabled()
  })

  it('says the pick was refused when the gateway finds it not available at the write', async () => {
    const save = vi
      .spyOn(api, 'saveDecisionsProvider')
      .mockRejectedValue(
        new ApiError(409, 'refused', JSON.stringify({ code: 'decisions_provider_entry_unavailable' })),
      )
    const { read } = await renderPicker(
      providerOf('jev', { entries: [ACME], provider_permitted: permitted('acme') }),
    )
    fireEvent.click(screen.getByRole('radio', { name: 'Acme decision model' }))
    fireEvent.click(screen.getByRole('button', { name: 'Use Acme decision model' }))
    await waitFor(() => expect(save).toHaveBeenCalledWith('acme'))
    expect(await screen.findByText('Not available now.')).toBeTruthy()
    // The list is read again, so the entry is redrawn as the gateway now sees it.
    await waitFor(() => expect(read.mock.calls.length).toBeGreaterThan(1))
  })
})

describe('a saved entry that nothing is sent to', () => {
  const saved = (entry: DecisionsModelEntry, allowed = true): DecisionsProviderData =>
    providerOf('none', {
      entries: [entry],
      saved_entry: 'acme',
      configured_endpoint: 'edition://acme',
      provider_permitted: { ...permitted(), acme: allowed },
    })

  it('is marked as saved and not available, and the button clears it', async () => {
    const save = vi.spyOn(api, 'saveDecisionsProvider').mockResolvedValue(providerOf('none'))
    // What the gateway lists for a saved entry whose check says "hidden".
    await renderPicker(saved({ ...ACME, available: false }))
    // Drawn selected, because it is the owner's saved pick, and locked: it is the one
    // option drawn so, and no button offers to write it.
    const acme = screen.getByRole('radio', { name: 'Acme decision model' }) as HTMLInputElement
    expect(screen.getAllByRole('radio').filter(r => (r as HTMLInputElement).checked)).toEqual([acme])
    expect(acme.disabled).toBe(true)
    expect(screen.queryByRole('button', { name: /^Use / })).toBeNull()
    expect(screen.queryByText('In use')).toBeNull()
    expect(rowOf('Acme decision model').textContent).toContain('Saved, not available')
    // The outcome first, then exactly what the button does.
    expect(
      screen.getByText(
        'Nothing is sent to Acme decision model: it is still saved in your settings but is not available now. Clearing it removes only Acme decision model from your settings and leaves no decision model chosen, or you can pick another model below.',
      ),
    ).toBeTruthy()
    const clear = screen.getByRole('button', { name: 'Clear from settings' })
    expect(screen.getByTestId('decisions-provider-edition-entry-acme').contains(clear)).toBe(true)
    fireEvent.click(clear)
    await waitFor(() => expect(save).toHaveBeenCalledWith('none'))
  })

  it('keeps the reason and the action of a shown entry beside the way to clear it', async () => {
    await renderPicker(saved(SIGNED_OUT))
    expect(screen.getByTestId('decisions-entry-reason').textContent).toBe('Sign in to Acme to use this model.')
    expect(screen.getByRole('button', { name: 'Sign in to Acme' })).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Clear from settings' })).toBeTruthy()
  })

  it("uses the administrator's words when the policy is why", async () => {
    await renderPicker(saved(ACME, false))
    expect(rowOf('Acme decision model').textContent).toContain('Saved, not allowed')
    expect(
      screen.getByText(/Acme decision model is still saved in your settings, but your administrator does not allow it/),
    ).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Clear from settings' })).toBeTruthy()
    // A model the administrator refuses is not drawn selected, as for a built-in one.
    expect(screen.getAllByRole('radio').filter(r => (r as HTMLInputElement).checked)).toEqual([])
  })

  it('stops drawing the saved entry selected once another option is picked', async () => {
    await renderPicker(saved({ ...ACME, available: false }))
    const none = screen.getByRole('radio', { name: 'No model' }) as HTMLInputElement
    fireEvent.click(none)
    expect(screen.getAllByRole('radio').filter(r => (r as HTMLInputElement).checked)).toEqual([none])
    // The pick takes over with the usual button; nothing was written by drawing.
    expect(screen.getByRole('button', { name: 'Use no model' })).toBeTruthy()
  })
})

describe('the provider read helpers', () => {
  it('names the saved entry only while nothing is sent to it', () => {
    const base = { configured_endpoint: 'edition://acme', saved_entry: 'acme' }
    expect(savedEntryNotAnswering({ ...base, active: 'none' })).toBe('acme')
    expect(savedEntryNotAnswering({ ...base, active: 'acme' })).toBeNull()
    expect(savedEntryNotAnswering({ active: 'none' })).toBeNull()
    expect(isRefusedHostedDefault({ ...base, active: 'none' })).toBe(true)
    expect(isRefusedHostedDefault({ ...base, active: 'acme' })).toBe(false)
    // A deliberate "No model" is not a saved entry.
    expect(isRefusedHostedDefault({ active: 'none', configured_endpoint: 'none' })).toBe(false)
  })

  it('does not call every model refused while an edition entry is allowed', () => {
    const refused = { presets: [LAYA], provider_permitted: { jev: false, laya: false } }
    expect(allModelsRefused(refused)).toBe(true)
    expect(allModelsRefused({ ...refused, entries: [ACME], provider_permitted: { jev: false, laya: false, acme: true } })).toBe(false)
    expect(allModelsRefused({ ...refused, entries: [ACME], provider_permitted: { jev: false, laya: false, acme: false } })).toBe(true)
  })
})
