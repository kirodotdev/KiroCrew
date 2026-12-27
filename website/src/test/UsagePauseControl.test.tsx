import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { api } from '../api/client'
import type { KiroUsagePayload } from '../api/client'
import type { KiroUsagePausePayload } from '../api/kiroUsageTypes'
import { parseKiroUsagePayload } from '../api/kiroUsage'
import KiroAccountModal from '../components/KiroAccountModal'
import { renderWithProviders } from './helpers'

vi.mock('../api/client', async importOriginal => {
  const mod = await importOriginal<typeof import('../api/client')>()
  return {
    ...mod,
    api: {
      ...mod.api,
      patchConfig: vi.fn(async () => ({ ok: true })),
      sessionsUsageRefresh: vi.fn(async () => ({})),
      sessionsUsage: vi.fn(async () => ({})),
      kiroUsage: vi.fn(async () => ({ sessions: { daily_history: [] }, billing: {} })),
      kirocrewConfig: vi.fn(async () => ({ agent: { acp_backend: 'kas' } })),
      kasLoginStatus: vi.fn(async () => ({ authenticated: true, provider: 'Google', identity: 'social' })),
      viewerOwnerOk: vi.fn(async () => true),
    },
  }
})

const RESET = 1_797_400_000
const WINDOWS = [
  { name: '5-hour limit', percent: 92, resets_at: RESET },
  { name: 'Weekly limit', percent: 40, resets_at: RESET + 86_400 },
]

function open(usagePause: KiroUsagePausePayload | undefined, windows = WINDOWS) {
  const usage = parseKiroUsagePayload({ usage: { windows, email: 'owner@example.com' }, usage_pause: usagePause })
  return renderWithProviders(<KiroAccountModal open onClose={vi.fn()} usage={usage} />)
}

// Back to each vi.fn's own default, so no test's one-time answer reaches another test.
beforeEach(() => {
  vi.resetAllMocks()
})

describe('usage pause: parsing', () => {
  it('reads the pause beside a windows reading, with its reset in milliseconds', () => {
    const state = parseKiroUsagePayload({
      usage: { windows: WINDOWS },
      usage_pause: { enabled: true, percent: 85, paused_until: RESET, window: '5-hour limit' },
    })
    expect(state).toMatchObject({ usagePause: { enabled: true, percent: 85, pausedUntil: RESET * 1000, window: '5-hour limit' } })
  })

  it('reads no pause beside a monthly reading, which names no reset to wait for', () => {
    const state = parseKiroUsagePayload({
      usage: { credits_used: 10, credits_plan: 100 },
      usage_pause: { enabled: true, percent: 85 },
    })
    expect(state).not.toHaveProperty('usagePause')
  })

  it.each<[string, KiroUsagePayload, unknown]>([
    ['no reading', { available: false }, 'none'],
    ['a missing sign-in', { available: false, reason: 'signin_required' }, 'signin-required'],
    ['a rejected sign-in', { available: false, reason: 'signin_required', credential_rejected: true }, 'signin-rejected'],
    ['an API key', { available: false, reason: 'api_key' }, 'api-key'],
    ['an API key whose credits Kiro does not give', { available: false, reason: 'api_key_no_credits' }, 'api-key-no-credits'],
    ['an account-only sign-in', { available: false, reason: 'account_unproven', account_type: 'ExternalIdP' }, { accountOnly: true, accountType: 'ExternalIdP' }],
    ['a plan without a limit', { available: false, reason: 'plan_without_limit' }, 'no-limit'],
  ])('carries an enabled pause beside %s', (_name, usage, expected) => {
    expect(parseKiroUsagePayload({
      usage,
      usage_pause: { enabled: true, percent: 85, paused_until: RESET, window: '5-hour limit' },
    })).toEqual({
      usagePauseState: true,
      state: expected,
      usagePause: { enabled: true, percent: 85, pausedUntil: RESET * 1000, window: '5-hour limit' },
    })
  })

  it.each([
    ['an older gateway', undefined],
    ['a share out of range', { enabled: true, percent: 0 }],
    ['a share that is not whole', { enabled: true, percent: 85.5 }],
    ['no armed flag', { percent: 85 }],
  ])('reads no pause from %s', (_name, raw) => {
    const state = parseKiroUsagePayload({ usage: { windows: WINDOWS }, usage_pause: raw as KiroUsagePausePayload })
    expect(state).not.toHaveProperty('usagePause')
  })
})

