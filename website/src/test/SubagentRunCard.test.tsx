import { describe, it, expect } from 'vitest'
import { screen, fireEvent } from '@testing-library/react'
import { renderWithProviders, createTestStore } from './helpers'
import SubagentRunCard, { extractSpawnRunLaunch, isSpawnRunTool } from '../pages/chat/SubagentRunCard'
import { NEVER_STARTED_PREFIX } from '../pages/chat/subagentQueuedReason'

/** The gate's terminal for a start the low-memory wait ended past its bound
 *  (`QUEUED_WAIT_EXPIRED_TEXT`, backend). */
const LOW_MEMORY_EXPIRED = `${NEVER_STARTED_PREFIX} (not enough memory freed up in time); retry once memory frees up`
/** The gate's terminal for a start the per-lane memory share held past the
 *  bound (`LANE_SHARE_NEVER_STARTED`, backend). */
const LANE_SHARE_EXPIRED = 'never started: waiting for its turn (subagents in another lane kept waiting to start and this lane already ran its share); retry once a running agent finishes'
import type { RootState } from '../store'
import type { ChatMessage, SubagentActivity } from '../types'

type ChatState = RootState['chat']

const SLOT = 'chat-1'

/** Mirrors the real spawn_run tool result shape produced by mcp_core.py. */
const SPAWN_OUTPUT = [
  'Spawned 3 subagent(s). Results will arrive as completion events:',
  '  1713e7d0 (kirocrew): INVESTIGATION ONLY -- trace the backend signals',
  '  5c15adde (kirocrew): INVESTIGATION ONLY -- trace the sidebar data flow',
  '  aa5da49b (kirocrew): INVESTIGATION ONLY -- trace the chat transcript cards',
  '',
  '⚠️ END YOUR TURN NOW — do no further work this turn.',
].join('\n')

function spawnToolMsg(overrides: Partial<ChatMessage> = {}): ChatMessage {
  return {
    role: 'tool',
    content: '🔧 spawn_run',
    cls: '',
    meta: { tool_call_id: 'tc_spawn', input: '{}', output: SPAWN_OUTPUT },
    ...overrides,
  }
}

function agent(id: string, status: SubagentActivity['status']): SubagentActivity {
  return {
    id, task: 't', agent: 'kirocrew', status, streaming: '', lastTool: '',
    startedAt: Date.now(), elapsed: 0, toolCount: 0, stalled: false,
  } as SubagentActivity
}

describe('extractSpawnRunLaunch — MCP result envelope', () => {
  // Verbatim shape observed on a real spawn_run wave: MCP-served tools persist
  // the result envelope, not bare text, so the launch header sits mid-line
  // after the JSON preamble and the per-agent lines are escaped \n. Both
  // anchored patterns failed against this, which is why no card rendered.
  const ENVELOPE = JSON.stringify({
    content: [
      {
        type: 'text',
        text:
          'Spawned 2 subagent(s). Results will arrive as completion events:\n' +
          '  b8f2f4d4: Print the current date and return it.\n' +
          '  e5f6a7b8 (kirocrew): Print the working directory and return it.\n',
      },
    ],
  })

  it('unwraps the envelope and recovers the header + agent ids', () => {
    const msg = { role: 'tool', content: '🔧 Running: @kirocrew-core/spawn_run', cls: '', meta: { output: ENVELOPE } } as ChatMessage
    expect(extractSpawnRunLaunch(msg)).toEqual({ ids: ['b8f2f4d4', 'e5f6a7b8'], announced: 2 })
    expect(isSpawnRunTool(msg)).toBe(true)
  })

  it('still parses bare-text output (native/ACP tools)', () => {
    const bare = 'Spawned 1 subagent(s). Results will arrive as completion events:\n  aaaa1111 (kirocrew): do a thing\n'
    const msg = { role: 'tool', content: '🔧 spawn', cls: '', meta: { output: bare } } as ChatMessage
    expect(extractSpawnRunLaunch(msg)).toEqual({ ids: ['aaaa1111'], announced: 1 })
  })

  it('recognises a queued-only wave (the gate deferred every member) as a launch', () => {
    // Without this the card never rendered for exactly the wave whose waiting
    // it exists to show: spawn_run heads a deferred group with `Queued N
    // subagent(s).` instead of `Spawned`.
    const queued =
      'Queued 1 subagent(s). Not started yet: low memory: 3.2 GB available, need 4 GB. ' +
      'The gateway re-checks every admit wait and starts each one once the condition clears; only then does its result arrive:\n' +
      '  aaaa1111 (kirocrew): do a thing\n'
    const msg = { role: 'tool', content: '🔧 spawn', cls: '', meta: { output: queued } } as ChatMessage
    expect(extractSpawnRunLaunch(msg)).toEqual({ ids: ['aaaa1111'], announced: 1 })
  })

  it('sums the announced count across a Spawned and a Queued group', () => {
    const mixed =
      'Spawned 1 subagent(s). Results will arrive as completion events:\n' +
      '  aaaa1111 (kirocrew): started\n' +
      'Queued 2 subagent(s). Not started yet: low memory: 3.2 GB available, need 4 GB. The gateway re-checks:\n' +
      '  bbbb2222 (kirocrew): waits\n' +
      '  cccc3333 (kirocrew): waits too\n'
    const msg = { role: 'tool', content: '🔧 spawn', cls: '', meta: { output: mixed } } as ChatMessage
    expect(extractSpawnRunLaunch(msg)).toEqual({ ids: ['aaaa1111', 'bbbb2222', 'cccc3333'], announced: 3 })
  })

  it('falls back to raw scanning when the envelope is truncated or malformed', () => {
    // The server caps persisted output, so a large envelope can arrive as
    // invalid JSON. Dropping the launch record there would lose the card.
    const truncated = '{"content": [{"type": "text", "text": "Spawned 2 subagent(s). Results'
    const msg = { role: 'tool', content: '🔧 spawn', cls: '', meta: { output: truncated } } as ChatMessage
    // No line-anchored match survives in the raw string, so no launch — but it
    // must not throw.
    expect(() => extractSpawnRunLaunch(msg)).not.toThrow()
  })

  it('returns null for an ordinary tool message without touching JSON', () => {
    const msg = { role: 'tool', content: '🔧 ls', cls: '', meta: { output: '{"content":[{"type":"text","text":"file-a\\nfile-b"}]}' } } as ChatMessage
    expect(extractSpawnRunLaunch(msg)).toBeNull()
    expect(isSpawnRunTool(msg)).toBe(false)
  })

  it('re-parses when meta.output changes on the same message object', () => {
    // The live path patches meta.output onto an existing message, so a cache
    // keyed only by object identity would pin the pre-output null result.
    const msg = { role: 'tool', content: '🔧 spawn', cls: '', meta: {} } as ChatMessage
    expect(extractSpawnRunLaunch(msg)).toBeNull()
    ;(msg.meta as Record<string, unknown>).output = ENVELOPE
    expect(extractSpawnRunLaunch(msg)).toEqual({ ids: ['b8f2f4d4', 'e5f6a7b8'], announced: 2 })
  })
})

