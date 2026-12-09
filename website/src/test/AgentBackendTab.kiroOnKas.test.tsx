/**
 * A stored Kiro CLI pick that sessions run on KAS gets a one-click save of KAS.
 *
 * kiro-cli serves `acp` on its v3 (KAS) engine, and the server resolves a stored
 * `"kiro"` to KAS while kiro-cli offers that engine, so `GET /api/acp-backends`
 * says `kiro_selection_runs_on_kas`. The panel then shows one line and one button
 * that PATCHes `agent.acp_backend` to `kas`, so the setting says what runs
 * (the a-kiro-cli-choice-runs-on-kas entry in docs/decisions).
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
  it('offers one click that saves KAS as the setting', async () => {
    acpBackendsMock.mockResolvedValue({ backends: rows, kiro_selection_runs_on_kas: true })
    wrap()
    const notice = await screen.findByTestId('kiro-runs-on-kas')
    // Named by the option's visible name, so the reader can match it to the list.
    expect(within(notice).getByTitle('Your Kiro CLI now runs Kiro Agent, so new sessions already use it. Save Kiro Agent to match.')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Save Kiro Agent as my setting' }))
    await waitFor(() => expect(patchConfigMock).toHaveBeenCalledWith('agent.acp_backend', 'kas'))
    // The click visibly lands where the callout was.
    expect((await screen.findByTestId('kiro-runs-on-kas-saved')).textContent).toBe(
      'Saved: Kiro Agent.',
    )
    // One saved line for one save: the open Kiro Agent row adds none of its own.
    expect(screen.getByRole('radio', { name: 'Kiro Agent' })).toBeChecked()
    expect(screen.queryByTestId('agent-harness-saved')).toBeNull()
    expect(screen.queryByTestId('kiro-runs-on-kas')).toBeNull()
    // The saved pick changes what the probe reports, so the panel asks again.
    await waitFor(() => expect(acpBackendsMock.mock.calls.length).toBeGreaterThan(1))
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
    // The states go once the setting is saved.
    fireEvent.click(screen.getByRole('button', { name: 'Save Kiro Agent as my setting' }))
    await screen.findByTestId('kiro-runs-on-kas-saved')
    expect(screen.queryByTestId('kiro-runs-on-kas-states')).toBeNull()
    expect(screen.queryByTestId('kiro-row-your-setting')).toBeNull()
  })

  it('lists no Kiro CLI row to switch to while a Kiro CLI pick runs on Kiro Agent', async () => {
    acpBackendsMock.mockResolvedValue({
      backends: rows,
      kiro_selection_runs_on_kas: true,
      kiro_cli_runs_on_kas: true,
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
      kiro_cli_runs_on_kas: true,
    })
    wrap()
    expect(await screen.findByRole('radio', { name: 'Kiro Agent' })).toHaveAttribute('aria-current', 'true')
    // Saving Kiro CLI here would still run new sessions on Kiro Agent.
    expect(screen.queryByRole('radio', { name: 'Kiro CLI' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Use Kiro CLI' })).toBeNull()
    expect(screen.queryByTitle('New sessions switch from Kiro Agent to Kiro CLI.')).toBeNull()
    expect(patchConfigMock).not.toHaveBeenCalled()
  })

  it('keeps the switch on the Kiro CLI row while another harness runs and Kiro Agent is not offered', async () => {
    kirocrewConfigMock.mockResolvedValue({ agent: { acp_backend: 'claude' } })
    schemaMock.mockReturnValue(schemaWith(['kiro', 'claude']))
    acpBackendsMock.mockResolvedValue({
      backends: rows,
      kiro_selection_runs_on_kas: false,
      kiro_cli_runs_on_kas: true,
    })
    wrap()
    fireEvent.click(await screen.findByRole('radio', { name: 'Kiro CLI' }))
    // Use here moves new sessions off Claude Code, so the switch stays.
    expect(await screen.findByRole('button', { name: 'Use Kiro CLI' })).toBeTruthy()
    expect(screen.getByTitle('New sessions switch from Claude Code to Kiro CLI.')).toBeTruthy()
    expect(screen.queryByTestId('kiro-row-runs-on-kas')).toBeNull()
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

  it('keeps the switch on the Kiro CLI row when Kiro CLI does not run on Kiro Agent', async () => {
    // A kiro-cli without v3, or the bundle route: a Kiro CLI pick keeps the v2
    // launch, so it is a real choice and keeps its row.
    acpBackendsMock.mockResolvedValue({ backends: rows, kiro_selection_runs_on_kas: false })
    wrap()
    fireEvent.click(await screen.findByRole('radio', { name: 'Kiro CLI' }))
    expect(await screen.findByRole('button', { name: 'Use Kiro CLI' })).toBeTruthy()
    expect(screen.getByTitle('New sessions switch from Kiro Agent to Kiro CLI.')).toBeTruthy()
    expect(screen.queryByTestId('kiro-row-runs-on-kas')).toBeNull()
  })

  it('leaves no Kiro CLI row to pick again after saving Kiro Agent', async () => {
    acpBackendsMock.mockResolvedValue({ backends: rows, kiro_selection_runs_on_kas: true })
    wrap()
    fireEvent.click(
      await screen.findByRole('button', { name: 'Save Kiro Agent as my setting' }),
    )
    await screen.findByTestId('kiro-runs-on-kas-saved')
    // Kiro Agent is saved and offered, so the list has no Kiro CLI row to go back to
    // and the callout stays gone.
    expect(screen.queryByRole('radio', { name: 'Kiro CLI' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Use Kiro CLI' })).toBeNull()
    expect(screen.queryByTestId('kiro-runs-on-kas')).toBeNull()
    expect(screen.queryByTestId('kiro-row-your-setting')).toBeNull()
    expect(patchConfigMock).toHaveBeenLastCalledWith('agent.acp_backend', 'kas')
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
