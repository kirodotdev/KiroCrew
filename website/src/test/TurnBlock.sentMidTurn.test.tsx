/**
 * A message the person sends while the agent works joins the running turn: as a steer
 * the turn reads at its next step, or as a queued send that runs after it. Either way
 * the agent's answer to it is rarely the last text below it, and collapse-all must
 * still show that answer: folding it reads to the person as a message the agent ignored.
 */
import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import type { ReactNode } from 'react'
import TurnBlock from '../pages/chat/TurnBlock'
import { groupDisplayItems, applyRunningState } from '../pages/chat/groupDisplayItems'
import type { DisplayItem, TurnItem } from '../pages/chat/types'
import type { ChatMessage } from '../types'

const ANSWER = 'The Edit button sits in the bar at the bottom right of the line item panel.'
const NARRATION = 'Back to the switchboard: saving the page with the answer buttons now.'
const LAST = 'The switchboard update is live. Each waiting item now has two answer buttons.'

const FIRST_DONE = 'The requisition is submitted for approval with the new account string set.'
const QUEUED_ACK = 'Publishing revision 2 now, then starting the design gate you asked for.'
const QUEUED_DONE = 'Both are underway: revision 2 is published and the design gate is being built.'
const LATER = 'A watch reported that the Auth-Gateway pipeline promoted to production.'

const STATS = { turn_stats: { elapsed_ms: 1000 } }

const renderTurnItem = (it: TurnItem): ReactNode => (
  it.kind === 'single'
    ? <div key={`m${it.msg.ts}`}>{it.msg.content}</div>
    : <div key={`g${it.startIdx}`} data-testid="row-group" />
)

/** Of `texts`, the ones on screen once `turn` has settled under collapse-all, with no click. */
const shownIn = (turn: DisplayItem, texts: string[]) => {
  render(<TurnBlock turn={turn} renderItem={renderTurnItem} collapseAll disclosureKey="t" />)
  return texts.filter(text => {
    const row = screen.queryByText(text)
    return row !== null && row.closest('[data-collapsed="true"]') === null
  })
}

/** Of `texts`, the ones on screen once the last turn block has settled, with no click. */
const onScreen = (messages: ChatMessage[], texts: string[]) => {
  const turns = applyRunningState(groupDisplayItems(messages.map((m, i) => ({ ...m, ts: String(i + 1) }))), false)
    .filter(i => i.kind === 'turn')
  return shownIn(turns[turns.length - 1], texts)
}

const tool = (name: string): ChatMessage => ({ role: 'tool', content: `Tool: ${name}`, ts: '' })
const say = (content: string, meta?: ChatMessage['meta']): ChatMessage => ({ role: 'assistant', content, ts: '', meta })

/** A steer, then the agent's replies with a tool call between each two. */
const afterSteer = (meta: ChatMessage['meta'], replies: string[]) => onScreen([
  { role: 'user', content: 'Fix the requisition, then add answer buttons to the switchboard.', ts: '' },
  tool('Save the dashboard page'),
  { role: 'user', content: 'How did you do it? Where was the edit button?', ts: '', meta },
  ...replies.flatMap((text, i) => (i < replies.length - 1 ? [say(text), tool('Apply the dashboard page')] : [say(text, STATS)])),
], replies)

describe('a settled turn that opens on a steer', () => {
  it('keeps the answer to the steer on screen beside the turn\'s last text', () => {
    expect(afterSteer({ steer: true, steerState: 'consumed' }, [ANSWER, NARRATION, LAST])).toEqual([ANSWER, LAST])
  })

  it('keeps it for a steer written before steers had a state', () => {
    expect(afterSteer({ steer: true }, [ANSWER, LAST])).toEqual([ANSWER, LAST])
  })

  it('folds as before after a steer the running turn did not take', () => {
    expect(afterSteer({ steer: true, steerState: 'requeued' }, [ANSWER, LAST])).toEqual([LAST])
  })

  it('folds as before after an ordinary message', () => {
    expect(afterSteer(undefined, [ANSWER, LAST])).toEqual([LAST])
  })

  it('keeps the answer, not the rest of the reply the steer cut, when it came mid-reply', () => {
    const cutHead = 'Saving the switchboard page now, and after that I will'
    const cutRest = 'apply it and check each waiting item shows both answer buttons.'
    expect(onScreen([
      { role: 'user', content: 'Fix the requisition, then add answer buttons to the switchboard.', ts: '' },
      tool('Save the requisition'),
      say(cutHead),
      { role: 'user', content: 'How did you do it? Where was the edit button?', ts: '', meta: { steer: true, steerState: 'consumed' } },
      say(cutRest),
      tool('Save the dashboard page'),
      say(ANSWER),
      tool('Apply the dashboard page'),
      say(LAST, STATS),
    ], [cutRest, ANSWER, LAST])).toEqual([ANSWER, LAST])
  })

  it('does not take a reasoning group for the tool step a cut reply runs up to', () => {
    // The app SDK's ChatMessageList wraps reasoning rows in a `group` item; the rest
    // of the cut reply still runs to the next tool call, not to that group.
    const cutRest = 'apply it and check each waiting item shows both answer buttons.'
    const single = (msg: ChatMessage, idx: number): TurnItem => ({ kind: 'single', msg: { ...msg, ts: String(idx + 1) }, idx })
    const items: TurnItem[] = [
      { kind: 'group', msgs: [{ role: 'thinking', content: 'Finishing the sentence first.', ts: '1' }], startIdx: 0 },
      single(say(cutRest), 1),
      single(tool('Save the dashboard page'), 2),
      single(say(ANSWER), 3),
      single(tool('Apply the dashboard page'), 4),
      single(say(LAST, STATS), 5),
    ]
    expect(shownIn({ kind: 'turn', items, complete: true, sentMidTurn: 'steerCutReply' }, [cutRest, ANSWER, LAST]))
      .toEqual([ANSWER, LAST])
  })
})

describe('a settled block that opens on a send queued behind the running turn', () => {
  const queued = (meta: ChatMessage['meta']) => onScreen([
    { role: 'user', content: 'Fix the requisition.', ts: '' },
    tool('Open the requisition'),
    { role: 'user', content: 'Publish revision 2, and build the design gate.', ts: '', meta },
    tool('Submit the requisition'),
    say(FIRST_DONE, STATS),
    say(QUEUED_ACK),
    tool('Publish revision 2'),
    say(QUEUED_DONE, STATS),
    tool('Read the pipeline'),
    say(LATER, STATS),
  ], [FIRST_DONE, QUEUED_ACK, QUEUED_DONE, LATER])

  it('keeps the last reply of each turn in it on screen', () => {
    expect(queued({ queuedEntryId: 'q1' })).toEqual([FIRST_DONE, QUEUED_DONE, LATER])
  })

  it('folds every reply but the last after an ordinary message, as before', () => {
    expect(queued(undefined)).toEqual([LATER])
  })
})