describe('SubagentRunCard — wave total comes from the header count', () => {
  // LEGACY scrollback only: waves persisted before SubagentManager pre-assigned
  // queued members their real id recorded those members as `q1`/`q2` (skipped by
  // the hex-id pattern), and the agents that eventually started carried FRESH
  // ids absent from the launch text — so they can never become observable to the
  // card and `ids.length` understates the wave permanently. Current waves list
  // every member's real id; see the 'fixed backend' case below.
  it('reports the announced total, not the number of parseable ids', () => {
    const store = createTestStore({
      chat: {
        activeSlot: SLOT,
        subagents: { b8f2f4d4: agent('b8f2f4d4', 'done') },
        subagentQueued: {},
      } as unknown as ChatState,
    })
    renderWithProviders(<SubagentRunCard launch={{ ids: ['b8f2f4d4'], announced: 2 }} slot={SLOT} />, { store })
    // Before: "1 agent finished" — understated the wave.
    // Also NOT "1 of 2 agents finished": the second member can never be
    // tallied, so a ratio would pin a permanently false claim in scrollback.
    expect(screen.getByText('2 agents launched')).toBeTruthy()
  })

  it('says the whole wave finished only when every member is observable', () => {
    const store = createTestStore({
      chat: {
        activeSlot: SLOT,
        subagents: { a1: agent('a1', 'done'), a2: agent('a2', 'done') },
        subagentQueued: {},
      } as unknown as ChatState,
    })
    renderWithProviders(<SubagentRunCard launch={{ ids: ['a1', 'a2'], announced: 2 }} slot={SLOT} />, { store })
    expect(screen.getByText('2 agents finished')).toBeTruthy()
  })

  it('does not claim the wave finished when a listed id fell out of the slice', () => {
    // History reload or "Dismiss done" drops entries, so an id in the launch
    // can be unresolvable even when ids.length === announced.
    const store = createTestStore({
      chat: {
        activeSlot: SLOT,
        subagents: { a1: agent('a1', 'done') },
        subagentQueued: {},
      } as unknown as ChatState,
    })
    renderWithProviders(<SubagentRunCard launch={{ ids: ['a1', 'a2'], announced: 2 }} slot={SLOT} />, { store })
    expect(screen.getByText('2 agents launched')).toBeTruthy()
  })

  it('counts every member of a staggered wave now that queued ids are real', () => {
    // The reported bug, end to end. Observed launch text (chat-9, 02:19:18Z):
    //   Spawned 2 subagent(s). …
    //     4fbc9f4b (kirocrew): RESEARCH …
    //     q1 (kirocrew): RESEARCH …
    // The second member started 2.0s later (the default spawn stagger) under a
    // fresh id, 8b2f1e3b, that appeared nowhere in the text — so the card saw one
    // member and said "1 agent running" while the sidebar and Subagents panel
    // both correctly said 2. SubagentManager now pre-assigns the queued member's
    // real id at accept time, so both ids reach the launch text and the card
    // agrees with the sidebar.
    const output =
      'Spawned 2 subagent(s). Results will arrive as completion events:\n' +
      '  4fbc9f4b (kirocrew): RESEARCH: is react-i18next\u2019s <Trans> still current\n' +
      '  8b2f1e3b (kirocrew): RESEARCH: what is the current React version\n'
    const parsed = extractSpawnRunLaunch({
      role: 'tool', content: '🔧 spawn_run', cls: '', meta: { output },
    } as ChatMessage)
    expect(parsed).toEqual({ ids: ['4fbc9f4b', '8b2f1e3b'], announced: 2 })

    const store = createTestStore({
      chat: {
        activeSlot: SLOT,
        subagents: { '4fbc9f4b': agent('4fbc9f4b', 'running'), '8b2f1e3b': agent('8b2f1e3b', 'tool') },
        subagentQueued: {},
      } as unknown as ChatState,
    })
    renderWithProviders(<SubagentRunCard launch={parsed!} slot={SLOT} />, { store })
    expect(screen.getByText('2 agents running')).toBeTruthy()
    expect(screen.queryByText('1 agent running')).toBeNull()
  })
})

