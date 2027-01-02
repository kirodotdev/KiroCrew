import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { api } from '../api/client'
import type { InstanceView } from '../api/client/instances'
import type { LocalGrant } from '../api/client/connectedComputers'
import { ApiError } from '../api/apiError'
import { LocalSharingCard, grantFailure } from '../pages/settings/LocalSharingCard'
import '../i18n'

// Issue 29949: this computer's own sharing controls (Remote Crew settings).
// Sharing needs native consent in the desktop shell; the page only names the
// crew. Narrowing (stop one grant, Off) works without the bridge or the switch.

const crew = (over: Partial<InstanceView>): InstanceView => ({
  id: 'build', name: 'Build box', ssh_host: 'build.example', remote_port: 1, local_port: 2, ttl: '',
  remote_bin: '', connection_method: 'ssh', ssm_target: '', aws_profile: '', aws_region: '', ssm_run_as: '',
  ...over,
} as InstanceView)

const grant = (over: Partial<LocalGrant>): LocalGrant => ({
  grant_id: 'g1', instance_id: 'build', gateway_id: 'gw', gateway_label: 'Build box', device_id: 'laptop',
  root: '/home/u/proj', mcp: [], status: 'active', created: 1, revoked_at: null, state: 'connected', ...over,
})

function mockInstances(instances: InstanceView[]) {
  return vi.spyOn(api, 'listInstances').mockResolvedValue({
    active: true, instances, warm_set_cap: 0, sso: {} as never,
  } as Awaited<ReturnType<typeof api.listInstances>>)
}
function mockGrants(grants: LocalGrant[], enabled = true) {
  return vi.spyOn(api, 'connectedComputersLocalGrants').mockResolvedValue({ grants, enabled })
}
function setBridge(share?: (instanceId: string) => Promise<unknown>) {
  const w = window as { connectedComputersAPI?: unknown }
  if (share) w.connectedComputersAPI = { share }
  else delete w.connectedComputersAPI
}
function renderCard() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return { ...render(<MemoryRouter><QueryClientProvider client={qc}><LocalSharingCard /></QueryClientProvider></MemoryRouter>), queryClient: qc }
}
async function renderCardWithInstancesReady() {
  const { queryClient } = renderCard()
  await act(async () => {
    await waitFor(() => expect(queryClient.getQueryState(['instances'])?.status).toBe('success'))
  })
}
beforeEach(() => { vi.restoreAllMocks() })
afterEach(() => { cleanup(); setBridge() })

