/**
 * Test: the top-bar Kiro credit segment separates "still loading" from "failed".
 *
 * The segment reads three things off one query: a business object, `null` (the
 * gateway's usage cache has not warmed), and `'none'` (the gateway holds no
 * reading, shown as a dash that opens the modal to refresh). None of those covers a FAILED request, whose
 * `data` is `undefined` — and `undefined` is falsy exactly like `null`, so a
 * 503 from `/api/sessions/usage` used to render the warming spinner forever
 * while the 30s refetch retried behind it. The fix reads `isError` alongside
 * `data`; these tests pin both branches so they cannot collapse back together.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import { i18nT } from '../i18n/t'
import type { RootState } from '../store'
import App from '../App'

vi.mock('../pages/ChatPage', () => ({ default: () => <div data-testid="chat-page">ChatPage</div> }))
vi.mock('../pages/SystemPage', () => ({ default: () => null }))
vi.mock('../pages/ProjectsPage', () => ({ default: () => null }))
vi.mock('../pages/LogsPage', () => ({ default: () => null }))
vi.mock('../pages/KiroCrewAgentsPage', () => ({ default: () => null }))
vi.mock('../pages/NotificationsPage', () => ({ default: () => null }))
vi.mock('../pages/SchedulePage', () => ({ default: () => null }))
vi.mock('../hooks/useWebSocket', () => ({ useWebSocket: () => ({ subscribeLogs: () => {} }) }))
vi.mock('../hooks/useAgents', () => ({ useAgents: vi.fn(() => ({ agents: [{ name: 'kirocrew' }], defaultAgent: 'kirocrew' })) }))
vi.mock('../providers/context', () => ({ useProvider: () => ({ id: 'acp' }) }))
vi.mock('../components/MarkdownRenderer', () => ({ default: ({ content }: { content: string }) => <span>{content}</span>, Lightbox: () => null }))

const { sessionsUsageMock, kirocrewConfigMock, isMobileMock } = vi.hoisted(() => ({
  sessionsUsageMock: vi.fn(),
  // Which harness the gateway runs. Per-test, because the whole point of the
  // non-kiro cases below is that the SAME failed usage read renders differently
  // depending on this answer.
  kirocrewConfigMock: vi.fn(),
  isMobileMock: vi.fn(() => false),
}))
vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => isMobileMock() }))
vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    notifications: vi.fn().mockResolvedValue({ notifications: [] }),
    status: vi.fn().mockResolvedValue({ uptime: '1h', sessions: 0, messages: 0, cron_jobs: 0, subagents: 0, lessons: 0 }),
    sessionsUsage: sessionsUsageMock,
    kirocrewConfig: kirocrewConfigMock,
    listApps: vi.fn().mockResolvedValue([]),
    system: vi.fn().mockResolvedValue({ mem_used_gb: 4.0, mem_total_gb: 16.0, cpu_pct: 25.0, disk_total_gb: 100.0, disk_free_gb: 60.0 }),
    chatSlotAgent: vi.fn().mockResolvedValue({}),
    chatSlotReasoningEffort: vi.fn().mockResolvedValue({}),
    chatSlotModel: vi.fn().mockResolvedValue({}),
    chatMode: vi.fn().mockResolvedValue({}),
    listInstances: vi.fn().mockResolvedValue({ instances: [], warm_set_cap: 5 }),
    // ThemeProvider's catalog query retries every 1s, 2s, 4s... until a read succeeds, and each failed retry notifies it.
    themes: vi.fn().mockResolvedValue({ themes: [] }),
  },
  isAuthBannerShown: vi.fn(() => false),
  ApiError: class ApiError extends Error {
    status: number
    constructor(status: number, message: string) {
      super(message)
      this.status = status
    }
  },
}))

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockImplementation((query: string) => ({
    matches: query === '(prefers-color-scheme: dark)',
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  })),
})
globalThis.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} } as unknown as typeof ResizeObserver

const connectedState = {
  dashboard: { connected: true, status: { platform: 'darwin' }, slots: [], approvalMode: 'normal' } as unknown as RootState['dashboard'],
}

describe('top-bar credit segment — failed vs loading', () => {
  beforeEach(() => {
    sessionsUsageMock.mockReset()
    // Default: the kiro-cli harness, so the no-reading dash below is a
    // Kiro-backend surface and every pre-existing case reads as it did before.
    kirocrewConfigMock.mockReset()
    kirocrewConfigMock.mockResolvedValue({ agent: { acp_backend: 'kiro' } })
    isMobileMock.mockReturnValue(false)
  })

  it('renders the unavailable label when the usage fetch fails', async () => {
    // A 503 from the gateway's readiness gate is the real-world shape of this.
    sessionsUsageMock.mockRejectedValue(Object.assign(new Error('Service Unavailable'), { status: 503 }))
    renderWithProviders(<App />, { route: '/chat', preloadedState: connectedState })

    expect(await screen.findByLabelText(i18nT('app.kiro_credit_usage_unavailable'))).toBeTruthy()
    // The warming spinner must be gone — that is the defect being pinned.
    expect(screen.queryByLabelText(i18nT('app.kiro_credit_usage_checking_2'))).toBeNull()
  })

  it('keeps the warming spinner while the request is still in flight', async () => {
    // Never settles, so the query stays pending and never reaches isError.
    sessionsUsageMock.mockReturnValue(new Promise(() => {}))
    renderWithProviders(<App />, { route: '/chat', preloadedState: connectedState })

    expect(await screen.findByLabelText(i18nT('app.kiro_credit_usage_checking_2'))).toBeTruthy()
    expect(screen.queryByLabelText(i18nT('app.kiro_credit_usage_unavailable'))).toBeNull()
  })

  it('shows the reading once usage resolves', async () => {
    sessionsUsageMock.mockResolvedValue({
      usage: { credits_used: 3044, credits_plan: 10000, resets: '2026-09-01', plan: 'KIRO POWER' },
    })
    renderWithProviders(<App />, { route: '/chat', preloadedState: connectedState })

    expect(await screen.findByLabelText(i18nT('app.kiro_account_credits'))).toBeTruthy()
    expect(screen.queryByLabelText(i18nT('app.kiro_credit_usage_unavailable'))).toBeNull()
    expect(screen.queryByLabelText(i18nT('app.kiro_credit_usage_checking_2'))).toBeNull()
  })

  it('renders no credit segment on mobile, where the readout capsule is not shown', async () => {
    // The phone bar has no readout capsule at all (the chat page's single top
    // bar holds two controls on the right, and a phone user does not act on a
    // resource readout), so neither the failed nor the warming credit segment
    // exists there — the dash-vs-spinner distinction is a desktop concern.
    isMobileMock.mockReturnValue(true)
    sessionsUsageMock.mockRejectedValue(Object.assign(new Error('Service Unavailable'), { status: 503 }))
    renderWithProviders(<App />, { route: '/chat', preloadedState: connectedState })

    await screen.findByRole('button', { name: i18nT('app.notifications') })
    expect(screen.queryByLabelText(i18nT('app.kiro_credit_usage_unavailable'))).toBeNull()
    expect(screen.queryByLabelText(i18nT('app.kiro_credit_usage_checking_2'))).toBeNull()
    expect(document.querySelector('.tb-capsule')).toBeNull()
  })

  it.each(['kiro', 'kas'])('keeps the pill as a dash on a reasonless unavailable payload on the %s harness, naming where to refresh', async (backend) => {
    // The gateway holds no reading (plan-less account with the scrape parked or
    // failed). The modal this dash opens carries the Refresh that can fix that,
    // so the dash must stay on screen -- a hidden pill would make that path
    // unreachable. Both Kiro harnesses run on the Kiro account.
    kirocrewConfigMock.mockResolvedValue({ agent: { acp_backend: backend } })
    sessionsUsageMock.mockResolvedValue({ usage: { available: false } })
    renderWithProviders(<App />, { route: '/chat', preloadedState: connectedState })

    const pill = await screen.findByLabelText(i18nT('app.kiro_credit_usage_no_reading'))
    expect(pill.textContent).toContain('—')
    expect(screen.queryByLabelText(i18nT('app.kiro_credit_usage_checking_2'))).toBeNull()
    expect(screen.queryByLabelText(i18nT('app.kiro_credit_usage_unavailable'))).toBeNull()
  })

  it('renders no credit segment on a non-kiro harness when the usage read fails', async () => {
    // The defect: `/api/sessions/usage` is refused with 503
    // `kiro_prerequisite_required` whenever the kiro-cli readiness latch is not
    // verified-ready -- which is the STANDING state of an install that runs a
    // different harness and never signs kiro-cli in. The pill's hide rule only
    // covered `none`, so that 503 resurrected a segment the harness had already
    // ruled out and the modal behind it said "Could not read your balance" about
    // a balance this harness does not have. Whether the surface exists is the
    // harness's verdict; the reading only decides what it shows.
    kirocrewConfigMock.mockResolvedValue({ agent: { acp_backend: 'claude' } })
    sessionsUsageMock.mockRejectedValue(Object.assign(new Error('Service Unavailable'), { status: 503 }))
    renderWithProviders(<App />, { route: '/chat', preloadedState: connectedState })

    // Wait for a capsule that renders, so "absent" is a settled fact rather
    // than a read taken before the config query resolved.
    await waitFor(() => expect(document.querySelector('.tb-capsule')).toBeTruthy())
    await waitFor(() => expect(screen.queryByLabelText(i18nT('app.kiro_credit_usage_unavailable'))).toBeNull())
    expect(screen.queryByLabelText(i18nT('app.kiro_credit_usage_checking_2'))).toBeNull()
    expect(screen.queryByLabelText(i18nT('app.kiro_credit_usage_no_reading'))).toBeNull()
  })

  it('closes an already-open account modal when a failed read is ruled out by the harness', async () => {
    // Opened while the cache was warming, then the read fails on a non-kiro
    // harness. The segment goes away, so the modal over it must go too -- an
    // overlay left behind a pill that no longer exists is the dead-end this
    // hide rule exists to prevent, and its Refresh could never succeed here.
    kirocrewConfigMock.mockResolvedValue({ agent: { acp_backend: 'claude' } })
    sessionsUsageMock.mockResolvedValueOnce({ usage: {} })
    sessionsUsageMock.mockRejectedValue(Object.assign(new Error('Service Unavailable'), { status: 503 }))
    const { queryClient } = renderWithProviders(<App />, { route: '/chat', preloadedState: connectedState })

    fireEvent.click(await screen.findByLabelText(i18nT('app.kiro_credit_usage_checking_2')))
    await screen.findByRole('dialog', { name: i18nT('components.kiroAccountModal.kiro_account') })

    await queryClient.invalidateQueries({ queryKey: ['kiro-usage'] })
    await waitFor(() =>
      expect(screen.queryByRole('dialog', { name: i18nT('components.kiroAccountModal.kiro_account') })).toBeNull(),
    )
    expect(screen.queryByText(i18nT('components.kiroAccountModal.credit_usage_unavailable'))).toBeNull()
  })

  it.each(['kiro', 'kas'])('keeps the failed dash on the %s harness, where the Kiro balance is real', async (backend) => {
    // The counterpart of the two cases above: on kiro-cli and on its KAS relay
    // (the default) a failed read is a failure to report, not a surface that
    // should not exist -- so the segment stays and the modal carries the retry.
    // Without this the hide rule could be widened until it swallowed the state
    // it was written to show.
    kirocrewConfigMock.mockResolvedValue({ agent: { acp_backend: backend } })
    sessionsUsageMock.mockRejectedValue(Object.assign(new Error('Service Unavailable'), { status: 503 }))
    renderWithProviders(<App />, { route: '/chat', preloadedState: connectedState })

    fireEvent.click(await screen.findByLabelText(i18nT('app.kiro_credit_usage_unavailable')))
    await screen.findByText(i18nT('components.kiroAccountModal.credit_usage_unavailable'))
  })

  it('shows the sign-in-type mark for an account whose balance cannot be tied to it', async () => {
    // account_unproven names who is signed in and carries no balance, and holds
    // until the sign-in changes: a terminal dash whose label says why.
    sessionsUsageMock.mockResolvedValue({
      usage: { available: false, reason: 'account_unproven', account_type: 'ExternalIdP' },
    })
    renderWithProviders(<App />, { route: '/chat', preloadedState: connectedState })

    const pill = await screen.findByLabelText(i18nT('app.kiro_credit_usage_sign_in_type'))
    // The muted dash its sibling no-value states show, plus the info mark the
    // modal's notice uses, so the set-up state does not read as a failed read.
    expect(pill.textContent).toContain('—')
    expect(within(pill).getByTestId('kiro-usage-sign-in-type-mark')).toBeInTheDocument()
    // The hover hint is the same sentence as the accessible name.
    expect(pill).toHaveAccessibleDescription(i18nT('app.kiro_credit_usage_sign_in_type'))
    expect(screen.queryByLabelText(i18nT('app.kiro_credit_usage_checking_2'))).toBeNull()
    expect(screen.queryByLabelText(i18nT('app.kiro_credit_usage_no_reading'))).toBeNull()
    expect(screen.queryByLabelText(i18nT('app.kiro_credit_usage_unavailable'))).toBeNull()
  })

  it.each([
    ['kiro', 'api_key', 'components.kiroAccountModal.credit_usage_api_key'],
    ['kas', 'api_key', 'components.kiroAccountModal.credit_usage_api_key'],
    ['kas', 'api_key_no_credits', 'components.kiroAccountModal.credit_usage_api_key_no_credits'],
  ] as const)('shows the API-key mark, not a balance, when sessions run on a KIRO_API_KEY on the %s harness (%s)', async (backend, reason, key) => {
    // kiro-cli keeps reporting its stored login while the chats bill the key's
    // account, so the gateway sends `api_key` instead of the login's balance. The
    // dash must say so, with the info mark that marks a configuration and not a
    // failed read.
    kirocrewConfigMock.mockResolvedValue({ agent: { acp_backend: backend } })
    sessionsUsageMock.mockResolvedValue({ usage: { available: false, reason } })
    renderWithProviders(<App />, { route: '/chat', preloadedState: connectedState })

    const label = i18nT(key)
    const pill = await screen.findByLabelText(label)
    expect(pill.textContent).toContain('—')
    expect(pill).toHaveAccessibleDescription(label)
    expect(within(pill).getByTestId('kiro-usage-api-key-mark')).toBeInTheDocument()
    expect(screen.queryByLabelText(i18nT('app.kiro_credit_usage_checking_2'))).toBeNull()
    expect(screen.queryByLabelText(i18nT('app.kiro_credit_usage_no_reading'))).toBeNull()
  })

  it('renders no API-key mark on a non-kiro harness, which has no Kiro balance to explain', async () => {
    kirocrewConfigMock.mockResolvedValue({ agent: { acp_backend: 'claude' } })
    sessionsUsageMock.mockResolvedValue({ usage: { available: false, reason: 'api_key' } })
    renderWithProviders(<App />, { route: '/chat', preloadedState: connectedState })

    await waitFor(() => expect(document.querySelector('.tb-capsule')).toBeTruthy())
    await waitFor(() =>
      expect(screen.queryByLabelText(i18nT('components.kiroAccountModal.credit_usage_api_key'))).toBeNull(),
    )
  })

  it('keeps the sign-in-type mark for that account when the config read fails', async () => {
    // The config read decides whether a `none` payload is on a Kiro harness.
    // An account_unproven payload only arises with kiro-cli, so a failed
    // config read must not remove its dash (and the modal's notice with it).
    sessionsUsageMock.mockResolvedValue({
      usage: { available: false, reason: 'account_unproven', account_type: 'ExternalIdP' },
    })
    kirocrewConfigMock.mockRejectedValue(Object.assign(new Error('boom'), { status: 500 }))
    renderWithProviders(<App />, { route: '/chat', preloadedState: connectedState })

    const pill = await screen.findByLabelText(i18nT('app.kiro_credit_usage_sign_in_type'))
    expect(within(pill).getByTestId('kiro-usage-sign-in-type-mark')).toBeInTheDocument()
  })

  it('shows the no-limit mark, and its notice behind it, for a plan that reports no credit limit', async () => {
    sessionsUsageMock.mockResolvedValue({ usage: { available: false, reason: 'plan_without_limit' } })
    renderWithProviders(<App />, { route: '/chat', preloadedState: connectedState })

    const pill = await screen.findByLabelText(i18nT('app.kiro_credit_usage_no_limit'))
    expect(pill.textContent).toContain('—')
    expect(within(pill).getByTestId('kiro-usage-no-limit-mark')).toBeInTheDocument()
    expect(pill).toHaveAccessibleDescription(i18nT('app.kiro_credit_usage_no_limit'))
    expect(screen.queryByLabelText(i18nT('app.kiro_credit_usage_no_reading'))).toBeNull()
    expect(screen.queryByLabelText(i18nT('app.kiro_credit_usage_unavailable'))).toBeNull()

    fireEvent.click(pill)
    await screen.findByText(i18nT('components.kiroAccountModal.credit_usage_no_limit'))
    expect(screen.queryByText(i18nT('components.kiroAccountModal.credit_usage_unavailable'))).toBeNull()
  })

  it('keeps the account modal open with Refresh when usage resolves to no reading', async () => {
    // Opened while the cache was warming, then the reading resolves to `none`.
    // The modal is where the user refreshes, so it must stay open with the
    // primary Refresh under the no-reading notice -- closing it would take the
    // recovery path away at the exact moment it is needed.
    sessionsUsageMock.mockResolvedValueOnce({ usage: {} })
    sessionsUsageMock.mockResolvedValue({ usage: { available: false } })
    const { queryClient } = renderWithProviders(<App />, { route: '/chat', preloadedState: connectedState })

    fireEvent.click(await screen.findByLabelText(i18nT('app.kiro_credit_usage_checking_2')))
    const dialog = await screen.findByRole('dialog', { name: i18nT('components.kiroAccountModal.kiro_account') })

    await queryClient.invalidateQueries({ queryKey: ['kiro-usage'] })
    await waitFor(() => expect(queryClient.getQueryData(['kiro-usage'])).toBe('none'))

    // The modal re-renders with the no-reading notice and the primary Refresh...
    await screen.findByText(i18nT('components.kiroAccountModal.credit_usage_no_reading'))
    expect(screen.getByRole('button', { name: i18nT('components.kiroAccountModal.refresh_balance') })).toBeEnabled()
    // AppShell retires its entrance class from a 600ms backstop timer armed at mount, then re-renders. Let that
    // update land before the window opens, or it arrives mid-window outside act. The 5000 is the ceiling for it.
    await waitFor(() => expect(screen.getByTestId('dashboard-shell')).not.toHaveClass('animate-rise'), { timeout: 5000 })
    // ...and is still there once any close (and its exit animation) would have
    // landed. An auto-close on `none` removes the dialog well inside this window.
    await new Promise(resolve => setTimeout(resolve, 600))
    expect(screen.queryByRole('dialog', { name: i18nT('components.kiroAccountModal.kiro_account') })).toBe(dialog)
    expect(screen.getByRole('button', { name: i18nT('components.kiroAccountModal.refresh_balance') })).toBeEnabled()
  })
})