describe('SubagentRunCard detection helpers', () => {
  it('extracts every accepted agent id from a spawn_run result', () => {
    const launch = extractSpawnRunLaunch(spawnToolMsg())
    expect(launch).not.toBeNull()
    expect(launch!.ids).toEqual(['1713e7d0', '5c15adde', 'aa5da49b'])
    expect(launch!.announced).toBe(3)
  })

  it('is stateful-regex safe — repeated calls return the same ids', () => {
    // The agent-line regex is /g and module-scoped; a stale lastIndex would
    // make the second call silently drop leading ids.
    const first = extractSpawnRunLaunch(spawnToolMsg())!.ids
    const second = extractSpawnRunLaunch(spawnToolMsg())!.ids
    expect(second).toEqual(first)
  })

  it('returns null for a non-spawn tool message', () => {
    const msg: ChatMessage = { role: 'tool', content: '🔧 Running: echo hi', cls: '', meta: { output: 'hi' } }
    expect(extractSpawnRunLaunch(msg)).toBeNull()
    expect(isSpawnRunTool(msg)).toBe(false)
  })

  it('returns null when the launch output has not arrived yet', () => {
    expect(extractSpawnRunLaunch(spawnToolMsg({ meta: { tool_call_id: 'tc_spawn' } }))).toBeNull()
  })

  it('still detects a launch whose per-agent lines are absent', () => {
    const msg = spawnToolMsg({ meta: { output: 'Spawned 1 subagent(s). Monitor results via polling:' } })
    const launch = extractSpawnRunLaunch(msg)
    expect(launch).not.toBeNull()
    expect(launch!.ids).toEqual([])
    expect(launch!.announced).toBe(1)
  })

  it('isSpawnRunTool is true only for the tool role', () => {
    expect(isSpawnRunTool(spawnToolMsg())).toBe(true)
    // The same text quoted in an assistant message must not render a card.
    expect(isSpawnRunTool(spawnToolMsg({ role: 'assistant' }))).toBe(false)
  })
})

