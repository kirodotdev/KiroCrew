/**
 * The live engine batch card shows each child's task, state, tools and time,
 * never the text a sub-agent streams, so a streamed frame of sub-agent text must
 * not re-render it: not a frame of an ordinary spawn_run agent in the same chat,
 * and not a frame of one of the card's own children. A child that ends still
 * re-renders it at once.
 */
import { describe, it, expect, afterEach, beforeEach, vi } from 'vitest'
import { act, render, screen } from '@testing-library/react'
import { Provider } from 'react-redux'
import { EngineSubagentLiveCard } from '../pages/chat/EngineSubagentRecord'
import { selectSlotSubagents, sseSubagentDone, sseSubagentSpawn } from '../store/chatSlice'
import { streamFlush } from '../store/streamFlush'
import { createTestStore } from './helpers'

const cardRenders = vi.hoisted(() => ({ n: 0 }))
vi.mock('../i18n/useLanguageGeneration', async (importOriginal) => {
  const real = await importOriginal<typeof import('../i18n/useLanguageGeneration')>()
  return { ...real, useLanguageGeneration: () => { cardRenders.n++; return real.useLanguageGeneration() } }
})

const SLOT = 'chat-1'
const spawn = (id: string, engine: boolean) =>
  sseSubagentSpawn({ slot: SLOT, id, task: `task ${id}`, agent: 'kirocrew-helper', ...(engine ? { engine: true, engine_turn: 'a1' } : {}) })

beforeEach(() => {
  cardRenders.n = 0
  vi.useFakeTimers()
  vi.setSystemTime(new Date('2026-11-24T08:00:00Z'))
})
afterEach(() => {
  vi.useRealTimers()
})

describe('the live engine batch card and streamed sub-agent text', () => {
  it.each([
    ['an ordinary spawn_run agent', 'plain'],
    ['one of the card\'s own children', 'native:a'],
  ])('60 frames of text from %s re-render no card', (_who, streaming) => {
    const store = createTestStore()
    store.dispatch(spawn('plain', false))
    store.dispatch(spawn('native:a', true))
    store.dispatch(spawn('native:b', true))
    render(<Provider store={store}><EngineSubagentLiveCard slot={SLOT} running /></Provider>)
    expect(screen.getByTestId('engine-subagent-live')).toHaveTextContent('2 agents running')
    const mounted = cardRenders.n
    for (let f = 0; f < 60; f++) {
      act(() => { store.dispatch(streamFlush({ slots: [], subagents: [{ id: streaming, slot: SLOT, text: `chunk ${f} ` }], recency: [] })) })
    }
    expect(selectSlotSubagents(store.getState(), SLOT)[streaming].streaming.length).toBeGreaterThan(0)
    expect(mounted).toBeGreaterThan(0)
    expect({ cardRendersAfter60Frames: cardRenders.n - mounted }).toEqual({ cardRendersAfter60Frames: 0 })

    act(() => { store.dispatch(sseSubagentDone({ slot: SLOT, id: 'native:a', elapsed: 3, engine: true, engine_turn: 'a1' })) })
    expect(screen.getByTestId('engine-subagent-live')).toHaveTextContent('1 agent running')
  })
})
