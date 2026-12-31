import { screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import { api } from '../api/client'
import type { CronJob } from '../types'
import { createTestStore, renderWithProviders } from '../test/helpers'
import { addNotification } from '../store/notificationsSlice'
import type { Notification } from '../types'
import ScheduleDenyRules from './ScheduleDenyRules'

vi.mock('../api/client', () => ({
  api: { cronDenyRule: vi.fn(() => Promise.resolve({ ok: true, rules: [] })) },
}))

// The gateway's own refusal note for j1 and r1, as the bell holds it.
const withNote = () => {
  const store = createTestStore()
  store.dispatch(addNotification({
    ts: 'n1', title: 'Cron job nightly was refused', body: '', deny_job: 'j1',
    actions: [{ id: 'deny_review', label: 'Review in job', url: '/schedule?job=j1&denyRule=r1' }],
    i18n: { id: 'cron_deny_refused_offer', params: { rule: 'r1', command: 'cmd' } },
  } as unknown as Notification))
  return store
}

const job = (work: string): CronJob => ({ id: 'j1', name: 'nightly', deny_rule_allows: [], deny_rule_work: work } as unknown as CronJob)

describe('the deny offer in the job dialog', () => {
  it('sends the job version that was on screen when the dialog opened', async () => {
    renderWithProviders(<ScheduleDenyRules job={job('v1')} offerRule="r1" onDismissOffer={() => {}} onSaved={() => {}} />, { store: withNote() })
    await userEvent.click(screen.getByRole('button', { name: /^Allow once/ }))
    expect(api.cronDenyRule).toHaveBeenCalledWith('j1', 'once', 'r1', 'v1')
  })

  it('offers no allow once the job changed under the open dialog', () => {
    const { rerender } = renderWithProviders(<ScheduleDenyRules job={job('v1')} offerRule="r1" onDismissOffer={() => {}} onSaved={() => {}} />, { store: withNote() })
    rerender(<ScheduleDenyRules job={job('v2')} offerRule="r1" onDismissOffer={() => {}} onSaved={() => {}} />)
    expect(screen.getByTestId('schedule-deny-changed')).toBeTruthy()
    expect(screen.queryByRole('button', { name: /^Allow once/ })).toBeNull()
    expect(screen.queryByRole('button', { name: /^Always allow/ })).toBeNull()
  })

  it('says what a rule with no description or note refuses before offering it', () => {
    renderWithProviders(<ScheduleDenyRules job={job('v1')} offerRule="r1" onDismissOffer={() => {}} onSaved={() => {}} />, { store: withNote() })
    expect(screen.getByTestId('schedule-deny-about').textContent).toBe('This rule refuses any command that matches r1.')
  })

  it('offers nothing for a link with no refusal note behind it', () => {
    renderWithProviders(<ScheduleDenyRules job={job('v1')} offerRule="r1" onDismissOffer={() => {}} onSaved={() => {}} />)
    expect(screen.queryByTestId('schedule-deny-offer')).toBeNull()
  })
})