describe('SubagentRunCard rendering', () => {
  const launch = { ids: ['a1', 'a2', 'a3'], announced: 3 }

  it('reports running agents from the live slice', () => {
    const store = createTestStore({
      chat: {
        activeSlot: SLOT,
        subagents: { a1: agent('a1', 'running'), a2: agent('a2', 'tool'), a3: agent('a3', 'done') },
        subagentQueued: {},
      } as unknown as ChatState,
    })
    renderWithProviders(<SubagentRunCard launch={launch} slot={SLOT} />, { store })
    expect(screen.getByText('2 agents running')).toBeTruthy()
  })

  it('surfaces queued agents that have not started yet', () => {
    // The regression this card exists for: a wave accepted but still behind the
    // concurrency cap has NO per-agent entries, so a card keyed only on
    // `subagents` would read as idle.
    const store = createTestStore({
      chat: { activeSlot: SLOT, subagents: {}, subagentQueued: { [SLOT]: 3 } } as unknown as ChatState,
    })
    renderWithProviders(<SubagentRunCard launch={launch} slot={SLOT} />, { store })
    expect(screen.getByTestId('subagent-card-queued').textContent).toContain('3 waiting')
    // "0 agents running" is technically true and useless for a fully-queued wave.
    expect(screen.getByText('3 agents queued')).toBeTruthy()
    expect(screen.queryByText('0 agents running')).toBeNull()
  })

  it('keeps the concurrency tooltip when the gateway gave no reason', () => {
    const store = createTestStore({
      chat: { activeSlot: SLOT, subagents: {}, subagentQueued: { [SLOT]: 3 } } as unknown as ChatState,
    })
    renderWithProviders(<SubagentRunCard launch={launch} slot={SLOT} />, { store })
    expect(screen.getByTestId('subagent-card-queued').getAttribute('title'))
      .toBe('Waiting to start — queued behind the concurrency limit')
  })

  it('explains a memory-deferred wait in the queued chip tooltip', () => {
    const store = createTestStore({
      chat: {
        activeSlot: SLOT,
        subagents: {},
        subagentQueued: { [SLOT]: 1 },
        subagentQueuedReason: { [SLOT]: { reason: 'low_memory', available_gb: 3.2, required_gb: 4.5 } },
      } as unknown as ChatState,
    })
    renderWithProviders(<SubagentRunCard launch={launch} slot={SLOT} />, { store })
    const title = screen.getByTestId('subagent-card-queued').getAttribute('title') ?? ''
    expect(title).toMatch(/4\.5\s?GB/)
    expect(title).toMatch(/3\.2\s?GB/)
    expect(title).not.toContain('concurrency limit')
    // The visible chip is unchanged: the count and the word "waiting".
    expect(screen.getByTestId('subagent-card-queued').textContent).toContain('1 waiting')
  })

  it('renders the deferral sentence as visible text on the card, not only in the tooltip', () => {
    const store = createTestStore({
      chat: {
        activeSlot: SLOT,
        subagents: {},
        subagentQueued: { [SLOT]: 1 },
        subagentQueuedReason: { [SLOT]: { reason: 'low_memory', available_gb: 3.2, required_gb: 4.5 } },
      } as unknown as ChatState,
    })
    renderWithProviders(<SubagentRunCard launch={launch} slot={SLOT} />, { store })
    const line = screen.getByTestId('subagent-card-wait-reason')
    expect(line.textContent).toContain('free up memory to continue')
    expect(line.getAttribute('role')).toBe('status')
    // The one sentence the user must act on is not the quietest text on the card.
    expect(line.className).toContain('text-warn')
  })

  it('keeps the wait line after one member finished while others still wait', () => {
    // A mixed wave: one member done, two deferred. Gating the line on "nothing
    // settled yet" hid an hours-long deferral the moment a sibling finished.
    const store = createTestStore({
      chat: {
        activeSlot: SLOT,
        subagents: { a1: agent('a1', 'done') },
        subagentQueued: { [SLOT]: 2 },
        subagentQueuedReason: { [SLOT]: { reason: 'low_memory', available_gb: 3.2, required_gb: 4.5 } },
      } as unknown as ChatState,
    })
    renderWithProviders(<SubagentRunCard launch={launch} slot={SLOT} />, { store })
    expect(screen.getByTestId('subagent-card-wait-reason').textContent).toContain('free up memory to continue')
  })

  it('drops the wait line once this whole wave has finished, even if the slot queues again', () => {
    // The count is keyed by slot, not by launch: a later wave's queue must not
    // be worn by a card whose own wave is over.
    const store = createTestStore({
      chat: {
        activeSlot: SLOT,
        subagents: { a1: agent('a1', 'done'), a2: agent('a2', 'done'), a3: agent('a3', 'error') },
        subagentQueued: { [SLOT]: 1 },
        subagentQueuedReason: { [SLOT]: { reason: 'low_memory', available_gb: 3.2, required_gb: 4.5 } },
      } as unknown as ChatState,
    })
    renderWithProviders(<SubagentRunCard launch={launch} slot={SLOT} />, { store })
    expect(screen.queryByTestId('subagent-card-wait-reason')).toBeNull()
  })

  it('renders no wait line for a bare count (older gateway)', () => {
    const store = createTestStore({
      chat: { activeSlot: SLOT, subagents: {}, subagentQueued: { [SLOT]: 3 } } as unknown as ChatState,
    })
    renderWithProviders(<SubagentRunCard launch={launch} slot={SLOT} />, { store })
    expect(screen.queryByTestId('subagent-card-wait-reason')).toBeNull()
  })

  it('reads a background slot from slotActivity, not the active map', () => {
    const store = createTestStore({
      chat: {
        activeSlot: 'chat-other',
        subagents: {},
        slotActivity: { [SLOT]: { toolLog: [], subagents: { a1: agent('a1', 'running') } } },
        subagentQueued: {},
      } as unknown as ChatState,
    })
    renderWithProviders(<SubagentRunCard launch={launch} slot={SLOT} />, { store })
    expect(screen.getByText('1 agent running')).toBeTruthy()
  })

  it('says the wave never started when the hold ended every member', () => {
    // The gate's terminal error for a start its macOS memory-pressure hold ended.
    // "3 agents finished" over a wave that launched nothing read as success, so
    // the header names what happened instead.
    const ended = (id: string) => ({
      ...agent(id, 'error'),
      error: `${NEVER_STARTED_PREFIX} (macOS memory pressure did not ease in time)`,
    })
    const store = createTestStore({
      chat: {
        activeSlot: SLOT,
        subagents: { a1: ended('a1'), a2: ended('a2'), a3: ended('a3') },
        subagentQueued: {},
      } as unknown as ChatState,
    })
    renderWithProviders(<SubagentRunCard launch={launch} slot={SLOT} />, { store })
    expect(screen.getByText('3 agents never started')).toBeTruthy()
    expect(screen.queryByText('3 agents finished')).toBeNull()
    // The terminal card keeps the cause and the way out, as the waiting card did.
    const reason = screen.getByTestId('subagent-card-never-started-reason').textContent ?? ''
    expect(reason).toContain('3 never started')
    expect(reason).toContain('macOS memory pressure did not ease in time')
    // The way out names the control that does it, so it is not read as automatic.
    expect(reason).toContain('Retry failed')
    // A failure renders through the shared error surface, outside the card's
    // button (errors-use-error-notice): an alert nested in a button is not read.
    const notice = screen.getByTestId('subagent-card-never-started-reason')
    expect(notice.getAttribute('role')).toBe('alert')
    expect(screen.getByTestId('subagent-run-card').contains(notice)).toBe(false)
  })

  it('says how many ran and shows the cause when only some members never started', () => {
    const store = createTestStore({
      chat: {
        activeSlot: SLOT,
        subagents: {
          a1: agent('a1', 'done'),
          a2: agent('a2', 'done'),
          a3: { ...agent('a3', 'error'), error: LOW_MEMORY_EXPIRED },
        },
        subagentQueued: {},
      } as unknown as ChatState,
    })
    renderWithProviders(<SubagentRunCard launch={launch} slot={SLOT} />, { store })
    expect(screen.getByText('2 of 3 agents ran')).toBeTruthy()
    expect(screen.queryByText('3 agents finished')).toBeNull()
    // The member that never started keeps its cause on the card all the same.
    // Counted, so the line binds to the one failed member, not the whole wave.
    // It names the reason that run ended with: a low-memory expiry is not a
    // macOS pressure hold.
    const reason = screen.getByTestId('subagent-card-never-started-reason').textContent ?? ''
    expect(reason).toBe(
      '1 never started — not enough memory freed up in time; free up memory, then use “Retry failed” in the Subagents panel',
    )
    expect(reason).not.toContain('macOS')
  })

  it('names each reason once when a wave ended both ways', () => {
    const store = createTestStore({
      chat: {
        activeSlot: SLOT,
        subagents: {
          a1: { ...agent('a1', 'error'), error: LOW_MEMORY_EXPIRED },
          a2: { ...agent('a2', 'error'), error: LOW_MEMORY_EXPIRED },
          a3: { ...agent('a3', 'error'), error: `${NEVER_STARTED_PREFIX} (macOS memory pressure did not ease in time)` },
        },
        subagentQueued: {},
      } as unknown as ChatState,
    })
    renderWithProviders(<SubagentRunCard launch={launch} slot={SLOT} />, { store })
    expect(screen.getByText('3 agents never started')).toBeTruthy()
    const notes = screen.getAllByTestId('subagent-card-never-started-reason').map(n => n.textContent ?? '')
    expect(notes).toHaveLength(2)
    expect(notes[0]).toContain('1 never started — macOS memory pressure did not ease in time')
    expect(notes[1]).toContain('2 never started — not enough memory freed up in time')
  })

  it('names the per-lane share, not memory, for members it held past the bound', () => {
    const store = createTestStore({
      chat: {
        activeSlot: SLOT,
        subagents: {
          a1: { ...agent('a1', 'error'), error: LANE_SHARE_EXPIRED },
          a2: { ...agent('a2', 'error'), error: LANE_SHARE_EXPIRED },
          a3: { ...agent('a3', 'error'), error: LOW_MEMORY_EXPIRED },
        },
        subagentQueued: {},
      } as unknown as ChatState,
    })
    renderWithProviders(<SubagentRunCard launch={launch} slot={SLOT} />, { store })
    expect(screen.getByText('3 agents never started')).toBeTruthy()
    const notes = screen.getAllByTestId('subagent-card-never-started-reason').map(n => n.textContent ?? '')
    expect(notes).toEqual([
      '2 never started — waiting for their turn: subagents in another lane kept waiting to start; once a running agent finishes, use “Retry failed” in the Subagents panel',
      '1 never started — not enough memory freed up in time; free up memory, then use “Retry failed” in the Subagents panel',
    ])
  })

  it('renders no never-started line for an ordinary settled wave', () => {
    const store = createTestStore({
      chat: {
        activeSlot: SLOT,
        subagents: { a1: agent('a1', 'done'), a2: agent('a2', 'done'), a3: agent('a3', 'error') },
        subagentQueued: {},
      } as unknown as ChatState,
    })
    renderWithProviders(<SubagentRunCard launch={launch} slot={SLOT} />, { store })
    expect(screen.queryByTestId('subagent-card-never-started-reason')).toBeNull()
  })

  it('shows a finished summary once the wave settles', () => {
    const store = createTestStore({
      chat: {
        activeSlot: SLOT,
        subagents: { a1: agent('a1', 'done'), a2: agent('a2', 'done'), a3: agent('a3', 'error') },
        subagentQueued: {},
      } as unknown as ChatState,
    })
    renderWithProviders(<SubagentRunCard launch={launch} slot={SLOT} />, { store })
    expect(screen.getByText('3 agents finished')).toBeTruthy()
  })

  it('clicking the card opens the Subagents panel on this wave', () => {
    const store = createTestStore({
      chat: { activeSlot: SLOT, subagents: { a1: agent('a1', 'running') }, subagentQueued: {} } as unknown as ChatState,
    })
    renderWithProviders(<SubagentRunCard launch={launch} slot={SLOT} />, { store })
    fireEvent.click(screen.getByTestId('subagent-run-card'))
    expect(store.getState().chat.activityOpen).toBe(true)
    expect(store.getState().chat.activityTab).toBe('subagents')
    expect(store.getState().chat.selectedSubagentId).toBe('a1')
  })

  it('a settled wave does not claim ANOTHER wave\u2019s queue depth', () => {
    // chat.subagentQueued is keyed by slot, not by launch: a second spawn_run
    // wave queueing behind the cap must not make this already-finished card
    // report "3 agents queued" and a "3 waiting" chip for agents that are not
    // its own. Settled therefore outranks queued in both label and chip.
    const store = createTestStore({
      chat: {
        activeSlot: SLOT,
        subagents: { a1: agent('a1', 'done'), a2: agent('a2', 'done'), a3: agent('a3', 'done') },
        subagentQueued: { [SLOT]: 3 },
      } as unknown as ChatState,
    })
    renderWithProviders(<SubagentRunCard launch={launch} slot={SLOT} />, { store })
    expect(screen.getByText('3 agents finished')).toBeTruthy()
    expect(screen.queryByText('3 agents queued')).toBeNull()
    expect(screen.queryByTestId('subagent-card-queued')).toBeNull()
  })
})

