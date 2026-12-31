import { screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import KiroAccountModal from '../components/KiroAccountModal'
import { fmtAmount, fmtWindowPercent, liveWindows, usageWindowsPillText } from '../components/KiroUsageWindows'
import { parseKiroUsagePayload } from '../api/kiroUsage'
import type { KiroUsagePayload } from '../api/client'
import { kiroUsageSegment } from '../shell/topbar/kiroUsageReadout'
import { renderWithProviders } from './helpers'

vi.mock('../api/client', async importOriginal => {
  const mod = await importOriginal<typeof import('../api/client')>()
  return {
    ...mod,
    api: {
      ...mod.api,
      sessionsUsageRefresh: vi.fn(),
      kiroUsage: vi.fn(async () => ({ sessions: { daily_history: [] }, billing: {} })),
      kirocrewConfig: vi.fn(async () => ({ agent: { acp_backend: 'kas' } })),
      kasLoginStatus: vi.fn(async () => ({ authenticated: true, provider: 'Google', identity: 'social' })),
      viewerOwnerOk: vi.fn(async () => true),
    },
  }
})

/** The usage answers a gateway publishes today: none carries `windows`. */
const TODAY: Record<string, KiroUsagePayload> = {
  plan: {
    credits_used: 636, credits_plan: 2_000, credits_overage: 0, resets: '2026-08-01',
    plan: 'KIRO PRO+', overage_rate: 0.04, cost_usd: 0, email: 'owner@example.com',
    bonus_credits: [{ name: 'Welcome bonus', used: 5, total: 500, days_left: 13 }],
  },
  stale: { credits_used: 10, credits_plan: 100, stale: true },
  noLimit: { available: false, reason: 'plan_without_limit', email: 'owner@example.com' },
  apiKey: { available: false, reason: 'api_key' },
  signin: { available: false, reason: 'signin_required', credential_rejected: true },
  unproven: { available: false, reason: 'account_unproven', account_type: 'ExternalIdp' },
  none: { available: false },
  warming: {},
}

const RESET = 1_797_400_000
const WINDOWS = [
  { name: 'Session', percent: 42.5, resets_at: RESET },
  { name: 'Weekly', percent: 18, resets_at: RESET + 86_400 },
]

/** Today's payloads parse to what they parsed to before windows existed. */
const TODAY_PARSED = {
  plan: {
    used: 636, limit: 2_000, overage: 0, resets: '2026-08-01', plan: 'KIRO PRO+', costUsd: 0, overageRate: 0.04,
    bonusCredits: [{ name: 'Welcome bonus', used: 5, total: 500, daysLeft: 13 }],
    stale: false, account: undefined, email: 'owner@example.com', accountType: undefined, startUrl: undefined, userId: undefined,
  },
  noLimit: 'no-limit',
  apiKey: 'api-key',
  signin: 'signin-rejected',
  unproven: { accountOnly: true, accountType: 'ExternalIdp' },
  none: 'none',
  warming: null,
} as const

describe('usage windows: parsing', () => {
  it.each(Object.entries(TODAY_PARSED))('parses today\'s %s payload as before', (name, want) => {
    const got = parseKiroUsagePayload({ usage: TODAY[name] })
    expect(got).toStrictEqual(want)
  })

  it('reads one bar per window, by its name, in the order sent', () => {
    const state = parseKiroUsagePayload({ usage: { windows: WINDOWS, plan: 'KIRO PRO', email: 'owner@example.com' } })
    expect(state).toMatchObject({
      used: 0,
      limit: 0,
      plan: 'KIRO PRO',
      email: 'owner@example.com',
      windows: [
        { name: 'Session', percent: 42.5, resetsAt: RESET * 1000 },
        { name: 'Weekly', percent: 18, resetsAt: (RESET + 86_400) * 1000 },
      ],
    })
    expect(state).not.toHaveProperty('pack')
  })

  it('reads a window with no reset as one that has not started', () => {
    const state = parseKiroUsagePayload({ usage: { windows: [{ name: 'Weekly', percent: 0 }] } })
    expect(state).toMatchObject({ windows: [{ name: 'Weekly', percent: 0, resetsAt: undefined }] })
  })

  it('keeps the bonuses, the add-on packs and money amounts of a windows reading', () => {
    const state = parseKiroUsagePayload({
      usage: {
        windows: WINDOWS,
        currency: 'USD',
        bonus_credits: [{ name: 'Welcome bonus', used: 5, total: 500, days_left: 13, used_amount: 1.5, limit_amount: 20 }],
        add_on_credits: { left: 40, total: 100, used_amount: 6, limit_amount: 10 },
      },
    })
    expect(state).toMatchObject({
      currency: 'USD',
      bonusCredits: [{ name: 'Welcome bonus', used: 5, total: 500, daysLeft: 13, usedAmount: 1.5, limitAmount: 20 }],
      addOnCredits: { left: 40, total: 100, usedAmount: 6, limitAmount: 10 },
    })
  })

  it('drops a currency that is not a three-letter code, and amounts that are not both sane', () => {
    const state = parseKiroUsagePayload({
      usage: {
        windows: WINDOWS,
        currency: 'dollars',
        bonus_credits: [{ name: 'Welcome bonus', used: 5, total: 500, used_amount: 1.5 }],
        add_on_credits: { left: 40, total: 100, used_amount: 6, limit_amount: 0 },
      },
    })
    expect(state).not.toHaveProperty('currency')
    const s = state as { bonusCredits: object[]; addOnCredits: object }
    expect(s.bonusCredits[0]).not.toHaveProperty('usedAmount')
    expect(s.addOnCredits).not.toHaveProperty('usedAmount')
  })

  it('keeps a terminal state terminal even when it carries windows', () => {
    expect(parseKiroUsagePayload({ usage: { available: false, reason: 'api_key', windows: WINDOWS } })).toBe('api-key')
  })

  it('drops a malformed window: no name, a long name, a bad share, or not an object', () => {
    const state = parseKiroUsagePayload({
      usage: {
        windows: [
          { name: 'Session', percent: Number.NaN },
          { percent: 7 },
          { name: '', percent: 7 },
          { name: 'x'.repeat(61), percent: 7 },
          { name: 'Monthly', percent: 7, resets_at: -1 },
          null,
          { name: 'Weekly', percent: 101 },
        ] as never,
      },
    })
    expect(state).toMatchObject({ windows: [{ name: 'Monthly', percent: 7, resetsAt: undefined }] })
    expect((state as { windows: unknown[] }).windows).toHaveLength(1)
  })

  it('reads at most five windows', () => {
    const windows = Array.from({ length: 7 }, (_, i) => ({ name: `W${i}`, percent: i }))
    const state = parseKiroUsagePayload({ usage: { windows } })
    expect((state as { windows: unknown[] }).windows).toHaveLength(5)
  })
})

describe('usage windows: the pill and the popup', () => {
  // The fixtures' resets are fixed instants: read them before they pass.
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime((RESET - 3_600) * 1000)
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  const pill = (usage: KiroUsagePayload) => {
    const state = parseKiroUsagePayload({ usage })
    return renderWithProviders(<>{kiroUsageSegment({ kiroUsageState: state, usageSegmentHidden: false, setKiroUsageOpen: vi.fn() }, 'seg', false)}</>)
  }

  it('shows the credit count for today\'s payload', () => {
    pill(TODAY.plan)
    expect(screen.getByText('/2.5K')).toBeInTheDocument()
    expect(screen.queryByTestId('kiro-usage-windows-pill')).toBeNull()
  })

  it.each([
    [0.03, '0.03'],
    [0.004, '0.004'],
    [0.5, '0.5'],
    [1234, '1.2K'],
  ])('shows a shared-pool user\'s %s credits used with no /limit', (used, text) => {
    pill({ credits_used: used, credits_no_limit: true })
    expect(screen.getByText(text)).toBeInTheDocument()
    expect(screen.queryByText(/^\//)).toBeNull()
  })

  it('shows the most-used window\'s name and share in the pill', () => {
    pill({ windows: WINDOWS })
    expect(screen.getByTestId('kiro-usage-windows-pill')).toHaveTextContent(/^Session 43%$/)
  })

  it('picks the most-used window wherever it is sent', () => {
    pill({ windows: [{ name: 'Session', percent: 10 }, { name: 'Weekly', percent: 80, resets_at: RESET }] })
    expect(screen.getByTestId('kiro-usage-windows-pill')).toHaveTextContent(/^Weekly 80%$/)
  })

  it('draws one bar per window, labelled by its name, with its reset', async () => {
    const usage = parseKiroUsagePayload({ usage: { windows: WINDOWS, email: 'owner@example.com' } })
    renderWithProviders(<KiroAccountModal open onClose={vi.fn()} usage={usage} />)
    await screen.findByTestId('kiro-usage-windows')
    const bars = screen.getAllByTestId('kiro-usage-window')
    expect(bars).toHaveLength(2)
    expect(bars[0]).toHaveTextContent('Session')
    expect(bars[0]).toHaveTextContent('43% used')
    expect(bars[1]).toHaveTextContent('Weekly')
    expect(screen.getByRole('progressbar', { name: 'Session' })).toHaveAttribute('aria-valuenow', '42.5')
    expect(screen.getAllByText(/^Resets /)).toHaveLength(2)
    expect(screen.queryByText('Starts with your next request')).toBeNull()
  })

  it('says a window with no reset starts with the next request', async () => {
    const usage = parseKiroUsagePayload({ usage: { windows: [{ name: 'Weekly', percent: 0 }] } })
    renderWithProviders(<KiroAccountModal open onClose={vi.fn()} usage={usage} />)
    const bar = await screen.findByTestId('kiro-usage-window')
    expect(bar).toHaveTextContent('Starts with your next request')
    expect(bar).not.toHaveTextContent(/Resets /)
  })

  it('draws no monthly credit numbers for a windows reading', async () => {
    const usage = parseKiroUsagePayload({ usage: { windows: WINDOWS, email: 'owner@example.com' } })
    renderWithProviders(<KiroAccountModal open onClose={vi.fn()} usage={usage} />)
    expect(await screen.findByTestId('kiro-usage-windows')).toBeInTheDocument()
    expect(screen.queryByRole('progressbar', { name: 'Kiro credit usage' })).toBeNull()
    expect(screen.queryByText(/Monthly Kiro credit usage/)).toBeNull()
  })

  it('shows the bonuses of a windows reading, in credits when no money is sent', async () => {
    const usage = parseKiroUsagePayload({
      usage: { windows: WINDOWS, bonus_credits: [{ name: 'Welcome bonus', used: 5, total: 500, days_left: 13 }] },
    })
    renderWithProviders(<KiroAccountModal open onClose={vi.fn()} usage={usage} />)
    expect(await screen.findByText('Welcome bonus')).toBeInTheDocument()
    expect(screen.getByText('Remaining credit balance: 495')).toBeInTheDocument()
    expect(screen.getByText('Used: 5 / 500')).toBeInTheDocument()
  })

  it('shows money amounts for bonuses and add-on packs when the service sends them', async () => {
    const usage = parseKiroUsagePayload({
      usage: {
        windows: WINDOWS,
        currency: 'USD',
        bonus_credits: [{ name: 'Welcome bonus', used: 5, total: 500, used_amount: 1.5, limit_amount: 20 }],
        add_on_credits: { left: 40, total: 100, used_amount: 6, limit_amount: 10 },
      },
    })
    renderWithProviders(<KiroAccountModal open onClose={vi.fn()} usage={usage} />)
    expect(await screen.findByText('Used: $1.50 / $20')).toBeInTheDocument()
    expect(screen.queryByText(/Remaining credit balance/)).toBeNull()
    expect(screen.getByTestId('kiro-credits-add-on')).toHaveTextContent('Used: $6 / $10')
  })

  it('draws no bars for today\'s answer', async () => {
    const usage = parseKiroUsagePayload({ usage: TODAY.plan })
    renderWithProviders(<KiroAccountModal open onClose={vi.fn()} usage={usage} />)
    expect(await screen.findByRole('progressbar', { name: 'Kiro credit usage' })).toBeInTheDocument()
    expect(screen.queryByTestId('kiro-usage-windows')).toBeNull()
  })
})

describe('fmtAmount', () => {
  it('drops the decimals of a whole amount and keeps two otherwise', () => {
    expect(fmtAmount(20, 'USD')).toBe('$20')
    expect(fmtAmount(1.5, 'USD')).toBe('$1.50')
  })
})

describe('liveWindows', () => {
  const NOW = 1_797_400_000_000
  const windows = [
    { name: '5-hour limit', percent: 100, resetsAt: NOW - 1 },
    { name: 'Weekly limit', percent: 40, resetsAt: NOW + 3_600_000 },
  ]

  it('reads a window whose reset passed as not running', () => {
    expect(liveWindows(windows, NOW)).toEqual([
      { name: '5-hour limit', percent: 0 },
      windows[1],
    ])
  })

  it('moves the pill to the window still running', () => {
    expect(usageWindowsPillText(windows)).toMatch(/^5-hour limit /)
    expect(usageWindowsPillText(liveWindows(windows, NOW))).toMatch(/^Weekly limit /)
  })

  it('gives a tie to the earlier window', () => {
    expect(usageWindowsPillText([{ name: 'A', percent: 50 }, { name: 'B', percent: 50 }])).toMatch(/^A /)
  })
})

describe('fmtWindowPercent', () => {
  it('never shows a window short of its limit as 100%', () => {
    expect(fmtWindowPercent(99.9)).toBe('99%')
    expect(fmtWindowPercent(100)).toBe('100%')
    expect(fmtWindowPercent(42.5)).toBe('43%')
    expect(usageWindowsPillText([{ name: 'Weekly limit', percent: 99.9 }])).toBe('Weekly limit 99%')
  })
})
