import { useQuery, useQueryClient } from '@tanstack/react-query'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import KiroAccountModal, { type KiroAccountUsage } from '../components/KiroAccountModal'
import { api } from '../api/client'
import type { KiroCreditUsage } from '../api/client'
import type { KiroUsageState } from '../api/kiroUsage'
import { parseKiroUsagePayload } from '../api/kiroUsage'
import { providerLabelFromWire } from '../components/kasProviderLabel'
import { installSoftNavigate, __resetNavSeamForTests } from '../utils/errorReport'
import { renderWithProviders } from './helpers'
import { i18nT } from '../i18n/t'

const { KIRO_USAGE_EMPTY } = vi.hoisted(() => ({
  KIRO_USAGE_EMPTY: {
    sessions: {
      total_sessions: 0,
      today: { sessions: 0, messages: 0, tool_calls: 0 },
      this_week: { sessions: 0, messages: 0, tool_calls: 0 },
      this_month: { sessions: 0, messages: 0, tool_calls: 0 },
      avg_msgs_per_session: 0,
      daily_history: [],
    },
    billing: {},
  },
}))

vi.mock('../api/client', async importOriginal => {
  const mod = await importOriginal<typeof import('../api/client')>()
  return {
    ...mod,
    api: {
      ...mod.api,
      sessionsUsageRefresh: vi.fn(),
      kiroUsage: vi.fn(async () => KIRO_USAGE_EMPTY),
      // The sign-out link's harness read; its own cases live in
      // KiroAccountModal.signOutLink.test.tsx.
      kirocrewConfig: vi.fn(async () => ({ agent: { acp_backend: 'kas' } })),
      kasLoginStatus: vi.fn(async () => ({ authenticated: true, provider: 'Google', identity: 'social' })),
      // The owner's popup: a failed owner check would add its own notice under the account.
      viewerOwnerOk: vi.fn(async () => true),
    },
  }
})

const refreshMock = vi.mocked(api.sessionsUsageRefresh)
const kiroUsageMock = vi.mocked(api.kiroUsage)
/** The next config read names the kiro-cli harness, whose sign-in-required state
 *  sends the user to `kiro-cli login`. On KAS that state names Crew's own sign-in
 *  instead (KiroAccountModal.signOutLink.test.tsx). */
const onKiroCliHarness = () =>
  vi.mocked(api.kirocrewConfig).mockResolvedValueOnce({ agent: { acp_backend: 'kiro' } } as never)
// A queued answer a test left unread must not reach the next test: back to the KAS default.
beforeEach(() => {
  vi.mocked(api.kirocrewConfig).mockReset()
})

const BASE_USAGE: KiroCreditUsage = {
  used: 10,
  limit: 100,
  overage: 0,
  bonusCredits: [],
  stale: false,
  email: 'owner@example.com',
  accountType: 'SocialGoogle',
}

