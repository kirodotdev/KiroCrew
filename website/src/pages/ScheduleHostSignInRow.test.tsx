import { describe, it, expect, vi, afterEach } from 'vitest'
import { fireEvent, screen, waitFor } from '@testing-library/react'
import { useConfigSchema, useConfigSchemaQuery } from '../components/settingRef/useConfigSchema'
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

/** Renders the row beside a marker that appears once the schema query holds data. */
function Probe() {
  const schema = useConfigSchema()
  return (
    <>
      {schema && <span data-testid="schema-loaded" />}
      <ScheduleHostSignInRow />
    </>
  )
}

/** Renders the row beside a marker that appears once the schema read has failed. */
function FailedProbe() {
  const { error } = useConfigSchemaQuery()
  return (
    <>
      {error && <span data-testid="schema-failed" />}
      <ScheduleHostSignInRow />
    </>
  )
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
    await waitFor(() => expect(toggle.hasAttribute('disabled')).toBe(false))
    fireEvent.click(toggle)
    await waitFor(() => expect(patchConfig).toHaveBeenCalledWith('cron.wait_for_host_sign_in', false))
  })

  it('draws nothing where the gateway does not list the key', async () => {
    const { allSettings: _unlisted, ...entry } = LISTED
    serveSchema([{ ...entry, label: 'Wait for host sign-in' }])
    const { container } = renderWithProviders(<Probe />)
    await screen.findByTestId('schema-loaded')
    expect(container.querySelector('[data-testid="schedule-host-sign-in"]')).toBeNull()
    expect(screen.queryByText('Wait for host sign-in')).toBeNull()
    expect(kirocrewConfig).not.toHaveBeenCalled()
  })

  it('says so when the schema cannot be read', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response('down', { status: 503 })))
    renderWithProviders(<ScheduleHostSignInRow />)
    expect(await screen.findByTestId('schedule-host-sign-in-error', {}, { timeout: 15000 })).toBeTruthy()
  })

  it('draws nothing for a caller the schema refuses as not the owner', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response('owner only', { status: 403 })))
    const { container } = renderWithProviders(<FailedProbe />)
    await screen.findByTestId('schema-failed')
    expect(container.querySelector('[data-testid="schedule-host-sign-in-error"]')).toBeNull()
    expect(container.querySelector('[data-testid="schedule-host-sign-in"]')).toBeNull()
  })

  it('draws a locked key read-only', async () => {
    serveSchema([{ ...LISTED, allSettings: { mode: 'readonly', reason: 'locked' } }])
    renderWithProviders(<ScheduleHostSignInRow />)
    const toggle = await screen.findByRole('switch')
    await waitFor(() => expect(kirocrewConfig).toHaveBeenCalled())
    expect(toggle.hasAttribute('disabled') || toggle.getAttribute('aria-disabled') === 'true').toBe(true)
  })
})
