/**
 * The Shared Crew memory-change notice is never folded away with the tool steps
 * around it: it lands mid-turn, beside the "Lesson saved" card, and it is the
 * only row that names who replaced the Crew preference. A collapsed turn (the
 * default `collapseAllSteps`) keeps it in view once the reply has finished.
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
    ? <div key={`m${it.msg.ts}`} data-testid={`row-${it.msg.role}-${String(it.msg.meta?.kind ?? '')}`}>{it.msg.content}</div>
    : <div key={`g${it.startIdx}`} data-testid="row-group" />
)

let seq = 0
const tool = (): ChatMessage => ({ role: 'tool', content: 'Tool: learn_add', ts: `${++seq}` })
const text = (s: string): ChatMessage => ({ role: 'assistant', content: s, ts: `${++seq}` })
const memoryNotice = (): ChatMessage => ({
  role: 'assistant', content: 'Bob changed a Crew preference: Always answer in British English', cls: 'msg msg-a', ts: `${++seq}`,
  meta: { kind: 'memory_change', memory_change: { actor: { id: 'p', kind: 'human', name: 'Bob' }, category: 'preference', new: 'Always answer in British English', old: ['Always answer in American English'] } },
})

describe('a collapsed turn', () => {
  it('keeps the memory-change notice visible once the reply has finished', () => {
    seq = 0
    const messages: ChatMessage[] = [
      { role: 'user', content: 'Remember for this Crew: always answer in British English.', ts: `${++seq}` },
      tool(), memoryNotice(), tool(),
      text('Saved. This newer preference replaces the older rule that said American English.'),
    ]
    const items = applyRunningState(groupDisplayItems(messages), false)
    const turn = items.find(i => i.kind === 'turn')
    expect(turn).toBeTruthy()
    render(<TurnBlock turn={turn as never} renderItem={renderTurnItem} collapseAll disclosureKey="t" />)
    const row = screen.getByTestId('row-assistant-memory_change')
    expect(row.textContent).toBe('Bob changed a Crew preference: Always answer in British English')
    expect(row.closest('[data-collapsed="true"]')).toBeNull()
    expect(screen.queryAllByTestId('row-tool-')).toHaveLength(0)
  })
})
