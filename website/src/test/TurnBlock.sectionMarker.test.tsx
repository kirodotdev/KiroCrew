/**
 * A section marker is never folded away with the steps around it. It marks the
 * boundary between two units of work, so a collapsed or fan-out-folded turn that
 * hid it would show no boundary at all.
 */
import { describe, it, expect, beforeEach, afterEach } from 'vitest'
import { act, cleanup, render, screen } from '@testing-library/react'
import type { ReactNode } from 'react'
import TurnBlock from '../pages/chat/TurnBlock'
import { groupDisplayItems, applyRunningState } from '../pages/chat/groupDisplayItems'
import type { TurnItem } from '../pages/chat/types'
import type { ChatMessage } from '../types'
import { loadChatConfig, saveChatConfig } from '../pages/chat/ChatSettings'
import { SectionMarkerGate } from '../pages/chat/SectionMarkerRow'

beforeEach(() => {
  localStorage.clear()
  act(() => { saveChatConfig({ ...loadChatConfig(), showSectionMarkers: true }) })
})
afterEach(() => cleanup())

const renderTurnItem = (it: TurnItem): ReactNode => {
  if (it.kind !== 'single') return <div key={`g${it.startIdx}`} data-testid="row-group" />
  const row = <div data-testid={`row-${it.msg.role}`}>{it.msg.content}</div>
  return it.msg.role === 'section_marker'
    ? <SectionMarkerGate key={`m${it.msg.ts}`}>{row}</SectionMarkerGate>
    : <div key={`m${it.msg.ts}`}>{row}</div>
}

let seq = 0
const tool = (): ChatMessage => ({ role: 'tool', content: '🔧 Running: grep', ts: `${++seq}` })
const text = (s: string): ChatMessage => ({ role: 'assistant', content: s, ts: `${++seq}` })
const marker = (): ChatMessage => ({
  role: 'section_marker', content: '— End of section: item-41 —', ts: `${++seq}`,
  meta: { label: 'item-41' },
})

describe('a collapsed turn', () => {
  it('keeps a section marker visible where it was written', () => {
    seq = 0
    const messages: ChatMessage[] = [
      { role: 'user', content: 'review the queue', ts: `${++seq}` },
      tool(), marker(), tool(),
      text('item-41 is done and item-42 is next in the queue.'),
    ]
    const items = applyRunningState(groupDisplayItems(messages), false)
    const turn = items.find(i => i.kind === 'turn')
    expect(turn).toBeTruthy()
    const { container } = render(<TurnBlock turn={turn as never} renderItem={renderTurnItem} collapseAll disclosureKey="t" />)
    const row = screen.getByTestId('row-section_marker')
    expect(row.closest('[data-collapsed="true"]')).toBeNull()
    const turnItems = (turn as Extract<typeof turn, { kind: 'turn' }>).items
    const toolRows = turnItems.flatMap((it, i) => (it.kind === 'single' && it.msg.role === 'tool' ? [i] : []))
    const foldRows = container.querySelectorAll('[data-fold-row]')
    expect(toolRows.length).toBe(2)
    expect(toolRows.every(i => foldRows[i].getAttribute('data-collapsed') === 'true')).toBe(true)
  })
})

describe('a collapsed turn with the setting off', () => {
  const foldOf = (messages: ChatMessage[]) => {
    const turn = applyRunningState(groupDisplayItems(messages), false).find(i => i.kind === 'turn')
    const { container, unmount } = render(<TurnBlock turn={turn as never} renderItem={renderTurnItem} collapseAll disclosureKey="t" />)
    const summary = container.querySelector('button[aria-expanded]')?.textContent
    const folded = container.querySelectorAll('[data-collapsed="true"]').length
    const markerShown = screen.queryByTestId('row-section_marker') !== null
    unmount()
    return { summary, folded, markerShown }
  }

  it('folds as if the marker were not there', () => {
    act(() => { saveChatConfig({ ...loadChatConfig(), showSectionMarkers: false }) })
    seq = 0
    const user: ChatMessage = { role: 'user', content: 'review the queue', ts: `${++seq}` }
    const a = tool(), b = tool(), m = marker()
    const done = text('item-41 is done and item-42 is next in the queue.')
    const without = foldOf([user, a, b, done])
    const withOff = foldOf([user, a, m, b, done])
    expect(withOff.markerShown).toBe(false)
    expect(without.summary).toBe('Worked through 2 steps')
    expect(withOff.summary).toBe(without.summary)
    expect(withOff.folded).toBe(without.folded)
  })
})
