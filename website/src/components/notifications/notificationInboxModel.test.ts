/**
 * The bell's inbox list (Smart notification): the union of the Command
 * Center's attention items, live local approval rows no attention item names,
 * and unread stored notes stamped `inbox: "waiting"`; oldest wait first.
 */
import { describe, expect, it } from 'vitest'
import { buildInboxItems, botOfSlot, inboxItemForNote, mirrorsChatWait, sameWait } from './notificationInboxModel'
import cases from '../../../../test/fixtures/inbox_same_wait_cases.json'
import crewCases from '../../../../test/fixtures/inbox_crew_cases.json'
import ruleCases from '../../../../test/fixtures/inbox_rule_cases.json'
import { dispatchIsCommandShaped } from '../../app-sdk/protocol/dispatchShape'
import { offeredReplyOptions } from '../../pages/chat/command-center/model'
import { waitingNoteCount } from './notificationInboxCount'
import { dismissIdsFor, serverIdsFor, waitKey } from './inboxBriefModel'
import { turnOffCrewModeAsLts } from '../../test/crewModeOff'
import { buildCommandCenter, fleetSources, mateWaitingThreads, crewWaitingApprovals, type AttentionItem } from '../../pages/chat/command-center/model'
import { crewModeView } from '../../lib/crewMode'
import type { ChatSlot, Notification } from '../../types'

const NO_MARKS = { retiredApprovals: {}, dismissFailed: {} }
const slot = (key: string, extra: Partial<ChatSlot> = {}): ChatSlot => ({ key, messages: 0, running: false, ...extra })
const note = (ts: string, extra: Partial<Notification> = {}): Notification => ({ kind: 'agent', title: `note ${ts}`, body: '', ts, ...extra })
const localRow = (ts: string, extra: Partial<Notification> = {}): Notification =>
  note(ts, { kind: 'approval', _local: true, approval_id: 'a1', approval_instance: 'i1', ...extra })
const coordinatorItem = (slotKey: string, id = 'a1', instance = 'i1', ts?: number): AttentionItem => ({
  id: `approval:${slotKey}:${id}:${instance}`, slot: slotKey, kind: 'approval', native: false,
  approval: { id, instance, slot: slotKey, tool: 'shell', tool_input: 'git push', ...(ts ? { ts } : {}) } as AttentionItem['approval'],
})
const build = (over: Partial<Parameters<typeof buildInboxItems>[0]>) =>
  buildInboxItems({ attention: [], notes: [], marks: NO_MARKS, slots: [], ...over })

