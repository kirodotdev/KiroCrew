import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, fireEvent, screen } from '@testing-library/react'
import { renderWithProviders } from '../../test/helpers'
import type { ComputerUseConfigData, ComputerUsePermissions, ComputerUseSetupDoc } from '../../api/client'
import { sseStatus } from '../../store/dashboardSlice'
import { setupDoc } from '../../test/computerUseSetupFixtures'

/* The grant poll, driven through the panel on a fake clock. Each config read is
 * one permission-probe child on the gateway, so the read count IS the probe count. */
vi.mock('../../api/client', () => ({
  api: {
    getComputerUseConfig: vi.fn(),
    saveComputerUseConfig: vi.fn(),
    getComputerUseSetup: vi.fn(),
    runComputerUseSetupAction: vi.fn(),
  },
}))

import { api } from '../../api/client'
import { ComputerUsePanel } from './ComputerUsePanel'

const getConfig = api.getComputerUseConfig as ReturnType<typeof vi.fn>
const getSetup = api.getComputerUseSetup as ReturnType<typeof vi.fn>

/** The panel's cadence and bound, spelled here so a change to either is a
 *  deliberate edit to this file too. */
const POLL_MS = 5000
const POLL_MAX_MS = 180_000

const MAC_NATIVE = setupDoc('ready', { platform: 'macos', session: { kind: 'aqua' }, driver: { kind: 'native' } })
/** A Mac at the desktop check: the only place the card shows the grant rows and their Open shortcut. */
const MAC_AT_CHECK = setupDoc('not_configured', {
  platform: 'macos',
  session: { kind: 'aqua' },
  driver: { kind: 'native' },
  steps: [{ id: 'verify', status: 'current' }, { id: 'ready', status: 'pending' }],
})

function config(platform: string, permissions: Partial<ComputerUsePermissions>): ComputerUseConfigData {
  return {
    enabled: true,
    supported: true,
    platform,
    reason: '',
    max_tree_nodes: 1200,
    max_tree_depth: 64,
    text_limit: 500,
    attach_screenshot: true,
    screenshot_max_px: 1280,
    screenshot_jpeg_quality: 55,
    allowed_apps: [],
    extra_denied_apps: [],
    permissions: { accessibility: 'granted', screen_recording: 'granted', responsible: { kind: 'unknown', name: '' }, ...permissions },
    limits: { max_tree_nodes: [1, 5000], screenshot_max_px: [320, 4096] },
  }
}

/** Advance fake time inside act, so every timer-driven read lands. */
async function tick(ms = 0) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms)
  })
}

/** Let a read that landed at the end of the last `tick` reach the screen.
 *  react-query hands a finished read to the component on a zero-delay timeout,
 *  and a fake clock schedules a zero-delay timeout made mid-tick 1 ms out. */
async function showLastRead() {
  await tick(1)
}

/** Fake timers go on before the render: react-query arms its interval with
 *  whatever setInterval is installed when the first read lands, so a clock
 *  installed after that never drives the poll. Nothing below waits on a real
 *  timer (no findBy or waitFor), only on `tick`. */
async function mount(data: ComputerUseConfigData, doc: ComputerUseSetupDoc) {
  vi.useFakeTimers()
  vi.setSystemTime(new Date('2026-03-02T09:00:00Z'))
  getConfig.mockResolvedValue(data)
  getSetup.mockResolvedValue(doc)
  // The shipped client never marks a read stale on its own, so only the poll reads.
  const { store } = renderWithProviders(<ComputerUsePanel />, { route: '/settings/computer-use', queryDefaults: { staleTime: Infinity } })
  await tick()
  expect(getConfig).toHaveBeenCalledTimes(1)
  return store
}

async function openMore() {
  fireEvent.click(screen.getByRole('button', { name: 'More' }))
  await tick()
}

