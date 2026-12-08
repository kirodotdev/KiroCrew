/**
 * The sub-agent chip above the composer shows each running agent's label, state,
 * last tool, tool count and time, never the text a sub-agent streams. Every
 * streamed sub-agent frame replaces the slot's sub-agent map, so a chip that
 * selects the whole map re-renders with every row on each frame while a Bot's
 * workers stream. A frame of streamed text must leave it still; an agent that
 * ends still re-renders it at once.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { Profiler } from 'react'
import { act, render, screen } from '@testing-library/react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import SubagentProgressBar from '../pages/chat/SubagentProgressBar'
import { selectSlotSubagents, sseSubagentDone, sseSubagentSpawn } from '../store/chatSlice'
import { streamFlush } from '../store/streamFlush'
import { createTestStore } from './helpers'

const SLOT = 'chat-1'
const IDS = Array.from({ length: 8 }, (_, i) => `a${i}`)

beforeEach(() => {
  vi.useFakeTimers()
  vi.setSystemTime(new Date('2026-12-07T08:00:00Z'))
})
afterEach(() => {
  vi.useRealTimers()
})

describe('the sub-agent chip and streamed sub-agent text', () => {
  it('60 frames of text from 3 of 8 running agents re-render no part of the chip', () => {
    const store = createTestStore()
    for (const id of IDS) store.dispatch(sseSubagentSpawn({ slot: SLOT, id, task: `task ${id}`, agent: 'kirocrew-helper' }))
    let commits = 0
    render(
      <QueryClientProvider client={new QueryClient()}>
        <Provider store={store}>
          <Profiler id="chip" onRender={() => { commits++ }}><SubagentProgressBar slot={SLOT} /></Profiler>
        </Provider>
      </QueryClientProvider>,
    )
    expect(screen.getByTestId('subagent-running-count')).toHaveTextContent(String(IDS.length))
    const frame = (f: number) => act(() => {
      store.dispatch(streamFlush({
        slots: [],
        subagents: IDS.slice(0, 3).map(id => ({ id, slot: SLOT, text: `chunk ${f} ` })),
        recency: [],
      }))
    })
    // The first chunk also settles each streaming agent's `retrying` flag, which the chip draws.
    frame(0)
    const mounted = commits
    for (let f = 1; f <= 60; f++) frame(f)
    expect(selectSlotSubagents(store.getState(), SLOT).a0.streaming.length).toBeGreaterThan(0)
    expect({ chipCommitsAfter60Frames: commits - mounted }).toEqual({ chipCommitsAfter60Frames: 0 })

    act(() => { store.dispatch(sseSubagentDone({ slot: SLOT, id: 'a0', elapsed: 3 })) })
    expect(screen.getByTestId('subagent-running-count')).toHaveTextContent(String(IDS.length - 1))
  })
})
