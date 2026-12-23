import { screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { api, type KiroCreditUsage, type KiroUsagePayload } from '../api/client'
import { parseKiroUsagePayload } from '../api/kiroUsage'
import { extraCreditsInUse, limitOptions, nothingPays, unlistedPacks, windowToWaitFor } from '../api/kiroUsageLimit'
import KiroAccountModal from '../components/KiroAccountModal'
import { fmtResetTime } from '../components/KiroUsageWindows'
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

const NOW = new Date(2026, 11, 22, 10, 0).getTime()
const HOUR = 3_600
const at = (hours: number) => NOW / 1000 + hours * HOUR
const SPENT_5H = { name: '5-hour limit', percent: 100, resets_at: at(2) }
const SPENT_WEEK = { name: 'Weekly limit', percent: 100, resets_at: at(72) }
const WEEK = { name: 'Weekly limit', percent: 24, resets_at: at(72) }
/** What the gateway sends when no bonus or add-on credits can pay. */
const NOTHING_PAYS = { extra_credits: [] }
const ALLOWED = { can_upgrade: true, can_buy_add_ons: true }

const read = (usage: KiroUsagePayload) => parseKiroUsagePayload({ usage }) as KiroCreditUsage

beforeEach(() => {
  vi.resetAllMocks()
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(NOW)
})
afterEach(() => {
  vi.useRealTimers()
})

describe('windowToWaitFor', () => {
  it('names the spent window that resets last', () => {
    expect(windowToWaitFor(read({ windows: [SPENT_5H, SPENT_WEEK], ...NOTHING_PAYS }), NOW)?.name).toBe('Weekly limit')
    expect(windowToWaitFor(read({ windows: [SPENT_5H, WEEK], ...NOTHING_PAYS }), NOW)?.name).toBe('5-hour limit')
  })

  it('names none when nothing is spent, or once the reset has passed', () => {
    expect(windowToWaitFor(read({ windows: [WEEK], ...NOTHING_PAYS }), NOW)).toBeUndefined()
    expect(windowToWaitFor(read({ windows: [SPENT_5H], ...NOTHING_PAYS }), NOW + 3 * HOUR * 1000)).toBeUndefined()
  })

  it('names none while extra credits can pay, and the spent one from the moment they expire', () => {
    const windows = [SPENT_5H, WEEK]
    expect(windowToWaitFor(read({ windows, extra_credits: [{ kind: 'add_on' }] }), NOW)).toBeUndefined()
    const usage = read({ windows, extra_credits: [{ kind: 'bonus', until: at(1) }] })
    expect(windowToWaitFor(usage, at(1) * 1000 - 1)).toBeUndefined()
    expect(windowToWaitFor(usage, at(1) * 1000)?.name).toBe('5-hour limit')
  })

  it('takes the gateway\'s word over the rows, which leave out what they cannot name or fit', () => {
    const windows = [SPENT_5H, WEEK]
    const rows = { add_on_credits: { left: 1, total: 10 }, bonus_credits: [{ name: 'Bonus', used: 1, total: 10 }] }
    expect(windowToWaitFor(read({ windows, ...rows, ...NOTHING_PAYS }), NOW)?.name).toBe('5-hour limit')
    expect(windowToWaitFor(read({ windows, bonus_credits: [], extra_credits: [{ kind: 'bonus' }] }), NOW)).toBeUndefined()
  })
})

describe('nothingPays', () => {
  it('is not known, so not true, when the gateway does not say', () => {
    expect(nothingPays(read({ windows: [SPENT_5H] }), NOW)).toBe(false)
    expect(windowToWaitFor(read({ windows: [SPENT_5H] }), NOW)).toBeUndefined()
    expect(nothingPays(read({ windows: [SPENT_5H], ...NOTHING_PAYS }), NOW)).toBe(true)
  })
})

describe('extraCreditsInUse', () => {
  it('is the first kind the gateway names that has not expired', () => {
    const usage = read({ windows: [SPENT_5H], extra_credits: [{ kind: 'bonus', until: at(1) }, { kind: 'add_on', until: at(3) }] })
    expect(extraCreditsInUse(usage, NOW)).toBe('bonus')
    expect(extraCreditsInUse(usage, at(1) * 1000)).toBe('add_on')
    expect(extraCreditsInUse(usage, at(3) * 1000)).toBeUndefined()
    expect(extraCreditsInUse(read({ windows: [WEEK] }), NOW)).toBeUndefined()
  })

  it('drops a kind it does not know', () => {
    const extra_credits = [null, { kind: 'loan' }, { kind: 'add_on', until: 'soon' }] as never
    expect(read({ windows: [WEEK], extra_credits }).extraCredits).toEqual([{ kind: 'add_on' }])
  })
})

describe('the bonus rows of a reading', () => {
  it('keep a name as long as the gateway allows, emoji included', () => {
    const rows = (length: number) =>
      read({ windows: [WEEK], bonus_credits: [{ name: 'x'.repeat(length - 1) + '\u{1F381}', used: 0, total: 5 }] }).bonusCredits
    expect(rows(100)).toHaveLength(1)
    expect(rows(101)).toHaveLength(0)
  })
})

describe('limitOptions', () => {
  it.each(['BuilderId', 'SocialGoogle', 'SocialGithub'])('offers a personal account (%s) only what its plan allows', account_type => {
    expect(limitOptions(read({ windows: [WEEK], account_type }), true)).toEqual({ upgrade: false, buyAddOns: false })
    expect(limitOptions(read({ windows: [WEEK], can_upgrade: true, account_type }), true)).toEqual({ upgrade: true, buyAddOns: false })
    expect(limitOptions(read({ windows: [WEEK], ...ALLOWED, account_type }), true)).toEqual({ upgrade: true, buyAddOns: true })
  })

  it('offers nothing to a viewer who is not known to be the Crew\'s owner', () => {
    expect(limitOptions(read({ windows: [WEEK], ...ALLOWED, account_type: 'BuilderId' }), false)).toEqual({ upgrade: false, buyAddOns: false })
  })

  it.each(['IamIdentityCenter', 'ExternalIdp', 'ApiKey', 'SomethingNew', undefined])('offers nothing to an account not known to be personal (%s)', account_type => {
    expect(limitOptions(read({ windows: [WEEK], ...ALLOWED, account_type }), true)).toEqual({ upgrade: false, buyAddOns: false })
  })
})

describe('unlistedPacks', () => {
  const pack = { used: 10, total: 10 }

  it('is what the sum holds beyond the packs it lists', () => {
    expect(unlistedPacks({ left: 8, total: 60, packs: [pack, pack, pack, pack, pack] })).toEqual({ used: 2, total: 10 })
    expect(unlistedPacks({ left: 12.5, total: 30, packs: [{ used: 12, total: 10 }] })).toEqual({ used: 7.5, total: 20 })
  })

  it('is nothing when the packs add up to the sum, or none is listed', () => {
    expect(unlistedPacks({ left: 0.1, total: 0.3, packs: [{ used: 0.1, total: 0.1 }, { used: 0.1, total: 0.2 }] })).toBeUndefined()
    expect(unlistedPacks({ left: 0, total: 5, packs: [pack] })).toBeUndefined()
    expect(unlistedPacks({ left: 5, total: 10 })).toBeUndefined()
  })

  it('carries money only when the sum and every listed pack do', () => {
    const paid = { ...pack, usedAmount: 4, limitAmount: 4 }
    const sum = { left: 5, total: 30, usedAmount: 10, limitAmount: 12 }
    expect(unlistedPacks({ ...sum, packs: [paid] })).toEqual({ used: 15, total: 20, usedAmount: 6, limitAmount: 8 })
    expect(unlistedPacks({ ...sum, packs: [paid, pack] })).toEqual({ used: 5, total: 10 })
    expect(unlistedPacks({ left: 5, total: 30, packs: [paid] })).toEqual({ used: 15, total: 20 })
  })
})

describe('the add-on packs of a reading', () => {
  it('keeps at most five, and drops a malformed one', () => {
    const pack = { used: 1, total: 10, days_left: 5 }
    const add_on_credits = { left: 5, total: 10, packs: [{ used: 1, total: 0 }, null, ...Array.from({ length: 6 }, () => pack)] as never }
    expect(read({ windows: [WEEK], add_on_credits }).addOnCredits?.packs).toEqual(
      Array.from({ length: 3 }, () => ({ used: 1, total: 10, daysLeft: 5 })),
    )
  })
})

describe('fmtResetTime', () => {
  it('shows the time alone today, and the day with it later', () => {
    expect(fmtResetTime(at(2) * 1000)).not.toContain('Dec')
    expect(fmtResetTime(at(72) * 1000)).toContain('Dec 25')
  })

  it('never names a minute before the reset, over midnight too', () => {
    expect(fmtResetTime(at(2) * 1000 + 50_000)).toContain('12:01')
    const lateTonight = new Date(2026, 11, 22, 23, 59, 30).getTime()
    expect(fmtResetTime(lateTonight)).toBe(fmtResetTime(lateTonight + 30_000))
    expect(fmtResetTime(lateTonight)).toContain('Dec 23')
  })
})

describe('a reached limit in the account popup', () => {
  const open = (usage: KiroUsagePayload) =>
    renderWithProviders(<KiroAccountModal open onClose={vi.fn()} usage={read({ email: 'owner@example.com', account_type: 'BuilderId', ...NOTHING_PAYS, ...usage })} />)

  it('says which window, until when, and links to the plans and the additional credits', async () => {
    open({ windows: [SPENT_5H, WEEK], ...ALLOWED })
    const notice = await screen.findByTestId('kiro-usage-limit-reached')
    expect(notice).toHaveTextContent('5-hour limit reached. You can continue after 12:00')
    expect(await within(notice).findByRole('link', { name: /See plans on app.kiro.dev/ })).toHaveAttribute('href', 'https://app.kiro.dev/settings/account#upgrade')
    expect(within(notice).getByRole('link', { name: /See additional credits on app.kiro.dev/ })).toHaveAttribute('href', 'https://app.kiro.dev/settings/account')
    expect(screen.queryByText(/^Using /)).toBeNull()
    expect(screen.getByRole('progressbar', { name: '5-hour limit' }).firstElementChild).toHaveClass('bg-warn')
    expect(screen.getByRole('progressbar', { name: 'Weekly limit' }).firstElementChild).toHaveClass('bg-accent')
  })

  it('offers no link the plan does not allow', async () => {
    open({ windows: [SPENT_5H, WEEK] })
    expect(within(await screen.findByTestId('kiro-usage-limit-reached')).queryByRole('link')).toBeNull()
  })

  it.each([
    ['is a teammate', async () => false],
    ['could not be checked', async () => { throw new Error('HTTP 502') }],
  ])('says the wait and offers no link when the viewer %s: it would open their own Kiro account', async (_who, ownerOk) => {
    vi.mocked(api.viewerOwnerOk).mockImplementation(ownerOk)
    open({ windows: [SPENT_5H, WEEK], ...ALLOWED })
    const notice = await screen.findByTestId('kiro-usage-limit-reached')
    await waitFor(() => expect(api.viewerOwnerOk).toHaveBeenCalled())
    await vi.mocked(api.viewerOwnerOk).mock.results[0].value.catch(() => undefined)
    expect(notice).toHaveTextContent('5-hour limit reached. You can continue after 12:00')
    expect(within(notice).queryByRole('link')).toBeNull()
  })

  it('says what pays on the spent bar, and shows no notice, while add-on credits are left', async () => {
    open({ windows: [SPENT_5H, WEEK], extra_credits: [{ kind: 'add_on' }], ...ALLOWED })
    const [spent, running] = await screen.findAllByTestId('kiro-usage-window')
    expect(spent).toHaveTextContent('Using additional credits')
    expect(running).not.toHaveTextContent('Using')
    expect(screen.getByRole('progressbar', { name: '5-hour limit' }).firstElementChild).toHaveClass('bg-accent')
    expect(screen.queryByTestId('kiro-usage-limit-reached')).toBeNull()
  })

  it('draws a plain full bar and no notice when the gateway does not say what pays', async () => {
    open({ windows: [SPENT_5H, WEEK], extra_credits: undefined })
    expect((await screen.findByRole('progressbar', { name: '5-hour limit' })).firstElementChild).toHaveClass('bg-accent')
    expect(screen.queryByTestId('kiro-usage-limit-reached')).toBeNull()
  })

  it('says the wait on a page whose last extra credits have expired since the reading', async () => {
    open({ windows: [SPENT_5H, WEEK], extra_credits: [{ kind: 'bonus', until: at(-1) }] })
    expect(await screen.findByTestId('kiro-usage-limit-reached')).toHaveTextContent('5-hour limit reached.')
    expect(screen.getByRole('progressbar', { name: '5-hour limit' }).firstElementChild).toHaveClass('bg-warn')
    expect(screen.queryByText(/^Using /)).toBeNull()
  })

  it('shows what one pack has used only when the sum above does not already say it', async () => {
    const pack = { used: 150, total: 250 }
    const money = { used_amount: 6, limit_amount: 10 }
    const cases = [
      // The sum in credits, the pack in money: the pack adds the amounts.
      [{ left: 100, total: 250, packs: [{ ...pack, ...money }] }, 'Used: $6 / $10'],
      [{ left: 100, total: 250, packs: [{ ...pack, ...money, days_left: 9 }] }, 'Used: $6 / $10Days until expiration: 9'],
      // The same grant in the same unit: the pack adds only its days left, or nothing.
      [{ left: 100, total: 250, ...money, packs: [{ ...pack, ...money, days_left: 9 }] }, 'Days until expiration: 9'],
      [{ left: 100, total: 250, packs: [pack] }, null],
    ] as const
    for (const [add_on_credits, text] of cases) {
      const view = open({ windows: [WEEK], currency: 'USD', add_on_credits: add_on_credits as never })
      await screen.findByTestId('kiro-credits-add-on')
      const row = screen.queryByTestId('kiro-credits-add-on-packs')
      if (text === null) expect(row).toBeNull()
      else expect(row?.textContent).toBe(text)
      view.unmount()
    }
  })

  it('never cuts a long window or bonus name, which a phone could not read by hovering', async () => {
    const window = 'Weekly limit for the largest models on this plan'
    const bonus = 'Conference attendee bonus credits for new workshops'
    open({ windows: [{ ...WEEK, name: window }], bonus_credits: [{ name: bonus, used: 1, total: 5 }] })
    for (const name of [window, bonus]) expect(await screen.findByText(name)).not.toHaveClass('truncate')
  })

  it('lists the packs in the order the gateway sends, then what the sum holds beyond them', async () => {
    open({
      windows: [WEEK],
      add_on_credits: { left: 23, total: 40, packs: [{ used: 5, total: 20, days_left: 300 }, { used: 10, total: 10, days_left: 3 }] },
    })
    const rows = Array.from((await screen.findByTestId('kiro-credits-add-on-packs')).children, row => row.textContent)
    expect(rows).toEqual([
      'Used: 5 / 20Days until expiration: 300',
      'Used: 10 / 10Days until expiration: 3',
      'Used: 2 / 10Other additional credits',
    ])
  })
})
