/**
 * The session-start notice that a tool was refused to the agent, or withheld from
 * it, is not folded away with the steps of the turn it lands in. The gateway tags
 * that `notice` row `meta.kind: 'tools_withheld'`. The same row without the tag
 * holds only information, and folds under the default `collapseAllSteps`.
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

const REFUSED = '⚠ Agent reader refuses every shell command.'
const INFO = 'ℹ Agent reader is defined in this folder and in your own agents folder.'
const TAG = { kind: 'tools_withheld' }

const row = (role: ChatMessage['role'], content: string, ts: string, meta?: Record<string, unknown>): ChatMessage => ({
  role, content, ts, ...(meta ? { meta } : {}),
})
const tool = (ts: string) => row('tool', '🔧 Running: tool_search', ts)
const answer = row('assistant', 'Done.', '90')

function collapsedTurn(rows: ChatMessage[]) {
  const messages = [row('user', 'List the files.', '0'), ...rows]
  const turn = applyRunningState(groupDisplayItems(messages), false).find(i => i.kind === 'turn')
  expect(turn).toBeTruthy()
  return render(<TurnBlock turn={turn as never} renderItem={renderTurnItem} collapseAll disclosureKey="t" />)
}

const isFolded = (text: string) => screen.getByText(text).closest('[data-collapsed="true"]') !== null

describe('a collapsed turn', () => {
  it('keeps a refused-tool notice visible, once, beside one tool call', () => {
    const { container } = collapsedTurn([row('notice', REFUSED, '1', TAG), tool('2'), answer])
    expect(screen.getAllByText(REFUSED)).toHaveLength(1)
    expect(isFolded(REFUSED)).toBe(false)
    expect(container.querySelectorAll('[data-collapsed="true"]')).toHaveLength(1)
  })

  it('keeps it visible beside a second notice row, which folds', () => {
    collapsedTurn([row('notice', REFUSED, '1', TAG), row('notice', INFO, '2'), tool('3'), answer])
    expect(isFolded(REFUSED)).toBe(false)
    expect(isFolded(INFO)).toBe(true)
  })

  it('folds an information-only row', () => {
    collapsedTurn([row('notice', INFO, '1'), tool('2'), answer])
    expect(isFolded(INFO)).toBe(true)
  })
})
