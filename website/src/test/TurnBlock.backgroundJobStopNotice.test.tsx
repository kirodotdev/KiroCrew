/**
 * A notice that Kiro Crew stopped a background job stays on screen after the turn.
 * The job's end starts a turn of its own, and the agent's reply in it would fold the
 * notice with the steps before it. The other background-job rows still fold.
 */
import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import type { ReactNode } from 'react'
import TurnBlock from '../pages/chat/TurnBlock'
import { groupDisplayItems, applyRunningState } from '../pages/chat/groupDisplayItems'
import type { TurnItem } from '../pages/chat/types'
import type { ChatMessage } from '../types'

const renderTurnItem = (it: TurnItem): ReactNode => (
  it.kind === 'single'
    ? <div key={`m${it.msg.ts}`} data-testid={`row-${it.msg.role}`}>{it.msg.content}</div>
    : <div key={`g${it.startIdx}`} data-testid="row-group" />
)

/** Whether the row with *meta* is on screen once the turn has settled, with no click. */
const noticeOnScreen = (meta: Record<string, unknown>) => {
  const messages: ChatMessage[] = [
    { role: 'user', content: 'Start the nightly export in the background.', ts: '1' },
    { role: 'tool', content: 'Tool: shell', ts: '2' },
    { role: 'assistant', content: 'STARTED', ts: '3' },
    { role: 'notice', content: 'the notice', cls: 'msg msg-warn', ts: '4', meta },
    { role: 'assistant', content: 'Kiro Crew stopped the nightly export to free memory.', ts: '5' },
  ]
  const turn = applyRunningState(groupDisplayItems(messages), false).find(i => i.kind === 'turn')
  render(<TurnBlock turn={turn as never} renderItem={renderTurnItem} collapseAll disclosureKey="t" />)
  const row = screen.queryByText('the notice')
  return row !== null && row.closest('[data-collapsed="true"]') === null
}

describe('a settled turn', () => {
  it.each([
    ['a stopped job', { kind: 'background_job_stop', notice: 'background_job_memory_stopped' }],
    ['a job the host memory guard stopped', { kind: 'compaction', notice: 'memory_guard' }],
    ["a workflow run that a Dashboard card's turn started", { kas_event: { type: 'card_turn_stopped' } }],
  ])('keeps the notice of %s on screen', (_name, meta) => {
    expect(noticeOnScreen(meta)).toBe(true)
  })

  it.each([
    ['background job', { kind: 'background_tasks' }],
    ['compaction', { kind: 'compaction' }],
  ])('folds a routine %s row', (_name, meta) => {
    expect(noticeOnScreen(meta)).toBe(false)
  })
})
