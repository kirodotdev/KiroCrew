/**
 * The answer to the person stays on screen when its turn then reads a notice about work
 * that runs beside it (a workflow's step, a background job) and says something about it.
 * The gateway marks such an answer with `meta.answer_before_notice`.
 */
import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import type { ReactNode } from 'react'
import TurnBlock from '../pages/chat/TurnBlock'
import { groupDisplayItems, applyRunningState } from '../pages/chat/groupDisplayItems'
import type { TurnItem } from '../pages/chat/types'
import type { ChatMessage } from '../types'

const ANSWER = 'A lighthouse warns ships of rocks and shows them the way into a harbour.'
const STEP_A = 'Step a of the quick workflow finished. The other steps are still running.'
const STEP_B = 'Step b of the quick workflow finished. The other steps are still running.'
const LAST = 'The quick workflow finished. All five steps reported success at the end.'

const renderTurnItem = (it: TurnItem): ReactNode => (
  it.kind === 'single'
    ? <div key={`m${it.msg.ts}`}>{it.msg.content}</div>
    : <div key={`g${it.startIdx}`} data-testid="row-group" />
)

/** The replies on screen once the turn has settled, with no click. */
const repliesOnScreen = (replies: { text: string; answered?: boolean }[]) => {
  const messages: ChatMessage[] = [
    { role: 'user', content: 'Run the workflow and tell me what a lighthouse is for.', ts: '1' },
    { role: 'tool', content: 'Tool: Run Workflow', ts: '2' },
    ...replies.map(({ text, answered }, i): ChatMessage => (
      { role: 'assistant', content: text, ts: String(3 + i), meta: answered ? { answer_before_notice: true } : undefined }
    )),
  ]
  const turn = applyRunningState(groupDisplayItems(messages), false).find(i => i.kind === 'turn')
  render(<TurnBlock turn={turn as never} renderItem={renderTurnItem} collapseAll disclosureKey="t" />)
  return replies.map(r => r.text).filter(text => {
    const row = screen.queryByText(text)
    return row !== null && row.closest('[data-collapsed="true"]') === null
  })
}

describe('a settled turn that read a notice after its answer', () => {
  it('keeps the answer on screen beside what the agent said about the notice', () => {
    expect(repliesOnScreen([{ text: ANSWER, answered: true }, { text: LAST }])).toEqual([ANSWER, LAST])
  })

  it('folds what the agent said about each earlier notice', () => {
    expect(repliesOnScreen([
      { text: ANSWER, answered: true }, { text: STEP_A, answered: true }, { text: STEP_B, answered: true }, { text: LAST },
    ])).toEqual([ANSWER, LAST])
  })

  it('folds a reply that carries no mark, as before', () => {
    expect(repliesOnScreen([{ text: ANSWER }, { text: LAST }])).toEqual([LAST])
  })
})