describe('LocalSharingCard', () => {
  it('B13: with no desktop bridge it cannot share, and says why', async () => {
    mockInstances([crew({})])
    mockGrants([])
    await renderCardWithInstancesReady()
    expect(await screen.findByText(/needs the Kiro Crew desktop app/)).toBeTruthy()
    expect(screen.queryByRole('button', { name: /Share a folder with/ })).toBeNull()
  })

  it('B02/B13: Share hands the desktop app only the crew id, and makes no HTTP call to grant', async () => {
    mockInstances([crew({})])
    mockGrants([])
    const share = vi.fn(async (_instanceId: string) => ({ ok: true, grant: {} }))
    setBridge(share)
    const fetchSpy = vi.spyOn(globalThis, 'fetch')
    renderCard()
    await userEvent.click(await screen.findByRole('button', { name: 'Share a folder with Build box' }))
    await waitFor(() => expect(share).toHaveBeenCalledWith('build'))
    expect(share.mock.calls[0]).toHaveLength(1)
    expect(fetchSpy.mock.calls.some(([url]) => String(url).includes('/local/consent'))).toBe(false)
    expect(await screen.findByText('This computer is shared with Build box.')).toBeTruthy()
  })

  it('B02: a cancelled native dialog shares nothing and shows no error', async () => {
    mockInstances([crew({})])
    const grants = mockGrants([])
    setBridge(async () => ({ ok: false, error: 'cancelled' }))
    renderCard()
    await userEvent.click(await screen.findByRole('button', { name: 'Share a folder with Build box' }))
    expect(await screen.findByText('Nothing was shared.')).toBeTruthy()
    expect(screen.queryByRole('alert')).toBeNull()
    expect(grants).toHaveBeenCalled()
  })

  it('an enrolment still running never holds back Stop sharing or Turn off all sharing', async () => {
    mockInstances([crew({}), crew({ id: 'ci', name: 'CI box' })])
    mockGrants([grant({})])
    const share = vi.fn((_instanceId: string) => new Promise(() => {}))
    setBridge(share)
    renderCard()
    await userEvent.click(await screen.findByRole('button', { name: 'Share a folder with CI box' }))
    await waitFor(() => expect(share).toHaveBeenCalledWith('ci'))
    await waitFor(() => expect(screen.getByRole('button', { name: 'Share a folder with CI box' })).toBeDisabled())
    expect(screen.getByRole('button', { name: 'Stop sharing with Build box' })).toBeEnabled()
    expect(screen.getByRole('button', { name: 'Turn off all sharing' })).toBeEnabled()
  })

  it('busy: every Share button is disabled while the native dialog is open', async () => {
    mockInstances([crew({}), crew({ id: 'ci', name: 'CI box' })])
    mockGrants([])
    let answer: (v: unknown) => void = () => {}
    const share = vi.fn((_instanceId: string) => new Promise(resolve => { answer = resolve }))
    setBridge(share)
    renderCard()
    await userEvent.click(await screen.findByRole('button', { name: 'Share a folder with Build box' }))
    await waitFor(() => expect(share).toHaveBeenCalledWith('build'))
    await waitFor(() => expect(screen.getByRole('button', { name: 'Share a folder with CI box' })).toBeDisabled())
    expect(screen.getByText(/Answer in the desktop app/)).toBeTruthy()
    answer({ ok: false, error: 'cancelled' })
    await waitFor(() => expect(screen.getByRole('button', { name: 'Share a folder with CI box' })).toBeEnabled())
  })

  it.each([
    ['protection_unavailable', /no system keychain or keyring/],
    ['turned_off', /turned off while you were choosing/],
    ['enrollment_failed', /could not be reached over SSH/],
    ['no_consent', /expired before you answered/],
    ['no_desktop_host', /Could not share this computer: no_desktop_host/],
  ])('a refused share (%s) is shown in words', async (code, text) => {
    mockInstances([crew({})])
    mockGrants([])
    setBridge(async () => ({ ok: false, error: code }))
    renderCard()
    await userEvent.click(await screen.findByRole('button', { name: 'Share a folder with Build box' }))
    expect(await screen.findByRole('alert')).toHaveTextContent(text)
  })

  it('feature off here: no Share, but existing grants can still be stopped', async () => {
    mockInstances([crew({})])
    mockGrants([grant({})], false)
    setBridge(async () => ({ ok: true }))
    await renderCardWithInstancesReady()
    expect(await screen.findByText(/Connected computers is turned off on this computer/)).toBeTruthy()
    // The switch is linked, not described.
    expect(screen.getByRole('link', { name: 'Turn it on in Feature Previews' }).getAttribute('href'))
      .toContain('highlight=developer.connected-computers')
    expect(screen.queryByRole('button', { name: /Share a folder with/ })).toBeNull()
    expect(screen.getByRole('button', { name: 'Stop sharing with Build box' })).toBeEnabled()
  })

  it('an auth failure reading grants is shown, not hidden as "feature off"', async () => {
    mockInstances([crew({})])
    vi.spyOn(api, 'connectedComputersLocalGrants').mockRejectedValue(
      new ApiError(403, 'Only the dashboard owner can do that', '{"code":"owner_only"}'))
    renderCard()
    expect(await screen.findByRole('alert')).toHaveTextContent('Only the dashboard owner can do that')
  })

  it('B07: Stop sharing ends only that grant', async () => {
    mockInstances([crew({}), crew({ id: 'ci', name: 'CI box' })])
    mockGrants([grant({}), grant({ grant_id: 'g2', instance_id: 'ci', gateway_label: 'CI box' })])
    const revoke = vi.spyOn(api, 'connectedComputersLocalRevoke').mockResolvedValue({ revoked: 'g1' })
    renderCard()
    await userEvent.click(await screen.findByRole('button', { name: 'Stop sharing with Build box' }))
    await waitFor(() => expect(revoke).toHaveBeenCalledWith('g1'))
    expect(revoke).toHaveBeenCalledTimes(1)
  })

  it('Off asks first; Cancel turns nothing off', async () => {
    mockInstances([crew({})])
    mockGrants([grant({})])
    const off = vi.spyOn(api, 'connectedComputersLocalOff').mockResolvedValue({ revoked: ['g1'] })
    renderCard()
    await userEvent.click(await screen.findByRole('button', { name: 'Turn off all sharing' }))
    const dialog = await screen.findByRole('dialog')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    expect(off).not.toHaveBeenCalled()
  })

  it('Off, confirmed, turns every grant off', async () => {
    mockInstances([crew({})])
    mockGrants([grant({})])
    const off = vi.spyOn(api, 'connectedComputersLocalOff').mockResolvedValue({ revoked: ['g1'] })
    renderCard()
    await userEvent.click(await screen.findByRole('button', { name: 'Turn off all sharing' }))
    const dialog = await screen.findByRole('dialog')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Turn off' }))
    await waitFor(() => expect(off).toHaveBeenCalledTimes(1))
  })

  it('only Remote Crews reached over SSH are offered', async () => {
    mockInstances([crew({}), crew({ id: 'ssm', name: 'SSM box', connection_method: 'ssm', ssh_host: '' })])
    mockGrants([])
    setBridge(async () => ({ ok: true }))
    renderCard()
    expect(await screen.findByRole('button', { name: 'Share a folder with Build box' })).toBeTruthy()
    expect(screen.queryByRole('button', { name: 'Share a folder with SSM box' })).toBeNull()
  })
})

describe('grant failure details', () => {
  it.each([
    ['unavailable: confinement self-test failed', 'Unavailable', 'confinement self-test failed'],
    ['refused: the system keyring changed', 'Refused', 'the system keyring changed'],
    ['disconnected: protocol error', 'Disconnected', 'protocol error'],
    ['refused by the remote gateway; share again', 'Refused', 'refused by the remote gateway; share again'],
  ])('shows %s as an inline alert with its reason', async (state, label, reason) => {
    mockInstances([crew({})])
    mockGrants([grant({ state })])
    renderCard()
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent(label)
    expect(alert).toHaveTextContent(reason)
    expect(within(alert).getByRole('button', { name: /Ask the agent/ })).toBeTruthy()
  })

  it.each(['connected', 'checking confinement', 'renewing access', 'disconnected', 'unavailable', 'refused',
    'waiting: connected computers is off on the remote gateway', 'run by another process'])
  ('keeps lifecycle state %s as ordinary text', async state => {
    expect(grantFailure(state)).toBe('')
    mockInstances([crew({})])
    mockGrants([grant({ state })])
    renderCard()
    await screen.findByRole('button', { name: 'Stop sharing with Build box' })
    expect(screen.queryByRole('alert')).toBeNull()
  })
})