describe('usage pause: the control under the bars', () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime((RESET - 3_600) * 1000)
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  it('offers Enable now while it is off, with help in an InfoTip and no status line', async () => {
    open({ enabled: false, percent: 90 })
    const block = await screen.findByTestId('kiro-usage-pause')
    expect(screen.getByLabelText('Pause agent work at')).toHaveValue(90)
    expect(screen.getByTestId('kiro-usage-pause-enable')).toHaveTextContent('Enable now')
    expect(screen.queryByTestId('kiro-usage-pause-status')).toBeNull()
    expect(block).not.toHaveTextContent('Chats keep running.')
    expect(within(block).getByRole('button', { name: 'More information' })).toHaveAttribute(
      'title',
      'Scheduled agent jobs and background work wait until the window resets. Chats keep running.',
    )
  })

  it('shows no control beside a reading with no windows', async () => {
    const usage = parseKiroUsagePayload({ usage: { credits_used: 10, credits_plan: 100 }, usage_pause: { enabled: true, percent: 85 } })
    renderWithProviders(<KiroAccountModal open onClose={vi.fn()} usage={usage} />)
    await screen.findByRole('progressbar', { name: /credit/i })
    expect(screen.queryByTestId('kiro-usage-pause')).toBeNull()
  })

  it('keeps Turn off and the pause deadline beside a no-reading notice', async () => {
    const usage = parseKiroUsagePayload({
      usage: { available: false },
      usage_pause: { enabled: true, percent: 85, paused_until: RESET, window: '5-hour limit' },
    })
    renderWithProviders(<KiroAccountModal open onClose={vi.fn()} usage={usage} />)

    expect(await screen.findByText('No balance reading is available for this account yet.')).toBeInTheDocument()
    expect(screen.getByLabelText('Pause agent work at')).toHaveValue(85)
    expect(screen.getByTestId('kiro-usage-pause-off')).toHaveTextContent('Turn off')
    expect(screen.getByTestId('kiro-usage-pause-status')).toHaveTextContent(/5-hour limit reached 85%/)
    expect(screen.queryByRole('progressbar')).toBeNull()
  })

  it('Enable now saves the share, arms the rule and reads usage at once', async () => {
    const user = userEvent.setup({ advanceTimers: () => {} })
    open({ enabled: false, percent: 90 })
    const field = await screen.findByLabelText('Pause agent work at')
    await user.clear(field)
    await user.type(field, '85')
    await user.click(screen.getByTestId('kiro-usage-pause-enable'))
    await waitFor(() => expect(api.sessionsUsageRefresh).toHaveBeenCalledTimes(1))
    expect(vi.mocked(api.patchConfig).mock.calls).toEqual([
      ['agent.usage_pause_percent', 85],
      ['agent.usage_pause_enabled', true],
    ])
  })

  it.each(['button', 'Enter key'])('enables with the saved percent through the %s without rewriting that percent', async action => {
    const user = userEvent.setup({ advanceTimers: () => {} })
    vi.mocked(api.patchConfig).mockImplementation(async path => {
      if (path === 'agent.usage_pause_percent') throw Object.assign(new Error('pinned'), { status: 409 })
      return { ok: true }
    })
    open({ enabled: false, percent: 90 })
    const field = await screen.findByLabelText('Pause agent work at')
    if (action === 'button') await user.click(screen.getByTestId('kiro-usage-pause-enable'))
    else {
      await user.click(field)
      await user.keyboard('{Enter}')
    }
    await waitFor(() => expect(api.sessionsUsageRefresh).toHaveBeenCalledTimes(1))
    expect(vi.mocked(api.patchConfig).mock.calls).toEqual([['agent.usage_pause_enabled', true]])
  })

  it.each(['0', '101', '8.5', ''])('refuses %j with a plain hint and sends nothing', async typed => {
    const user = userEvent.setup({ advanceTimers: () => {} })
    open({ enabled: false, percent: 90 })
    const field = await screen.findByLabelText('Pause agent work at')
    await user.clear(field)
    if (typed) await user.type(field, typed)
    const hint = screen.getByTestId('kiro-usage-pause-invalid')
    expect(hint).toHaveTextContent('Enter a whole number from 1 to 100.')
    // A hint about the draft, not a failure: no alert, and the field names it.
    expect(screen.queryByRole('alert')).toBeNull()
    expect(field).toHaveAttribute('aria-invalid', 'true')
    expect(field.getAttribute('aria-describedby')).toBe(hint.id)
    expect(screen.getByTestId('kiro-usage-pause-enable')).toBeDisabled()
    await user.keyboard('{Enter}')
    expect(api.patchConfig).not.toHaveBeenCalled()
  })

  it('says so when the usage read after Enable now fails, keeps the pause on and offers the agent hand-off', async () => {
    const user = userEvent.setup({ advanceTimers: () => {} })
    vi.mocked(api.sessionsUsageRefresh).mockRejectedValueOnce(Object.assign(new Error('HTTP 503'), { status: 503 }))
    open({ enabled: false, percent: 90 })
    await user.click(await screen.findByTestId('kiro-usage-pause-enable'))
    expect(await screen.findByText("Couldn't read your usage now. The pause is on. Press Refresh to read it again.")).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Ask the agent' })).toBeInTheDocument()
    expect(api.patchConfig).toHaveBeenCalledWith('agent.usage_pause_enabled', true)
  })

  it('does not treat a refresh that is already running as a failure', async () => {
    const user = userEvent.setup({ advanceTimers: () => {} })
    vi.mocked(api.sessionsUsageRefresh).mockRejectedValueOnce(Object.assign(new Error('HTTP 409'), { status: 409 }))
    open({ enabled: false, percent: 90 })
    await user.click(await screen.findByTestId('kiro-usage-pause-enable'))
    await waitFor(() => expect(api.sessionsUsageRefresh).toHaveBeenCalledTimes(1))
    // The write has settled once the button is no longer busy, so the checks below see its outcome.
    await waitFor(() => expect(screen.getByTestId('kiro-usage-pause-enable')).toBeEnabled())
    expect(screen.queryByText(/Couldn't read your usage now/)).toBeNull()
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('keeps a failed read shown when the saved share changes under it', async () => {
    const user = userEvent.setup({ advanceTimers: () => {} })
    vi.mocked(api.sessionsUsageRefresh).mockRejectedValueOnce(Object.assign(new Error('HTTP 500'), { status: 500 }))
    const view = open({ enabled: false, percent: 90 })
    const field = await screen.findByLabelText('Pause agent work at')
    await user.clear(field)
    await user.type(field, '85')
    await user.click(screen.getByTestId('kiro-usage-pause-enable'))
    const notice = "Couldn't read your usage now. The pause is on. Press Refresh to read it again."
    expect(await screen.findByText(notice)).toBeInTheDocument()
    // The usage re-read brings the saved share and the switch back.
    const saved = parseKiroUsagePayload({ usage: { windows: WINDOWS, email: 'owner@example.com' }, usage_pause: { enabled: true, percent: 85 } })
    view.rerender(<KiroAccountModal open onClose={vi.fn()} usage={saved} />)
    expect(await screen.findByLabelText('Pause agent work at')).toHaveValue(85)
    expect(screen.queryByTestId('kiro-usage-pause-status')).toBeNull()
    expect(screen.getByText(notice)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Ask the agent' })).toBeInTheDocument()
  })

  it('clears a failed read once Refresh brings a fresh reading', async () => {
    const user = userEvent.setup({ advanceTimers: () => {} })
    vi.mocked(api.sessionsUsageRefresh)
      .mockRejectedValueOnce(Object.assign(new Error('HTTP 503'), { status: 503 }))
      .mockResolvedValueOnce({ usage: { windows: WINDOWS, email: 'owner@example.com' }, usage_pause: { enabled: true, percent: 90 } })
    open({ enabled: false, percent: 90 })
    await user.click(await screen.findByTestId('kiro-usage-pause-enable'))
    const notice = "Couldn't read your usage now. The pause is on. Press Refresh to read it again."
    expect(await screen.findByText(notice)).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Refresh' }))
    await waitFor(() => expect(api.sessionsUsageRefresh).toHaveBeenCalledTimes(2))
    await waitFor(() => expect(screen.queryByText(notice)).toBeNull())
  })

  it('omits duplicate armed status, and Save writes only a new share', async () => {
    const user = userEvent.setup({ advanceTimers: () => {} })
    open({ enabled: true, percent: 95 })
    await screen.findByTestId('kiro-usage-pause')
    expect(screen.queryByTestId('kiro-usage-pause-status')).toBeNull()
    expect(screen.queryByText('On. Agent work pauses at 95% used.')).toBeNull()
    expect(screen.queryByTestId('kiro-usage-pause-save')).toBeNull()
    const field = screen.getByLabelText('Pause agent work at')
    await user.clear(field)
    await user.type(field, '80')
    await user.click(screen.getByTestId('kiro-usage-pause-save'))
    await waitFor(() => expect(api.patchConfig).toHaveBeenCalledWith('agent.usage_pause_percent', 80))
    expect(api.patchConfig).toHaveBeenCalledTimes(1)
    expect(api.sessionsUsageRefresh).not.toHaveBeenCalled()
  })

  it('drops a saved draft, so a share set back elsewhere shows as saved', async () => {
    const user = userEvent.setup({ advanceTimers: () => {} })
    const at = (percent: number) =>
      parseKiroUsagePayload({ usage: { windows: WINDOWS, email: 'owner@example.com' }, usage_pause: { enabled: true, percent } })
    const view = renderWithProviders(<KiroAccountModal open onClose={vi.fn()} usage={at(90)} />)
    const field = await screen.findByLabelText('Pause agent work at')
    await user.clear(field)
    await user.type(field, '85')
    await user.click(screen.getByTestId('kiro-usage-pause-save'))
    await waitFor(() => expect(api.patchConfig).toHaveBeenCalledWith('agent.usage_pause_percent', 85))
    view.rerender(<KiroAccountModal open onClose={vi.fn()} usage={at(85)} />)
    expect(await screen.findByLabelText('Pause agent work at')).toHaveValue(85)
    // Another surface sets the share back to 90.
    view.rerender(<KiroAccountModal open onClose={vi.fn()} usage={at(90)} />)
    expect(await screen.findByLabelText('Pause agent work at')).toHaveValue(90)
    expect(screen.queryByTestId('kiro-usage-pause-status')).toBeNull()
    expect(screen.queryByTestId('kiro-usage-pause-save')).toBeNull()
  })

  it('says it is paused, for which window and until when', async () => {
    open({ enabled: true, percent: 85, paused_until: RESET, window: '5-hour limit' })
    const status = await screen.findByTestId('kiro-usage-pause-status')
    expect(status).toHaveAttribute('data-state', 'paused')
    expect(status).toHaveTextContent(/^5-hour limit reached 85%\. Agent work is paused until .+\.$/)
  })

  it('removes the paused status once the reset has passed', async () => {
    vi.setSystemTime((RESET + 60) * 1000)
    open({ enabled: true, percent: 85, paused_until: RESET, window: '5-hour limit' }, [
      { name: '5-hour limit', percent: 0, resets_at: RESET + 5 * 3_600 },
    ])
    await screen.findByTestId('kiro-usage-pause')
    expect(screen.queryByTestId('kiro-usage-pause-status')).toBeNull()
  })

  it('Turn off writes the switch alone', async () => {
    const user = userEvent.setup({ advanceTimers: () => {} })
    open({ enabled: true, percent: 85, paused_until: RESET, window: '5-hour limit' })
    await user.click(await screen.findByTestId('kiro-usage-pause-off'))
    await waitFor(() => expect(api.patchConfig).toHaveBeenCalledWith('agent.usage_pause_enabled', false))
    expect(api.patchConfig).toHaveBeenCalledTimes(1)
    expect(api.sessionsUsageRefresh).not.toHaveBeenCalled()
  })

  it('offers the agent hand-off when enabling the saved value fails', async () => {
    const user = userEvent.setup({ advanceTimers: () => {} })
    vi.mocked(api.patchConfig).mockRejectedValueOnce(new Error('HTTP 500'))
    open({ enabled: false, percent: 90 })
    await user.click(await screen.findByTestId('kiro-usage-pause-enable'))
    expect(await screen.findByText("Couldn't save the usage pause. Try again.")).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Ask the agent' })).toBeInTheDocument()
    expect(api.sessionsUsageRefresh).not.toHaveBeenCalled()
  })

  it('withholds the agent hand-off when a failed save leaves an unsaved draft', async () => {
    const user = userEvent.setup({ advanceTimers: () => {} })
    vi.mocked(api.patchConfig).mockRejectedValueOnce(new Error('HTTP 500'))
    open({ enabled: false, percent: 90 })
    const field = await screen.findByLabelText('Pause agent work at')
    await user.clear(field)
    await user.type(field, '85')
    await user.click(screen.getByTestId('kiro-usage-pause-enable'))
    expect(await screen.findByText("Couldn't save the usage pause. Try again.")).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Ask the agent' })).toBeNull()
    expect(field).toHaveValue(85)
  })
})
