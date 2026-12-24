/**
 * A stored Kiro CLI pick that sessions run on KAS gets a callout that explains it.
 *
 * kiro-cli serves `acp` on its v3 (KAS) engine, and the server resolves a stored
 * `"kiro"` to KAS while kiro-cli offers that engine, so `GET /api/acp-backends`
 * says `kiro_selection_runs_on_kas`. The panel then shows one line naming both
 * states and offers no save: a saved `kiro` keeps the sandbox kiro-cli's own
 * sandbox gave it, so nothing here rewrites `agent.acp_backend`.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, fireEvent, waitFor, within } from '@testing-library/react'

const { patchConfigMock, kirocrewConfigMock, schemaMock, acpBackendsMock, acpBackendRecheckMock } = vi.hoisted(() => ({
  patchConfigMock: vi.fn(() => Promise.resolve({})),
  kirocrewConfigMock: vi.fn(() => Promise.resolve({ agent: { acp_backend: 'kas' } })),
  schemaMock: vi.fn(),
  acpBackendsMock: vi.fn(),
  acpBackendRecheckMock: vi.fn(),
}))

vi.mock('../api/client', () => ({
  api: {
    kirocrewConfig: kirocrewConfigMock,
    patchConfig: patchConfigMock,
    acpBackends: acpBackendsMock,
    acpBackendRecheck: acpBackendRecheckMock,
  },
}))

// The connected-servers sign-in card is pinned in RemoteSignInCard.test.tsx; it
// reads the connected-servers API this file does not mock.
vi.mock('../pages/developer/RemoteSignInCard', () => ({ RemoteSignInCard: () => null }))

vi.mock('../components/settingRef/useConfigSchema', () => ({
  useConfigSchema: () => schemaMock(),
}))

vi.mock('../pages/developer/KiroAccountStatusLine', () => ({
  KiroAccountStatusLine: () => <div data-testid="kiro-account-status-line" />,
}))

import { schemaWith, probeRow, wrap } from './AgentBackendTabTestUtils'

const rows = [probeRow('kiro'), probeRow('kas'), probeRow('claude')]

beforeEach(() => {
  localStorage.clear()
  patchConfigMock.mockClear()
  kirocrewConfigMock.mockResolvedValue({ agent: { acp_backend: 'kas' } })
  acpBackendsMock.mockReset()
  acpBackendRecheckMock.mockReset()
  schemaMock.mockReturnValue(schemaWith(['kiro', 'claude', 'kas']))
})

describe('a Kiro CLI pick that runs on KAS', () => {
  it('explains the pick with no save action and makes no config write', async () => {
    // A saved Kiro CLI pick keeps the sandbox kiro-cli's own sandbox gave it, so
    // the callout explains and never rewrites the setting.
    acpBackendsMock.mockResolvedValue({ backends: rows, kiro_selection_runs_on_kas: true })
    wrap()
    const notice = await screen.findByTestId('kiro-runs-on-kas')
    expect(within(notice).getByTitle('Your Kiro CLI now runs Kiro Agent, so new sessions already use it.')).toBeInTheDocument()
    // The info tip is the callout's only control: no action saves anything.
    expect(within(notice).queryAllByRole('button').map(b => b.textContent?.trim() ?? '')).toEqual([''])
    expect(screen.queryByRole('button', { name: /save kiro agent/i })).toBeNull()
    expect(screen.queryByTestId('kiro-runs-on-kas-saved')).toBeNull()
    await waitFor(() => expect(acpBackendsMock).toHaveBeenCalled())
    expect(patchConfigMock).not.toHaveBeenCalled()
  })

  it('names both states in the callout, with no Kiro CLI row in the list', async () => {
    acpBackendsMock.mockResolvedValue({ backends: rows, kiro_selection_runs_on_kas: true })
    wrap()
    expect((await screen.findByTestId('kiro-runs-on-kas-states')).textContent).toBe(
      'Your setting: Kiro CLI · New sessions use: Kiro Agent',
    )
    // The stored pick loads as Kiro Agent, which is offered, so Kiro CLI has no row
    // and the callout is the one place that names it.
    expect(await screen.findByRole('radio', { name: 'Kiro Agent' })).toHaveAttribute('aria-current', 'true')
    expect(screen.queryByRole('radio', { name: 'Kiro CLI' })).toBeNull()
    expect(screen.queryByTestId('kiro-row-your-setting')).toBeNull()
  })

  it('lists no Kiro CLI row to switch to while a Kiro CLI pick runs on Kiro Agent', async () => {
    acpBackendsMock.mockResolvedValue({
      backends: rows,
      kiro_selection_runs_on_kas: true,
    })
    wrap()
    await screen.findByTestId('kiro-runs-on-kas')
    // The setting already is Kiro CLI and it runs on Kiro Agent: no row, no switch.
    expect(screen.queryByRole('radio', { name: 'Kiro CLI' })).toBeNull()
    expect(screen.queryByTestId('kiro-row-runs-on-kas')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Use Kiro CLI' })).toBeNull()
    expect(screen.queryByTitle('New sessions switch from Kiro Agent to Kiro CLI.')).toBeNull()
    expect(patchConfigMock).not.toHaveBeenCalled()
  })

  it('lists no Kiro CLI row with Kiro Agent saved, when Kiro CLI would run on it', async () => {
    acpBackendsMock.mockResolvedValue({
      backends: rows,
      kiro_selection_runs_on_kas: false,
    })
    wrap()
    expect(await screen.findByRole('radio', { name: 'Kiro Agent' })).toHaveAttribute('aria-current', 'true')
    // Saving Kiro CLI here would still run new sessions on Kiro Agent.
    expect(screen.queryByRole('radio', { name: 'Kiro CLI' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Use Kiro CLI' })).toBeNull()
    expect(screen.queryByTitle('New sessions switch from Kiro Agent to Kiro CLI.')).toBeNull()
    expect(patchConfigMock).not.toHaveBeenCalled()
  })

  it('lists no Kiro CLI row while another harness runs, even where Kiro Agent is not offered', async () => {
    // The Kiro CLI harness is removed, so there is no Kiro CLI to switch to.
    kirocrewConfigMock.mockResolvedValue({ agent: { acp_backend: 'claude' } })
    schemaMock.mockReturnValue(schemaWith(['kiro', 'claude']))
    acpBackendsMock.mockResolvedValue({
      backends: rows,
      kiro_selection_runs_on_kas: false,
    })
    wrap()
    expect(await screen.findByRole('radio', { name: 'Claude Code' })).toBeTruthy()
    expect(screen.queryByRole('radio', { name: 'Kiro CLI' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Use Kiro CLI' })).toBeNull()
  })

  it('keeps the switch on every other row', async () => {
    acpBackendsMock.mockResolvedValue({ backends: rows, kiro_selection_runs_on_kas: true })
    wrap()
    await screen.findByTestId('kiro-runs-on-kas')
    fireEvent.click(screen.getByRole('radio', { name: 'Claude Code' }))
    expect(await screen.findByRole('button', { name: 'Use Claude Code' })).toBeTruthy()
    expect(screen.getByTitle('New sessions switch from Kiro Agent to Claude Code.')).toBeTruthy()
    expect(screen.queryByTestId('kiro-row-runs-on-kas')).toBeNull()
  })

  it('keeps the callout when another harness is checked again', async () => {
    acpBackendsMock.mockResolvedValue({
      backends: [...rows.slice(0, 2), probeRow('claude', { installed: 'missing' })],
      kiro_selection_runs_on_kas: true,
    })
    acpBackendRecheckMock.mockResolvedValue({ backend: probeRow('claude') })
    wrap()
    await screen.findByTestId('kiro-runs-on-kas')
    fireEvent.click(screen.getByRole('radio', { name: 'Claude Code' }))
    fireEvent.click(await screen.findByRole('button', { name: /check again/i }))
    await waitFor(() => expect(acpBackendRecheckMock).toHaveBeenCalledWith('claude'))
    await waitFor(() => expect(screen.queryByRole('button', { name: /checking/i })).toBeNull())
    expect(screen.getByTestId('kiro-runs-on-kas')).toBeTruthy()
  })

  it('shows nothing when the setting already says what runs', async () => {
    acpBackendsMock.mockResolvedValue({ backends: rows, kiro_selection_runs_on_kas: false })
    wrap()
    await screen.findAllByRole('radio')
    await waitFor(() => expect(acpBackendsMock).toHaveBeenCalled())
    expect(screen.queryByTestId('kiro-runs-on-kas')).toBeNull()
  })

  it('shows nothing on a gateway that predates the field', async () => {
    acpBackendsMock.mockResolvedValue({ backends: rows })
    wrap()
    await screen.findAllByRole('radio')
    expect(screen.queryByTestId('kiro-runs-on-kas')).toBeNull()
  })
})
