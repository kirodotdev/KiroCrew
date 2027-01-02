import { useLayoutEffect, useRef, useState } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, screen, waitFor } from '@testing-library/react'
import { flushSync } from 'react-dom'
import '../i18n/all'

import { api } from '../api/client'
import { computerUseLiveStore } from '../hooks/useComputerUseLive'
import { encodeLiveFrame } from '../live/liveFrame'
import TurnBlock from '../pages/chat/TurnBlock'
import { useStableRowKeys, useTranscriptRows } from '../pages/chat/page/transcriptRows'
import type { DrivingRun } from '../types/drivingRun'
import type { DisplayItem, TurnItem } from '../pages/chat/types'
import type { ChatMessage } from '../types'
import { renderWithProviders } from './helpers'

/**
 * The live cards while React throws a background render away.
 *
 * The main chat draws its rows from a deferred render. Earlier history that lands, or a
 * change to a tool row above the reply, starts one, and the next flush of a streaming reply
 * interrupts it. Nothing of it may reach the cards on screen. React is the real one here:
 * the test only makes its clock say, as the new rows are rendered, that the time slice is
 * used up, so React yields inside that render and the flush comes before its commit.
 */

const CHAT = 'chat-1'
const T0 = 1_780_000_000
const row = (at: number, role: string, content: string, meta: Record<string, unknown> = {}): ChatMessage => ({ role, content, cls: '', ts: String(T0 + at), meta })
const tool = (at: number, name: string, output = ''): ChatMessage => row(at, 'tool', `🔧 ${name}`, { tool_call_id: `tc-${at}`, tool_name: name, output })
const RUNS: readonly DrivingRun[] = [{ id: 'aa11', session: 'subagent:aa11', name: 'Budget', since: (T0 + 2) * 1000, started: (T0 + 1.5) * 1000, running: true }]
const NO_RUNS: readonly DrivingRun[] = []
const NO_APPS: ReadonlySet<string> = new Set()

/** The chat's newest rows: an ask, `call`, and a reply that streams. */
const talk = (call: ChatMessage, steered: boolean): ChatMessage[] => [
  row(0, 'user', 'fill in the sheet'), call, row(2, 'assistant', 'working on it'),
  ...(steered ? [row(3, 'user', 'in euros', { steer: true })] : []),
  row(4, 'streaming', 'so'),
]
const longer = (messages: ChatMessage[]) => [...messages.slice(0, -1), { ...messages[messages.length - 1], content: 'so far it is' }]

/** What a change that waits for a background render does to the rows. */
const CHANGES: [string, (messages: ChatMessage[]) => ChatMessage[]][] = [
  ['earlier history lands', messages => [row(-9, 'user', 'an older ask'), row(-8, 'assistant', 'an older reply', { turn_stats: { credits: 1 } }), ...messages]],
  ['a tool row above the reply changes', messages => messages.map(m => (m.role === 'tool' ? { ...m, meta: { ...m.meta, duration_ms: 1200 } } : m))],
]

/** The rows the last finished render drew, and the call for the next rows React starts on. */
let drawn: ChatMessage[]
let started: { rows: ChatMessage[]; tell: () => void } | null
let late: number
let flush: (messages: ChatMessage[]) => void

function Drawn({ rows }: { rows: ChatMessage[] }) {
  if (started && rows === started.rows) {
    late += 1000
    started.tell()
  }
  useLayoutEffect(() => { drawn = rows }, [rows])
  return null
}

const renderItem = (item: TurnItem) => (item.kind === 'single' ? <p>{item.msg.content}</p> : null)

/** The rows of the main chat, from its own hooks, with no virtualizer around them. */
function Chat({ first, runs }: { first: ChatMessage[]; runs: readonly DrivingRun[] }) {
  const [messages, setMessages] = useState(first)
  flush = setMessages
  const displayItemsRef = useRef<DisplayItem[]>([])
  const scrollerRef = useRef(null)
  const { renderedTranscript, renderedDisplayItems, turnLive } = useTranscriptRows({
    messages, transcriptLoaded: true, slotRunning: true, activeSlot: CHAT, appToolCallIds: NO_APPS, drivingRuns: runs, displayItemsRef, scrollerRef,
  })
  const { virtualKey } = useStableRowKeys({ renderedDisplayItems, appToolCallIds: NO_APPS, activeSlot: CHAT })
  return (
    <>
      <Drawn rows={renderedTranscript.messages} />
      {renderedDisplayItems.map((item, i) => (item.kind === 'turn'
        ? <TurnBlock key={virtualKey(item, i)} turn={item} renderItem={renderItem} browserLiveSessionKey={CHAT} live={turnLive(item)} />
        : <div key={virtualKey(item, i)}>{renderItem(item)}</div>))}
    </>
  )
}

