/**
 * The inbox's decision brief: the server's brief and chat context joined onto
 * the live client list by each identifier kind, and the parts each kind draws.
 */
import { describe, expect, it } from 'vitest'
import { inboxBriefParts, joinInboxExtras, offeringText, serverIdsFor } from './inboxBriefModel'
import { buildInboxItems, type InboxItem } from './notificationInboxModel'
import type { AttentionItem } from '../../pages/chat/command-center/model'
import type { ChatSlot, Notification } from '../../types'

const NO_MARKS = { retiredApprovals: {}, dismissFailed: {} }
const slot = (key: string, extra: Partial<ChatSlot> = {}): ChatSlot => ({ key, messages: 0, running: false, ...extra })
const SLOTS = [slot('s1'), slot('s2', { options_ts: 't9', has_options: true, options: ['A', 'B'], last_message: 'Pick one. [OPTIONS: A | B]' }), slot('s3')]
const byKey = new Map(SLOTS.map(s => [s.key, s]))
const tx = (text: string, truncated = false) => ({ text, truncated })
const CTX = { request: tx('Push the branch'), last_reply: tx('All six guard files pass.') }

const coordinator: AttentionItem = { id: 'approval:s1:a1:i1', slot: 's1', kind: 'approval', native: false,
  approval: { id: 'a1', instance: 'i1', slot: 's1', tool: 'shell', tool_input: 'git push', tool_purpose: 'Push the merged round.' } }
const native: AttentionItem = { id: 'native-approval:s1:r1:m1', slot: 's1', kind: 'approval', native: true,
  approval: { id: 'r1', request_mid: 'm1', slot: 's1', tool: 'shell', tool_input: 'ls' } }
const question: AttentionItem = { id: 'question:s3:q1', slot: 's3', kind: 'question',
  question: { slot: 's3', ask_id: 'q1', questions: [{ question: 'Which?', options: [{ label: 'A' }] }] } }
const followUp: AttentionItem = { id: 'options:s2:t9:A', slot: 's2', kind: 'question',
  question: { slot: 's2', followUp: true, questions: [{ question: '', options: [{ label: 'A' }, { label: 'B' }] }] } }
const session: AttentionItem = { id: 'session-input:s3', slot: 's3', kind: 'open_session' }
const note: Notification = { kind: 'agent', title: 'n', body: '', ts: '1700000000.5', inbox: 'waiting', slot: 's1' }
const row: Notification = { kind: 'approval', title: 'r', body: '', ts: '1700000000.6', _local: true, approval_id: 'cron', approval_instance: 'c1' }

const items = (attention: AttentionItem[], notes: Notification[] = []) => buildInboxItems({ attention, notes, marks: NO_MARKS, slots: SLOTS })

describe('serverIdsFor', () => {
  it('names each kind by the id the gateway gives it', () => {
    const list = items([coordinator, native, question, followUp, session], [note, row])
    const ids = Object.fromEntries(list.map(i => [i.id, serverIdsFor(i, byKey)[0]]))
    expect(ids).toEqual({
      'approval:s1:a1:i1': 'approval:a1:i1',
      'native-approval:s1:r1:m1': 'native:s1:r1:m1',
      'question:s3:q1': 'question:s3:q1',
      'options:s2:t9:A': 'options:s2:t9',
      'session-input:s3': 'chat:s3',
      'note:1700000000.5': 'note:1700000000.5',
      'approval-row:1700000000.6': 'approval:cron:c1',
    })
  })
})

describe('offeringText', () => {
  it("is the reply that offers the choice, not a note posted after it", () => {
    const offers = slot('s2', { options_ts: 't9', last_activity_ts: 't9', last_message: 'Pick one.', prompt_preview: 'Pick **one**.' })
    expect(offeringText(offers)).toBe('Pick one.')
    expect(offeringText({ ...offers, last_activity_ts: 't10', last_message: 'The build is green' })).toBe('Pick one.')
    // A reply that is only its options line has no text, and no other message stands in for it.
    expect(offeringText({ ...offers, last_activity_ts: 't10', last_message: 'The build is green', prompt_preview: '' })).toBe('')
    expect(offeringText({ ...offers, last_message: 'An older message', prompt_preview: '' })).toBe('')
    expect(offeringText(undefined)).toBe('')
  })
})

