/**
 * Settings > Agent Harness > Strands > Python environment.
 *
 * The claims: a missing environment offers Set up, an environment behind Kiro
 * Crew's pins offers Upgrade naming the pinned releases, and a ready one offers
 * nothing; the typed package index reaches the install call, and a non-https one
 * blocks the button; a running job shows its state and the harness rows are re-read
 * once it ends; a failed job shows the gateway's reason; a read refused as not for
 * this reader shows nothing, and any other failed read shows an error with a retry.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

import { api } from '../../api/client'
import type { StrandsPythonEnvStatus } from '../../api/client/config'
import { StrandsPythonEnvCard } from './StrandsPythonEnvCard'

const MIRROR = 'https://pypi.tuna.tsinghua.edu.cn/simple'

let status: StrandsPythonEnvStatus
let client: QueryClient

const pins = (harness: string, agents: string): StrandsPythonEnvStatus['packages'] => [
  { name: 'strands-harness', pinned: '0.7.0', installed: harness ? [harness] : [] },
  { name: 'strands-agents', pinned: '1.69.0', installed: agents ? [agents] : [] },
]

function renderCard() {
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <StrandsPythonEnvCard />
    </QueryClientProvider>,
  )
}

beforeEach(() => {
  status = {
    venv: '/home/u/.kiro/crew/pi-gate/strands/.venv',
    issue: 'the Strands harness needs a Python environment',
    packages: pins('', ''),
    behind: false,
    installing: false,
    error: '',
    error_code: '',
  }
  vi.spyOn(api, 'strandsPythonEnv').mockImplementation(async () => structuredClone(status))
})

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

describe('StrandsPythonEnvCard', () => {
  it('offers Set up for a missing environment and sends the typed mirror', async () => {
    const install = vi.spyOn(api, 'strandsPythonEnvInstall').mockImplementation(async () => {
      status = { ...status, installing: true }
      return structuredClone(status)
    })
    renderCard()
    const button = await screen.findByTestId('strands-python-env-install')
    expect(button.textContent).toBe('Set up Python environment')
    expect(screen.getByTestId('strands-python-env-state').textContent).toBe(
      "Installs strands-harness 0.7.0, strands-agents 1.69.0 into Kiro Crew's own folder. Your system Python is not changed.",
    )
    expect(screen.getByText('Takes a few minutes.')).toBeTruthy()
    fireEvent.change(screen.getByLabelText(/Package index/), { target: { value: `  ${MIRROR} ` } })
    fireEvent.click(button)
    await waitFor(() => expect(install).toHaveBeenCalledWith(MIRROR))
    expect(await screen.findByText(/Setting up the Python environment/)).toBeTruthy()
    expect(screen.getByTestId('strands-python-env-state').querySelector('.animate-spin')).toBeTruthy()
    expect(screen.queryByTestId('strands-python-env-install')).toBeNull()
  })

  it('blocks a package index that is not https', async () => {
    const install = vi.spyOn(api, 'strandsPythonEnvInstall')
    renderCard()
    const button = await screen.findByTestId('strands-python-env-install')
    fireEvent.change(screen.getByLabelText(/Package index/), { target: { value: 'http://mirror.example/simple' } })
    expect((button as HTMLButtonElement).disabled).toBe(true)
    expect(screen.getByText('Enter an address that starts with https://.')).toBeTruthy()
    // The credential line shows only for an address that carries one.
    fireEvent.change(screen.getByLabelText(/Package index/), { target: { value: 'https://u:p@mirror.example/simple' } })
    expect(screen.getByText('Remove the user name and password from the address.')).toBeTruthy()
    fireEvent.click(button)
    expect(install).not.toHaveBeenCalled()
  })

  it('offers Upgrade naming the pins when the environment is behind them', async () => {
    status = { ...status, issue: '', packages: pins('0.6.0', '1.67.0'), behind: true }
    renderCard()
    const button = await screen.findByTestId('strands-python-env-install')
    expect(button.textContent).toBe('Upgrade Python environment')
    // Each package that moves, from what is installed to the pin.
    expect(screen.getByTestId('strands-python-env-state').textContent).toBe(
      'Kiro Crew now pins newer releases: strands-harness 0.6.0 → 0.7.0, strands-agents 1.67.0 → 1.69.0. Upgrade to install them.',
    )
  })

  it('offers nothing for a ready environment', async () => {
    status = { ...status, issue: '', packages: pins('0.7.0', '1.69.0') }
    renderCard()
    expect((await screen.findByTestId('strands-python-env-state')).textContent).toBe(
      'Python environment ready: strands-harness 0.7.0, strands-agents 1.69.0.',
    )
    expect(screen.queryByTestId('strands-python-env-install')).toBeNull()
  })

  it('re-reads the harness rows once a running job ends, and shows its failure', async () => {
    status = { ...status, installing: true }
    renderCard()
    await screen.findByText(/Setting up the Python environment/)
    const invalidate = vi.spyOn(client, 'invalidateQueries')
    status = {
      ...status,
      installing: false,
      error: 'Installing the Strands Python packages failed (exit 1)',
      error_code: 'no_release',
    }
    await client.refetchQueries({ queryKey: ['strandsPythonEnv'] })
    // One step to take, with pip's own lines folded under Details.
    expect(await screen.findByText(/does not have the releases .* needs\. Clear Package index/)).toBeTruthy()
    const failure = screen.getByTestId('strands-python-env-failure')
    expect(failure.querySelector('details pre')?.textContent).toBe(
      'Installing the Strands Python packages failed (exit 1)',
    )
    expect(failure.querySelector('details')?.open).toBe(false)
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ['acpBackends'] })
    expect(screen.getByTestId('strands-python-env-install')).toBeTruthy()
  })

  it('reads the environment again when the card mounts again', async () => {
    renderCard()
    await screen.findByTestId('strands-python-env-install')
    // Set up in a terminal meanwhile: a remount must not reuse the cached "not ready".
    status = { ...status, issue: '', packages: pins('0.7.0', '1.69.0') }
    cleanup()
    render(
      <QueryClientProvider client={client}>
        <StrandsPythonEnvCard />
      </QueryClientProvider>,
    )
    expect(await screen.findByText(/Python environment ready/)).toBeTruthy()
  })

  it('keeps a failed poll visible over the answer it already holds', async () => {
    status = { ...status, installing: true }
    renderCard()
    await screen.findByText(/Setting up the Python environment/)
    vi.spyOn(api, 'strandsPythonEnv').mockRejectedValue(
      Object.assign(new Error('gateway error'), { status: 500, body: '' }),
    )
    await client.refetchQueries({ queryKey: ['strandsPythonEnv'] }).catch(() => undefined)
    expect(await screen.findByText('Could not read the Python environment')).toBeTruthy()
    expect(screen.getByText('Retry')).toBeTruthy()
  })

  it('shows nothing when the read is not for this reader or not on this gateway', async () => {
    for (const refusal of [
      Object.assign(new Error('owner only'), { status: 403, body: '{"code":"owner_only"}' }),
      Object.assign(new Error('not found'), { status: 404, body: '' }),
    ]) {
      const read = vi.spyOn(api, 'strandsPythonEnv').mockRejectedValue(refusal)
      const { container } = renderCard()
      await waitFor(() => expect(read).toHaveBeenCalled())
      await waitFor(() => expect(client.getQueryState(['strandsPythonEnv'])?.status).toBe('error'))
      expect(container.textContent).toBe('')
      cleanup()
    }
  })

  it('shows a failed read with a retry that reads again', async () => {
    const read = vi
      .spyOn(api, 'strandsPythonEnv')
      .mockRejectedValueOnce(Object.assign(new Error('gateway error'), { status: 500, body: '' }))
    renderCard()
    expect(await screen.findByText('Could not read the Python environment')).toBeTruthy()
    fireEvent.click(screen.getByText('Retry'))
    expect(await screen.findByTestId('strands-python-env-install')).toBeTruthy()
    expect(read).toHaveBeenCalledTimes(2)
  })
})