describe('SubagentRunCard — opening from a background pane retargets the panel first', () => {
  // The Subagents panel is mounted for `activeSlot`, and split view never moves
  // activeSlot with pane focus. Without the retarget the click opens ANOTHER
  // session's panel — usually "No subagents running" — while the card's own
  // label promises this wave's detail.
  const launch = { ids: ['a1'], announced: 1 }

  it('activates the card\u2019s own session, then opens the panel on this wave', () => {
    const store = createTestStore({
      chat: {
        activeSlot: 'some-other-slot',
        subagents: {},
        slotActivity: { [SLOT]: { subagents: { a1: agent('a1', 'running') } } },
        subagentQueued: {},
        // switchSlot.pending reads these, so a partial state would throw
        // inside the reducer rather than exercise the retarget.
        slotHistory: [], slotMessages: {}, messages: [], toolLog: [],
      } as unknown as ChatState,
    })
    renderWithProviders(<SubagentRunCard launch={launch} slot={SLOT} />, { store })
    fireEvent.click(screen.getByTestId('subagent-run-card'))
    // switchSlot.pending assigns activeSlot synchronously as it is dispatched,
    // so the panel is already pointed at this card's session by the time the
    // tab opens.
    expect(store.getState().chat.activeSlot).toBe(SLOT)
    expect(store.getState().chat.activityOpen).toBe(true)
    expect(store.getState().chat.activityTab).toBe('subagents')
  })

  it('keeps the affordance in a background pane rather than going quiet', () => {
    // The alternative — dropping the button when the pane is not active — leaves
    // a dead end in the one surface split view exists for: a failed wave with no
    // route to its detail and no cue that one exists.
    const store = createTestStore({
      chat: {
        activeSlot: 'some-other-slot',
        subagents: {},
        slotActivity: { [SLOT]: { subagents: { a1: agent('a1', 'failed') } } },
        subagentQueued: {},
      } as unknown as ChatState,
    })
    renderWithProviders(<SubagentRunCard launch={launch} slot={SLOT} />, { store })
    const card = screen.getByTestId('subagent-run-card')
    expect(card.tagName).toBe('BUTTON')
    expect(card.getAttribute('title')).toBeTruthy()
  })

  it('does not retarget when the card already belongs to the active session', () => {
    const store = createTestStore({
      chat: { activeSlot: SLOT, subagents: { a1: agent('a1', 'running') }, subagentQueued: {} } as unknown as ChatState,
    })
    renderWithProviders(<SubagentRunCard launch={launch} slot={SLOT} />, { store })
    fireEvent.click(screen.getByTestId('subagent-run-card'))
    expect(store.getState().chat.activeSlot).toBe(SLOT)
    expect(store.getState().chat.activityTab).toBe('subagents')
  })
})

