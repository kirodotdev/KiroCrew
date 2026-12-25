import { describe, it, expect, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import type { ReactNode } from 'react'
import type { ChatMessage } from '../types'
import type { TurnItem } from '../pages/chat/types'
import ChatMessageList from '../app-sdk/ChatMessageList'
import { withLiveThinking } from '../app-sdk/liveThinking'

vi.mock('../pages/chat/ThinkingBlock', () => ({
  default: ({ content }: { content: string }) => <div data-testid="thinking-block">{content}</div>,
}))
vi.mock('../pages/chat/AssistantMessage', () => ({
  default: ({ content }: { content: string }) => <div data-testid="assistant-message">{content}</div>,
}))
vi.mock('../pages/chat/UserMessage', () => ({
  default: ({ content }: { content: string }) => <div data-testid="user-message">{content}</div>,
}))
vi.mock('../pages/chat/CollapsibleToolGroup', () => ({
  default: ({ children }: { children?: ReactNode }) => <div data-testid="group">{children}</div>,
}))
vi.mock('../pages/chat/TurnBlock', () => ({
  default: ({ turn, renderItem }: { turn: { items: TurnItem[] }; renderItem: (item: TurnItem, i: number) => ReactNode }) => (
    <div>{turn.items.map((item, i) => <div key={i}>{renderItem(item, i)}</div>)}</div>
  ),
}))

const row = (role: string, content = role): ChatMessage => ({ role, content, cls: '' })

describe('withLiveThinking', () => {
  it.each([
    ['above the open reply text', [row('user'), row('tool'), row('streaming')], ['user', 'tool', 'thinking', 'streaming']],
    ['after a tool called since the reply text began', [row('user'), row('streaming'), row('tool')], ['user', 'streaming', 'tool', 'thinking']],
    ['after the rows when no reply text has begun', [row('user'), row('tool')], ['user', 'tool', 'thinking']],
  ])('places the reasoning %s', (_name, rows, roles) => {
    expect(withLiveThinking(rows, 'pondering').map(m => m.role)).toEqual(roles)
  })

  it("keys the row by its turn's prompt, so each turn's row has its own open state", () => {
    const turn = (mid: string) => [{ ...row('user'), meta: { mid } }, row('streaming')]
    const key = (rows: ChatMessage[]) => withLiveThinking(rows, 'pondering').find(m => m.role === 'thinking')?.meta?.liveThinking
    expect(key(turn('m-1'))).toBe(key(turn('m-1')))
    expect(key(turn('m-1'))).not.toBe(key(turn('m-2')))
  })

  it('uses a non-user turn opener for both transcript identities', () => {
    const cron = { ...row('inject'), ts: 'cron-1', meta: { injectKind: 'cron' } }
    const live = withLiveThinking([row('user'), cron, row('streaming')], 'pondering')
      .find(m => m.meta?.liveThinking)
    expect(live?.meta?.liveThinking).toBe('live-thinking:cron-1')
    expect(live?.meta?.clientTs).toBe('live-thinking:cron-1')
  })

  it.each([undefined, ''])('leaves the rows as they are with no reasoning (%j)', thinking => {
    const rows = [row('user'), row('streaming')]
    expect(withLiveThinking(rows, thinking)).toBe(rows)
  })
})

describe('ChatMessageList liveThinking', () => {
  it('draws the running turn reasoning as a reasoning row', () => {
    render(<ChatMessageList messages={[row('user', 'hi')]} running liveThinking="checking the logs first" />)
    expect(screen.getByTestId('thinking-block').textContent).toBe('checking the logs first')
  })

  it('draws no reasoning without it, and still none for a plain thinking row', () => {
    render(<ChatMessageList messages={[row('user', 'hi'), row('thinking', 'old trace')]} running />)
    expect(screen.queryByTestId('thinking-block')).toBeNull()
  })
})
