import { screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import KiroAccountModal from '../components/KiroAccountModal'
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
  { window: 'five_hour', percent: 42.5, resets_at: RESET },
  { window: 'weekly', percent: 18, resets_at: RESET + 86_400 },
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

  it('reads one bar per window and the pack beside the credits', () => {
    const state = parseKiroUsagePayload({ usage: { credits_plan: 100, credits_used: 1, windows: WINDOWS, pack: { percent: 3, resets_at: RESET } } })
    expect(state).toMatchObject({
      used: 1,
      limit: 100,
      windows: [
        { window: 'five_hour', percent: 42.5, resetsAt: RESET * 1000 },
        { window: 'weekly', percent: 18, resetsAt: (RESET + 86_400) * 1000 },
      ],
      pack: { percent: 3, resetsAt: RESET * 1000 },
    })
  })

  it('reads a windows-only payload as a reading of the windows', () => {
    const usage = { windows: WINDOWS, plan: 'KIRO PRO', email: 'owner@example.com' }
    expect(parseKiroUsagePayload({ usage })).toMatchObject({ used: 0, limit: 0, plan: 'KIRO PRO', email: 'owner@example.com', windows: [{}, {}] })
  })

  it('keeps a terminal state terminal even when it carries windows', () => {
    expect(parseKiroUsagePayload({ usage: { available: false, reason: 'api_key', windows: WINDOWS } })).toBe('api-key')
  })

  it('drops a malformed window, one of an unknown kind, and a pack with no window', () => {
    const state = parseKiroUsagePayload({
      usage: {
        credits_plan: 100,
        credits_used: 1,
        windows: [
          { window: 'five_hour', percent: Number.NaN },
          { window: 'daily', percent: 7 },
          { window: 'monthly', percent: 7, resets_at: -1 },
          null,
          { window: 'weekly', percent: 5_000 },
        ] as never,
      },
    })
    expect(state).toMatchObject({ windows: [{ window: 'monthly', percent: 7, resetsAt: undefined }] })
    expect((state as { windows: unknown[] }).windows).toHaveLength(1)
    const packOnly = parseKiroUsagePayload({ usage: { credits_plan: 100, credits_used: 1, pack: { percent: 3 } } })
    expect(packOnly).not.toHaveProperty('pack')
    expect(packOnly).not.toHaveProperty('windows')
  })
})

describe('usage windows: the pill and the popup', () => {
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

  it('keeps a shared-pool user\'s credits used beside the window shares', () => {
    pill({ credits_used: 12, credits_no_limit: true, windows: WINDOWS })
    expect(screen.getByTestId('kiro-usage-windows-pill')).toHaveTextContent('12 · 5h 43% · Wk 18%')
  })

  it('shows each window\'s share in the pill', () => {
    pill({ ...TODAY.plan, windows: WINDOWS })
    expect(screen.getByTestId('kiro-usage-windows-pill')).toHaveTextContent('5h 43% · Wk 18%')
  })

  it('draws one bar per window, then the pack, and keeps the credits in the popup', async () => {
    const usage = parseKiroUsagePayload({ usage: { ...TODAY.plan, windows: WINDOWS, pack: { percent: 3 } } })
    renderWithProviders(<KiroAccountModal open onClose={vi.fn()} usage={usage} />)
    expect(await screen.findByTestId('kiro-usage-window-five_hour')).toHaveTextContent('5-hour limit')
    expect(screen.getByTestId('kiro-usage-window-weekly')).toHaveTextContent('Weekly limit')
    expect(screen.getByTestId('kiro-usage-pack')).toHaveTextContent('Add-on pack')
    expect(screen.getByTestId('kiro-usage-window-five_hour')).toHaveTextContent('43% used')
    expect(screen.getByRole('progressbar', { name: '5-hour limit' })).toHaveAttribute('aria-valuenow', '42.5')
    expect(screen.getAllByText(/^Resets /)).toHaveLength(3)
    expect(screen.getByRole('progressbar', { name: 'Kiro credit usage' })).toBeInTheDocument()
  })

  it('draws only the bars for a windows-only reading', async () => {
    const usage = parseKiroUsagePayload({ usage: { windows: WINDOWS, email: 'owner@example.com' } })
    renderWithProviders(<KiroAccountModal open onClose={vi.fn()} usage={usage} />)
    expect(await screen.findByTestId('kiro-usage-windows')).toBeInTheDocument()
    expect(screen.queryByRole('progressbar', { name: 'Kiro credit usage' })).toBeNull()
    expect(screen.queryByText(/Remaining credit balance/)).toBeNull()
    expect(screen.queryByText(/Monthly Kiro credit usage/)).toBeNull()
  })

  it('draws no bars for today\'s answer', async () => {
    const usage = parseKiroUsagePayload({ usage: TODAY.plan })
    renderWithProviders(<KiroAccountModal open onClose={vi.fn()} usage={usage} />)
    expect(await screen.findByRole('progressbar', { name: 'Kiro credit usage' })).toBeInTheDocument()
    expect(screen.queryByTestId('kiro-usage-windows')).toBeNull()
  })
})