/**
 * A run parked on an unanswered spawn approval launched no process, so this card
 * must not report it as running (#7318). It used to be folded into the running
 * tally, which put a spinning loader and the words "1 agent running" in
 * scrollback for a wave that was in fact waiting on the user -- and the card is
 * the surface that OUTLIVES the transient chip above the composer, so the false
 * claim is the one that persists.
 */
describe('SubagentRunCard — a run parked on a spawn approval is not running', () => {
  const launch = { ids: ['a1', 'a2'], announced: 2 }

  /** A 'pending' entry as `sseSubagentPending` writes it: approval_id included. */
  const parked = (id: string): SubagentActivity =>
    ({ ...agent(id, 'pending'), approval_id: `spawn:${id}` }) as SubagentActivity

  const storeWith = (subagents: Record<string, SubagentActivity>) => createTestStore({
    chat: { activeSlot: SLOT, subagents, subagentQueued: {} } as unknown as ChatState,
  })

  it('does not claim a wholly parked wave is running', () => {
    const store = storeWith({ a1: parked('a1'), a2: parked('a2') })
    renderWithProviders(<SubagentRunCard launch={launch} slot={SLOT} />, { store })
    expect(screen.queryByText('2 agents running')).toBeNull()
    expect(screen.getByTestId('subagent-card-awaiting').textContent).toContain('2')
  })

  it('counts only the members that actually started', () => {
    const store = storeWith({ a1: parked('a1'), a2: agent('a2', 'running') })
    renderWithProviders(<SubagentRunCard launch={launch} slot={SLOT} />, { store })
    expect(screen.getByText('1 agent running')).toBeTruthy()
    expect(screen.getByTestId('subagent-card-awaiting').textContent).toContain('1')
  })

  it('shows no awaiting chip when nothing is parked', () => {
    const store = storeWith({ a1: agent('a1', 'running'), a2: agent('a2', 'done') })
    renderWithProviders(<SubagentRunCard launch={launch} slot={SLOT} />, { store })
    expect(screen.getByText('1 agent running')).toBeTruthy()
    expect(screen.queryByTestId('subagent-card-awaiting')).toBeNull()
  })

  it('leaves a pending entry with no approval_id in the running tally', () => {
    // `approval_id` is the discriminator, not `status` alone: with no approval to
    // point at, the entry cannot be reported as blocked on the user.
    const store = storeWith({ a1: agent('a1', 'pending'), a2: agent('a2', 'running') })
    renderWithProviders(<SubagentRunCard launch={launch} slot={SLOT} />, { store })
    expect(screen.getByText('2 agents running')).toBeTruthy()
    expect(screen.queryByTestId('subagent-card-awaiting')).toBeNull()
  })
  it('neither awaits nor runs a member whose approval is gone', () => {
    // A terminal refusal withdrew the decision everywhere it is offered, and no
    // outcome is known: not owed to the user, and not yet proven running.
    const gone = { ...parked('a1'), approvalGone: 'spawn:a1' } as SubagentActivity
    const store = storeWith({ a1: gone, a2: agent('a2', 'running') })
    renderWithProviders(<SubagentRunCard launch={launch} slot={SLOT} />, { store })
    expect(screen.getByText('1 agent running')).toBeTruthy()
    expect(screen.queryByTestId('subagent-card-awaiting')).toBeNull()
  })
})

