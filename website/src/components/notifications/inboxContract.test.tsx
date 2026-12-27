/**
 * The dashboard half of the inbox contract. `test/fixtures/notification_inbox_response.json`
 * is one real `GET /api/notifications/inbox` response with an item of every kind,
 * produced through the real handler by `test/test_notification_inbox_route.py`
 * (`test_the_response_matches_the_contract_fixture`), which fails when the route's
 * shape moves. Here the live client list is built from the identifiers each item
 * carries, the real join runs on the response, and every kind must get its brief
 * and its chat context, drawn as text.
 */
import { describe, expect, it, vi } from 'vitest'
import { act, render, screen } from '@testing-library/react'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import fixture from '../../../../test/fixtures/notification_inbox_response.json'
import type { NotificationInboxServerItem } from '../../api/client/notifications'
import type { AttentionItem, PendingQuestion } from '../../pages/chat/command-center/model'
import type { ChatSlot, Notification } from '../../types'
import { createTestStore } from '../../test/helpers'
import { buildInboxItems } from './notificationInboxModel'
import { inboxBriefParts, joinInboxExtras } from './inboxBriefModel'
import { InboxWithCard } from './InboxWithCard.testHarness'
import type { NotificationInboxData } from './useNotificationInbox'

vi.mock('../../pages/chat/useJevAutoSend', () => ({ useJevAutoSend: () => false }))

type FixtureItem = NotificationInboxServerItem & {
  kind: string
  slot: string
  approval_id?: string
  instance?: string
  request_id?: string
  request_mid?: string
  ask_id?: string
  options_ts?: string
  note_ts?: string
  payload: { questions?: PendingQuestion['questions']; options?: string[]; approval?: { tool_purpose?: string }; note?: Notification }
}
const ITEMS = (fixture as { items: FixtureItem[] }).items
const one = (pred: (i: FixtureItem) => boolean) => {
  const found = ITEMS.find(pred)
  if (!found) throw new Error('the fixture lost an item kind')
  return found
}
const coordinatorItem = one(i => i.kind === 'approval' && !!i.approval_id)
const nativeItem = one(i => i.kind === 'approval' && !!i.request_mid)
const questionItem = one(i => i.kind === 'question')
const choiceItem = one(i => i.kind === 'choice')
const noteItem = one(i => i.kind === 'note')

/** The live client list, as the dashboard's own sources would hold these waits. */
function clientList() {
  const slots: ChatSlot[] = [...new Set(ITEMS.map(i => i.slot))].map(key => ({ key, messages: 1, running: false,
    ...(key === choiceItem.slot ? { has_options: true, options: choiceItem.payload.options, options_ts: choiceItem.options_ts } : {}) }))
  const attention: AttentionItem[] = [
    { id: `approval:${coordinatorItem.slot}:${coordinatorItem.approval_id}:${coordinatorItem.instance}`, slot: coordinatorItem.slot, kind: 'approval', native: false,
      approval: { id: coordinatorItem.approval_id!, instance: coordinatorItem.instance, slot: coordinatorItem.slot, tool: 'shell', tool_input: 'rm -rf build', tool_purpose: coordinatorItem.payload.approval?.tool_purpose } },
    { id: `native-approval:${nativeItem.slot}:${nativeItem.request_id}:${nativeItem.request_mid}`, slot: nativeItem.slot, kind: 'approval', native: true,
      approval: { id: nativeItem.request_id!, request_mid: nativeItem.request_mid, slot: nativeItem.slot, tool: 'shell', tool_input: 'ls -la' } },
    // The card as the pending read gives it, without its brief: the join supplies it.
    { id: `question:${questionItem.slot}:${questionItem.ask_id}`, slot: questionItem.slot, kind: 'question',
      question: { slot: questionItem.slot, ask_id: questionItem.ask_id, questions: questionItem.payload.questions! } },
    { id: `options:${choiceItem.slot}:x`, slot: choiceItem.slot, kind: 'question',
      question: { slot: choiceItem.slot, followUp: true, questions: [{ question: '', options: (choiceItem.payload.options ?? []).map(label => ({ label })) }] } },
  ]
  const notes: Notification[] = [{ kind: 'cron', title: 'Reminder', body: 'now', ts: noteItem.note_ts!, inbox: 'waiting', slot: noteItem.slot },
    // The Bot reply note cut from the choice's own reply: the same wait, which the
    // route leaves out beside its choice and the bell folds into it.
    { kind: 'agent', channel: 'system.member', title: 'Bot', body: 'Pick one', ts: 'mirror-ts', inbox: 'waiting', slot: choiceItem.slot, reply_ts: choiceItem.options_ts }]
  const items = buildInboxItems({ attention, notes, marks: { retiredApprovals: {}, dismissFailed: {} }, slots })
  return { items, slots }
}