describe('ComputerUsePanel grant poll', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    // The Open buttons call window.open; jsdom has no browser to open.
    vi.spyOn(window, 'open').mockReturnValue(null)
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  it('re-reads Screen Recording on macOS while Accessibility is already granted', async () => {
    await mount(config('macos', { accessibility: 'granted', screen_recording: 'missing' }), MAC_AT_CHECK)
    await openMore()
    expect(screen.getByTestId('cu-status-screen-recording')).toHaveTextContent('Not allowed')
    getConfig.mockResolvedValue(config('macos', { accessibility: 'granted', screen_recording: 'granted' }))
    await tick(POLL_MS)
    expect(getConfig).toHaveBeenCalledTimes(2)
    await showLastRead()
    expect(screen.getByTestId('cu-status-screen-recording')).toHaveTextContent('Allowed')
    expect(screen.getByTestId('cu-status-screen-recording')).not.toHaveTextContent('Not allowed')
    // Both granted is terminal: no further probe.
    await tick(POLL_MAX_MS)
    expect(getConfig).toHaveBeenCalledTimes(2)
  })

  it('retries an unknown reading on macOS, at most once every 5 seconds', async () => {
    // A probe that timed out reads unknown on a host that may hold both grants.
    await mount(config('macos', { accessibility: 'unknown', screen_recording: 'unknown' }), MAC_NATIVE)
    await tick(POLL_MS - 1)
    expect(getConfig).toHaveBeenCalledTimes(1)
    await tick(1)
    expect(getConfig).toHaveBeenCalledTimes(2)
    await tick(POLL_MS - 1)
    expect(getConfig).toHaveBeenCalledTimes(2)
    await tick(1)
    expect(getConfig).toHaveBeenCalledTimes(3)
  })

  it('stops retrying unknown once the bound runs out', async () => {
    await mount(config('macos', { accessibility: 'unknown', screen_recording: 'missing' }), MAC_NATIVE)
    await tick(POLL_MAX_MS)
    const atBound = getConfig.mock.calls.length
    // One read at mount, then one per interval up to the bound, never more.
    expect(atBound).toBe(1 + POLL_MAX_MS / POLL_MS)
    await tick(POLL_MAX_MS)
    expect(getConfig).toHaveBeenCalledTimes(atBound)
  })

  it('stops once each grant is granted or unsupported', async () => {
    await mount(config('macos', { accessibility: 'granted', screen_recording: 'unsupported' }), MAC_NATIVE)
    await tick(POLL_MAX_MS)
    expect(getConfig).toHaveBeenCalledTimes(1)
  })

  it('reads again while the gateway may not record the screen, and once more when it started again', async () => {
    const store = await mount(config('macos', { may_record: false }), MAC_NATIVE)
    await showLastRead()
    expect(screen.getByText('Needs restart')).toBeInTheDocument()
    await tick(POLL_MAX_MS)
    const atBound = getConfig.mock.calls.length
    expect(atBound).toBe(1 + POLL_MAX_MS / POLL_MS)
    getConfig.mockResolvedValue(config('macos', { may_record: true }))
    await tick(POLL_MAX_MS)
    expect(getConfig).toHaveBeenCalledTimes(atBound)
    // The person opened Kiro Crew again, with this page still up.
    await act(async () => { store.dispatch(sseStatus({ start_time: 2000 } as never)) })
    await tick(POLL_MS)
    await showLastRead()
    expect(getConfig).toHaveBeenCalledTimes(atBound + 1)
    expect(screen.queryByText('Needs restart')).not.toBeInTheDocument()
    await tick(POLL_MAX_MS)
    expect(getConfig).toHaveBeenCalledTimes(atBound + 1)
  })

  it('restarts the bound on each Open click, without an extra read', async () => {
    await mount(config('macos', { accessibility: 'missing', screen_recording: 'granted' }), MAC_AT_CHECK)
    await openMore()
    await tick(POLL_MAX_MS)
    const atBound = getConfig.mock.calls.length
    await tick(POLL_MAX_MS)
    expect(getConfig).toHaveBeenCalledTimes(atBound)

    fireEvent.click(screen.getByTestId('cu-status-open-accessibility'))
    expect(window.open).toHaveBeenCalledTimes(1)
    // The click itself reads nothing: the next probe waits a full interval.
    await tick(POLL_MS - 1)
    expect(getConfig).toHaveBeenCalledTimes(atBound)
    await tick(1)
    expect(getConfig).toHaveBeenCalledTimes(atBound + 1)

    // A second click while the poll runs neither reads nor shortens the interval.
    fireEvent.click(screen.getByTestId('cu-status-open-accessibility'))
    await tick(POLL_MS - 1)
    expect(getConfig).toHaveBeenCalledTimes(atBound + 1)
    await tick(1)
    expect(getConfig).toHaveBeenCalledTimes(atBound + 2)

    // The bound now runs from the last click, then stops again.
    await tick(POLL_MAX_MS)
    const afterClick = getConfig.mock.calls.length
    expect(afterClick).toBe(atBound + 1 + POLL_MAX_MS / POLL_MS)
    await tick(POLL_MAX_MS)
    expect(getConfig).toHaveBeenCalledTimes(afterClick)
  })

  it('never polls an unsupported Mac', async () => {
    // That view shows the reason and no grant row, and a Mac whose frameworks did
    // not load reads unknown on every probe, so a retry would change nothing.
    const reason = 'the computer-use driver is not available here'
    await mount(
      { ...config('macos', { accessibility: 'unknown', screen_recording: 'unknown' }), supported: false, reason },
      setupDoc('unsupported', { platform: 'macos', session: { kind: 'aqua' } }),
    )
    expect(screen.getByText(reason)).toBeInTheDocument()
    expect(screen.queryByTestId('cu-status-accessibility')).toBeNull()
    await tick(POLL_MAX_MS)
    expect(getConfig).toHaveBeenCalledTimes(1)
  })

  it.each([
    ['windows', { accessibility: 'unknown', screen_recording: 'unknown' }],
    ['windows', { accessibility: 'missing', screen_recording: 'missing' }],
    ['linux', { accessibility: 'unknown', screen_recording: 'unknown' }],
  ] as const)('never polls on %s (%o)', async (platform, permissions) => {
    // The Windows probe answers granted or unsupported, and unknown after a
    // timeout. Polling that would spawn a probe child every 5 s for the bound.
    await mount(config(platform, permissions), setupDoc('ready', { platform }))
    await tick(POLL_MAX_MS)
    expect(getConfig).toHaveBeenCalledTimes(1)
  })
})