describe('buildInboxItems', () => {
  it("lists an app's note whose slot is no chat's key, with no chat", () => {
    const [item] = build({ notes: [note('1700000000.0', { inbox: 'waiting', slot: 7 as unknown as string })] })
    expect([item.id, item.slot]).toEqual(['note:1700000000.0', undefined])
  })

  it("names no Bot as the sender of an app's note about that Bot's chat", () => {
    const slots = [slot('member-scout', { mode: 'member', agent: 'Scout' })]
    const about = (source: string) => build({ slots, notes: [note('1700000000.0', { inbox: 'waiting', slot: 'member-scout', source })] })[0].bot
    expect([about('app:mochi'), about('crew-api:g1'), about('system')]).toEqual([undefined, undefined, { slug: 'scout', name: 'Scout' }])
  })

  it('folds a row into its own request, not into another one its chat holds', () => {
    // A row only its chat decides also stands for "some request of that chat".
    const row = localRow('1700000301.0', { slot: 's1', approval_id: 'a2', deny_override: true })
    const items = build({ slots: [slot('s1')], notes: [row], attention: [coordinatorItem('s1', 'a1'), coordinatorItem('s1', 'a2')] })
    expect(items.map(i => [i.id, i.kind === 'attention' && i.noteTs])).toEqual([
      ['approval:s1:a1:i1', []], ['approval:s1:a2:i1', ['1700000301.0']],
    ])
  })

  it('lists the three sources once each, oldest first', () => {
    const items = build({
      slots: [slot('s1'), slot('s2')],
      attention: [coordinatorItem('s1', 'a1', 'i1', 1_700_000_300)],
      notes: [
        // Named by the attention item above: folded into it, not listed twice.
        localRow('1700000301.0', { slot: 's1' }),
        // A cron job's approval names no slot, so the Command Center has no item for it.
        localRow('1700000100.0', { approval_id: 'cron', approval_instance: 'c1' }),
        note('1700000200.0', { inbox: 'waiting', slot: 's2' }),
      ],
    })
    expect(items.map(i => i.id)).toEqual(['approval-row:1700000100.0', 'note:1700000200.0', 'approval:s1:a1:i1'])
    const owner = items[2]
    expect(owner.kind === 'attention' && owner.noteTs).toEqual(['1700000301.0'])
    // The banner's Review on the folded row opens the attention item's row.
    expect(inboxItemForNote(items, '1700000301.0')?.id).toBe('approval:s1:a1:i1')
  })

  it.each([{ soft_confirm: 's3.rb' }, { aws_first_use: '1' }, { deny_override: true }, { deny_override_rule: 'r1' }])(
    'lists an approval only its chat decides once: its local row folds into the chat\'s item (%o)', mark => {
      // The inventory lists it as `session-approval:<slot>` with no `approval`, so no id can match.
      const items = build({
        slots: [slot('s1')],
        attention: [{ id: 'session-approval:s1', slot: 's1', kind: 'approval' }],
        notes: [localRow('1700000301.0', { slot: 's1', ...mark } as Partial<Notification>)],
      })
      expect(items.map(i => i.id)).toEqual(['session-approval:s1'])
      expect(items[0].kind === 'attention' && items[0].noteTs).toEqual(['1700000301.0'])
    })

  it.each([{ soft_confirm: 's3.rb' }, { aws_first_use: '1' }])(
    "lists a chat's approvals that only it decides once, with Open chat and no answer (%o)", mark => {
      // The Command Center offers buttons on these, so the inventory carries the approval.
      const one = (id: string): AttentionItem => ({ id: `approval:s1:${id}:i1`, slot: 's1', kind: 'approval', native: false, approval: { id, slot: 's1', ...mark } })
      const items = build({ slots: [slot('s1')], attention: [one('a1'), one('a2')] })
      expect(items.map(i => i.id)).toEqual(['session-approval:s1'])
      expect(items[0].kind === 'attention' && items[0].attention.approval).toBeUndefined()
      expect(items[0].kind === 'attention' && items[0].attention).not.toHaveProperty('crewCard')
      // One of them flagged: the one item of the chat says so, whichever came first.
      const flagged: AttentionItem = { ...one('a3'), approval: { ...one('a3').approval!, safety_flagged: '1' } }
      for (const attention of [[one('a1'), flagged], [flagged, one('a1')]]) {
        expect(build({ slots: [slot('s1')], attention })).toMatchObject([{ attention: { safety_flagged: '1' } }])
      }
      expect(items[0].kind === 'attention' && items[0].attention.safety_flagged).toBeUndefined()
    })

  it.each([
    ["a sub-agent's deny-rule override", { slots: [slot('s1')], approvals: [{ id: 'a1', instance: 'i1', slot: 'dashboard:s1', tool: 'shell', deny_override_rule: 'r1' }] }],
    ['a waiting call that names no request', { slots: [slot('s1', { pending_approval: true, pending_approval_info: { tool: 'shell', tool_input: 'ls', tool_kind: 'execute' } })], approvals: [] }],
  ])('says that a safety check flagged %s, which only its chat decides', (_name, { slots, approvals }) => {
    const itemOf = (mark: { safety_flagged?: string }) => {
      const { attention } = buildCommandCenter({
        root: null, subagents: {}, workflows: [], questions: [],
        slots: slots.map(s => ({ ...s, ...(s.pending_approval_info ? { pending_approval_info: { ...s.pending_approval_info, ...mark } } : {}) })),
        approvals: approvals.map(a => ({ ...a, ...mark })),
      })
      // The row of the bell folds into the item, so the item is what says it.
      return build({ slots, attention, notes: [localRow('1700000301.0', { slot: 's1', deny_override: true })] })
    }
    expect(itemOf({ safety_flagged: '1' })).toMatchObject([{ id: 'session-approval:s1', noteTs: ['1700000301.0'], attention: { safety_flagged: '1' } }])
    const [plain] = itemOf({})
    expect(plain.kind === 'attention' && plain.attention.safety_flagged).toBeUndefined()
  })

  it("keeps the conductor a Crew Mode worker's request is answered with", () => {
    const attention: AttentionItem = { id: 'approval:w1:a1:i1', slot: 'w1', kind: 'approval', crewCard: 'lead', approval: { id: 'a1', slot: 'w1', deny_override: true } }
    const [item] = build({ slots: [slot('lead'), slot('w1')], attention: [attention] })
    expect(item.kind === 'attention' && item.attention).toMatchObject({ id: 'session-approval:w1', crewCard: 'lead' })
  })

  it('keeps a slotless local approval row, and a live row even once read', () => {
    const items = build({ notes: [localRow('1', { acked: true })] })
    expect(items.map(i => [i.kind, i.slot])).toEqual([['approval_row', undefined]])
  })

  it('drops a retired approval row', () => {
    expect(build({ notes: [localRow('1')], marks: { retiredApprovals: { 1: true }, dismissFailed: {} } })).toEqual([])
  })

  it('drops a read waiting note, and never lists a held one or one with no mark that it waits', () => {
    const items = build({ notes: [
      note('1', { inbox: 'waiting', acked: true }),
      note('2'),
      note('3', { inbox: 'held' }),
    ] })
    expect(items).toEqual([])
  })

  it('lists what was already waiting when the setting was turned on: a marked note, and a critical one', () => {
    const items = build({ notes: [note('1', { waits: true }), note('2'), note('3', { priority: 'critical' })] })
    expect(items.map(i => i.id)).toEqual(['note:1', 'note:3'])
  })

  it('puts an item whose source names no time after the timed ones, in source order', () => {
    const items = build({
      slots: [slot('s1'), slot('s2')],
      attention: [
        { id: 'session-input:s1', slot: 's1', kind: 'open_session' },
        { id: 'session-input:s2', slot: 's2', kind: 'open_session' },
      ],
      notes: [note('1700000000.0', { inbox: 'waiting' })],
    })
    expect(items.map(i => i.id)).toEqual(['note:1700000000.0', 'session-input:s1', 'session-input:s2'])
  })

  it('never folds an asks_user note, which names no reply, into a live choice', () => {
    const followUp: AttentionItem = { id: 'options:s1:t:A', slot: 's1', kind: 'question',
      question: { slot: 's1', followUp: true, questions: [{ question: '', options: [{ label: 'A' }] }] } }
    // The body lists the same choices, which two questions can share: folded, answering
    // one would read the other.
    const asks = note('1700000000.0', { inbox: 'waiting', asks_user: true, slot: 's1', body: '1. A' })
    const items = build({ slots: [slot('s1', { has_options: true, options: ['A'], options_ts: 't' })], attention: [followUp], notes: [asks] })
    expect(items.map(i => i.id).sort()).toEqual(['note:1700000000.0', 'options:s1:t:A'])
    const live = items.find(i => i.id === 'options:s1:t:A')
    expect(live?.kind === 'attention' && live.noteTs).toEqual([])
  })

  it("folds a Bot's reply note into the live choice cut from the same reply, and only that one", () => {
    const followUp: AttentionItem = { id: 'options:m1:r1:Red', slot: 'm1', kind: 'question',
      question: { slot: 'm1', followUp: true, questions: [{ question: '', options: [{ label: 'Red' }] }] } }
    const offering = slot('m1', { has_options: true, options: ['Red'], options_ts: 'r1' })
    // No asks_user: a Bot's DM reply note is marked by the reply it was cut from.
    const reply = note('1700000000.0', { inbox: 'waiting', slot: 'm1', channel: 'system.member', reply_ts: 'r1' })
    const folded = build({ slots: [offering], attention: [followUp], notes: [reply] })
    expect(folded.map(i => i.id)).toEqual(['options:m1:r1:Red'])
    expect(folded[0].kind === 'attention' && folded[0].noteTs).toEqual(['1700000000.0'])
    // A note cut from an earlier reply is another wait.
    const earlier = { ...reply, reply_ts: 'r0' }
    expect(build({ slots: [offering], attention: [followUp], notes: [earlier] }).map(i => i.id).sort())
      .toEqual(['note:1700000000.0', 'options:m1:r1:Red'])
    // With the chat closed the note is the only thing that says so: listed alone.
    expect(build({ slots: [], attention: [], notes: [reply] }).map(i => i.id)).toEqual(['note:1700000000.0'])
    // A queued message may be the answer: the chat offers no choice, and its note is no wait
    // of its own. Another wait's note still is, and so is this one while the chat runs on.
    const queued = { ...offering, queue_depth: 1 }
    expect(build({ slots: [queued], attention: [], notes: [reply] })).toEqual([])
    expect(build({ slots: [queued], attention: [], notes: [earlier] }).map(i => i.id)).toEqual(['note:1700000000.0'])
    expect(build({ slots: [{ ...queued, running: true }], attention: [], notes: [reply] }).map(i => i.id)).toEqual(['note:1700000000.0'])
  })

  it("lists a KAS workflow ask note once, as its chat's Open chat item, and every other note on its own", () => {
    const chat: AttentionItem = { id: 'session-input:wf', slot: 'wf', kind: 'open_session' }
    const ask = note('1700000000.0', { inbox: 'waiting', slot: 'wf', channel: 'system.approval', kas_ask: 'wf-1:n2' })
    const folded = build({ slots: [slot('wf', { needs_input: true })], attention: [chat], notes: [ask] })
    expect(folded.map(i => i.id)).toEqual(['session-input:wf'])
    expect(folded[0].kind === 'attention' && folded[0].noteTs).toEqual(['1700000000.0'])
    // A dead turn, a refused cron run, a pending config change: no reply, choices or
    // ask named, so none is folded into a live item, even in the same chat.
    const followUp: AttentionItem = { id: 'options:wf:t:A', slot: 'wf', kind: 'question',
      question: { slot: 'wf', followUp: true, questions: [{ question: '', options: [{ label: 'A' }] }] } }
    const others = [
      note('1700000000.1', { inbox: 'waiting', slot: 'wf', channel: 'system.turn' }),
      note('1700000000.2', { inbox: 'waiting', channel: 'system.cron' }),
      note('1700000000.3', { inbox: 'waiting', slot: 'wf' }),
    ]
    const items = build({ slots: [slot('wf', { has_options: true, options: ['A'], options_ts: 't' })], attention: [followUp, chat], notes: others })
    expect(items.filter(i => i.kind === 'note')).toHaveLength(3)
  })

  it('lists a chat that waits on something only the chat can answer, once, with Open chat', () => {
    const waits = slot('s1', { needs_full_chat: true, last_activity_ts: '2026-12-22T07:00:00Z' })
    const items = build({ slots: [waits, slot('s2')], attention: [], notes: [] })
    expect(items.map(i => i.id)).toEqual(['full-chat:s1'])
    expect(items[0].kind === 'attention' && items[0].attention.kind).toBe('open_session')
    // A chat another item already stands for is not listed twice.
    const asked: AttentionItem = { id: 'session-input:s1', slot: 's1', kind: 'open_session' }
    expect(build({ slots: [waits], attention: [asked], notes: [] }).map(i => i.id)).toEqual(['session-input:s1'])
  })

  it("names the Bot of a Bot's session and of the Bot's own thread", () => {
    const slots = [slot('member-scout', { mode: 'member', agent: 'Scout' }), slot('w', { mate_root: 'member-scout' }), slot('plain')]
    const byKey = new Map(slots.map(s => [s.key, s]))
    expect(botOfSlot('w', byKey)).toEqual({ slug: 'scout', name: 'Scout' })
    expect(botOfSlot('member-scout', byKey)).toEqual({ slug: 'scout', name: 'Scout' })
    expect(botOfSlot('plain', byKey)).toBeUndefined()
  })
})