describe('the inbox contract fixture', () => {
  it('lists each wait once, so the bell counts what the route counts', () => {
    const { items } = clientList()
    expect(items).toHaveLength((fixture as { count: number }).count)
    expect(items.some(i => i.kind === 'note' && i.note.ts === 'mirror-ts')).toBe(false)
  })

  it('joins a brief and a context onto every kind, by the identifiers both sides carry', () => {
    const { items, slots } = clientList()
    const extras = joinInboxExtras(items, ITEMS, new Map(slots.map(s => [s.key, s])))
    const byKind = (id: string) => extras.get(items.find(i => i.id.startsWith(id))!.id)
    for (const prefix of ['approval:', 'native-approval:', 'question:', 'options:', 'note:']) {
      expect(byKind(prefix)?.context?.request?.text, prefix).toBeTruthy()
    }
    expect(byKind('question:')?.brief?.background).toBe(questionItem.brief?.background)
    expect(byKind('options:')?.brief?.reply?.text).toBe(choiceItem.brief?.reply?.text)
    expect(byKind('note:')?.brief?.body?.text).toBe(noteItem.brief?.body?.text)
    // Each part the row draws is text, never one of the route's objects.
    for (const item of items) {
      const parts = inboxBriefParts(item, extras.get(item.id))
      for (const value of [parts.background, parts.whyYou, parts.reply?.text, parts.context?.request?.text, parts.context?.last_reply?.text]) {
        if (value !== undefined) expect(typeof value).toBe('string')
      }
    }
    // The approval's brief is the dashboard's own: its purpose, never the server's sentences.
    const approval = items.find(i => i.id.startsWith('approval:'))!
    expect(inboxBriefParts(approval, extras.get(approval.id)).whyYou).toBe(coordinatorItem.brief?.why_you)
  })

  it('draws every open row as words, with no object leaking into the page', () => {
    const { items, slots } = clientList()
    const inbox: NotificationInboxData = {
      items, extras: joinInboxExtras(items, ITEMS, new Map(slots.map(s => [s.key, s]))), loading: false, stale: false,
      onQuestionDraftChange: () => {}, onQuestionSend: () => {}, questionDraft: () => undefined, crewGaps: [], restoredQuestionNotices: [], dismissRestoredQuestionNotice: () => {}, extrasFailed: false, settleNote: () => {}, settleFailed: {},
    }
    const { container } = render(<QueryClientProvider client={new QueryClient()}><Provider store={createTestStore({ dashboard: { slots } } as never)}><MemoryRouter>
      <InboxWithCard inbox={inbox} />
    </MemoryRouter></Provider></QueryClientProvider>)
    // Each row opens its card; every card reads as words.
    let read = ''
    for (const toggle of Array.from(container.querySelectorAll<HTMLElement>('[data-inbox-toggle]'))) {
      act(() => { toggle.click() })
      const card = screen.getByTestId('notification-inbox-card')
      expect(card.textContent).not.toContain('[object Object]')
      read += card.textContent
    }
    expect(read).toContain(questionItem.brief!.background!)
    expect(read).toContain(choiceItem.context!.request!.text)
    expect(read).toContain(coordinatorItem.context!.request!.text)
  })
})
