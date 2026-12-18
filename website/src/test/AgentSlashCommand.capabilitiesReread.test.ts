import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { createTestStore } from './helpers'
import type { ChatSlot } from '../types'
import type { RootState } from '../store'

// The agent pickers and the agent-cycle shortcut re-read a chat's selection
// capabilities after a switch, because the gateway reset the session the cached
// answer describes. A typed `/agent <name>` makes the same switch and must too.

const { mockChatSlotAgent } = vi.hoisted(() => ({ mockChatSlotAgent: vi.fn() }))

vi.mock('../api/client', async (importActual) => {
  const actual = await importActual<typeof import('../api/client')>()
  return {
    ApiError: actual.ApiError,
    api: new Proxy({ chatSlotAgent: mockChatSlotAgent }, {
      get: (t, prop) => {
        if (prop in t) return (t as Record<string, unknown>)[prop as string]
        return vi.fn().mockResolvedValue({})
      },
    }),
    SEARCH_MIN_CHARS: 2,
  }
})

import { ApiError } from '../api/client'
import { queryClient } from '../api/queryClient'
import { interceptSlashCommand } from '../pages/chat/ChatInput'

const SLOT = 'chat-1'
const OTHER = 'chat-2'
const capsKey = (key: string) => ['slot-selection-capabilities', key]

const slot = (key: string): ChatSlot => ({
  key, title: key, messages: 1, running: false, mode: '', created: '', last_ts: '',
  pending_approval: false, waiting_for_input: false, last_activity_ts: undefined,
  agent: 'kirocrew',
} as ChatSlot)

function store() {
  return createTestStore({
    dashboard: { slots: [slot(SLOT), slot(OTHER)] } as unknown as RootState['dashboard'],
  })
}

const oldAnswer = { known: true, effort_supported: true, effort_levels: ['low', 'high'] }
const invalidated = (key: string) => queryClient.getQueryState(capsKey(key))?.isInvalidated ?? false

describe('/agent <name> re-reads the chat\'s selection capabilities', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    queryClient.clear()
    queryClient.setQueryData(capsKey(SLOT), oldAnswer)
    queryClient.setQueryData(capsKey(OTHER), oldAnswer)
    mockChatSlotAgent.mockImplementation(async (_s: string, agent: string, kind?: string) =>
      ({ ok: true, agent, agent_kind: kind ?? '', workspace: 'default' }))
  })
  afterEach(() => { queryClient.clear() })

  it('marks the switched chat\'s cached answer stale, and only that chat\'s', async () => {
    const result = await interceptSlashCommand('/agent fable', SLOT, store().dispatch)

    expect(result).toEqual({ intercepted: true })
    expect(invalidated(SLOT)).toBe(true)
    expect(invalidated(OTHER)).toBe(false)
  })

  it('does it on every switch in a row', async () => {
    const s = store()
    let reread = 0
    for (const name of ['fable', 'kiro_planner', 'team.reviewer', 'kirocrew', 'fable']) {
      queryClient.setQueryData(capsKey(SLOT), oldAnswer)
      await interceptSlashCommand(`/agent ${name}`, SLOT, s.dispatch)
      if (invalidated(SLOT)) reread += 1
    }
    expect(reread).toBe(5)
  })

  it('leaves the answer alone when the switch is refused', async () => {
    mockChatSlotAgent.mockRejectedValue(new ApiError(409, 'no such agent'))

    const result = await interceptSlashCommand('/agent nobody', SLOT, store().dispatch)

    expect(result).toMatchObject({ intercepted: true, failed: true })
    expect(invalidated(SLOT)).toBe(false)
  })
})