describe('KiroAccountModal', () => {
  beforeEach(() => {
    localStorage.removeItem('kirocrew:account-email-hidden')
    __resetNavSeamForTests()
    sessionStorage.clear()
    installSoftNavigate(() => {})
  })

  afterEach(() => {
    __resetNavSeamForTests()
  })

  it('combines owner identity, plan, remaining credits, and billing details', async () => {
    renderWithProviders(
      <KiroAccountModal
        open
        onClose={vi.fn()}
        usage={{
          ...BASE_USAGE,
          used: 636,
          limit: 2_000,
          overage: 0,
          resets: '2026-08-01',
          plan: 'KIRO PRO+',
          overageRate: 0.04,
          costUsd: 0,
          bonusCredits: [
            { name: 'Welcome bonus', used: 500, total: 500, daysLeft: 13 },
            { name: 'Amb-Kiro-crew-test', used: 185.84, total: 2_000, daysLeft: 153 },
          ],
        }}
      />,
    )

    expect(await screen.findByText('owner@example.com')).toBeInTheDocument()
    expect(screen.getByText('OW')).toBeInTheDocument()
    expect(screen.getByText('Signed in with Google')).toBeInTheDocument()
    expect(screen.getByText('KIRO PRO+')).toBeInTheDocument()
    expect(screen.getByText(/Remaining credit balance: 1,364/)).toBeInTheDocument()
    expect(screen.getByText('$0.04 / credit')).toBeInTheDocument()
    expect(screen.getByText('$0.00')).toBeInTheDocument()
    expect(screen.getByText('Bonus credits')).toBeInTheDocument()
    expect(screen.getByText('Welcome bonus')).toBeInTheDocument()
    expect(screen.getByText('Amb-Kiro-crew-test')).toBeInTheDocument()
    expect(screen.getByText(/Remaining credit balance: 1,814.16/)).toBeInTheDocument()
    expect(screen.getByText(/Used: 185.84 \/ 2,000/)).toBeInTheDocument()
    expect(screen.getByText(/Days until expiration: 153/)).toBeInTheDocument()

    const progress = screen.getByRole('progressbar', { name: 'Kiro credit usage' })
    expect(progress).toHaveAttribute('aria-valuemin', '0')
    expect(progress).toHaveAttribute('aria-valuemax', '2000')
    expect(progress).toHaveAttribute('aria-valuenow', '636')

    const manage = screen.getByRole('link', { name: /Manage account/ })
    expect(manage).toHaveAttribute('href', 'https://app.kiro.dev/settings/account')
    expect(manage).toHaveAttribute('target', '_blank')
    expect(manage).toHaveAttribute('rel', 'noopener noreferrer')
  })

  it('names the subscription on the link to the Kiro plan page (#23812)', () => {
    // Someone looking to cancel or change a plan scans for "subscription"; the
    // link is the only way from Kiro Crew to that page, so it must say so.
    renderWithProviders(<KiroAccountModal open onClose={vi.fn()} usage={BASE_USAGE} />)
    const manage = screen.getByRole('link', { name: 'Manage account & subscription' })
    expect(manage).toHaveAttribute('href', 'https://app.kiro.dev/settings/account')
  })

  describe('run-out forecast', () => {
    beforeEach(() => {
      // Only Date is faked: React Query and testing-library keep real timers.
      vi.useFakeTimers({ toFake: ['Date'] })
      vi.setSystemTime(new Date(2026, 9, 14))
    })
    afterEach(() => {
      vi.useRealTimers()
      kiroUsageMock.mockReset()
      kiroUsageMock.mockImplementation(async () => KIRO_USAGE_EMPTY)
    })

    it('names the projected run-out date under the meter', async () => {
      // 1,300 used over 13 days of an Oct 1 -> Nov 1 cycle: 100/day, 1,700 left.
      renderWithProviders(
        <KiroAccountModal open onClose={vi.fn()} usage={{ ...BASE_USAGE, used: 1_300, limit: 3_000, resets: '2026-11-01' }} />,
      )
      expect(await screen.findByTestId('kiro-credit-forecast')).toHaveTextContent(
        "At this cycle's pace, you'll run out around Oct 30, before the reset.",
      )
    })

    it('reads the weekday shape from the Usage report and can say it lasts', async () => {
      // Same 1,300 used, but all history spend sits on Tuesdays: two Tuesdays
      // remain before the reset, so the shaped projection lasts.
      const days = []
      for (let i = 1; i <= 28; i++) {
        const d = new Date(2026, 9, 14 - i)
        const date = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
        days.push({ date, sessions: 0, messages: 0, tool_calls: 0, credits: d.getDay() === 2 ? 700 : 0 })
      }
      kiroUsageMock.mockImplementation(async () => ({
        ...KIRO_USAGE_EMPTY,
        sessions: { ...KIRO_USAGE_EMPTY.sessions, daily_history: days },
      }))
      renderWithProviders(
        <KiroAccountModal open onClose={vi.fn()} usage={{ ...BASE_USAGE, used: 1_300, limit: 3_000, resets: '2026-11-01' }} />,
      )
      expect(await screen.findByTestId('kiro-credit-forecast')).toHaveTextContent(
        "At this cycle's pace, your credits should last until the reset.",
      )
    })

    it('shows no line while the Usage report is still refreshing', async () => {
      kiroUsageMock.mockImplementation(async () => ({ ...KIRO_USAGE_EMPTY, refreshing: true }))
      const { queryClient } = renderWithProviders(
        <KiroAccountModal open onClose={vi.fn()} usage={{ ...BASE_USAGE, used: 1_300, limit: 3_000, resets: '2026-11-01' }} />,
      )
      // Wait until the refreshing report is actually in the cache, so the
      // absence below is the guard's doing and not a still-pending fetch.
      await waitFor(() => {
        const cached = queryClient.getQueriesData<{ refreshing?: boolean }>({ queryKey: ['provider-usage'] })
        expect(cached.some(([, d]) => d?.refreshing === true)).toBe(true)
      })
      expect(screen.queryByTestId('kiro-credit-forecast')).toBeNull()
    })

    it('says the plan lasts when the pace reaches the reset', async () => {
      renderWithProviders(
        <KiroAccountModal open onClose={vi.fn()} usage={{ ...BASE_USAGE, used: 1_300, limit: 5_000, resets: '2026-11-01' }} />,
      )
      expect(await screen.findByTestId('kiro-credit-forecast')).toHaveTextContent(
        "At this cycle's pace, your credits should last until the reset.",
      )
    })

    it('reports a failed refetch even while an earlier report is cached', async () => {
      const { queryClient } = renderWithProviders(
        <KiroAccountModal open onClose={vi.fn()} usage={{ ...BASE_USAGE, used: 1_300, limit: 3_000, resets: '2026-11-01' }} />,
      )
      expect(await screen.findByTestId('kiro-credit-forecast')).toBeInTheDocument()
      kiroUsageMock.mockImplementation(async () => { throw new Error('boom') })
      await queryClient.refetchQueries({ queryKey: ['provider-usage'] })
      expect(await screen.findByText('Could not load recent usage.')).toBeInTheDocument()
      expect(screen.queryByTestId('kiro-credit-forecast')).toBeNull()
    })

    it('retries the forecast read from the modal Refresh', async () => {
      refreshMock.mockResolvedValue({ usage: { credits_plan: 3000, credits_used: 1300, resets: '2026-11-01' } })
      kiroUsageMock.mockImplementation(async () => { throw new Error('boom') })
      renderWithProviders(
        <KiroAccountModal open onClose={vi.fn()} usage={{ ...BASE_USAGE, used: 1_300, limit: 3_000, resets: '2026-11-01' }} />,
      )
      expect(await screen.findByText('Could not load recent usage.')).toBeInTheDocument()
      kiroUsageMock.mockImplementation(async () => KIRO_USAGE_EMPTY)
      fireEvent.click(screen.getByRole('button', { name: /^Refresh$/ }))
      expect(await screen.findByTestId('kiro-credit-forecast')).toBeInTheDocument()
    })

    it('reports a failed per-day read through ErrorNotice with the hand-off', async () => {
      kiroUsageMock.mockImplementation(async () => { throw new Error('boom') })
      const onClose = vi.fn()
      renderWithProviders(
        <KiroAccountModal open onClose={onClose} usage={{ ...BASE_USAGE, used: 1_300, limit: 3_000, resets: '2026-11-01' }} />,
      )
      expect(await screen.findByText(
        'Could not load recent usage.',
        {}, { timeout: 10_000 },
      )).toBeInTheDocument()
      expect(screen.queryByTestId('kiro-credit-forecast')).toBeNull()
      expect(screen.getByText(/Remaining credit balance/)).toBeInTheDocument()
      const dialog = screen.getByRole('dialog')
      fireEvent.click(within(dialog).getByRole('button', { name: /Ask the agent/i }))
      expect(onClose).toHaveBeenCalled()
    }, 15_000)
  })

  it('caps the bar and remaining credits when usage exceeds the plan', async () => {
    renderWithProviders(
      <KiroAccountModal
        open
        onClose={vi.fn()}
        usage={{ ...BASE_USAGE, used: 2_500, limit: 2_000, overage: 500 }}
      />,
    )

    expect(await screen.findByText('owner@example.com')).toBeInTheDocument()
    expect(screen.getByText(/Remaining credit balance: 0/)).toBeInTheDocument()
    expect(screen.getByText('125%')).toBeInTheDocument()
    expect(screen.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '2000')
  })

  it('keeps the panel useful when structured identity is unavailable', async () => {
    renderWithProviders(
      <KiroAccountModal
        open
        onClose={vi.fn()}
        usage={{ ...BASE_USAGE, email: undefined, account: undefined, accountType: undefined }}
      />,
    )

    expect(await screen.findByText('Account details unavailable')).toBeInTheDocument()
    expect(screen.getByText(/Remaining credit balance: 90/)).toBeInTheDocument()
  })

  it('hides email by default and persists an explicit visibility choice', async () => {
    const firstRender = renderWithProviders(
      <KiroAccountModal open onClose={vi.fn()} usage={BASE_USAGE} />,
    )

    const email = await screen.findByText('owner@example.com')
    expect(email).toHaveClass('blur-[5px]')
    expect(localStorage.getItem('kirocrew:account-email-hidden')).not.toBe('0')
    fireEvent.click(screen.getByRole('button', { name: 'Show email' }))
    expect(email).not.toHaveClass('blur-[5px]')
    expect(localStorage.getItem('kirocrew:account-email-hidden')).toBe('0')

    firstRender.unmount()
    renderWithProviders(
      <KiroAccountModal open onClose={vi.fn()} usage={BASE_USAGE} />,
    )

    const persistedEmail = await screen.findByText('owner@example.com')
    expect(persistedEmail).not.toHaveClass('blur-[5px]')
    fireEvent.click(screen.getByRole('button', { name: 'Hide email' }))
    expect(persistedEmail).toHaveClass('blur-[5px]')
    expect(localStorage.getItem('kirocrew:account-email-hidden')).toBe('1')
  })

  it('keeps the generic label for an unspecified social provider', async () => {
    renderWithProviders(
      <KiroAccountModal
        open
        onClose={vi.fn()}
        usage={{ ...BASE_USAGE, accountType: 'Social' }}
      />,
    )

    expect(await screen.findByText('Signed in with Social login')).toBeInTheDocument()
  })

  // An external identity provider sign-in: whoami answers
  // {"accountType":"ExternalIdP","email":""}, so the published reading carries
  // an account type and no name. The pill renders, and the unavailable notice
  // does not replace it.
  it('shows the provider of an account that reports a type and no name', async () => {
    const usage = parseKiroUsagePayload({
      usage: {
        credits_used: 2480.1,
        credits_plan: 10000,
        credits_overage: 0,
        source: 'text',
        account_type: 'ExternalIdP',
      },
    })
    renderWithProviders(<KiroAccountModal open onClose={vi.fn()} usage={usage} />)

    expect(await screen.findByText('Signed in with Work account')).toBeInTheDocument()
    expect(screen.queryByText('Account details unavailable')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Show email' })).not.toBeInTheDocument()
    expect(screen.getByText(/Remaining credit balance/)).toBeInTheDocument()
  })

  // One name for one provider: the modal labels an external identity provider
  // with the sign-in flow's own mapping, whatever spelling whoami used.
  it.each(['ExternalIdP', 'ExternalIdp', 'External-IdP'])(
    'labels %s with the sign-in flow provider name',
    async (accountType) => {
      const usage = parseKiroUsagePayload({
        usage: { available: false, reason: 'account_unproven', account_type: accountType },
      })
      renderWithProviders(<KiroAccountModal open onClose={vi.fn()} usage={usage} />)

      expect(
        await screen.findByText(`Signed in with ${providerLabelFromWire('ExternalIdp')}`),
      ).toBeInTheDocument()
    },
  )

  // The notice names the provider through the badge's own mapping, so the two
  // can never disagree: a state that ever carries another type names that type
  // in both places, not the organization identity provider under a different badge.
  it('names the same provider in the notice as in the badge', async () => {
    const usage = parseKiroUsagePayload({
      usage: { available: false, reason: 'account_unproven', account_type: 'IamIdentityCenter' },
    })
    renderWithProviders(<KiroAccountModal open onClose={vi.fn()} usage={usage} />)

    const provider = i18nT('app.iam_identity_center')
    expect(await screen.findByText(`Signed in with ${provider}`)).toBeInTheDocument()
    expect(
      screen.getByText(i18nT('components.kiroAccountModal.credit_usage_sign_in_type', { provider })),
    ).toBeInTheDocument()
  })

  // The gateway cannot tie a reading to this sign-in (nothing names the user,
  // only the provider): it reports who is signed in and no balance. That holds
  // until the sign-in changes, so the modal says so from the first view and
  // offers no Refresh, which would only answer the same.
  it('shows the account and the sign-in-type notice with no Refresh', async () => {
    const usage = parseKiroUsagePayload({
      usage: { available: false, reason: 'account_unproven', account_type: 'ExternalIdP' },
    })
    // The state carries the account type and nothing else: the gateway
    // publishes it only when no field names the user.
    expect(usage).toEqual({ accountOnly: true, accountType: 'ExternalIdP' })
    renderWithProviders(<KiroAccountModal open onClose={vi.fn()} usage={usage} />)

    expect(await screen.findByText('Signed in with Work account')).toBeInTheDocument()
    expect(screen.queryByText('Account details unavailable')).not.toBeInTheDocument()
    const notice = i18nT('components.kiroAccountModal.credit_usage_sign_in_type', { provider: 'Work account' })
    expect(screen.getByText(notice)).toBeInTheDocument()
    // The notice names the provider the badge shows and the one cause the
    // gateway can prove: kiro-cli reports no user for this sign-in. It promises
    // nothing about what a fresh sign-in or the account page would show; the
    // Manage account link still stands below it.
    expect(notice).toContain('this Work account sign-in')
    expect(notice).toContain('kiro-cli doesn’t report which user is signed in')
    expect(notice).not.toContain('signing in again')
    expect(notice).not.toContain(i18nT('app.manage_account'))
    expect(screen.getByRole('link', { name: new RegExp(i18nT('app.manage_account')) })).toBeInTheDocument()
    expect(screen.queryByText('Could not read your balance.')).not.toBeInTheDocument()
    expect(screen.queryByText('No balance reading is available for this account yet.')).not.toBeInTheDocument()
    expect(screen.queryByText(/Remaining credit balance/)).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Refresh/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  // The sessions run on a KIRO_API_KEY while kiro-cli's login is another
  // account, so the balance the login would show is not what the chats spend.
  // The modal says whose credits are used and offers no Refresh, which would
  // answer the same until the key is removed.
  it.each([
    ['api_key', 'api-key', 'components.kiroAccountModal.credit_usage_api_key'],
    ['api_key_no_credits', 'api-key-no-credits', 'components.kiroAccountModal.credit_usage_api_key_no_credits'],
  ] as const)('explains the API key state %s, with no Refresh and no alert', async (reason, state, key) => {
    const usage = parseKiroUsagePayload({ usage: { available: false, reason } })
    expect(usage).toBe(state)
    renderWithProviders(<KiroAccountModal open onClose={vi.fn()} usage={usage} />)

    const notice = i18nT(key)
    expect(await screen.findByText(notice)).toBeInTheDocument()
    expect(screen.queryByText('Could not read your balance.')).not.toBeInTheDocument()
    expect(screen.queryByText('No balance reading is available for this account yet.')).not.toBeInTheDocument()
    expect(screen.queryByText(/Remaining credit balance/)).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Refresh/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  // The gateway always sends the type for this state. A state that arrives
  // without one still names a provider in the notice, so the sentence never
  // reads "this  sign-in".
  it('names the organization identity provider in the notice when the state carries no type', async () => {
    const usage = parseKiroUsagePayload({ usage: { available: false, reason: 'account_unproven' } })
    expect(usage).toEqual({ accountOnly: true, accountType: undefined })
    renderWithProviders(<KiroAccountModal open onClose={vi.fn()} usage={usage} />)

    const notice = i18nT('components.kiroAccountModal.credit_usage_sign_in_type', {
      provider: providerLabelFromWire('externalidp'),
    })
    expect(notice).toContain('this Work account sign-in')
    expect(await screen.findByText(notice)).toBeInTheDocument()
  })

  // The usage service answered and reports no credit limit: there is no
  // balance, and another read answers the same, so the modal says why from the
  // first view, as a passive notice with no Refresh and no failure.
  it('says the plan reports no credit limit, with no Refresh and no failure', async () => {
    const usage = parseKiroUsagePayload({ usage: { available: false, reason: 'plan_without_limit' } })
    expect(usage).toBe('no-limit')
    renderWithProviders(<KiroAccountModal open onClose={vi.fn()} usage={usage} />)

    expect(await screen.findByText(i18nT('components.kiroAccountModal.credit_usage_no_limit'))).toBeInTheDocument()
    expect(screen.queryByText('Could not read your balance.')).not.toBeInTheDocument()
    expect(screen.queryByText('No balance reading is available for this account yet.')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Refresh/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  // A shared credit pool's user with no personal limit: the Kiro CLI and IDE show
  // the credits used and the purchased packs, with no bar and no balance.
  it('shows the credits used and the purchased credits of a shared pool with no personal limit', async () => {
    const usage = parseKiroUsagePayload({
      usage: {
        credits_used: 1234,
        credits_no_limit: true,
        resets: '2027-01-01',
        add_on_credits: { left: 1100, total: 1500 },
      },
    })
    expect(usage).toMatchObject({ used: 1234, limit: 0, noLimit: true })
    renderWithProviders(<KiroAccountModal open onClose={vi.fn()} usage={usage} />)

    const pool = await screen.findByTestId('kiro-credits-shared-pool')
    expect(within(pool).getByText('1,234')).toBeInTheDocument()
    expect(within(pool).getByText(i18nT('components.kiroAccountModal.shared_pool_note'))).toBeInTheDocument()
    expect(screen.queryByRole('progressbar')).not.toBeInTheDocument()
    expect(within(screen.getByTestId('kiro-credits-add-on')).getByText(
      i18nT('components.kiroAccountModal.additional_credits_value', { left: '1,100', total: '1,500' }),
    )).toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('shows the organization pool beside the credits the user used', async () => {
    const usage = parseKiroUsagePayload({
      usage: { credits_used: 12, credits_no_limit: true, credit_pool: { used: 90000, total: 100200 } },
    })
    expect(usage).toMatchObject({ used: 12, noLimit: true, creditPool: { used: 90000, total: 100200 } })
    renderWithProviders(<KiroAccountModal open onClose={vi.fn()} usage={usage} />)

    expect(within(await screen.findByTestId('kiro-credits-shared-pool')).getByText('12')).toBeInTheDocument()
    const org = screen.getByTestId('kiro-credits-organization-pool')
    expect(within(org).getByText(
      i18nT('components.kiroAccountModal.organization_pool_value', { used: '90,000', total: '100,200' }),
    )).toBeInTheDocument()
    expect(within(org).getByRole('progressbar')).toHaveAttribute('aria-valuenow', '90000')
  })

  it('shows the organization pool used amount alone when it has no limit', async () => {
    const usage = parseKiroUsagePayload({
      usage: { credits_used: 12, credits_no_limit: true, credit_pool: { used: 900 } },
    })
    renderWithProviders(<KiroAccountModal open onClose={vi.fn()} usage={usage} />)
    const org = await screen.findByTestId('kiro-credits-organization-pool')
    expect(within(org).getByText(
      i18nT('components.kiroAccountModal.organization_pool_used', { used: '900' }),
    )).toBeInTheDocument()
    expect(within(org).queryByRole('progressbar')).not.toBeInTheDocument()
  })

  it('keeps a purchased-credit sum above one billion', () => {
    const usage = parseKiroUsagePayload({
      usage: { credits_used: 1, credits_no_limit: true, add_on_credits: { left: 1_020_000_000, total: 1_020_000_000 } },
    })
    expect((usage as KiroCreditUsage).addOnCredits).toEqual({ left: 1_020_000_000, total: 1_020_000_000 })
  })

  it('keeps a shared-pool used amount under one credit', () => {
    const usage = parseKiroUsagePayload({ usage: { credits_used: 0.4, credits_no_limit: true } })
    expect(usage).toMatchObject({ used: 0.4, noLimit: true })
  })

  it('drops a malformed organization pool', () => {
    const usage = parseKiroUsagePayload({
      usage: { credits_used: 5, credits_no_limit: true, credit_pool: { used: -1, total: 10 } },
    })
    expect((usage as KiroCreditUsage).creditPool).toBeUndefined()
  })

  it('drops a malformed purchased-credit sum and keeps the shared-pool reading', () => {
    const usage = parseKiroUsagePayload({
      usage: {
        credits_used: 5,
        credits_no_limit: true,
        add_on_credits: { left: -1, total: 0 },
      },
    })
    expect(usage).toMatchObject({ used: 5, noLimit: true })
    expect((usage as KiroCreditUsage).addOnCredits).toBeUndefined()
  })

  it('renders independent identity and usage failure states', async () => {
    renderWithProviders(<KiroAccountModal open onClose={vi.fn()} usage="none" />)

    expect(await screen.findByText('Account details unavailable')).toBeInTheDocument()
    // `none` names the absence of a reading; only `failed` reports a read that failed.
    expect(screen.getByText('No balance reading is available for this account yet.')).toBeInTheDocument()
    expect(screen.queryByText('Could not read your balance.')).not.toBeInTheDocument()
  })

  it('states the failure instead of spinning when the fetch failed cold', async () => {
    // 'failed' and null are both "no reading", but only null still has a fetch
    // outstanding. Spinning on 'failed' would repeat, one level down, the defect
    // the top-bar pill was fixed for: the drill-in must not claim it is checking.
    renderWithProviders(<KiroAccountModal open onClose={vi.fn()} usage="failed" />)

    expect(await screen.findByText('Account details unavailable')).toBeInTheDocument()
    expect(screen.getByText('Could not read your balance.')).toBeInTheDocument()
    expect(screen.queryByText('Checking account…')).not.toBeInTheDocument()
    expect(screen.queryByLabelText('Checking credit usage')).not.toBeInTheDocument()
  })

  it('renders a cold failure through ErrorNotice with the agent hand-off, Refresh under it', async () => {
    // 'failed' is a failure to recover from, not a configuration the account is
    // in, so it takes the shared error surface. The hand-off opens the chat this
    // modal sits over, so the modal closes with it; Refresh stays as the retry.
    const onClose = vi.fn()
    renderWithProviders(<KiroAccountModal open onClose={onClose} usage="failed" />)

    const dialog = await screen.findByRole('dialog', { name: 'Kiro Account' })
    const alert = within(dialog).getByRole('status')
    expect(alert).toHaveTextContent('Could not read your balance.')
    expect(within(dialog).getByRole('button', { name: /^Refresh$/ })).toBeEnabled()
    const handoff = within(dialog).getByRole('button', { name: /Ask the agent/i })
    fireEvent.click(handoff)
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1))
  })

  it('keeps spinning only while the reading is genuinely still in flight', async () => {
    renderWithProviders(<KiroAccountModal open onClose={vi.fn()} usage={null} />)

    expect(await screen.findByText('Checking account…')).toBeInTheDocument()
    expect(screen.queryByText('Account details unavailable')).not.toBeInTheDocument()
  })

  it('tells the user to sign in again and offers no Refresh for it', async () => {
    // 'signin-required' is terminal until the user re-authenticates. The /usage
    // read needs the same sign-in, so a Refresh here could only fail again.
    onKiroCliHarness()
    renderWithProviders(<KiroAccountModal open onClose={vi.fn()} usage="signin-required" />)

    expect(await screen.findByText(/Sign in to Kiro again/)).toBeInTheDocument()
    expect(screen.queryByText(/usage_text_scrape_enabled/)).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /^Refresh$/ })).not.toBeInTheDocument()
    expect(screen.queryByText('Could not read your balance.')).not.toBeInTheDocument()
    expect(screen.queryByText('Checking account…')).not.toBeInTheDocument()
    expect(screen.queryByLabelText('Checking credit usage')).not.toBeInTheDocument()
  })

  it('offers the agent hand-off on an expired sign-in and closes the modal with it', async () => {
    // An expired sign-in is the one unreadable state the user can act on, so it
    // renders through the shared ErrorNotice rather than a hand-written notice
    // (AUTOSDE errors-use-error-notice). The hand-off opens the chat this modal
    // sits over, so the modal must close with it: a hand-off the user cannot see
    // reads as a dead button.
    onKiroCliHarness()
    const onClose = vi.fn()
    renderWithProviders(
      <KiroAccountModal open onClose={onClose} usage="signin-required" />,
    )

    const handoff = await screen.findByRole('button', { name: /Ask the agent/i })
    expect(onClose).not.toHaveBeenCalled()

    fireEvent.click(handoff)

    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1))
  })

  it('leaves the hand-off off the state that reports a configuration, not a failure', async () => {
    // An account-only sign-in (a provider named, no user) describes how the
    // account is set up; there is no error for the agent to act on, so it keeps
    // the passive notice. This pins the split — a blanket migration would put a
    // recovery button next to a line that needs no recovery.
    const usage = { accountOnly: true, accountType: 'ExternalIdP' } as const
    renderWithProviders(<KiroAccountModal open onClose={vi.fn()} usage={usage} />)

    expect(
      screen.queryByRole('button', { name: /Ask the agent/i }),
    ).not.toBeInTheDocument()
  })

  it('calls onClose from the accessible close control', async () => {
    const onClose = vi.fn()
    renderWithProviders(
      <KiroAccountModal open onClose={onClose} usage={BASE_USAGE} />,
    )

    fireEvent.click(screen.getByRole('button', { name: 'Close' }))
    await waitFor(() => expect(onClose).toHaveBeenCalledOnce())
  })

  it('exposes a named modal dialog without an explicit ariaLabel', async () => {
    renderWithProviders(
      <KiroAccountModal open onClose={vi.fn()} usage={BASE_USAGE} />,
    )

    // The name comes from the rendered title (icon + text) via Modal's
    // aria-labelledby default, so it cannot fall out of sync with the header.
    const dialog = await screen.findByRole('dialog', { name: 'Kiro Account' })
    expect(dialog).toHaveAttribute('aria-modal', 'true')
  })
})

/**
 * Mirrors App.tsx: the modal's `usage` prop is derived from the `['kiro-usage']`
 * query, and the Refresh button writes its result into that same query. So a
 * successful click must re-render the meter through the prop, not through
 * component-local state — this harness is what makes that path testable.
 */
function QueryFedModal({ initial, onClose = vi.fn() }: { initial: KiroAccountUsage; onClose?: () => void }) {
  const qc = useQueryClient()
  const { data } = useQuery<KiroUsageState>({
    queryKey: ['kiro-usage'],
    // The refetch an invalidation triggers must not undo the written value.
    queryFn: () => (qc.getQueryData<KiroUsageState>(['kiro-usage']) ?? null),
    initialData: initial === 'failed' ? null : initial,
  })
  // A 'failed' start seeds the query with null (nothing cached) and shows the
  // failed notice until a refresh writes a reading into the query.
  return <KiroAccountModal open onClose={onClose} usage={data ?? (initial === 'failed' ? 'failed' : null)} />
}

const REFUSAL = (status: number, body: string) =>
  Object.assign(new Error(`HTTP ${status}`), { status, body })

const REFRESH = { name: /^Refresh$/ }
const REFRESHING = { name: 'Refreshing…' }

describe('KiroAccountModal refresh', () => {
  // The refresh-outcome tests start from the passive 'none' state: 'failed'
  // renders its own ErrorNotice, which would shadow the refresh's notice.
  beforeEach(() => {
    refreshMock.mockReset()
  })

  // A refresh out of a failed read that comes back account_unproven adds no
  // outcome notice of its own: the state it lands in carries its notice.
  it('adds no outcome notice when a refresh returns account_unproven', async () => {
    const payload = { available: false, reason: 'account_unproven', account_type: 'ExternalIdP' }
    refreshMock.mockResolvedValue({ usage: payload })
    renderWithProviders(<KiroAccountModal open onClose={vi.fn()} usage="failed" />)
    const dialog = await screen.findByRole('dialog', { name: 'Kiro Account' })
    fireEvent.click(within(dialog).getByRole('button', REFRESH))
    await waitFor(() => expect(refreshMock).toHaveBeenCalledTimes(1))
    expect(await within(dialog).findByRole('button', REFRESH)).toBeEnabled()
    expect(within(dialog).getAllByRole('status')).toHaveLength(1)
  })

  it('reports an unreadable gateway config through ErrorNotice and retries the config read', async () => {
    // The top bar could not learn which harness runs, so nothing about the
    // balance is established. The failure takes the shared error surface with
    // its hand-off, and Refresh under it re-asks for BOTH the config and the
    // balance; opening on this state already re-asks for the config once.
    refreshMock.mockResolvedValue({ usage: { available: false } })
    const onClose = vi.fn()
    // Mounted closed first so the spy is in place before the content (and its
    // opening re-ask) mounts: Modal renders its children only while open.
    const { queryClient, rerender } = renderWithProviders(
      <KiroAccountModal open={false} onClose={onClose} usage="config-unreadable" />,
    )
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    rerender(<KiroAccountModal open onClose={onClose} usage="config-unreadable" />)
    await waitFor(() => expect(invalidate).toHaveBeenCalledWith({ queryKey: ['kirocrewConfig'] }))
    const dialog = screen.getByRole('dialog', { name: 'Kiro Account' })
    const alert = within(dialog).getByRole('status')
    expect(alert).toHaveTextContent('Could not load settings. Press Refresh to try again.')
    expect(within(alert).getByRole('button', { name: /Ask the agent/i })).toBeInTheDocument()
    expect(within(dialog).queryByRole('progressbar')).not.toBeInTheDocument()

    invalidate.mockClear()
    fireEvent.click(within(dialog).getByRole('button', REFRESH))
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ['kirocrewConfig'] })
    await waitFor(() => expect(refreshMock).toHaveBeenCalledTimes(1))

    // The hand-off opens the chat under this overlay, so it closes the modal.
    fireEvent.click(within(alert).getByRole('button', { name: /Ask the agent/i }))
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1))
  })

  it('offers Refresh under the no-reading notice and beside a live reading, nowhere else', () => {
    // The two no-reading states a refresh can fill: primary action under the
    // notice, each state with its own sentence.
    for (const [usage, notice] of [['failed', 'Could not read your balance.'], ['none', 'No balance reading is available for this account yet.']] as const) {
      const { unmount } = renderWithProviders(<KiroAccountModal open onClose={vi.fn()} usage={usage} />)
      expect(screen.getByText(notice)).toBeInTheDocument()
      expect(screen.getByRole('button', REFRESH)).toBeEnabled()
      unmount()
    }
    // A live reading keeps a compact Refresh beside the meter.
    {
      const { unmount } = renderWithProviders(<KiroAccountModal open onClose={vi.fn()} usage={BASE_USAGE} />)
      expect(screen.getByRole('progressbar')).toBeInTheDocument()
      expect(screen.getByRole('button', REFRESH)).toBeEnabled()
      unmount()
    }
    // An expired sign-in would fail again; a loading cache has nothing to
    // refresh yet.
    for (const usage of ['signin-required', null] as const) {
      const { unmount } = renderWithProviders(<KiroAccountModal open onClose={vi.fn()} usage={usage} />)
      expect(screen.queryByRole('button', REFRESH)).not.toBeInTheDocument()
      unmount()
    }
  })

  it('uses the one verb and no cost words anywhere in the modal', () => {
    for (const usage of ['failed', BASE_USAGE] as const) {
      const { unmount } = renderWithProviders(<KiroAccountModal open onClose={vi.fn()} usage={usage} />)
      const dialog = screen.getByRole('dialog', { name: 'Kiro Account' })
      expect(within(dialog).getAllByRole('button', REFRESH)).toHaveLength(1)
      expect(dialog.textContent).not.toMatch(/credits?\)|spend|spent|Check balance|only the person/i)
      unmount()
    }
  })

  it('disables the button and says it is refreshing while the POST is in flight', async () => {
    let settle: (v: { usage: Record<string, unknown> }) => void = () => {}
    refreshMock.mockImplementation(() => new Promise(resolve => { settle = resolve }))
    renderWithProviders(<QueryFedModal initial="failed" />)

    fireEvent.click(screen.getByRole('button', REFRESH))

    const pending = await screen.findByRole('button', REFRESHING)
    expect(pending).toBeDisabled()
    expect(pending).toHaveAttribute('aria-busy', 'true')
    expect(refreshMock).toHaveBeenCalledTimes(1)
    // A second click while pending cannot reach the mutation: the button is
    // disabled, so one click storm is one refresh.
    fireEvent.click(pending)
    expect(refreshMock).toHaveBeenCalledTimes(1)

    settle({ usage: { credits_plan: 1000, credits_used: 41 } })
    await screen.findByRole('progressbar', { name: 'Kiro credit usage' })
  })

  // #23655: the label swap resized the button while `transition-all` animated
  // it, which left a second, stale button painted over it on mobile WebKit. The
  // residue came from animating the resize, not from the resize -- so only
  // colors transition, and the button is free to be the width of the label it
  // shows. #25265 froze the width instead, by holding both labels in one grid
  // cell; that padded the idle button out to "Refreshing…" in every locale and
  // left dead space after "Refresh", so the width change is taken deliberately
  // and the slack is what this pins against.
  it('swaps the single label it carries, with only colors transitioning (#23655)', async () => {
    let settle: (v: { usage: Record<string, unknown> }) => void = () => {}
    refreshMock.mockImplementation(() => new Promise(resolve => { settle = resolve }))
    renderWithProviders(<QueryFedModal initial={{ ...BASE_USAGE }} />)
    const dialog = await screen.findByRole('dialog', { name: 'Kiro Account' })
    const idleLabel = i18nT('components.kiroAccountModal.refresh_balance')
    const pendingLabel = i18nT('components.kiroAccountModal.refreshing_balance')
    // Exactly one label is in the button, so its width is that label's own and
    // carries no room reserved for the other. The name is that same text, which
    // rules out an `aria-label` carrying a state the button does not show.
    const expectOneLabel = (button: HTMLElement, shown: string) => {
      expect(button.className).not.toMatch(/\btransition-all\b/)
      expect(button.className).toMatch(/\btransition-colors\b/)
      expect(button.textContent).toBe(shown)
      expect(button).toHaveAccessibleName(shown)
    }

    const idle = within(dialog).getByRole('button', REFRESH)
    expectOneLabel(idle, idleLabel)
    fireEvent.click(idle)
    const pending = await within(dialog).findByRole('button', REFRESHING)
    expect(pending).toBe(idle)
    expectOneLabel(pending, pendingLabel)

    settle({ usage: { credits_plan: 1000, credits_used: 41 } })
    const settled = await within(dialog).findByRole('button', REFRESH)
    expectOneLabel(settled, idleLabel)
  })

  it('renders the meter from the refreshed payload and keeps Refresh beside it', async () => {
    refreshMock.mockResolvedValue({
      usage: { credits_plan: 2000, credits_used: 636, plan: 'KIRO PRO+', resets: '2026-08-01' },
    })
    const { queryClient } = renderWithProviders(<QueryFedModal initial="failed" />)

    fireEvent.click(screen.getByRole('button', REFRESH))

    const progress = await screen.findByRole('progressbar', { name: 'Kiro credit usage' })
    expect(progress).toHaveAttribute('aria-valuenow', '636')
    expect(progress).toHaveAttribute('aria-valuemax', '2000')
    expect(screen.getByText('KIRO PRO+')).toBeInTheDocument()
    // The notice is gone; the compact Refresh and the check time take its place.
    expect(screen.queryByText('Could not read your balance.')).not.toBeInTheDocument()
    expect(screen.getByText(/Checked at/)).toBeInTheDocument()
    expect(screen.getByRole('button', REFRESH)).toBeEnabled()
    // The pill's query holds the same reading, so the top bar updates too.
    const cached = queryClient.getQueryData<KiroUsageState>(['kiro-usage'])
    expect(cached).toMatchObject({ used: 636, limit: 2000 })
  })

  it('states a stale reading as a fact, with Refresh beside it', () => {
    renderWithProviders(<KiroAccountModal open onClose={vi.fn()} usage={{ ...BASE_USAGE, stale: true }} />)
    expect(
      screen.getByText('Showing an earlier reading; the latest refresh did not return one.'),
    ).toBeInTheDocument()
    expect(screen.queryByText(/may be/)).not.toBeInTheDocument()
    expect(screen.getByRole('button', REFRESH)).toBeEnabled()
  })

  it('reports a 409 through the error surface with the hand-off, holds Refresh, and re-reads the query once it settles', async () => {
    // The gateway is already refreshing. The refusal is surfaced like every
    // other refresh outcome -- an ErrorNotice with the agent hand-off -- and
    // the modal re-reads the pill's query once after the other refresh has had
    // time to finish, so its result shows without another press.
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      refreshMock.mockRejectedValue(REFUSAL(409, '{"code":"refresh_in_flight"}'))
      const onClose = vi.fn()
      const { queryClient } = renderWithProviders(<QueryFedModal initial="none" onClose={onClose} />)
      const invalidate = vi.spyOn(queryClient, 'invalidateQueries')

      fireEvent.click(screen.getByRole('button', REFRESH))

      const dialog = await screen.findByRole('dialog', { name: 'Kiro Account' })
      const alert = await within(dialog).findByRole('alert')
      expect(alert).toHaveTextContent('A refresh is already running.')
      expect(within(dialog).queryByRole('status')).not.toBeInTheDocument()
      expect(within(alert).getByRole('button', { name: /Ask the agent/i })).toBeInTheDocument()
      // Refresh is held while the notice shows: pressing it would only get the
      // same 409 again. Held, not pending -- the other refresh is the one running.
      const refreshButton = screen.getByRole('button', REFRESH)
      expect(refreshButton).toBeDisabled()
      expect(refreshButton).not.toHaveAttribute('aria-busy')
      fireEvent.click(refreshButton)
      expect(refreshMock).toHaveBeenCalledTimes(1)

      // The click retries the forecast's Usage report; the pill's reading is
      // not re-read until the other refresh has had time to finish.
      expect(invalidate).not.toHaveBeenCalledWith({ queryKey: ['kiro-usage'] })
      await act(async () => { await vi.advanceTimersByTimeAsync(3100) })
      expect(invalidate).toHaveBeenCalledWith({ queryKey: ['kiro-usage'] })
      // The re-read has landed: the notice has done its job and Refresh is offered again.
      await waitFor(() => expect(within(dialog).queryByRole('alert')).not.toBeInTheDocument())
      expect(screen.getByRole('button', REFRESH)).toBeEnabled()
      expect(onClose).not.toHaveBeenCalled()
    } finally {
      vi.useRealTimers()
    }
  })

  it('closes the modal from the 409 notice\'s hand-off', async () => {
    refreshMock.mockRejectedValue(REFUSAL(409, '{"code":"refresh_in_flight"}'))
    const onClose = vi.fn()
    renderWithProviders(<QueryFedModal initial="none" onClose={onClose} />)
    fireEvent.click(screen.getByRole('button', REFRESH))
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('A refresh is already running.')
    // The hand-off opens the chat under this overlay, so it closes the modal.
    fireEvent.click(within(alert).getByRole('button', { name: /Ask the agent/i }))
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1))
  })

  it('does not stamp a refresh that returned the earlier reading as checked now', async () => {
    // The gateway answered with its dimmed prior reading: nothing new was
    // fetched. The meter renders it (dimmed), but "Checked at" would claim a
    // freshness the numbers do not have, so the outcome is reported instead.
    refreshMock.mockResolvedValue({
      usage: { credits_plan: 2000, credits_used: 636, stale: true },
    })
    const onClose = vi.fn()
    renderWithProviders(<QueryFedModal initial="none" onClose={onClose} />)

    fireEvent.click(screen.getByRole('button', REFRESH))

    const dialog = await screen.findByRole('dialog', { name: 'Kiro Account' })
    // Surfaced as an error: the refresh the user asked for fetched nothing new,
    // so it takes the shared error surface with its hand-off, not a status line.
    const alert = await within(dialog).findByRole('alert')
    expect(alert).toHaveTextContent('The refresh did not return a new reading. Showing the earlier one.')
    expect(within(dialog).queryByRole('status')).not.toBeInTheDocument()
    expect(within(dialog).getByRole('progressbar')).toHaveAttribute('aria-valuenow', '636')
    expect(within(dialog).queryByText(/Checked at/)).not.toBeInTheDocument()
    // One statement of the fact: the gray stale line yields to the notice that
    // says the same thing, instead of both rendering under the same meter.
    expect(within(dialog).queryByText(/Showing an earlier reading; the latest refresh/)).not.toBeInTheDocument()
    expect(within(dialog).getAllByText(/earlier/)).toHaveLength(1)
    // Not a hold: the user may press again at once.
    expect(within(dialog).getByRole('button', REFRESH)).toBeEnabled()
    // The hand-off opens the chat under this overlay, so it closes the modal.
    fireEvent.click(within(dialog).getByRole('button', { name: /Ask the agent/i }))
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1))
  })

  it('reports any other failure plainly, as nothing more than a failed refresh', async () => {
    refreshMock.mockRejectedValue(REFUSAL(500, 'boom'))
    renderWithProviders(<QueryFedModal initial="none" />)
    fireEvent.click(screen.getByRole('button', REFRESH))
    // The one failure sentence: a refresh that failed leaves the user where
    // "could not read your balance" already had them.
    const alert = (await screen.findByText('Could not read your balance.')).closest('[role="alert"]')
    expect(alert).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Ask the agent/i })).toBeInTheDocument()
    expect(screen.queryByRole('progressbar')).not.toBeInTheDocument()
    // A plain failure is not a hold: the user can try again at once.
    expect(screen.getByRole('button', REFRESH)).toBeEnabled()
  })

  it('keeps an active pause and Turn off when a refresh returns no reading', async () => {
    const reset = 4_102_444_800
    const pause = { enabled: true, percent: 85, paused_until: reset, window: '5-hour limit' } as const
    const initial = parseKiroUsagePayload({
      usage: { windows: [{ name: '5-hour limit', percent: 92, resets_at: reset }], email: 'owner@example.com' },
      usage_pause: pause,
    }) as KiroAccountUsage
    refreshMock.mockResolvedValue({ usage: { available: false }, usage_pause: pause })
    const { queryClient } = renderWithProviders(<QueryFedModal initial={initial} />)

    fireEvent.click(screen.getByRole('button', REFRESH))

    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('Could not read your balance.')
    expect(queryClient.getQueryData(['kiro-usage'])).toMatchObject({
      usagePauseState: true,
      state: 'none',
      usagePause: { enabled: true, percent: 85, pausedUntil: reset * 1000, window: '5-hour limit' },
    })
    expect(screen.getByLabelText('Pause agent work at')).toHaveValue(85)
    expect(screen.getByTestId('kiro-usage-pause-off')).toHaveTextContent('Turn off')
    expect(screen.getByTestId('kiro-usage-pause-status')).toHaveTextContent(/5-hour limit reached 85%/)
    expect(screen.queryByRole('progressbar')).not.toBeInTheDocument()
  })

  it('replaces the standing failure notice with the refresh outcome instead of stacking them', async () => {
    // The `failed` state already says "could not read"; a refresh that fails
    // too must not add a second banner under it. One alert, one hand-off --
    // the fact is stated once, in the one sentence both share.
    refreshMock.mockRejectedValue(REFUSAL(500, 'boom'))
    renderWithProviders(<QueryFedModal initial="failed" />)
    const dialog = await screen.findByRole('dialog', { name: 'Kiro Account' })
    expect(within(dialog).getByRole('status')).toHaveTextContent('Could not read your balance.')

    fireEvent.click(within(dialog).getByRole('button', REFRESH))

    await waitFor(() => expect(refreshMock).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(within(dialog).queryByRole('button', REFRESHING)).not.toBeInTheDocument())
    const alerts = within(dialog).getAllByRole('alert')
    expect(alerts).toHaveLength(1)
    expect(alerts[0]).toHaveTextContent('Could not read your balance.')
    expect(within(dialog).getAllByText('Could not read your balance.')).toHaveLength(1)
    expect(within(dialog).getAllByRole('button', { name: /Ask the agent/i })).toHaveLength(1)
    // Refresh still sits under the (one) notice it can retry.
    expect(within(dialog).getByRole('button', REFRESH)).toBeEnabled()
  })

  it('replaces the standing failure notice with the 409 notice instead of stacking them', async () => {
    // The 409 is an outcome notice like the others: one alert at a time, so it
    // takes the standing "could not read" notice's place while it shows, and
    // Refresh under it is held.
    refreshMock.mockRejectedValue(REFUSAL(409, '{"code":"refresh_in_flight"}'))
    renderWithProviders(<QueryFedModal initial="failed" />)
    const dialog = await screen.findByRole('dialog', { name: 'Kiro Account' })
    expect(within(dialog).getByRole('status')).toHaveTextContent('Could not read your balance.')

    fireEvent.click(within(dialog).getByRole('button', REFRESH))

    await within(dialog).findByText('A refresh is already running.')
    const alerts = within(dialog).getAllByRole('alert')
    expect(alerts).toHaveLength(1)
    expect(alerts[0]).toHaveTextContent('A refresh is already running.')
    expect(within(dialog).queryByText('Could not read your balance.')).not.toBeInTheDocument()
    expect(within(dialog).getAllByRole('button', { name: /Ask the agent/i })).toHaveLength(1)
    expect(within(dialog).getByRole('button', REFRESH)).toBeDisabled()
  })

  it('explains a parked scrape from the skipped marker and writes its payload into the query', async () => {
    refreshMock.mockResolvedValue({ usage: { available: false }, skipped: 'scrape_parked', retry_after: 3600 })
    const { queryClient } = renderWithProviders(<QueryFedModal initial="none" />)

    fireEvent.click(screen.getByRole('button', REFRESH))

    const paused = await screen.findByText(
      'Balance checks are paused because recent ones failed. Try again in about 60 min.',
    )
    expect(paused.closest('[role="alert"]')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Ask the agent/i })).toBeInTheDocument()
    expect(queryClient.getQueryData(['kiro-usage'])).toBe('none')
    expect(screen.queryByRole('progressbar')).not.toBeInTheDocument()
    // Refresh is held while the notice says when to try again: pressing it
    // would only produce the same parked answer. Held, not pending.
    const refreshButton = screen.getByRole('button', REFRESH)
    expect(refreshButton).toBeDisabled()
    expect(refreshButton).not.toHaveAttribute('aria-busy')
    expect(screen.queryByRole('button', REFRESHING)).not.toBeInTheDocument()
  })

  it("drops the previous account's reading when a parked refresh comes back without one", async () => {
    // Account A's reading is on screen; the user switched accounts and the
    // scrape is parked, so the refresh answers the parked marker with an
    // unavailable payload. That payload must land in the pill's query NOW, not
    // after its next poll, so neither the modal nor the pill keeps showing A.
    refreshMock.mockResolvedValue({ usage: { available: false }, skipped: 'scrape_parked', retry_after: 3600 })
    const { queryClient } = renderWithProviders(<QueryFedModal initial={BASE_USAGE} />)
    expect(screen.getByText('owner@example.com')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', REFRESH))

    await waitFor(() => expect(queryClient.getQueryData(['kiro-usage'])).toBe('none'))
    await waitFor(() => expect(screen.queryByText('owner@example.com')).not.toBeInTheDocument())
    expect(screen.queryByRole('progressbar')).not.toBeInTheDocument()
    expect(screen.getByText(/Balance checks are paused because recent ones failed/)).toBeInTheDocument()
    expect(screen.getByRole('button', REFRESH)).toBeDisabled()
  })

  it('shows the no-limit notice, not a failure, when a refresh lands on a plan with no limit', async () => {
    refreshMock.mockResolvedValue({ usage: { available: false, reason: 'plan_without_limit' } })
    const { queryClient } = renderWithProviders(<QueryFedModal initial="none" />)

    fireEvent.click(screen.getByRole('button', REFRESH))

    expect(await screen.findByText(i18nT('components.kiroAccountModal.credit_usage_no_limit'))).toBeInTheDocument()
    expect(queryClient.getQueryData(['kiro-usage'])).toBe('no-limit')
    expect(screen.queryByText('Could not read your balance.')).not.toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('treats a refresh that produced no plan as a failure and writes that state into the query', async () => {
    refreshMock.mockResolvedValue({ usage: { available: false } })
    const { queryClient } = renderWithProviders(<QueryFedModal initial="none" />)

    fireEvent.click(screen.getByRole('button', REFRESH))

    const failed = await screen.findByText('Could not read your balance.')
    expect(failed.closest('[role="alert"]')).toBeInTheDocument()
    expect(queryClient.getQueryData(['kiro-usage'])).toBe('none')
  })

  it('puts the refresh outcome above Refresh in the no-reading state too, replacing the standing box', async () => {
    // Same shape as `failed`: the outcome notice takes the standing box's
    // place above the button, so the notice is in one position whichever
    // no-reading state the modal opened in.
    refreshMock.mockRejectedValue(REFUSAL(500, 'boom'))
    renderWithProviders(<QueryFedModal initial="none" />)
    const dialog = await screen.findByRole('dialog', { name: 'Kiro Account' })
    expect(within(dialog).getByText('No balance reading is available for this account yet.')).toBeInTheDocument()

    fireEvent.click(within(dialog).getByRole('button', REFRESH))

    const alert = await within(dialog).findByRole('alert')
    expect(alert).toHaveTextContent('Could not read your balance.')
    expect(within(dialog).queryByText('No balance reading is available for this account yet.')).not.toBeInTheDocument()
    const button = within(dialog).getByRole('button', REFRESH)
    expect(alert.compareDocumentPosition(button) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('drops the previous account\'s reading the moment a refresh comes back without one', async () => {
    // Account A's reading (email + balance) is on screen. The user switched
    // kiro-cli to an account with no live credential; the refresh answers
    // signin_required. The pill's query must hold that state NOW -- not after
    // its next poll -- so neither the modal nor the pill keeps showing A.
    refreshMock.mockResolvedValue({ usage: { available: false, reason: 'signin_required' } })
    onKiroCliHarness()
    const { queryClient } = renderWithProviders(<QueryFedModal initial={BASE_USAGE} />)
    expect(screen.getByText('owner@example.com')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', REFRESH))

    await waitFor(() => expect(queryClient.getQueryData(['kiro-usage'])).toBe('signin-required'))
    await waitFor(() => expect(screen.queryByText('owner@example.com')).not.toBeInTheDocument())
    expect(screen.queryByRole('progressbar')).not.toBeInTheDocument()
    expect(screen.getByText(/Sign in to Kiro again/)).toBeInTheDocument()
  })
})
