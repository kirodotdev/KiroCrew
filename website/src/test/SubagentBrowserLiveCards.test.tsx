import { describe, it, expect, vi } from 'vitest'
import { screen } from '@testing-library/react'
import { renderWithProviders, createTestStore } from './helpers'
import type { RootState } from '../store'
import type { SubagentActivity } from '../types'

vi.mock('../pages/chat/BrowserLiveCard', () => ({
  default: (p: { sessionKey: string; anchorKey: string; running: boolean }) => (
    <div data-testid="card" data-session={p.sessionKey} data-anchor={p.anchorKey} data-running={String(p.running)} />
  ),
}))

import SubagentBrowserLiveCards, { subagentBrowserLiveKey } from '../pages/chat/SubagentBrowserLiveCards'

type ChatState = RootState['chat']

function agent(id: string, status: SubagentActivity['status']): SubagentActivity {
  return { id, task: 't', agent: 'kirocrew', status, streaming: '', lastTool: '', startedAt: 0, elapsed: 0, toolCount: 0, stalled: false } as SubagentActivity
}

describe('SubagentBrowserLiveCards', () => {
  it('draws one card per launched run, keyed by the run, live while it runs', () => {
    const store = createTestStore({
      chat: {
        activeSlot: 'chat-1',
        subagents: { a1: agent('a1', 'running'), b2: agent('b2', 'done') },
        subagentQueued: {},
      } as unknown as ChatState,
    })
    renderWithProviders(<SubagentBrowserLiveCards ids={['a1', 'b2', 'c3']} slot="chat-1" />, { store })
    const cards = screen.getAllByTestId('card')
    expect(cards.map(c => [c.dataset.session, c.dataset.anchor, c.dataset.running])).toEqual([
      ['subagent_a1', 'subagent:a1', 'true'],
      ['subagent_b2', 'subagent:b2', 'false'],
      ['subagent_c3', 'subagent:c3', 'false'],
    ])
  })

  it('reads a background slot from its own activity bucket', () => {
    const store = createTestStore({
      chat: {
        activeSlot: 'chat-2',
        subagents: {},
        slotActivity: { 'chat-1': { subagents: { a1: agent('a1', 'tool') } } },
        subagentQueued: {},
      } as unknown as ChatState,
    })
    renderWithProviders(<SubagentBrowserLiveCards ids={['a1']} slot="chat-1" />, { store })
    expect(screen.getByTestId('card').dataset.running).toBe('true')
  })

  it('folds the colon of the run key as the gateway does', () => {
    expect(subagentBrowserLiveKey('a1b2')).toBe('subagent_a1b2')
  })
})
