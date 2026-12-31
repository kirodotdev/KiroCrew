/**
 * "Learn when to ping from my answers" on a bell feed row: Sooner, Later and
 * Not needed as one radio group, shown to the machine owner or an admitted
 * teammate outside a relayed pane, with the switch on and on a note the gateway
 * stamped `learn_bot`; the pressed answer is the note's stored `feedback`; and
 * the note whose answer made a rule names that rule, with Undo for either.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'

const relay = vi.hoisted(() => ({ on: false }))
vi.mock('../lib/basePath', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../lib/basePath')>()),
  isRelayedPane: () => relay.on,
}))

const mockApi = vi.hoisted(() => ({
  notifications: vi.fn(),
  ackNotification: vi.fn(),
  kirocrewConfig: vi.fn(),
  viewerOwnerOk: vi.fn(),
  viewerTeammateAdmitted: vi.fn(),
  notificationBotRules: vi.fn(),
  answerNotification: vi.fn(),
  removeNotificationBotRule: vi.fn(),
}))
vi.mock('../api/client', () => ({ api: mockApi }))
// The bell loads these parts through LazyNoteFeedback. Here they render with the
// row, so the gate probe settles in the same commit as any control they show.
vi.mock('../components/notifications/LazyNoteFeedback', () => import('../components/notifications/NoteFeedback'))

import { renderWithProviders, createTestStore } from './helpers'
import { NoteFeedbackGateProbe, noteFeedbackGateSettled } from './noteFeedbackProbe'
import NotificationFeed from '../components/notifications/NotificationFeed'
import { setNotificationFeedback } from '../store/notificationsSlice'
import type { RootState } from '../store'
import type { Notification, NoteAnswer } from '../types'
import { i18nT } from '../i18n/t'

globalThis.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} } as unknown as typeof ResizeObserver

const LABEL_KEY: Record<NoteAnswer, string> = {
  sooner: 'components.notifications.noteFeedback.sooner',
  later: 'components.notifications.noteFeedback.later',
  not_needed: 'components.notifications.noteFeedback.not_needed',
}

const learnable: Notification = {
  kind: 'agent', ts: '2026-12-16T10:00:00Z', title: 'PR merged', body: 'body', acked: false,
  source: 'system', channel: 'system.monitor', priority: 'default', learn_bot: 'helper',
}
// A distinct session each, so the rows do not stack under one head.
const plain: Notification = { ...learnable, ts: '2026-12-16T09:30:00Z', title: 'Plain note', session_key: 's-plain', learn_bot: undefined }
const RULE_ID = 'a'.repeat(32)
const rule = {
  id: RULE_ID, bot: 'helper', name: 'Helper', source: 'system.monitor', rule: 'digest',
  since: '2026-12-16T10:00:01Z', from: ['2026-12-16T09:00:00Z', learnable.ts],
}

function renderFeed(items: Notification[], variant: 'panel' | 'mac' = 'panel') {
  const store = createTestStore({ notifications: { items } as RootState['notifications'] })
  return renderWithProviders(
    <><NotificationFeed selectedTs={null} onSelect={() => {}} variant={variant} /><NoteFeedbackGateProbe /></>,
    { store },
  )
}

const answerGroup = () => screen.findByRole('radiogroup', { name: i18nT('components.notifications.noteFeedback.answer_group') })
const radio = (answer: NoteAnswer) => screen.getByRole('radio', { name: i18nT(LABEL_KEY[answer]) })
const undoLabel = () => i18nT('components.notifications.noteFeedback.undo')

beforeEach(() => {
  localStorage.clear()
  relay.on = false
  vi.resetAllMocks()
  mockApi.notifications.mockResolvedValue({ notifications: [] })
  mockApi.ackNotification.mockResolvedValue({})
  mockApi.kirocrewConfig.mockResolvedValue({ dashboard: { note_feedback: true } })
  mockApi.viewerOwnerOk.mockResolvedValue(true)
  mockApi.viewerTeammateAdmitted.mockResolvedValue(false)
  mockApi.notificationBotRules.mockResolvedValue({ rules: [] })
  mockApi.answerNotification.mockImplementation(async (ts: string, answer: NoteAnswer) => ({ ts, feedback: answer, rule: null }))
  mockApi.removeNotificationBotRule.mockResolvedValue({ removed: true })
})

describe('the answer control on a feed row', () => {
  it.each(['panel', 'mac'] as const)('shows the machine owner Sooner, Later and Not needed as one radio group (%s)', async variant => {
    renderFeed([learnable], variant)
    const group = await answerGroup()
    const radios = within(group).getAllByRole('radio')
    expect(radios.map(r => r.textContent)).toEqual([i18nT(LABEL_KEY.sooner), i18nT(LABEL_KEY.later), i18nT(LABEL_KEY.not_needed)])
    expect(radios.every(r => r.getAttribute('aria-checked') === 'false')).toBe(true)
    expect(group.closest('[data-ts]')?.getAttribute('data-ts')).toBe(learnable.ts)
    expect(mockApi.viewerTeammateAdmitted).not.toHaveBeenCalled()
  })

  it('shows an admitted Shared Crew teammate the answer control and Undo', async () => {
    mockApi.viewerOwnerOk.mockResolvedValue(false)
    mockApi.viewerTeammateAdmitted.mockResolvedValue(true)
    mockApi.notificationBotRules.mockResolvedValue({ rules: [rule] })
    renderFeed([learnable])
    expect(await answerGroup()).toBeInTheDocument()
    expect(within(await screen.findByTestId('note-rule-line')).getByRole('button', { name: undoLabel() })).toBeInTheDocument()
  })

  it('is not shown to a viewer who is neither the owner nor an admitted teammate', async () => {
    mockApi.viewerOwnerOk.mockResolvedValue(false)
    renderFeed([learnable])
    await noteFeedbackGateSettled()
    expect(screen.queryByRole('radiogroup')).toBeNull()
  })

  it('shows no answer control or Undo in a relayed pane', async () => {
    relay.on = true
    mockApi.viewerOwnerOk.mockResolvedValue(false)
    mockApi.viewerTeammateAdmitted.mockResolvedValue(true)
    mockApi.notificationBotRules.mockResolvedValue({ rules: [rule] })
    renderFeed([learnable])
    await noteFeedbackGateSettled()
    expect(screen.queryByRole('radiogroup')).toBeNull()
    expect(within(await screen.findByTestId('note-rule-line')).queryByRole('button')).toBeNull()
  })

  it('is not shown while the switch is off', async () => {
    mockApi.kirocrewConfig.mockResolvedValue({ dashboard: { note_feedback: false } })
    renderFeed([learnable])
    expect((await noteFeedbackGateSettled()).dataset.on).toBe('false')
    expect(screen.queryByRole('radiogroup')).toBeNull()
  })

  it('is not shown on a note without learn_bot', async () => {
    renderFeed([plain, learnable])
    await answerGroup()
    const groups = screen.getAllByRole('radiogroup')
    expect(groups).toHaveLength(1)
    expect(groups[0].closest('[data-ts]')?.getAttribute('data-ts')).toBe(learnable.ts)
  })

  it('sends the pressed answer for that note, then shows it pressed', async () => {
    const { store } = renderFeed([learnable])
    await answerGroup()
    await userEvent.click(radio('later'))
    await waitFor(() => expect(mockApi.answerNotification).toHaveBeenCalledWith(learnable.ts, 'later'))
    await waitFor(() => expect(store.getState().notifications.items[0].feedback).toBe('later'))
    await waitFor(() => {
      expect(radio('later')).toHaveAttribute('aria-checked', 'true')
      expect(radio('later')).not.toHaveAttribute('aria-disabled')
    })
  })

  it('presses the note\'s stored feedback, and follows it when it changes', async () => {
    const { store } = renderFeed([{ ...learnable, feedback: 'sooner' }])
    await answerGroup()
    expect(radio('sooner')).toHaveAttribute('aria-checked', 'true')
    act(() => { store.dispatch(setNotificationFeedback({ ts: learnable.ts, feedback: 'not_needed' })) })
    expect(radio('not_needed')).toHaveAttribute('aria-checked', 'true')
    expect(radio('sooner')).toHaveAttribute('aria-checked', 'false')
  })

  it('shows a failed answer as an error with no hand-off, and keeps the stored answer pressed', async () => {
    mockApi.answerNotification.mockRejectedValue(new Error('persist_failed'))
    renderFeed([{ ...learnable, feedback: 'sooner' }])
    await answerGroup()
    await userEvent.click(radio('not_needed'))
    const error = await screen.findByTestId('note-feedback-answer-error')
    expect(error).toHaveTextContent(i18nT('components.notifications.noteFeedback.answer_failed'))
    expect(within(error).queryByRole('button')).toBeNull()
    await waitFor(() => expect(radio('sooner')).toHaveAttribute('aria-checked', 'true'))
    expect(radio('not_needed')).toHaveAttribute('aria-checked', 'false')
  })
})

describe('the rule line under the note whose answer made a rule', () => {
  it('names the rule, and Undo removes it and hands focus back to the answers', async () => {
    mockApi.notificationBotRules.mockResolvedValue({ rules: [rule] })
    renderFeed([learnable])
    const line = await screen.findByTestId('note-rule-line')
    expect(line).toHaveTextContent(i18nT('components.notifications.noteFeedback.rule_line_digest', { source: 'monitor', bot: 'Helper' }))
    mockApi.notificationBotRules.mockResolvedValue({ rules: [] })
    await userEvent.click(within(line).getByRole('button', { name: undoLabel() }))
    await waitFor(() => expect(mockApi.removeNotificationBotRule).toHaveBeenCalledWith({ bot: 'helper', source: 'system.monitor', id: RULE_ID }))
    await waitFor(() => expect(screen.queryByTestId('note-rule-line')).toBeNull())
    await waitFor(() => expect(document.activeElement?.getAttribute('role')).toBe('radio'))
  })

  it('is shown only under the last note the rule names', async () => {
    mockApi.notificationBotRules.mockResolvedValue({ rules: [rule] })
    renderFeed([{ ...learnable, ts: rule.from[0], title: 'Earlier', session_key: 's-earlier' }, learnable])
    await screen.findByTestId('note-rule-line')
    expect(screen.getByText('Earlier')).toBeInTheDocument()
    const lines = screen.getAllByTestId('note-rule-line')
    expect(lines).toHaveLength(1)
    expect(lines[0].closest('[data-ts]')?.getAttribute('data-ts')).toBe(learnable.ts)
  })

  it('shows a viewer who is neither the owner nor an admitted teammate the line with no Undo', async () => {
    mockApi.viewerOwnerOk.mockResolvedValue(false)
    mockApi.notificationBotRules.mockResolvedValue({ rules: [rule] })
    renderFeed([learnable])
    const line = await screen.findByTestId('note-rule-line')
    await noteFeedbackGateSettled()
    expect(within(line).queryByRole('button')).toBeNull()
  })

  it('shows a failed Undo as an error with no hand-off, and keeps the line', async () => {
    mockApi.notificationBotRules.mockResolvedValue({ rules: [rule] })
    mockApi.removeNotificationBotRule.mockRejectedValue(new Error('persist_failed'))
    renderFeed([learnable])
    const line = await screen.findByTestId('note-rule-line')
    await userEvent.click(within(line).getByRole('button', { name: undoLabel() }))
    const error = await screen.findByTestId('note-rule-undo-error')
    expect(error).toHaveTextContent(i18nT('components.notifications.noteFeedback.undo_failed'))
    expect(within(error).queryByRole('button')).toBeNull()
    expect(screen.getByTestId('note-rule-line')).toBeInTheDocument()
  })
})

describe('a failed read behind the control', () => {
  it('reports a failed teammate check, and Retry reads it again', async () => {
    mockApi.viewerOwnerOk.mockResolvedValue(false)
    mockApi.viewerTeammateAdmitted.mockRejectedValueOnce(new Error('offline')).mockResolvedValue(true)
    renderFeed([learnable])
    await screen.findByTestId('note-feedback-read-error')
    await userEvent.click(screen.getByRole('button', { name: i18nT('components.notifications.crewmateNoteFace.retry') }))
    await waitFor(() => expect(mockApi.viewerTeammateAdmitted).toHaveBeenCalledTimes(2))
    expect(await answerGroup()).toBeInTheDocument()
    expect(screen.queryByTestId('note-feedback-read-error')).toBeNull()
  })

  it('is reported once, with a Retry that reads again', async () => {
    mockApi.kirocrewConfig.mockRejectedValueOnce(new Error('offline'))
    renderFeed([learnable, { ...learnable, ts: '2026-12-16T10:05:00Z', title: 'Second', session_key: 's-second' }])
    const errors = await screen.findAllByTestId('note-feedback-read-error')
    expect(errors).toHaveLength(1)
    await userEvent.click(screen.getByRole('button', { name: i18nT('components.notifications.crewmateNoteFace.retry') }))
    expect(await screen.findAllByRole('radiogroup', { name: i18nT('components.notifications.noteFeedback.answer_group') })).toHaveLength(2)
    expect(screen.queryByTestId('note-feedback-read-error')).toBeNull()
  })
})
