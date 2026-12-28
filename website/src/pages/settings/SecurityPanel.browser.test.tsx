/**
 * Settings -> Security -> Browser: the switch for `browser.local_network_access`.
 *
 * Pinned here: the rail has a Browser row and the section draws the switch with
 * its one-line description; an absent key reads as on (the shipped default); a
 * saved off reads as off; a click writes exactly that key through the one-path
 * config PATCH; a failed read draws no switch. The backend half is
 * test/test_browser_local_network.py.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, fireEvent, waitFor, cleanup, within } from '@testing-library/react'

import { renderWithProviders } from '../../test/helpers'

vi.mock('../../api/client', async () => ({
  ApiError: (await vi.importActual<typeof import('../../api/apiError')>('../../api/apiError')).ApiError,
  api: {
    deniedCommands: vi.fn(),
    governancePolicy: vi.fn(),
    securityPosture: vi.fn(),
    kirocrewConfig: vi.fn(),
    patchConfig: vi.fn(),
    tailnetStatus: vi.fn(),
  },
}))

import { api } from '../../api/client'
import { SecurityPanel } from './SecurityPanel'

const mock = (fn: unknown) => fn as ReturnType<typeof vi.fn>

function render() {
  return renderWithProviders(<SecurityPanel />, { route: '/?section=browser', queryDefaults: { retry: false } })
}

const theSwitch = async () => within(await screen.findByTestId('browser-local-network-row')).getByRole('switch')

describe('SecurityPanel - browser', () => {
  beforeEach(() => {
    cleanup()
    vi.clearAllMocks()
    mock(api.deniedCommands).mockResolvedValue({ builtins: [], user_added: [], disable_all: false, effective_count: 0, governance_locked: false })
    mock(api.securityPosture).mockResolvedValue({ controls: [], counts: {} })
    mock(api.governancePolicy).mockResolvedValue({ version: null, has_policy: false, profile: null, unavailable: false, scopes: [] })
    mock(api.tailnetStatus).mockResolvedValue({ enabled: false, governance_pinned: false, host: '', origin: '', resolved_at: 0, state: 'off' })
    mock(api.patchConfig).mockResolvedValue({})
  })

  it('renders the switch in the Browser section, on by default, with its description', async () => {
    mock(api.kirocrewConfig).mockResolvedValue({})
    render()
    const row = await screen.findByTestId('browser-local-network-row')
    expect(screen.getAllByText('Browser').length).toBeGreaterThan(0)
    expect(within(row).getByText('Let the agent’s browser reach your local network')).toBeTruthy()
    // Both sides of the trade-off are visible, each on its own line.
    expect(within(row).getByText(
      'Turn this off if the agent browses sites you don’t trust. Internal sites that load data from your network will then stop loading.',
    )).toBeTruthy()
    expect(within(row).getByText('Applies the next time the agent’s browser starts.')).toBeTruthy()
    expect(row.querySelector('[data-setting-key="browser.local_network_access"]')).not.toBeNull()
    expect(await theSwitch()).toHaveAttribute('aria-checked', 'true')
  })

  it('a saved off reads as off, and a click writes exactly the key', async () => {
    mock(api.kirocrewConfig).mockResolvedValue({ browser: { local_network_access: false } })
    render()
    const sw = await theSwitch()
    expect(sw).toHaveAttribute('aria-checked', 'false')
    fireEvent.click(sw)
    await waitFor(() => expect(api.patchConfig).toHaveBeenCalledWith('browser.local_network_access', true))
    expect(api.patchConfig).toHaveBeenCalledTimes(1)
  })

  it('turning it off writes false', async () => {
    mock(api.kirocrewConfig).mockResolvedValue({ browser: { local_network_access: true } })
    render()
    fireEvent.click(await theSwitch())
    await waitFor(() => expect(api.patchConfig).toHaveBeenCalledWith('browser.local_network_access', false))
  })

  it('a failed read draws no switch', async () => {
    mock(api.kirocrewConfig).mockRejectedValue(new Error('boom'))
    render()
    await screen.findByTestId('browser-local-network-read-failed')
    expect(screen.queryByTestId('browser-local-network-row')).toBeNull()
  })
})