describe('joinInboxExtras', () => {
  it("joins by exact id, and falls back to another wait of the chat's own for context only", () => {
    const list = items([coordinator, question, session])
    const joined = joinInboxExtras(list, [
      { id: 'approval:a1:i1', slot: 's1', context: CTX },
      { id: 'question:s3:q1', slot: 's3', brief: { why_you: 'Only you know the budget.' }, context: { request: tx('Plan it') } },
    ], byKey)
    expect(joined.get('approval:s1:a1:i1')).toEqual({ context: CTX })
    expect(joined.get('question:s3:q1')).toEqual({ brief: { why_you: 'Only you know the budget.' }, context: { request: tx('Plan it') } })
    // The chat's item gets the same chat's context, never another item's brief.
    expect(joined.get('session-input:s3')).toEqual({ context: { request: tx('Plan it') } })
  })

  it('an item that names its own question, reply or approval takes the context of no other wait of its chat', () => {
    // The read may be of the wait that came after it.
    const joined = joinInboxExtras(items([followUp, question, native]), [
      { id: 'chat:s2', slot: 's2', context: CTX }, { id: 'question:s3:q2', slot: 's3', context: CTX }, { id: 'native:s1:r2:m2', slot: 's1', context: CTX },
    ], byKey)
    expect(joined.size).toBe(0)
  })

  it("a choice never shows a reply the read calls its chat's last one", () => {
    const id = serverIdsFor(items([followUp])[0], byKey)[0]
    const joined = joinInboxExtras(items([followUp]), [{ id, slot: 's2', context: CTX }], byKey)
    expect(joined.get('options:s2:t9:A')).toEqual({ context: { request: CTX.request } })
    // Nothing else known of the chat: no context at all, rather than an empty one.
    expect(joinInboxExtras(items([followUp]), [{ id, slot: 's2', context: { last_reply: CTX.last_reply } }], byKey).size).toBe(0)
  })

  it('a note or a coordinator approval shows only the context read for it, and lends it to no other item', () => {
    // Each can outlive its turn, so its context is the chat as it was then (`rows_when_asked`).
    const now = { request: tx('A later question') }
    const then = { request: tx('What failed') }
    const live = [{ id: 'native:s1:r1:m1', slot: 's1', context: now }]
    const older = items([coordinator, native], [note])
    const alone = joinInboxExtras(older, [...live, { id: 'note:1700000000.5', slot: 's1' }], byKey)
    expect(Object.fromEntries(alone)).toEqual({ 'native-approval:s1:r1:m1': { context: now } })
    const each = joinInboxExtras(older, [
      { id: 'approval:a1:i1', slot: 's1', context: then }, { id: 'note:1700000000.5', slot: 's1', context: then },
    ], byKey)
    expect(Object.fromEntries(each)).toEqual({ 'approval:s1:a1:i1': { context: then }, 'note:1700000000.5': { context: then } })
  })

  it('leaves every item without extras when the read failed or returned nothing usable', () => {
    const list = items([coordinator])
    expect(joinInboxExtras(list, undefined, byKey).size).toBe(0)
    expect(joinInboxExtras(list, [{ id: 'approval:a1:i1', context: { request: tx('  ') } }], byKey).size).toBe(0)
    // A text of another shape (a bare string) is left out, never drawn as an object.
    expect(joinInboxExtras(list, [{ id: 'approval:a1:i1', context: { request: 'bare' } as never }], byKey).size).toBe(0)
  })
})

