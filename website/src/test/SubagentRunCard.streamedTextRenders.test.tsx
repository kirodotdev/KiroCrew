/**
 * A spawn_run card shows its wave's counts and states, never the agents'
 * streamed text, so a streamed frame of sub-agent text must not re-render
 * the cards on screen: not the finished waves' cards, and not the running
 * wave's card while its counts stay the same. A finish still re-renders it.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { act, screen } from '@testing-library/react'
import { renderWithProviders, createTestStore } from './helpers'
import SubagentRunCard from '../pages/chat/SubagentRunCard'
import { streamFlush } from '../store/streamFlush'
import chatReducer, { sseSubagentDone } from '../store/chatSlice'
import type { SubagentActivity } from '../types'

const cardRenders = vi.hoisted(() => ({ n: 0 }))
vi.mock('../i18n/useLanguageGeneration', async (importOriginal) => {
  const real = await importOriginal<typeof import('../i18n/useLanguageGeneration')>()
  return { ...real, useLanguageGeneration: () => { cardRenders.n++; return real.useLanguageGeneration() } }
})

const SLOT = 'chat-1'

function agent(id: string, status: SubagentActivity['status']): SubagentActivity {
  return {
    id, task: 't', agent: 'kirocrew', status, streaming: '', lastTool: '',
    startedAt: 0, elapsed: 0, toolCount: 0, stalled: false,
  } as SubagentActivity
}

beforeEach(() => { cardRenders.n = 0 })

describe('spawn_run cards and streamed sub-agent text', () => {
  it.each([1, 5])('%i cards on screen: 60 frames of one agent\'s text re-render no card', (waves) => {
    const launches = Array.from({ length: waves }, (_, w) => ({ ids: [`w${w}a`, `w${w}b`, `w${w}c`], announced: 3 }))
    const subagents: Record<string, SubagentActivity> = {}
    launches.forEach((launch, w) => {
      for (const id of launch.ids) subagents[id] = agent(id, w === waves - 1 ? 'running' : 'done')
    })
    const store = createTestStore({ chat: { ...chatReducer(undefined, { type: '@@test/init' }), activeSlot: SLOT, subagents } })
    renderWithProviders(<>{launches.map(l => <SubagentRunCard key={l.ids[0]} launch={l} slot={SLOT} />)}</>, { store })
    const mounted = cardRenders.n
    const streaming = launches[waves - 1].ids[0]
    for (let f = 0; f < 60; f++) {
      act(() => { store.dispatch(streamFlush({ slots: [], subagents: [{ id: streaming, slot: SLOT, text: `chunk ${f} ` }], recency: [] })) })
    }
    expect(store.getState().chat.subagents[streaming].streaming.length).toBeGreaterThan(0)
    expect(mounted).toBeGreaterThanOrEqual(waves)
    expect({ waves, cardRendersAfter60Frames: cardRenders.n - mounted }).toEqual({ waves, cardRendersAfter60Frames: 0 })

    expect(screen.getByText('3 agents running')).toBeTruthy()
    act(() => { store.dispatch(sseSubagentDone({ slot: SLOT, id: streaming, elapsed: 1 })) })
    expect(screen.getByText('2 agents running')).toBeTruthy()
  })
})
