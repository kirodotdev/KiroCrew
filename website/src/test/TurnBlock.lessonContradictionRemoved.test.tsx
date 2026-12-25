/**
 * The row naming a lesson the contradiction check removed is never folded away
 * with the steps of the turn it lands in. The gateway writes it as a `notice` row
 * tagged `meta.kind: 'lesson_contradiction_removed'` once the saving turn ends, so
 * a recovery that resumes the turn replies below it, and under the default
 * `collapseAllSteps` every untagged row before the answer folds into the steps pane.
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

const NOTICE = 'Removed a saved lesson because a new lesson contradicts it. Removed: "Always indent with tabs."; new: "Never use tabs; indent with 4 spaces."'

let seq = 0
const tool = (): ChatMessage => ({ role: 'tool', content: 'Tool: learn_add', ts: `${++seq}` })
const notice = (meta?: Record<string, unknown>): ChatMessage => ({
  role: 'notice', content: NOTICE, cls: 'msg msg-warn', ts: `${++seq}`, ...(meta ? { meta } : {}),
})

function collapsedTurn(rows: ChatMessage[]) {
  const messages: ChatMessage[] = [{ role: 'user', content: 'Indent with 4 spaces from now on.', ts: 'u' }, ...rows]
  const turn = applyRunningState(groupDisplayItems(messages), false).find(i => i.kind === 'turn')
  expect(turn).toBeTruthy()
  return render(<TurnBlock turn={turn as never} renderItem={renderTurnItem} collapseAll disclosureKey="t" />)
}

describe('a collapsed turn', () => {
  it('keeps the lesson-removed row visible once the reply has finished', () => {
    seq = 0
    const { container } = collapsedTurn([
      tool(), notice({ kind: 'lesson_contradiction_removed' }), tool(),
      { role: 'assistant', content: 'Saved: indent with 4 spaces.', ts: '90' },
    ])
    const row = screen.getByTestId('row-notice')
    expect(row.textContent).toBe(NOTICE)
    expect(row.closest('[data-collapsed="true"]')).toBeNull()
    // Only the two tool rows fold.
    expect(container.querySelectorAll('[data-collapsed="true"]')).toHaveLength(2)
  })

  it('folds the same row when it carries no tag', () => {
    seq = 0
    collapsedTurn([tool(), notice(), tool(), { role: 'assistant', content: 'Saved: indent with 4 spaces.', ts: '90' }])
    expect(screen.getByTestId('row-notice').closest('[data-collapsed="true"]')).not.toBeNull()
  })
})