describe('inboxBriefParts', () => {
  const first = (list: InboxItem[]) => list[0]
  it('an approval: why you is its purpose, the context is its background, and it never carries a recommendation', () => {
    const parts = inboxBriefParts(first(items([coordinator])), { context: CTX, brief: { background: 'ignored', why_you: 'ignored' } })
    expect(parts).toEqual({ context: CTX, whyYou: 'Push the merged round.', statedReason: true, approvalConsequences: true })
    expect(parts).not.toHaveProperty('recommended')
  })

  it('an approval whose agent gave no reason says so, unless a held spawn says it on its card', () => {
    const asked = (approval: object): InboxItem => first(items([{ ...coordinator, approval: { ...coordinator.approval!, tool_purpose: ' ', ...approval } }]))
    expect(inboxBriefParts(asked({}), undefined)).toEqual({ context: undefined, whyYou: undefined, whyMissing: true, statedReason: true, approvalConsequences: true })
    expect(inboxBriefParts(asked({ id: 'spawn:1', tool: 'This agent needs a person to start it. spawn_run(review)' }), undefined).whyMissing).toBeUndefined()
    // A tab's own row learns it from the gateway's brief, so with none read it says nothing.
    const [adopted] = items([], [{ ...row, body: '**Source:** taskrunner' }])
    expect(inboxBriefParts(adopted, { brief: {} }).whyMissing).toBe(true)
    expect(inboxBriefParts(adopted, undefined).whyMissing).toBeUndefined()
    const [reasoned] = items([], [{ ...row, approval_reason: 'Held for you.' }])
    expect(inboxBriefParts(reasoned, { brief: {} }).whyMissing).toBeUndefined()
  })

  it("a reply keeps the gateway's blocked links, as the chat's own row does", () => {
    const link_blocks = [{ url: 'https://x.example/?q=1' }]
    const [choice] = items([{ id: 'options:s1', slot: 's1', kind: 'question', question: { slot: 's1', followUp: true, questions: [] } } as unknown as AttentionItem])
    const parts = inboxBriefParts(choice, { brief: { reply: { text: 'Pick one\n[OPTIONS: A | B]', truncated: false, link_blocks } } })
    expect(parts.reply).toEqual({ text: 'Pick one', truncated: false, link_blocks })
  })

  it("an approval's purpose shows its hidden and reordering characters, as every approval view does", () => {
    const att: AttentionItem = { id: 'approval:x:i', slot: 's1', kind: 'approval', native: false,
      approval: { id: 'x', instance: 'i', slot: 's1', tool: 'shell', tool_input: 'ls', tool_purpose: 'List \u202Efiles\u200B' } }
    const [item] = buildInboxItems({ attention: [att], notes: [], marks: NO_MARKS, slots: SLOTS })
    const why = inboxBriefParts(item, undefined).whyYou ?? ''
    expect(why).not.toMatch(/[\u202E\u200B]/)
    expect(why).toContain('[U+202E]')
  })

  it("an approval row's stated purpose shows its hidden and reordering characters", () => {
    const row: Notification = { kind: 'approval', title: 'Tool approval: shell', body: '**Source:** cron', ts: '1', _local: true, approval_id: 'a1', approval_instance: 'i1', slot: 's1' }
    const [item] = buildInboxItems({ attention: [], notes: [row], marks: NO_MARKS, slots: SLOTS })
    const why = inboxBriefParts(item, { brief: { why_you: 'Clean \u202Ebuild\u200B' } }).whyYou ?? ''
    expect(why).not.toMatch(/[\u202E\u200B]/)
    expect(why).toContain('[U+202E]')
  })

  it("an approval row: why you is the gateway's stated purpose, unless its body already says it", () => {
    const [adopted] = items([], [{ ...row, body: '**Source:** taskrunner' }])
    const brief = { why_you: 'Task requires manual approval before execution' }
    expect(inboxBriefParts(adopted, { brief }).whyYou).toBe('Task requires manual approval before execution')
    const [live] = items([], [{ ...row, body: '**Source:** taskrunner\n\nTask requires manual approval before execution' }])
    expect(inboxBriefParts(live, { brief }).whyYou).toBeUndefined()
    expect(inboxBriefParts(adopted, undefined).whyYou).toBeUndefined()
  })

  it("a question: the asker's brief first, the chat's context only without one", () => {
    const withBrief = { ...question, question: { ...question.question!, brief: { background: 'Round 31 merged.', why_you: 'It is your budget.' } } }
    expect(inboxBriefParts(first(items([withBrief])), { context: CTX }))
      .toEqual({ background: 'Round 31 merged.', context: undefined, whyYou: 'It is your budget.', approvalConsequences: false })
    expect(inboxBriefParts(first(items([question])), { context: CTX }))
      .toEqual({ background: undefined, context: CTX, whyYou: undefined, approvalConsequences: false })
  })

  it('an [OPTIONS:] reply: the whole reply without its tag line, and what the person asked', () => {
    const parts = inboxBriefParts(first(items([followUp])), { brief: { reply: tx('Two ways.\n\nRerun, or fix it.\n[OPTIONS: A | B]', true) }, context: { request: tx('Fix CI') } })
    expect(parts.reply).toEqual({ text: 'Two ways.\n\nRerun, or fix it.', truncated: true })
    expect(parts.context).toEqual({ request: tx('Fix CI') })
    // Without the gateway's read there is no whole reply: the preview is the row's title.
    expect(inboxBriefParts(first(items([followUp])), undefined).reply).toBeUndefined()
  })
})
