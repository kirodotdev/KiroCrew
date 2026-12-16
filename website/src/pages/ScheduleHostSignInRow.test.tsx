import { describe, it, expect, vi, afterEach } from 'vitest'
import { fireEvent, screen, waitFor } from '@testing-library/react'
import { renderWithProviders } from '../test/helpers'

const kirocrewConfig = vi.fn(async () => ({ cron: { wait_for_host_sign_in: true } }))
const patchConfig = vi.fn(async () => ({ ok: true }))
vi.mock('../api/client', () => ({ api: { kirocrewConfig: () => kirocrewConfig(), patchConfig: (...a: unknown[]) => patchConfig(...(a as [])) } }))

import ScheduleHostSignInRow from './ScheduleHostSignInRow'

const LISTED = {
  path: 'cron.wait_for_host_sign_in',
  type: 'boolean',
  label: 'Edition label',
  help: 'Edition help.',
  defaultValue: true,
  allSettings: { mode: 'edit', control: 'bool', resettable: true },
}

function serveSchema(entries: object[]) {
  vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ entries }), { status: 200 })))
}

describe('ScheduleHostSignInRow', () => {
  afterEach(() => { vi.unstubAllGlobals(); kirocrewConfig.mockClear(); patchConfig.mockClear() })

  it("shows the edition's words and saves the switch", async () => {
    serveSchema([LISTED])
    renderWithProviders(<ScheduleHostSignInRow />)
    expect(await screen.findByText('Edition label')).toBeTruthy()
    expect(screen.getByText('Edition help.')).toBeTruthy()
    const toggle = await screen.findByRole('switch')
    await waitFor(() => expect(toggle.getAttribute('aria-checked')).toBe('true'))
    fireEvent.click(toggle)
    await waitFor(() => expect(patchConfig).toHaveBeenCalledWith('cron.wait_for_host_sign_in', false))
  })

  it('draws nothing where the gateway does not list the key', async () => {
    const { allSettings: _unlisted, ...entry } = LISTED
    serveSchema([{ ...entry, label: 'Wait for host sign-in' }])
    const { container } = renderWithProviders(<ScheduleHostSignInRow />)
    await waitFor(() => expect(vi.mocked(fetch)).toHaveBeenCalled())
    expect(container.querySelector('[data-testid="schedule-host-sign-in"]')).toBeNull()
    expect(kirocrewConfig).not.toHaveBeenCalled()
  })
})
