/**
 * "Learn when to ping from my answers" in the notification detail panel: the
 * answer control on a note that can teach, and the tag on a note a learned rule
 * shaped ("Raised" / "Held" / "Silenced by your rule"), whose Undo the machine
 * owner or an admitted teammate gets while that rule is still the pair's rule.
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
  ackNotification: vi.fn(),
  unackNotification: vi.fn(),
  kirocrewConfig: vi.fn(),
  viewerOwnerOk: vi.fn(),
  viewerTeammateAdmitted: vi.fn(),
  notificationBotRules: vi.fn(),
  answerNotification: vi.fn(),
  removeNotificationBotRule: vi.fn(),
}))
vi.mock('../api/client', () => ({ api: mockApi }))
vi.mock('../components/MarkdownRenderer', () => ({
  default: ({ content }: { content: string }) => <span>{content}</span>,
  Lightbox: () => null,
}))
vi.mock('../pages/chat', () => ({ CronAckBar: () => null }))
// The panel loads these parts through LazyNoteFeedback. Here they render with the
// panel, so the gate probe settles in the same commit as any control they show.
vi.mock('../components/notifications/LazyNoteFeedback', () => import('../components/notifications/NoteFeedback'))

import { renderWithProviders, createTestStore } from './helpers'
import { NoteFeedbackGateProbe, noteFeedbackGateSettled } from './noteFeedbackProbe'
import { ThemeBootProbe, themeBootSettled } from './themeBootSettled'
import NotificationDetailPanel from '../components/notifications/NotificationDetailPanel'
import type { RootState } from '../store'
import type { Notification, NoteLearnedRule } from '../types'
import { i18nT } from '../i18n/t'

globalThis.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} } as unknown as typeof ResizeObserver

const TAG_KEY: Record<NoteLearnedRule, string> = {
  now: 'components.notifications.noteFeedback.tag_now',
  digest: 'components.notifications.noteFeedback.tag_digest',
  silent: 'components.notifications.noteFeedback.tag_silent',
}

const learnable: Notification = {
  kind: 'agent', ts: '2026-12-16T10:00:00Z', title: 'PR merged', body: 'body', acked: true,
  source: 'system', channel: 'system.monitor', priority: 'default', learn_bot: 'helper',
}
const RULE_ID = 'a'.repeat(32)
const OTHER_RULE_ID = 'c'.repeat(32)
const held: Notification = { ...learnable, priority: 'passive', learned_rule: 'digest', learned_rule_id: RULE_ID, held: true }
const digestRule = {
  id: RULE_ID, bot: 'helper', name: 'Helper', source: 'system.monitor', rule: 'digest',
  since: '2026-12-16T09:00:01Z', from: ['2026-12-16T08:00:00Z', '2026-12-16T09:00:00Z'],
}

async function renderPanel(n: Notification) {
  const store = createTestStore({ notifications: { items: [n] } as RootState['notifications'] })
  renderWithProviders(<><NotificationDetailPanel n={n} onClose={vi.fn()} /><NoteFeedbackGateProbe /><ThemeBootProbe /></>, { store })
  await themeBootSettled()
  return store
}

const undoLabel = () => i18nT('components.notifications.noteFeedback.undo')

beforeEach(() => {
  relay.on = false
  vi.resetAllMocks()
  mockApi.ackNotification.mockResolvedValue({})
  mockApi.unackNotification.mockResolvedValue({})
  mockApi.kirocrewConfig.mockResolvedValue({ dashboard: { note_feedback: true } })
  mockApi.viewerOwnerOk.mockResolvedValue(true)
  mockApi.viewerTeammateAdmitted.mockResolvedValue(false)
  mockApi.notificationBotRules.mockResolvedValue({ rules: [] })
  mockApi.answerNotification.mockImplementation(async (ts: string, answer: string) => ({ ts, feedback: answer, rule: null }))
  mockApi.removeNotificationBotRule.mockResolvedValue({ removed: true })
})

describe('the answer control in the detail panel', () => {
  it('shows the owner the three answers and sends the one pressed', async () => {
    await renderPanel(learnable)
    const group = await screen.findByRole('radiogroup', { name: i18nT('components.notifications.noteFeedback.answer_group') })
    await userEvent.click(within(group).getByRole('radio', { name: i18nT('components.notifications.noteFeedback.sooner') }))
    await waitFor(() => expect(mockApi.answerNotification).toHaveBeenCalledWith(learnable.ts, 'sooner'))
  })

  it('is not shown to a viewer who is neither the owner nor an admitted teammate', async () => {
    mockApi.viewerOwnerOk.mockResolvedValue(false)
    await renderPanel(learnable)
    await noteFeedbackGateSettled()
    expect(screen.queryByRole('radiogroup')).toBeNull()
  })

  it('shows an admitted Shared Crew teammate the answer control and Undo', async () => {
    mockApi.viewerOwnerOk.mockResolvedValue(false)
    mockApi.viewerTeammateAdmitted.mockResolvedValue(true)
    mockApi.notificationBotRules.mockResolvedValue({ rules: [digestRule] })
    await renderPanel(held)
    expect(await screen.findByRole('radiogroup', { name: i18nT('components.notifications.noteFeedback.answer_group') })).toBeInTheDocument()
    expect(await within(await screen.findByTestId('note-rule-tag')).findByRole('button', { name: undoLabel() })).toBeInTheDocument()
  })

  it('shows no answer control or Undo in a relayed pane', async () => {
    relay.on = true
    mockApi.viewerOwnerOk.mockResolvedValue(false)
    mockApi.viewerTeammateAdmitted.mockResolvedValue(true)
    mockApi.notificationBotRules.mockResolvedValue({ rules: [digestRule] })
    await renderPanel(held)
    await noteFeedbackGateSettled()
    expect(screen.queryByRole('radiogroup')).toBeNull()
    expect(within(await screen.findByTestId('note-rule-tag')).queryByRole('button')).toBeNull()
  })
})

describe('a failed viewer check', () => {
  it('reports a failed teammate check, and Retry reads it again', async () => {
    mockApi.viewerOwnerOk.mockResolvedValue(false)
    mockApi.viewerTeammateAdmitted.mockRejectedValueOnce(new Error('offline')).mockResolvedValue(true)
    await renderPanel(learnable)
    await screen.findByTestId('note-feedback-read-error')
    await userEvent.click(screen.getByRole('button', { name: i18nT('components.notifications.crewmateNoteFace.retry') }))
    await waitFor(() => expect(mockApi.viewerTeammateAdmitted).toHaveBeenCalledTimes(2))
    expect(await screen.findByRole('radiogroup', { name: i18nT('components.notifications.noteFeedback.answer_group') })).toBeInTheDocument()
    expect(screen.queryByTestId('note-feedback-read-error')).toBeNull()
  })
})

describe('the tag on a note a learned rule shaped', () => {
  it.each([['now', 'default'], ['digest', 'passive'], ['silent', 'passive']] as const)(
    'names the %s rule', async (learned, priority) => {
      await renderPanel({ ...learnable, learned_rule: learned, priority })
      expect(await screen.findByTestId('note-rule-tag')).toHaveTextContent(i18nT(TAG_KEY[learned]))
    },
  )

  it('offers the owner Undo while the rule still holds, and Undo removes it', async () => {
    mockApi.notificationBotRules.mockResolvedValue({ rules: [digestRule] })
    await renderPanel(held)
    const tag = await screen.findByTestId('note-rule-tag')
    const undo = await within(tag).findByRole('button', { name: undoLabel() })
    mockApi.notificationBotRules.mockResolvedValue({ rules: [] })
    await userEvent.click(undo)
    await waitFor(() => expect(mockApi.removeNotificationBotRule).toHaveBeenCalledWith({ bot: 'helper', source: 'system.monitor', id: RULE_ID }))
    await waitFor(() => expect(within(tag).queryByRole('button')).toBeNull())
    // The tag stays: it says how this note was delivered.
    expect(tag).toHaveTextContent(i18nT(TAG_KEY.digest))
    await waitFor(() => expect(document.activeElement).toBe(screen.getByTestId('notif-detail-close')))
  })

  it('offers Undo on a private note shaped by the current rule', async () => {
    const privateHeld: Notification = { ...held, restricted: true }
    delete privateHeld.learn_bot
    mockApi.notificationBotRules.mockResolvedValue({ rules: [digestRule] })
    await renderPanel(privateHeld)
    const tag = await screen.findByTestId('note-rule-tag')
    expect(await within(tag).findByRole('button', { name: undoLabel() })).toBeInTheDocument()
  })

  it('offers no Undo once the pair has another rule', async () => {
    // Answers on this held note made a new rule for the pair, so the rule line
    // names it from the same rules read the tag's Undo reads.
    mockApi.notificationBotRules.mockResolvedValue({ rules: [{ ...digestRule, id: OTHER_RULE_ID, rule: 'now', from: [digestRule.from[1], held.ts] }] })
    await renderPanel(held)
    expect(await screen.findByTestId('note-rule-line')).toHaveTextContent(
      i18nT('components.notifications.noteFeedback.rule_line_now', { source: 'monitor', bot: 'Helper' }),
    )
    await noteFeedbackGateSettled()
    const tag = screen.getByTestId('note-rule-tag')
    expect(within(tag).queryByRole('button')).toBeNull()
  })

  it('shows a viewer who is neither the owner nor an admitted teammate the tag with no Undo', async () => {
    mockApi.viewerOwnerOk.mockResolvedValue(false)
    mockApi.notificationBotRules.mockResolvedValue({ rules: [digestRule] })
    await renderPanel(held)
    await noteFeedbackGateSettled()
    const tag = screen.getByTestId('note-rule-tag')
    expect(tag).toHaveTextContent(i18nT(TAG_KEY.digest))
    expect(within(tag).queryByRole('button')).toBeNull()
  })
})