describe('waitingNoteCount (tab title with Smart notification on)', () => {
  it('counts waiting unread notes and live approval rows only', () => {
    const notes = [
      note('1'), note('2', { waits: true, acked: true }), note('3', { inbox: 'held' }),
      note('4', { inbox: 'waiting' }), note('5', { inbox: 'waiting', acked: true }),
      localRow('6', { acked: true }), localRow('7'),
    ]
    expect(waitingNoteCount(notes, { retiredApprovals: { 7: true }, dismissFailed: {} })).toBe(2)
  })
})

describe("fleetSources: a Bot's sessions in the bell's inbox", () => {
  const thread = slot('member-scout', { mode: 'member', agent: 'Scout' })
  const fleet = (slots: ChatSlot[], botSessions: boolean, extra: Partial<Parameters<typeof buildCommandCenter>[0]> = {}) =>
    buildCommandCenter({ root: null, subagents: {}, workflows: [], questions: [], approvals: [], ...fleetSources(slots, botSessions), ...extra })

  it("lists a Bot session's native approval as its own answerable item, with no roll-up", () => {
    const slots = [thread, slot('w', { created_by: 'member-scout', mate_root: 'member-scout', pending_approval: true,
      pending_approval_info: { origin: 'native', request_id: 'r1', request_mid: 'm1', tool: 'shell', tool_input: 'ls', tool_kind: 'execute' } })]
    const attention = fleet(slots, true).attention
    expect(attention.map(a => [a.id, a.native, a.approval?.request_mid])).toEqual([['native-approval:w:r1:m1', true, 'm1']])
    expect(attention.some(a => a.mateChat)).toBe(false)
    const [item] = build({ attention, slots })
    expect(item.bot).toEqual({ slug: 'scout', name: 'Scout' })
  })

  it('lists each open approval of a session, and dismissing the first leaves the second', () => {
    const request = (n: number) => ({ origin: 'native' as const, request_id: `r${n}`, request_mid: `m${n}`, tool: 'shell', tool_input: `echo ${n}`, tool_kind: 'execute' })
    const slots = [slot('w', { pending_approval: true, pending_approval_info: { ...request(1), more: [request(2)] } })]
    const attention = fleet(slots, true).attention
    expect(attention.map(a => [a.id, a.approval?.request_mid, a.approval?.tool_input])).toEqual([
      ['native-approval:w:r1:m1', 'm1', 'echo 1'], ['native-approval:w:r2:m2', 'm2', 'echo 2']])
    expect(build({ attention, slots, dismissed: ['native:w:r1:m1'] }).map(i => i.id)).toEqual(['native-approval:w:r2:m2'])
  })

  it("lists a Bot session's question card", () => {
    const slots = [thread, slot('w', { created_by: 'member-scout', mate_root: 'member-scout', needs_input: true })]
    const questions = [{ slot: 'w', ask_id: 'q1', questions: [{ question: 'Which?', options: [{ label: 'A' }, { label: 'B' }] }] }]
    expect(fleet(slots, true, { questions }).attention.map(a => [a.id, a.kind])).toEqual([['question:w:q1', 'question']])
  })

  it('keeps a Slack chat the session list leaves out while it offers a choice, and only then', () => {
    const slack = (extra: Partial<ChatSlot>) => slot('slack_1', { slack_list_hidden: true, ...extra })
    const offering = [slack({ has_options: true, options: ['A', 'B'], options_ts: 't1' })]
    expect(fleet(offering, true).attention.map(a => [a.slot, a.kind])).toEqual([['slack_1', 'question']])
    expect(fleetSources([slack({})], true).slots).toEqual([])
    // The All Dashboards scope follows the session list's own preference.
    expect(fleetSources(offering).slots).toEqual([])
  })

  it('leaves the All Dashboards scope exactly as it was', () => {
    const slots = [thread, slot('w', { created_by: 'member-scout', mate_root: 'member-scout', pending_approval: true }),
      slot('root', { crew_mode_root: true }), slot('worker', { crew_root: 'root', pending_approval: true })]
    expect(fleetSources(slots)).toEqual({ slots: crewModeView(slots), crewWaiting: crewWaitingApprovals(slots), mateWaiting: mateWaitingThreads(slots), flaggedBehind: {} })
    const before = buildCommandCenter({ root: null, subagents: {}, workflows: [], questions: [], approvals: [],
      slots: crewModeView(slots), crewWaiting: crewWaitingApprovals(slots), mateWaiting: mateWaitingThreads(slots) }, 0)
    expect(buildCommandCenter({ root: null, subagents: {}, workflows: [], questions: [], approvals: [], ...fleetSources(slots) }, 0)).toEqual(before)
    expect(before.attention.filter(a => a.mateChat).map(a => a.slot)).toEqual(['member-scout'])
    // With Bot sessions listed, the Bot's own item is gone and its session's is there.
    expect(fleet(slots, true).attention.some(a => a.mateChat)).toBe(false)
    expect(fleet(slots, true).attention.map(a => a.slot)).toContain('w')
  })
})

