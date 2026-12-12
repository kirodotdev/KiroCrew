// A run that was asked to stop keeps the clone until its current candidate ends, and the
// backend refuses a new run, a config write and a clone meanwhile. The panel must not
// present that state as an idle one with a Run button.
import { describe, it, expect, vi, afterEach } from 'vitest'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'

import { renderWithProviders } from '../../test/helpers'
import { i18nT } from '../../i18n/t'
import SetupPanel from './SetupPanel'

const CONFIGURED = { clone: { path: '/srv/u/clone' }, target_display: 'owner/repo', branch: 'main', directCommit: false }
const RUN = i18nT('autoImprovement.runBtn')
const STOP = i18nT('autoImprovement.stopBtn')
const IDLE = i18nT('autoImprovement.idleStatus')
const STOPPING = i18nT('autoImprovement.stoppingBtn')
const STOPPING_LINE = i18nT('autoImprovement.stoppingStatus')

function installRun(run: Record<string, unknown>) {
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
    const path = String(input).replace('/api/apps/auto-improvement', '')
    const body = path === '/branches' ? { branches: ['main'] } : path === '/run' ? run : { ok: true }
    return new Response(JSON.stringify(body), { status: 200 })
  }))
}

afterEach(() => vi.unstubAllGlobals())

/** The poll interval the panel's run query picks once it has read `status`. */
async function pollIntervalFor(status: string) {
  installRun({ status })
  const { queryClient, unmount } = renderWithProviders(<SetupPanel config={CONFIGURED} />)
  const query = queryClient.getQueryCache().find({ queryKey: ['auto-improvement-run'] })!
  await waitFor(() => expect(query.state.data).toEqual({ status }))
  const interval = query.options.refetchInterval
  unmount()
  return typeof interval === 'function' ? interval(query) : interval
}

describe('SetupPanel while a run is stopping', () => {
  it('does not offer Run or say idle while the run is still stopping', async () => {
    installRun({ status: 'stopping', cycle: 2, kept: 0, drafted: 1 })
    renderWithProviders(<SetupPanel config={CONFIGURED} />)
    // Marked aria-disabled, not disabled, so a keyboard user keeps focus on it.
    const button = await screen.findByRole('button', { name: STOPPING })
    expect(button).toHaveAttribute('aria-disabled', 'true')
    expect(button).toBeEnabled()
    expect(screen.getByRole('status')).toHaveTextContent(STOPPING_LINE)
    expect(screen.queryByRole('button', { name: RUN })).toBeNull()
    expect(screen.queryByText(IDLE)).toBeNull()
  })

  it('sends no second stop when the Stopping button is pressed', async () => {
    installRun({ status: 'stopping', cycle: 2, kept: 0, drafted: 1 })
    renderWithProviders(<SetupPanel config={CONFIGURED} />)
    const button = await screen.findByRole('button', { name: STOPPING })
    // A stop request is sent from a mutation, after the click's own task; act flushes it.
    await act(async () => { fireEvent.click(button) })
    const posts = vi.mocked(fetch).mock.calls.filter(([, init]) => init?.method === 'POST')
    expect(posts).toEqual([])
  })

  it('keeps a live Stop for a run that is still running', async () => {
    installRun({ status: 'running', cycle: 2, kept: 0, drafted: 1 })
    renderWithProviders(<SetupPanel config={CONFIGURED} />)
    expect(await screen.findByRole('button', { name: STOP })).toBeEnabled()
    expect(screen.queryByText(STOPPING_LINE)).toBeNull()
  })

  it('sends one stop while the first stop request is still in flight', async () => {
    installRun({ status: 'running', cycle: 2, kept: 0, drafted: 1 })
    const answered = vi.mocked(fetch).getMockImplementation()!
    let release = () => {}
    const held = new Promise<void>((resolve) => { release = resolve })
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input).endsWith('/run/stop')) await held
      return answered(input, init)
    })
    vi.stubGlobal('fetch', fetchMock)
    renderWithProviders(<SetupPanel config={CONFIGURED} />)
    const button = await screen.findByRole('button', { name: STOP })
    try {
      await act(async () => { fireEvent.click(button) })
      await waitFor(() => expect(button).toHaveAttribute('aria-disabled', 'true'))
      await act(async () => { fireEvent.click(button) })
      const stops = fetchMock.mock.calls.filter(([input]) => String(input).endsWith('/run/stop'))
      expect(stops).toHaveLength(1)
      expect(button).toBeEnabled()
    } finally {
      release()
    }
  })

  it.each(['stopped', 'idle', 'done'])('offers Run once the run is %s', async (status) => {
    installRun({ status })
    const { queryClient } = renderWithProviders(<SetupPanel config={CONFIGURED} />)
    // The first render has no run yet and offers Run either way, so wait for the fetched status.
    await waitFor(() => expect(queryClient.getQueryData(['auto-improvement-run'])).toEqual({ status }))
    expect(screen.getByRole('button', { name: RUN })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: STOP })).toBeNull()
  })

  it('polls a stopping run as often as a running one', async () => {
    const running = await pollIntervalFor('running')
    expect(await pollIntervalFor('stopping')).toBe(running)
    expect(await pollIntervalFor('stopped')).not.toBe(running)
  })
})