/**
 * The chip icons and the state glyph are aria-hidden, so before this the card's
 * accessible name read "2 agents launched 1 1 1": bare numbers with no meaning.
 * Each chip and the glyph now carry sr-only words, and the bare digit is hidden.
 */
describe('SubagentRunCard — stat chips and state glyph speak in words', () => {
  const storeWith = (subagents: Record<string, SubagentActivity>) => createTestStore({
    chat: { activeSlot: SLOT, subagents, subagentQueued: {} } as unknown as ChatState,
  })

  it('names every chip in the button accessible name', () => {
    const store = storeWith({
      a1: agent('a1', 'done'),
      a2: agent('a2', 'done'),
      a3: agent('a3', 'error'),
      a4: agent('a4', 'stopped'),
    })
    renderWithProviders(
      <SubagentRunCard launch={{ ids: ['a1', 'a2', 'a3', 'a4'], announced: 4 }} slot={SLOT} />,
      { store },
    )
    const button = screen.getByRole('button', { name: /2 agents done/ })
    expect(button.textContent).toContain('1 agent failed')
    expect(button.textContent).toContain('1 agent stopped')
    // The visible digit is hidden from assistive tech; the sr-only words replace it.
    for (const id of ['subagent-card-done', 'subagent-card-failed', 'subagent-card-stopped']) {
      const chip = screen.getByTestId(id)
      const digit = chip.querySelector('span[aria-hidden="true"]')
      expect(digit?.textContent).toMatch(/^\d+$/)
      expect(chip.querySelector('.sr-only')?.textContent).toMatch(/agents? (done|failed|stopped)$/)
    }
    // A failure outranks the finished state, as the glyph does.
    expect(screen.getByTestId('subagent-card-state').textContent).toBe('Failed')
  })

  it('shows a wave where every run was stopped as stopped, not finished', () => {
    const store = storeWith({ a1: agent('a1', 'stopped') })
    renderWithProviders(<SubagentRunCard launch={{ ids: ['a1'], announced: 1 }} slot={SLOT} />, { store })
    expect(screen.getByTestId('subagent-card-glyph-stopped')).toBeTruthy()
    expect(screen.getByTestId('subagent-card-state').textContent).toBe('Stopped')
    // It had started, so the heading says stopped and never that it did not run.
    expect(screen.getAllByText('1 agent stopped')).toHaveLength(2)
    expect(screen.queryByText(/never started|finished/)).toBeNull()
  })

  it('says Rejected, and no other word, when the person rejected the start', () => {
    const rejected = { ...agent('a1', 'stopped'), startRejected: true } as SubagentActivity
    renderWithProviders(
      <SubagentRunCard launch={{ ids: ['a1'], announced: 1 }} slot={SLOT} />,
      { store: storeWith({ a1: rejected }) },
    )
    // The heading and the glyph's hidden words: the word of the Subagents panel.
    expect(screen.getAllByText('Rejected')).toHaveLength(2)
    expect(screen.getByTestId('subagent-card-state').textContent).toBe('Rejected')
    expect(screen.queryByTestId('subagent-card-rejected')).toBeNull()
    expect(screen.queryByText(/never started|stopped/i)).toBeNull()
    expect(screen.getByTestId('subagent-card-glyph-rejected')).toBeTruthy()
    expect(screen.queryByTestId('subagent-card-stopped')).toBeNull()
    expect(screen.queryByText(/finished/)).toBeNull()
  })

  it('counts the rejected starts of a wave', () => {
    const rejected = (id: string) => ({ ...agent(id, 'stopped'), startRejected: true } as SubagentActivity)
    renderWithProviders(
      <SubagentRunCard launch={{ ids: ['a1', 'a2'], announced: 2 }} slot={SLOT} />,
      { store: storeWith({ a1: rejected('a1'), a2: rejected('a2') }) },
    )
    expect(screen.getByTestId('subagent-card-rejected').textContent).toBe(' 2 Rejected')
    expect(screen.queryByTestId('subagent-card-stopped')).toBeNull()
  })

  it('counts a rejected start apart from the runs that ran', () => {
    const rejected = { ...agent('a1', 'stopped'), startRejected: true } as SubagentActivity
    renderWithProviders(
      <SubagentRunCard launch={{ ids: ['a1', 'a2'], announced: 2 }} slot={SLOT} />,
      { store: storeWith({ a1: rejected, a2: agent('a2', 'done') }) },
    )
    expect(screen.getByText('1 of 2 agents ran')).toBeTruthy()
  })

  it('shows no settled mark while another member still waits to start', () => {
    const rejected = { ...agent('a1', 'stopped'), startRejected: true } as SubagentActivity
    renderWithProviders(
      <SubagentRunCard launch={{ ids: ['a1', 'a2'], announced: 2 }} slot={SLOT} />,
      { store: storeWith({ a1: rejected }) },
    )
    expect(screen.getByTestId('subagent-card-glyph-idle')).toBeTruthy()
    expect(screen.queryByTestId('subagent-card-glyph-stopped')).toBeNull()
    expect(screen.queryByTestId('subagent-card-glyph-rejected')).toBeNull()
    expect(screen.queryByTestId('subagent-card-state')).toBeNull()
    expect(screen.getByTestId('subagent-card-rejected')).toBeTruthy()
  })

  it.each([
    ['failed, as an expired start approval does', agent('a2', 'error')],
    ['was stopped', agent('a2', 'stopped')],
  ])('does not claim that a run beside a rejected start ran when it %s', (_why, other) => {
    const rejected = { ...agent('a1', 'stopped'), startRejected: true } as SubagentActivity
    renderWithProviders(
      <SubagentRunCard launch={{ ids: ['a1', 'a2'], announced: 2 }} slot={SLOT} />,
      { store: storeWith({ a1: rejected, a2: other }) },
    )
    expect(screen.getByText('2 agents')).toBeTruthy()
    expect(screen.queryByText(/agents ran|finished/)).toBeNull()
    expect(screen.getByTestId('subagent-card-rejected')).toBeTruthy()
    expect(!!screen.queryByTestId('subagent-card-stopped')).toBe(other.status === 'stopped')
    expect(!!screen.queryByTestId('subagent-card-failed')).toBe(other.status === 'error')
  })

  it('names the awaiting chip and the glyph for a parked wave', () => {
    const parked = { ...agent('a1', 'pending'), approval_id: 'spawn:a1' } as SubagentActivity
    renderWithProviders(
      <SubagentRunCard launch={{ ids: ['a1'], announced: 1 }} slot={SLOT} />,
      { store: storeWith({ a1: parked }) },
    )
    expect(screen.getByTestId('subagent-card-awaiting').querySelector('.sr-only')?.textContent)
      .toBe('1 agent waiting for approval')
    expect(screen.getByTestId('subagent-card-state').textContent).toBe('Waiting for approval')
  })

  it('labels the running and finished glyphs', () => {
    const { unmount } = renderWithProviders(
      <SubagentRunCard launch={{ ids: ['a1'], announced: 1 }} slot={SLOT} />,
      { store: storeWith({ a1: agent('a1', 'running') }) },
    )
    expect(screen.getByTestId('subagent-card-state').textContent).toBe('Running')
    unmount()
    renderWithProviders(
      <SubagentRunCard launch={{ ids: ['a1'], announced: 1 }} slot={SLOT} />,
      { store: storeWith({ a1: agent('a1', 'done') }) },
    )
    expect(screen.getByTestId('subagent-card-state').textContent).toBe('Finished')
  })

  it('does not say "Finished" for a wave it cannot fully see', () => {
    // a2 fell out of the slice ("Dismiss done"), so the headline says only
    // "launched"; the glyph words must not claim more than the headline.
    renderWithProviders(
      <SubagentRunCard launch={{ ids: ['a1', 'a2'], announced: 2 }} slot={SLOT} />,
      { store: storeWith({ a1: agent('a1', 'done') }) },
    )
    expect(screen.getByText('2 agents launched')).toBeTruthy()
    expect(screen.queryByTestId('subagent-card-state')).toBeNull()
  })
})