describe('the one wait rule (the table the gateway reads too)', () => {
  it('gives every case of test/fixtures/inbox_same_wait_cases.json', () => {
    for (const c of cases.same_wait) {
      const row = slot(c.chat.key, { has_options: true, options: c.chat.options, options_ts: c.chat.options_ts })
      expect(sameWait({ kind: 'agent', title: 't', body: '', ts: '1', ...c.note } as Notification, row), c.name).toBe(c.expect)
    }
    for (const c of cases.mirrors_chat_wait) {
      expect(mirrorsChatWait({ kind: 'agent', title: 't', body: '', ts: '1', ...c.note } as Notification, c.slot), c.name).toBe(c.expect)
    }
  })
})

describe('the rules the gateway copies (the table its route reads too)', () => {
  it('gives every case of test/fixtures/inbox_rule_cases.json', () => {
    for (const c of ruleCases.command_shaped) expect(dispatchIsCommandShaped(c.label), JSON.stringify(c.label)).toBe(c.expect)
    for (const c of ruleCases.offered) expect(offeredReplyOptions(c.row as ChatSlot), JSON.stringify(c.row)).toEqual(c.expect)
  })
})

describe("a conductor's waiting workers (the table the gateway's route reads too)", () => {
  type Case = {
    name: string; slots: object[]; items: { id: string; workers?: number; answerable: boolean; open?: string; flagged?: boolean }[]
    conductor_mode?: boolean; approvals?: object[]; dismissed?: string[]; dismisses?: string[]
  }
  const bell = (c: Case) => {
    const slots = c.slots.map(row => ({ messages: 0, running: false, ...row }) as unknown as ChatSlot)
    const { attention } = buildCommandCenter({ root: null, subagents: {}, workflows: [], questions: [],
      approvals: (c.approvals ?? []) as never, dismissed: c.dismissed, ...fleetSources(slots, true) }, 0)
    return { items: build({ attention, slots, dismissed: c.dismissed }), slotByKey: new Map(slots.map(row => [row.key, row])) }
  }

  it.each(crewCases.cases as Case[])('$name', c => {
    if (c.conductor_mode === false) turnOffCrewModeAsLts()
    const { items, slotByKey } = bell(c)
    const given = Object.fromEntries(items.map(item => {
      if (item.kind !== 'attention') throw new Error(item.kind)
      const a = item.attention
      return [serverIdsFor(item, slotByKey)[0], { workers: a.crewCount, answerable: !!a.approval && !a.crewCard, open: a.crewCard ?? a.slot, flagged: !!a.safety_flagged }]
    }))
    expect(given).toEqual(Object.fromEntries(c.items.map(want => [want.id, {
      workers: want.workers, answerable: want.answerable, open: want.open ?? given[want.id]?.open, flagged: !!want.flagged,
    }])))
    expect(items).toHaveLength(c.items.length)
    const crew = items.find(item => item.kind === 'attention' && item.attention.crewCount !== undefined)
    if (c.dismisses) expect(dismissIdsFor(crew!, slotByKey).sort()).toEqual([...c.dismisses].sort())
  })

  it("uses the oldest counted worker's own fallback stamp, not its conductor's", () => {
    const c = crewCases.cases[0]
    const [lead, first, second] = c.slots
    const { items } = bell({ ...c, slots: [
      { ...lead, last_activity_ts: '2026-12-16T09:00:00Z' },
      { ...first, last_activity_ts: '2026-12-16T09:30:00Z', last_turn_ts: '2026-12-16T08:00:00Z' },
      { ...second, last_turn_ts: '2026-12-16T09:20:00Z', last_ts: '2026-12-16T09:10:00Z' },
    ] })
    expect(items).toHaveLength(1)
    expect(items[0].at).toBe(Date.parse('2026-12-16T09:20:00Z'))
  })

  it("keys the conductor's card by the requests it counts, so a worker's next one is another wait", () => {
    const [two, ...rest] = (crewCases.cases as Case[]).filter(c => c.slots.length === 3 && c.items[0]?.workers === 2)
    expect(rest.length).toBeGreaterThan(0)
    const key = (c: Case) => { const { items, slotByKey } = bell(c); return waitKey(items[0], slotByKey) }
    expect(key({ ...two, slots: two.slots.slice(0, 2) })).not.toBe(key(two))
    expect(key({ ...two, slots: [...two.slots].reverse() })).toBe(key(two))
  })
})