const scope = globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }
let posts: [boolean, string | undefined][]

beforeEach(() => {
  started = null
  late = 0
  posts = []
  computerUseLiveStore.__resetForTests()
  const now = performance.now.bind(performance)
  vi.spyOn(performance, 'now').mockImplementation(() => now() + late)
  vi.stubGlobal('IntersectionObserver', undefined)
  vi.stubGlobal('createImageBitmap', vi.fn(async () => ({ close: vi.fn() })))
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({ drawImage: vi.fn() } as unknown as CanvasRenderingContext2D)
  vi.spyOn(api, 'computerUseLiveVisibility').mockImplementation(async (key, visible, _client, run) => {
    posts.push([visible, run])
    return { ok: true, session_key: run ? `subagent:${run}` : key, visible, heartbeat_s: 10 }
  })
  vi.spyOn(api, 'computerUseLiveAck').mockResolvedValue({ ok: true, acked: true })
})
afterEach(() => {
  scope.IS_REACT_ACT_ENVIRONMENT = true
  cleanup()
  computerUseLiveStore.__resetForTests()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

const paint = (key: string) => act(async () => {
  computerUseLiveStore.applyBinary(encodeLiveFrame({ type: 'computer_use_live_frame', session_key: key, stream: 'st-1', seq: 1, w: 640, h: 400, app: 'Sheet', ...(key.startsWith('subagent:') ? { run: key.slice(9) } : {}) }, new Uint8Array([0xff, 0xd8, 1])))
})

/**
 * Land `change`, stop React inside its background render, flush the growing reply, and run
 * `then` before that render can start again. Returns once the change is on screen.
 */
async function interrupted(messages: ChatMessage[], change: (messages: ChatMessage[]) => ChatMessage[], then: () => void) {
  scope.IS_REACT_ACT_ENVIRONMENT = false
  const changed = change(messages)
  const reached = new Promise<void>(tell => { started = { rows: changed, tell } })
  flushSync(() => flush(changed))
  // The urgent render keeps the rows on screen; the change waits for the background.
  expect(drawn).toBe(messages)
  await reached
  started = null
  // React began on the new rows and gave the thread back: nothing of them is committed.
  expect(drawn).toBe(messages)
  const grown = longer(changed)
  flushSync(() => flush(grown))
  expect(drawn).toBe(messages)
  then()
  await waitFor(() => expect(drawn).toBe(grown))
}

const card = (id: string) => screen.queryByTestId(id)

describe.each(CHANGES)('a background render that is thrown away as %s', (_what, change) => {
  it('leaves a running sub-agent\'s card mounted, live and watched', async () => {
    const messages = talk(tool(1, 'spawn_run', 'Spawned 1 subagent(s).\n  aa11: fill in the sheet\n'), false)
    renderWithProviders(<Chat first={messages} runs={RUNS} />)
    await waitFor(() => expect(posts).toEqual([[true, 'aa11']]))
    await paint('subagent:aa11')
    const before = card('computer-use-live-card')
    expect(before).toHaveAttribute('data-state', 'live')
    const same = () => {
      expect(card('computer-use-live-card')).toBe(before)
      expect(before).toHaveAttribute('data-state', 'live')
    }
    await interrupted(messages, change, same)
    same()
    expect(posts).toEqual([[true, 'aa11']])
  })

  it('leaves the card a steer holds mounted, live and watched', async () => {
    const messages = talk(tool(1, 'computer_click'), true)
    renderWithProviders(<Chat first={messages} runs={NO_RUNS} />)
    await waitFor(() => expect(posts).toEqual([[true, undefined]]))
    await paint(CHAT)
    const before = card('computer-use-live-card')
    expect(before).toHaveAttribute('data-state', 'live')
    const same = () => {
      expect(card('computer-use-live-card')).toBe(before)
      expect(before).toHaveAttribute('data-state', 'live')
    }
    await interrupted(messages, change, same)
    same()
    expect(posts).toEqual([[true, undefined]])
  })
})
