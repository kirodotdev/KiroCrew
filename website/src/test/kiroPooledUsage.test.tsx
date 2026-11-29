import { screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import KiroAccountModal from '../components/KiroAccountModal'
import type { KiroCreditUsage } from '../api/client'
import { parseKiroUsagePayload } from '../api/kiroUsage'
import { kiroUsageSegment } from '../shell/topbar/kiroUsageReadout'
import { i18nT } from '../i18n/t'
import { renderWithProviders } from './helpers'

// A credit-sharing account: its own credits come from the organization's shared
// pool, with or without a personal limit an administrator set.

vi.mock('../api/client', async importOriginal => {
  const mod = await importOriginal<typeof import('../api/client')>()
  return {
    ...mod,
    api: {
      ...mod.api,
      sessionsUsageRefresh: vi.fn(),
      kiroUsage: vi.fn(async () => ({
        sessions: {
          total_sessions: 0,
          today: { sessions: 0, messages: 0, tool_calls: 0 },
          this_week: { sessions: 0, messages: 0, tool_calls: 0 },
          this_month: { sessions: 0, messages: 0, tool_calls: 0 },
          avg_msgs_per_session: 0,
          daily_history: [],
        },
        billing: {},
      })),
      kirocrewConfig: vi.fn(async () => ({ agent: { acp_backend: 'kas' } })),
      kasLoginStatus: vi.fn(async () => ({ authenticated: true, provider: 'Google', identity: 'social' })),
    },
  }
})

const NO_LIMIT = parseKiroUsagePayload({
  usage: { credits_used: 15.45, pooled: true, plan: 'KIRO CREDIT POOLING', resets: '2026-12-01' },
}) as KiroCreditUsage
const WITH_LIMIT = parseKiroUsagePayload({
  usage: { credits_used: 50, credits_plan: 200, pooled: true, plan: 'KIRO CREDIT POOLING', resets: '2026-12-01' },
}) as KiroCreditUsage

describe('pooled usage payload', () => {
  it('reads a pooled answer with no personal limit as a reading with no limit', () => {
    expect(NO_LIMIT).toMatchObject({ used: 15, limit: null, pooled: true, overage: 0, resets: '2026-12-01' })
  })

  it('reads a personal limit as the limit', () => {
    expect(WITH_LIMIT).toMatchObject({ used: 50, limit: 200, pooled: true })
  })

  it('keeps a used amount without a plan as no reading when it is not pooled', () => {
    expect(parseKiroUsagePayload({ usage: { credits_used: 15 } })).toBeNull()
  })

  it('marks an ordinary plan as not pooled', () => {
    expect(parseKiroUsagePayload({ usage: { credits_used: 5, credits_plan: 100 } })).toMatchObject({ pooled: false })
  })
})

describe('pooled credit pill', () => {
  const renderSegment = (usage: KiroCreditUsage) =>
    renderWithProviders(<>{kiroUsageSegment({ kiroUsageState: usage, usageSegmentHidden: false, setKiroUsageOpen: vi.fn() }, 'seg', false)}</>)

  it('shows only the credits used when no personal limit is set', () => {
    renderSegment(NO_LIMIT)
    const pill = screen.getByRole('button', { name: i18nT('app.kiro_pooled_credits_used') })
    expect(pill).toHaveTextContent('15')
    expect(pill.textContent).not.toContain('/')
  })

  it('shows credits used of the personal limit', () => {
    renderSegment(WITH_LIMIT)
    const pill = screen.getByRole('button', { name: i18nT('app.kiro_pooled_credits_of_limit') })
    expect(pill).toHaveTextContent('50/200')
  })
})

describe('pooled Kiro account panel', () => {
  it('shows credits used, the reset date and why there is no balance', async () => {
    renderWithProviders(<KiroAccountModal open onClose={vi.fn()} usage={NO_LIMIT} />)
    expect(await screen.findByTestId('kiro-credits-pooled-no-limit')).toBeInTheDocument()
    expect(screen.getByText('KIRO CREDIT POOLING')).toBeInTheDocument()
    expect(screen.getByText(i18nT('components.kiroAccountModal.pooled_used_this_cycle'))).toBeInTheDocument()
    expect(screen.getByText(i18nT('components.kiroAccountModal.pooled_no_limit'))).toBeInTheDocument()
    expect(screen.queryByRole('progressbar')).not.toBeInTheDocument()
    expect(screen.queryByText(i18nT('app.overage_used'))).not.toBeInTheDocument()
  })

  it('labels a personal limit as the user’s own and drops the overage details', async () => {
    renderWithProviders(<KiroAccountModal open onClose={vi.fn()} usage={WITH_LIMIT} />)
    expect(await screen.findByTestId('kiro-credits-pooled-limit')).toHaveTextContent(
      i18nT('components.kiroAccountModal.pooled_your_limit'),
    )
    expect(screen.getByRole('progressbar', { name: 'Kiro credit usage' })).toHaveAttribute('aria-valuemax', '200')
    expect(screen.getByText(i18nT('components.kiroAccountModal.pooled_with_limit'))).toBeInTheDocument()
    expect(screen.queryByText(i18nT('app.overage_used'))).not.toBeInTheDocument()
  })
})
