/**
 * Settings → Notifications → Sources → Bot notifications: the switch writes
 * `dashboard.note_feedback`, the rules are grouped by Bot (a gone Bot under its
 * slug), the empty list says how a rule is made, and Undo is available to the
 * machine owner or an admitted teammate outside a relayed pane.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'

const relay = vi.hoisted(() => ({ on: false }))
vi.mock('../lib/basePath', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../lib/basePath')>()),
  isRelayedPane: () => relay.on,
}))

const mockApi = vi.hoisted(() => ({
  kirocrewConfig: vi.fn(),
  patchConfig: vi.fn(),
  viewerOwnerOk: vi.fn(),
  viewerTeammateAdmitted: vi.fn(),
  notificationBotRules: vi.fn(),
  removeNotificationBotRule: vi.fn(),
}))
vi.mock('../api/client', () => ({ api: mockApi }))

import { renderWithProviders } from './helpers'
import { NoteFeedbackGateProbe, noteFeedbackGateSettled } from './noteFeedbackProbe'
import { LearnedRulesSection } from '../pages/settings/NotificationsLearnedRules'
import { i18nT } from '../i18n/t'

const RULE_ID = 'a'.repeat(32)
const rule = (over: Record<string, unknown>) => ({
  id: RULE_ID, bot: 'helper', name: 'Helper', source: 'system.monitor', rule: 'digest',
  since: '2026-12-16T10:00:00Z', from: ['a', 'b'], ...over,
})

let config: { dashboard: { note_feedback: boolean } }

function renderSection() {
  return renderWithProviders(<><LearnedRulesSection /><NoteFeedbackGateProbe /></>)
}

const toggle = () => screen.getByRole('switch', { name: i18nT('pages.settings.notificationsLearnedRules.toggle_label') })
const groupLabels = () => screen.getAllByTestId('learned-rules-group').map(g => g.firstElementChild?.textContent)

beforeEach(() => {
  relay.on = false
  vi.resetAllMocks()
  config = { dashboard: { note_feedback: false } }
  mockApi.kirocrewConfig.mockImplementation(async () => structuredClone(config))
  mockApi.patchConfig.mockImplementation(async (_path: string, value: boolean) => { config.dashboard.note_feedback = value; return {} })
  mockApi.viewerOwnerOk.mockResolvedValue(true)
  mockApi.viewerTeammateAdmitted.mockResolvedValue(false)
  mockApi.notificationBotRules.mockResolvedValue({ rules: [] })
  mockApi.removeNotificationBotRule.mockResolvedValue({ removed: true })
})

describe('the Learn when to ping switch', () => {
  it('writes dashboard.note_feedback and shows the saved value', async () => {
    renderSection()
    await waitFor(() => expect(toggle()).not.toBeDisabled())
    expect(toggle()).toHaveAttribute('aria-checked', 'false')
    await userEvent.click(toggle())
    await waitFor(() => expect(mockApi.patchConfig).toHaveBeenCalledWith('dashboard.note_feedback', true))
    await waitFor(() => expect(toggle()).toHaveAttribute('aria-checked', 'true'))
    expect((await noteFeedbackGateSettled()).dataset.on).toBe('true')
  })

  it('names its config key for the settings registry and its deep link', async () => {
    renderSection()
    await waitFor(() => expect(toggle()).not.toBeDisabled())
    expect(toggle().closest('[data-setting-key]')?.getAttribute('data-setting-key')).toBe('dashboard.note_feedback')
    await screen.findByTestId('learned-rules-empty')
  })
})

describe('the learned rules list', () => {
  it('groups the rules by Bot, a gone Bot under its slug', async () => {
    mockApi.notificationBotRules.mockResolvedValue({ rules: [
      rule({ bot: 'zed', name: 'Zed', source: 'system.member', rule: 'now' }),
      rule({ bot: 'helper', name: 'Helper', source: 'system.monitor', rule: 'digest' }),
      rule({ bot: 'helper', name: 'Helper', source: 'system.agent', rule: 'silent' }),
      rule({ bot: 'old-bot', name: '', source: 'system.monitor', rule: 'silent' }),
    ] })
    renderSection()
    await screen.findAllByTestId('learned-rules-group')
    expect(groupLabels()).toEqual(['Helper', 'old-bot', 'Zed'])
    const [helper, , zed] = screen.getAllByTestId('learned-rules-group')
    const helperRows = within(helper).getAllByTestId('learned-rule-row')
    expect(helperRows.map(r => r.textContent)).toEqual([
      expect.stringContaining('agent'),
      expect.stringContaining('monitor'),
    ])
    expect(helperRows[0]).toHaveTextContent(i18nT('pages.settings.notificationsLearnedRules.rule_silent'))
    expect(helperRows[1]).toHaveTextContent(i18nT('pages.settings.notificationsLearnedRules.rule_digest'))
    const [zedRow] = within(zed).getAllByTestId('learned-rule-row')
    expect(zedRow).toHaveTextContent(i18nT('pages.settings.notificationsPanel.channel_member'))
    expect(zedRow).toHaveTextContent(i18nT('pages.settings.notificationsLearnedRules.rule_now'))
  })

  it('says how a rule is made when there is none', async () => {
    renderSection()
    expect(await screen.findByTestId('learned-rules-empty')).toHaveTextContent(i18nT('pages.settings.notificationsLearnedRules.empty'))
  })

  it('reports a failed list read', async () => {
    mockApi.notificationBotRules.mockRejectedValue(new Error('offline'))
    renderSection()
    expect(await screen.findByTestId('learned-rules-load-error')).toHaveTextContent(i18nT('pages.settings.notificationsLearnedRules.load_failed'))
  })

  it('lets the owner undo a rule, which leaves the list', async () => {
    mockApi.notificationBotRules.mockResolvedValue({ rules: [rule({ rule: 'silent' })] })
    renderSection()
    const [row] = await screen.findAllByTestId('learned-rule-row')
    const undo = await within(row).findByRole('button', { name: i18nT('components.notifications.noteFeedback.undo') })
    mockApi.notificationBotRules.mockResolvedValue({ rules: [] })
    await userEvent.click(undo)
    await waitFor(() => expect(mockApi.removeNotificationBotRule).toHaveBeenCalledWith({ bot: 'helper', source: 'system.monitor', id: RULE_ID }))
    expect(await screen.findByTestId('learned-rules-empty')).toBeInTheDocument()
    await waitFor(() => expect(document.activeElement).toBe(screen.getByTestId('learned-rules-list')))
  })

  it('lets an admitted Shared Crew teammate Undo a rule', async () => {
    mockApi.viewerOwnerOk.mockResolvedValue(false)
    mockApi.viewerTeammateAdmitted.mockResolvedValue(true)
    mockApi.notificationBotRules.mockResolvedValue({ rules: [rule({})] })
    renderSection()
    const [row] = await screen.findAllByTestId('learned-rule-row')
    expect(await within(row).findByRole('button', { name: i18nT('components.notifications.noteFeedback.undo') })).toBeInTheDocument()
  })

  it('shows a viewer who is neither the owner nor an admitted teammate the rules with no Undo', async () => {
    mockApi.viewerOwnerOk.mockResolvedValue(false)
    mockApi.notificationBotRules.mockResolvedValue({ rules: [rule({})] })
    renderSection()
    const [row] = await screen.findAllByTestId('learned-rule-row')
    await noteFeedbackGateSettled()
    expect(within(row).queryByRole('button')).toBeNull()
  })

  it('shows no Undo in a relayed pane', async () => {
    relay.on = true
    mockApi.viewerOwnerOk.mockResolvedValue(false)
    mockApi.viewerTeammateAdmitted.mockResolvedValue(true)
    mockApi.notificationBotRules.mockResolvedValue({ rules: [rule({})] })
    renderSection()
    const [row] = await screen.findAllByTestId('learned-rule-row')
    await noteFeedbackGateSettled()
    expect(within(row).queryByRole('button')).toBeNull()
  })

  it('reports a failed teammate check', async () => {
    mockApi.viewerOwnerOk.mockResolvedValue(false)
    mockApi.viewerTeammateAdmitted.mockRejectedValue(new Error('offline'))
    mockApi.notificationBotRules.mockResolvedValue({ rules: [rule({})] })
    renderSection()
    const error = await screen.findByTestId('learned-rules-owner-error')
    expect(error).toHaveTextContent(i18nT('pages.settings.notificationsLearnedRules.owner_check_failed'))
  })
})
