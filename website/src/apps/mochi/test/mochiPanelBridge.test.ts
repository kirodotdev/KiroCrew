/**
 * Pins the Mochi panel bridge's chat transport contract.
 *
 * The load-bearing behavior is slot filtering: the panel shares the dashboard's
 * global WebSocket, so without the filter the pet would render turns belonging
 * to whatever slot the user has open in the dashboard.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'

class FakeWebSocket {
  static last: FakeWebSocket | null = null
  onopen: (() => void) | null = null
  onmessage: ((ev: { data: string }) => void) | null = null
  onclose: (() => void) | null = null
  onerror: (() => void) | null = null
  readonly url: string
  closed = false
  sent: string[] = []

  send(payload: string): void {
    this.sent.push(payload)
  }

  constructor(url: string) {
    this.url = url
    FakeWebSocket.last = this
  }

  close(): void {
    this.closed = true
  }

  emit(type: string, data: Record<string, unknown>): void {
    this.onmessage?.({ data: JSON.stringify({ type, data }) })
  }

  /** The REAL wire shape for an app-scoped event: namespaced under `app_event`
   *  with the true event name + payload in the envelope (see apps/event_bus.py). */
  emitAppEvent(event: string, payload: Record<string, unknown>): void {
    this.onmessage?.({
      data: JSON.stringify({
        type: 'app_event',
        data: { event, app: 'mochi', data: payload },
      }),
    })
  }

  emitRaw(payload: string): void {
    this.onmessage?.({ data: payload })
  }
}

describe('mochi panelBridge chat transport', () => {
  let bridge: typeof import('../panel/panelBridge')

  beforeEach(async () => {
    vi.resetModules()
    vi.stubGlobal('WebSocket', FakeWebSocket as unknown as typeof WebSocket)
    FakeWebSocket.last = null
    bridge = await import('../panel/panelBridge')
  })

  it('connects to the same-origin dashboard websocket', () => {
    bridge.onChatDone(() => {})
    expect(FakeWebSocket.last?.url).toContain('/api/ws')
  })

  it('asks for its own slot\'s stream frames alone', () => {
    bridge.onChatDone(() => {})
    const ws = FakeWebSocket.last!
    expect(ws.url).toContain('caps=chunk_scope.1')
    ws.onopen?.()
    expect(ws.sent.map(m => JSON.parse(m))).toEqual([{ type: 'chunk_watch', slots: ['mochi'] }])
  })

  it('forwards mochi:chat-push into the transcript listeners as a pet message', () => {
    // The backend publishes chat-push only AFTER its re-notify guard accepts
    // the push (hooks.py _push_to_chat), so the bridge renders every arrival.
    // It must land in the SAME listener set as real chat frames — ChatPanel
    // has no second path.
    const messages: Record<string, unknown>[] = []
    bridge.onChatMessage((m) => messages.push(m))
    const ws = FakeWebSocket.last!
    ws.emit('mochi:chat-push', { content: 'the long story', timestamp: 42 })
    expect(messages).toHaveLength(1)
    expect(messages[0].role).toBe('assistant')
    expect(messages[0].content).toBe('the long story')
    expect(messages[0].timestamp).toBe(42)
    // An empty push must not flash an empty transcript row.
    ws.emit('mochi:chat-push', { content: '' })
    expect(messages).toHaveLength(1)
  })

  it('unwraps the namespaced app_event wire frame to the real event', () => {
    // App events ship on the wire as {type:"app_event", data:{event, app, data}}
    // (apps/event_bus.py). If the bridge does not unwrap that, EVERY app-scoped
    // event (notify bubble, appearance/colour-map, watchlist, pinned, chat-push)
    // silently stops — the regression this pins.
    const messages: Record<string, unknown>[] = []
    bridge.onChatMessage((m) => messages.push(m))
    const notes: unknown[] = []
    bridge.subscribeAppEvent('mochi:notify', (p) => notes.push(p))
    const ws = FakeWebSocket.last!

    ws.emitAppEvent('mochi:chat-push', { content: 'wrapped story', timestamp: 7 })
    ws.emitAppEvent('mochi:notify', { summary: 'hi' })

    expect(messages).toHaveLength(1)
    expect(messages[0].content).toBe('wrapped story')
    expect(notes).toEqual([{ summary: 'hi' }])
  })

  it('delivers chunks, messages and done for the mochi slot', () => {
    const chunks: string[] = []
    const messages: Record<string, unknown>[] = []
    let doneCount = 0
    bridge.onChatChunk((c) => chunks.push(c))
    bridge.onChatMessage((m) => messages.push(m))
    bridge.onChatDone(() => {
      doneCount += 1
    })

    const ws = FakeWebSocket.last!
    ws.emit('chat_chunk', { slot: bridge.MOCHI_SLOT, content: 'he' })
    ws.emit('chat_chunk', { slot: bridge.MOCHI_SLOT, content: 'llo' })
    ws.emit('chat_message', {
      slot: bridge.MOCHI_SLOT,
      role: 'assistant',
      content: 'hello',
    })
    ws.emit('chat_done', { slot: bridge.MOCHI_SLOT })

    expect(chunks).toEqual(['he', 'llo'])
    expect(messages).toHaveLength(1)
    expect(messages[0].role).toBe('assistant')
    expect(doneCount).toBe(1)
  })

  it('hands a content patch for a committed row to the transcript as a _patch frame', () => {
    // The gateway holds the last run of text before a tool call off the row it
    // was cut from, then gives it back as this patch keyed by the row's `mid`.
    // Without it the pet drops that word ("check the [config] file").
    const frames: Record<string, unknown>[] = []
    bridge.onChatMessage((m) => frames.push(m))
    const ws = FakeWebSocket.last!

    ws.emit('chat_message_update', {
      slot: bridge.MOCHI_SLOT,
      ts: 't1',
      mid: 'm1',
      content: 'Let me check the config',
    })
    // Nothing for a row the panel draws: a tool row's update, another slot's
    // row, and a patch that changes only meta.
    ws.emit('chat_message_update', { slot: bridge.MOCHI_SLOT, tool_call_id: 'tc-1', content: 'ls' })
    ws.emit('chat_message_update', { slot: 'default', mid: 'm2', content: 'not mine' })
    ws.emit('chat_message_update', { slot: bridge.MOCHI_SLOT, mid: 'm3', meta: { steerState: 'consumed' } })

    expect(frames).toEqual([{ _patch: 'm1', content: 'Let me check the config' }])
  })

  it('ignores chat events belonging to another slot', () => {
    const chunks: string[] = []
    let doneCount = 0
    bridge.onChatChunk((c) => chunks.push(c))
    bridge.onChatDone(() => {
      doneCount += 1
    })

    const ws = FakeWebSocket.last!
    ws.emit('chat_chunk', { slot: 'default', content: 'not mine' })
    ws.emit('chat_message', { slot: 'default', role: 'assistant', content: 'x' })
    ws.emit('chat_done', { slot: 'default' })

    expect(chunks).toEqual([])
    expect(doneCount).toBe(0)
  })

  it('passes slots updates through unfiltered (they are global)', () => {
    const seen: unknown[] = []
    bridge.onSlotsUpdate((s) => seen.push(s))
    FakeWebSocket.last!.emit('slots', { slots: [{ key: 'default' }] })
    expect(seen).toHaveLength(1)
  })

  it('survives malformed frames without throwing', () => {
    const chunks: string[] = []
    bridge.onChatChunk((c) => chunks.push(c))
    const ws = FakeWebSocket.last!
    expect(() => ws.emitRaw('not json')).not.toThrow()
    ws.emit('chat_chunk', { slot: bridge.MOCHI_SLOT, content: 'ok' })
    expect(chunks).toEqual(['ok'])
  })

  it('unsubscribing stops delivery', () => {
    const chunks: string[] = []
    const off = bridge.onChatChunk((c) => chunks.push(c))
    const ws = FakeWebSocket.last!
    ws.emit('chat_chunk', { slot: bridge.MOCHI_SLOT, content: 'a' })
    off()
    ws.emit('chat_chunk', { slot: bridge.MOCHI_SLOT, content: 'b' })
    expect(chunks).toEqual(['a'])
  })

  it('sendMessage posts to the mochi slot with ws fan-out', async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ ok: true, agent: 'mochi' }) })
    vi.stubGlobal('fetch', fetchMock)

    await bridge.sendMessage('hi')

    // ensureSlot binds the slot first, then the chat turn is posted.
    const chatCall = fetchMock.mock.calls.find((c) => c[0] === '/api/chat?ws=1')!
    expect(chatCall).toBeTruthy()
    expect(JSON.parse(chatCall[1].body)).toEqual({ message: 'hi', slot: bridge.MOCHI_SLOT })
  })

  it('sendMessage carries a screenshot as meta when present', async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ ok: true, agent: 'mochi' }) })
    vi.stubGlobal('fetch', fetchMock)

    await bridge.sendMessage('look', 'data:image/png;base64,AAA')

    const chatCall = fetchMock.mock.calls.find((c) => c[0] === '/api/chat?ws=1')!
    const body = JSON.parse(chatCall[1].body)
    expect(body.meta).toEqual({ screenshot: 'data:image/png;base64,AAA' })
  })

  // Agent binding — the pet's slot MUST be bound to the mochi agent, or the
  // ambient dashboard agent answers its chat.
  it('binds the app slot to an app-id-prefixed agent name', () => {
    expect(bridge.MOCHI_SLOT).toBe('mochi')
    expect(bridge.MOCHI_AGENT).toBe('mochi')
    // kiro-cli keys agents by the JSON "name" field, not by the namespaced link
    // filename the app bridge writes, so agent names are ONE FLAT GLOBAL
    // namespace. 'mochi-pet' is claimed by an unrelated standalone build on some
    // machines; the agent name must stay app-id-prefixed so it cannot collide.
    expect(bridge.MOCHI_AGENT.startsWith('mochi')).toBe(true)
    expect(bridge.MOCHI_AGENT).not.toBe('mochi-pet')
  })

  it('sendMessage binds the slot to the mochi agent before the first send', async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ ok: true, agent: 'mochi' }) })
    vi.stubGlobal('fetch', fetchMock)
    await bridge.sendMessage('hi')
    const createCall = fetchMock.mock.calls.find((c) => c[0] === '/api/chat/slots')!
    expect(createCall).toBeTruthy()
    expect(createCall[1].method).toBe('POST')
    expect(JSON.parse(createCall[1].body)).toEqual({ name: 'mochi', agent: 'mochi' })
  })

  it('re-binds the agent when the slot is deleted elsewhere', async () => {
    // Closing the slot from the dashboard used to leave this page latched, so the
    // next send created a slot with the DEFAULT agent -- taking the pet's prompt,
    // skills, MCP and context-usage reporting with it, silently.
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ ok: true, agent: 'mochi' }) })
    vi.stubGlobal('fetch', fetchMock)
    await bridge.sendMessage('first')
    const binds = () => fetchMock.mock.calls.filter((c) => c[0] === '/api/chat/slots').length
    expect(binds()).toBe(1)

    await bridge.sendMessage('second')
    expect(binds()).toBe(1) // still latched — no redundant POST

    bridge.onSlotsUpdate(() => {}) // opens the socket, as the panel does
    FakeWebSocket.last!.emit('slots', { slots: [{ key: 'someone-else' }] }) // ours is gone
    await bridge.sendMessage('third')
    expect(binds()).toBe(2) // re-bound
  })

  it('drops core-internal roles so tool calls are not drawn as pet replies', () => {
    // Core appends tool/done/chunk/system/permission/notice rows to the slot and
    // broadcasts each as a chat_message. Upstream Mochi never saw them; rendering
    // them produced the "🔧 Running: …" bubbles AND suppressed the waiting paws
    // (any streamed text hides them).
    for (const role of ['tool', 'done', 'chunk', 'system', 'permission', 'notice']) {
      expect(bridge.isRenderableChatRole(role)).toBe(false)
    }
  })

  it('keeps user, assistant and error visible', () => {
    // error is kept deliberately: the panel has no other surface for a failed turn.
    for (const role of ['user', 'assistant', 'error']) {
      expect(bridge.isRenderableChatRole(role)).toBe(true)
    }
    expect(bridge.isRenderableChatRole(undefined)).toBe(false)
  })

  it('binds the slot only once across sends (idempotent)', async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ ok: true, agent: 'mochi' }) })
    vi.stubGlobal('fetch', fetchMock)
    await bridge.sendMessage('one')
    await bridge.sendMessage('two')
    const createCalls = fetchMock.mock.calls.filter((c) => c[0] === '/api/chat/slots')
    expect(createCalls).toHaveLength(1)
  })

  it('re-binds on the next send if the bind failed', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce({ ok: false, status: 503 }) // ensureSlot fails
      .mockResolvedValue({ ok: true, json: async () => ({ ok: true, agent: 'mochi' }) })
    vi.stubGlobal('fetch', fetchMock)
    await bridge.sendMessage('one')
    await bridge.sendMessage('two')
    const createCalls = fetchMock.mock.calls.filter((c) => c[0] === '/api/chat/slots')
    expect(createCalls.length).toBeGreaterThanOrEqual(2)
  })

  it('refuses to send when the slot is owned by another agent', async () => {
    // get_or_create returns an existing foreign-agent slot UNCHANGED; sending the
    // pet's turn into it would hijack/corrupt that session. ensureSlot must abort.
    const fetchMock = vi
      .fn()
      .mockResolvedValue({ ok: true, json: async () => ({ agent: 'someone-else' }) })
    vi.stubGlobal('fetch', fetchMock)
    await expect(bridge.sendMessage('hi')).rejects.toThrow(/another agent/)
    // The chat turn was NOT posted into the foreign slot.
    expect(fetchMock.mock.calls.some((c) => c[0] === '/api/chat?ws=1')).toBe(false)
  })

  // The optimistic echo is emitted BEFORE the dispatch (base ordering), so an
  // accepted send whose HTTP response is lost keeps its bubble and a fast WS
  // reply cannot invert the transcript. The ONE outcome that must not keep it —
  // a definite refusal — is undone by a correlated `_retract` frame.
  it('echoes the user turn before dispatch and keeps it on a 2xx acceptance', async () => {
    const frames: Array<Record<string, unknown>> = []
    bridge.onChatMessage((m) => frames.push(m))
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ ok: true, agent: 'mochi' }) })
    vi.stubGlobal('fetch', fetchMock)
    await bridge.sendMessage('hi')
    // Exactly one user bubble, and no retraction frame.
    expect(frames.filter((m) => m.role === 'user').map((m) => m.content)).toEqual(['hi'])
    expect(frames.some((m) => typeof m._retract === 'string')).toBe(false)
    // The echo is tagged optimistic — the consumer defers the `message_sent`
    // count to the receipt — and `sendMessage` reports exactly one stat on this
    // accepted outcome.
    expect(frames.find((m) => m.role === 'user')?._optimistic).toBe(true)
    const statSends = fetchMock.mock.calls
      .filter((c) => c[0] === '/api/apps/mochi/stat')
      .map((c) => JSON.parse(c[1].body).kind)
      .filter((k: string) => k === 'message_sent')
    expect(statSends).toEqual(['message_sent'])
  })

  it('echoes then RETRACTS the user turn when the gateway refuses with a non-2xx', async () => {
    const frames: Array<Record<string, unknown>> = []
    bridge.onChatMessage((m) => frames.push(m))
    // slot binds ok (agent mochi); the chat POST is a definite 409 refusal.
    const fetchMock = vi.fn().mockImplementation((url: string) => {
      if (url === '/api/chat/slots') return Promise.resolve({ ok: true, json: async () => ({ ok: true, agent: 'mochi' }) })
      if (url === '/api/chat?ws=1') return Promise.resolve({ ok: false, status: 409, json: async () => ({ error: 'the slot is busy with another turn' }) })
      return Promise.resolve({ ok: true, json: async () => ({}) }) // pet-event etc.
    })
    vi.stubGlobal('fetch', fetchMock)
    await expect(bridge.sendMessage('hi')).rejects.toMatchObject({ status: 409 })
    // The echo was emitted (base ordering) and then retracted by its id, so the
    // consumer that applies both frames is left with no user bubble.
    const echoed = frames.find((m) => m.role === 'user')
    expect(echoed).toBeDefined()
    expect(frames.some((m) => m._retract === echoed!.id)).toBe(true)
    // A definite refusal must NOT count `message_sent` — the durable backend
    // counter has no decrement path, so a refused send would inflate it forever.
    const statSends = fetchMock.mock.calls
      .filter((c) => c[0] === '/api/apps/mochi/stat')
      .map((c) => JSON.parse(c[1].body).kind)
      .filter((k: string) => k === 'message_sent')
    expect(statSends).toEqual([])
  })

  it('RETAINS the echo on a transport failure (the turn may have landed)', async () => {
    const frames: Array<Record<string, unknown>> = []
    bridge.onChatMessage((m) => frames.push(m))
    const fetchMock = vi.fn().mockImplementation((url: string) => {
      if (url === '/api/chat/slots') return Promise.resolve({ ok: true, json: async () => ({ ok: true, agent: 'mochi' }) })
      if (url === '/api/chat?ws=1') return Promise.reject(new TypeError('Failed to fetch')) // offline/DNS
      return Promise.resolve({ ok: true, json: async () => ({}) }) // pet-event etc.
    })
    vi.stubGlobal('fetch', fetchMock)
    await expect(bridge.sendMessage('hi')).rejects.toThrow(/Failed to fetch/)
    // The echo is kept (no retraction) so the WS reply, if the turn reached the
    // gateway, threads under it.
    expect(frames.filter((m) => m.role === 'user').map((m) => m.content)).toEqual(['hi'])
    expect(frames.some((m) => typeof m._retract === 'string')).toBe(false)
    // The chat-turn latch (set by `user_input`) is NOT touched by the
    // NON-TERMINAL `delivery_uncertain` pet event: a transport rejection has an
    // INDETERMINATE outcome (the turn may still be running over a surviving
    // socket), so it must NOT emit the terminal `error` (which would flush
    // deferred pushes ahead of a reply that may yet arrive) AND must leave the
    // latch active so the interleave gate keeps protecting that possibly-live
    // reply until a terminal event or the _CHAT_TURN_MAX_MS ceiling.
    const petEvents = fetchMock.mock.calls
      .filter((c) => c[0] === '/api/apps/mochi/pet-event')
      .map((c) => JSON.parse(c[1].body).event)
    expect(petEvents).toContain('delivery_uncertain')
    expect(petEvents).not.toContain('error')
    // A transport rejection commonly still DELIVERED the turn (lost response),
    // and `messages.sent` is a best-effort monotonic counter, so the uncertain
    // path counts `message_sent` once rather than dropping a delivered message.
    const statSends = fetchMock.mock.calls
      .filter((c) => c[0] === '/api/apps/mochi/stat')
      .map((c) => JSON.parse(c[1].body).kind)
      .filter((k: string) => k === 'message_sent')
    expect(statSends).toEqual(['message_sent'])
  })

  it('stopGeneration targets the mochi slot', async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ ok: true, agent: 'mochi' }) })
    vi.stubGlobal('fetch', fetchMock)

    await bridge.stopGeneration()

    expect(fetchMock.mock.calls[0][0]).toBe(`/api/chat/slots/${bridge.MOCHI_SLOT}/stop`)
  })

  it('forwards context usage percentage for the mochi slot only', () => {
    const seen: number[] = []
    bridge.onContextUsage((p) => seen.push(p))
    const ws = FakeWebSocket.last!
    ws.emit('context_usage', { slot: 'default', pct: 90 })
    ws.emit('context_usage', { slot: bridge.MOCHI_SLOT, pct: 42.5 })
    expect(seen).toEqual([42.5])
  })

  it('getChatHistory returns the slot messages', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue({
        ok: true,
        json: async () => ({ messages: [{ role: 'user', content: 'hi' }] }),
      }),
    )
    await expect(bridge.getChatHistory()).resolves.toEqual([
      { role: 'user', content: 'hi' },
    ])
  })

  it('getChatHistory yields an empty array when the slot does not exist yet', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: false, status: 404 }))
    await expect(bridge.getChatHistory()).resolves.toEqual([])
  })

  it('getChatHistory swallows transport failures', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('offline')))
    await expect(bridge.getChatHistory()).resolves.toEqual([])
  })

  it('readChatHistory tells a failed read from a slot with no rows', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: async () => ({ messages: [] }) }))
    await expect(bridge.readChatHistory()).resolves.toEqual([])
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: false, status: 404 }))
    await expect(bridge.readChatHistory()).resolves.toEqual([])
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: false, status: 500 }))
    await expect(bridge.readChatHistory()).resolves.toBeNull()
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: async () => ({}) }))
    await expect(bridge.readChatHistory()).resolves.toBeNull()
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('offline')))
    await expect(bridge.readChatHistory()).resolves.toBeNull()
  })

  it('newSession deletes the slot and tolerates a missing one', async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ ok: true, agent: 'mochi' }) })
    vi.stubGlobal('fetch', fetchMock)
    await bridge.newSession()
    const [url, init] = fetchMock.mock.calls[0]
    expect(url).toBe(`/api/chat/slots/${bridge.MOCHI_SLOT}`)
    expect(init.method).toBe('DELETE')

    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: false, status: 404 }))
    await expect(bridge.newSession()).resolves.toBeUndefined()
  })

  it('newSession surfaces real server errors to the caller', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: false, status: 500 }))
    await expect(bridge.newSession()).rejects.toThrow(/newSession failed: 500/)
  })

  // Connection indicator — the builtin's "online" is the WebSocket, not a
  // separate gateway process (see panelBridge's DECISION note).
  it('getBackendStatus resolves the live socket state', async () => {
    await expect(bridge.getBackendStatus()).resolves.toBe(false)
    FakeWebSocket.last!.onopen?.()
    await expect(bridge.getBackendStatus()).resolves.toBe(true)
  })

  it('onBackendStatus fires on open and close transitions only', () => {
    const seen: boolean[] = []
    bridge.onBackendStatus((o) => seen.push(o))
    const ws = FakeWebSocket.last!
    ws.onopen?.()
    ws.onopen?.() // duplicate open — must not re-fire
    ws.onclose?.()
    expect(seen).toEqual([true, false])
  })

  it('retryConnect cancels backoff and reopens the socket immediately', () => {
    vi.useFakeTimers()
    try {
      const seen: boolean[] = []
      bridge.onBackendStatus((o) => seen.push(o))
      const ws1 = FakeWebSocket.last!
      ws1.onopen?.()
      ws1.onclose?.() // schedules a backoff reconnect
      expect(seen).toEqual([true, false])

      void bridge.retryConnect()
      const ws2 = FakeWebSocket.last!
      expect(ws2).not.toBe(ws1)
      ws2.onopen?.()
      expect(seen).toEqual([true, false, true])
      vi.clearAllTimers()
    } finally {
      vi.useRealTimers()
    }
  })

  // Pet state / mood — the backend PetStateManager is the source of truth. The
  // panel/pet read the current value once (getPetState) then track live changes
  // over the shared WS. These events are app-scoped ({args:[value]}), not
  // slot-scoped chat frames, so they must survive the slot filter.
  it('getPetState reads the backend pet-state route', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue({
        ok: true,
        json: async () => ({ state: 'thinking', mood: 'happy' }),
      }),
    )
    await expect(bridge.getPetState()).resolves.toBe('thinking')
  })

  it('getPetState falls back to offline on a missing route or transport error', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: false, status: 404 }))
    await expect(bridge.getPetState()).resolves.toBe('offline')
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('offline')))
    await expect(bridge.getPetState()).resolves.toBe('offline')
  })

  it('onStateChange delivers backend pet:state-change events (args payload)', () => {
    const seen: string[] = []
    bridge.onStateChange((s) => seen.push(s))
    FakeWebSocket.last!.emit('pet:state-change', { args: ['working'] })
    expect(seen).toEqual(['working'])
  })

  it('onMood delivers backend mochi:mood events (args payload)', () => {
    const seen: string[] = []
    bridge.onMood((m) => seen.push(m))
    FakeWebSocket.last!.emit('mochi:mood', { args: ['curious'] })
    expect(seen).toEqual(['curious'])
  })

  it('pet state/mood events are not dropped by the slot filter', () => {
    const states: string[] = []
    const chunks: string[] = []
    bridge.onStateChange((s) => states.push(s))
    bridge.onChatChunk((c) => chunks.push(c))
    const ws = FakeWebSocket.last!
    // No `slot` field on the pet event — must still be delivered.
    ws.emit('pet:state-change', { args: ['idle'] })
    expect(states).toEqual(['idle'])
    expect(chunks).toEqual([])
  })
})

/**
 * The live-refresh and approval branches.
 *
 * All of these frames were already arriving on this socket; `ws.onmessage` had
 * no branch for them, so they were parsed and thrown away — which is why the pin
 * rail polled, the appearance needed a pet reopen, and tool approvals never
 * appeared in the pet's chat at all.
 */
describe('mochi panelBridge live events', () => {
  let bridge: typeof import('../panel/panelBridge')

  beforeEach(async () => {
    vi.resetModules()
    vi.stubGlobal('WebSocket', FakeWebSocket as unknown as typeof WebSocket)
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: async () => ({}) }))
    FakeWebSocket.last = null
    bridge = await import('../panel/panelBridge')
  })

  it('delivers the pinned:* family with its payload', () => {
    const changed: unknown[] = []
    const updated: unknown[] = []
    const deleted: unknown[] = []
    bridge.onPinnedFilesChanged((p) => changed.push(p))
    bridge.onPinnedFileUpdated((p) => updated.push(p))
    bridge.onPinnedFileDeleted((p) => deleted.push(p))
    const ws = FakeWebSocket.last!
    ws.emit('pinned:files-changed', { args: [[{ path: '/a' }]] })
    ws.emit('pinned:file-updated', { args: [{ path: '/a', updatedAt: 7 }] })
    ws.emit('pinned:file-deleted', { args: [{ path: '/a' }] })
    expect(changed).toEqual([[{ path: '/a' }]])
    expect(updated).toEqual([{ path: '/a', updatedAt: 7 }])
    expect(deleted).toEqual([{ path: '/a' }])
  })

  it('delivers notifications and the appearance broadcasts', () => {
    const notes: unknown[] = []
    const packs: number[] = []
    const maps: unknown[] = []
    bridge.onNotification((n) => notes.push(n))
    bridge.onGalleryPacksChanged(() => packs.push(1))
    bridge.onColorMapChanged((m) => maps.push(m))
    const ws = FakeWebSocket.last!
    ws.emit('mochi:notify', { args: [{ summary: 'hi' }] })
    ws.emit('mochi:gallery-packs-changed', { args: [{ packId: 'p1' }] })
    ws.emit('mochi:color-map-changed', { args: [{ catPreset: 'calico' }] })
    expect(notes).toEqual([{ summary: 'hi' }])
    expect(packs).toEqual([1])
    expect(maps).toEqual([{ catPreset: 'calico' }])
  })

  it('delivers approval requests for the pet slot only', () => {
    const seen: Record<string, unknown>[] = []
    bridge.onApprovalRequest((r) => seen.push(r))
    const ws = FakeWebSocket.last!
    ws.emit('approval', { slot: 'mochi', id: 'a1', tool: 'fs_write' })
    ws.emit('approval', { slot: 'other', id: 'a2', tool: 'fs_write' })
    expect(seen.map((r) => r.id)).toEqual(['a1'])
  })

  it('renders a permission-role chat frame as an approval card (path B)', () => {
    // The pet's own turn surfaces approvals as a `permission` chat_message whose
    // `cls` holds the meta — NOT a dedicated `approval` frame. Without rebuilding
    // it the pet showed nothing while the dashboard rendered the same card.
    const seen: Record<string, unknown>[] = []
    bridge.onApprovalRequest((r) => seen.push(r))
    const cls = JSON.stringify({
      request_id: 'req-9',
      tool_title: 'fs_read',
      tool_input: '/tmp/x',
      trust_grantable: '1',
    })
    FakeWebSocket.last!.emit('chat_message', { slot: 'mochi', role: 'permission', content: 'fs_read', cls })
    expect(seen).toEqual([{ id: 'req-9', tool: 'fs_read', toolInput: '/tmp/x', trustGrantable: true }])
  })

  it('does NOT re-open a permission frame already resolved (history replay)', () => {
    const seen: Record<string, unknown>[] = []
    bridge.onApprovalRequest((r) => seen.push(r))
    const cls = JSON.stringify({ request_id: 'req-9', tool_title: 'fs_read', resolved: 'approved' })
    FakeWebSocket.last!.emit('chat_message', { slot: 'mochi', role: 'permission', content: 'fs_read', cls })
    expect(seen).toEqual([])
  })

  it('ignores a permission frame for another slot, and never renders it as a bubble', () => {
    const approvals: Record<string, unknown>[] = []
    const messages: Record<string, unknown>[] = []
    bridge.onApprovalRequest((r) => approvals.push(r))
    bridge.onChatMessage((m) => messages.push(m))
    const cls = JSON.stringify({ request_id: 'req-1', tool_title: 'fs_read' })
    const ws = FakeWebSocket.last!
    ws.emit('chat_message', { slot: 'other', role: 'permission', content: 'fs_read', cls })
    ws.emit('chat_message', { slot: 'mochi', role: 'permission', content: 'fs_read', cls })
    expect(approvals.map((r) => r.id)).toEqual(['req-1']) // only the mochi one
    expect(messages).toEqual([]) // permission is never a renderable bubble
  })

  it('delivers approval_resolved even though it carries no slot', () => {
    // The gateway's resolve frame has no slot; requiring one would mean the pet
    // never learns that the dashboard already answered, leaving a dead card.
    const seen: Record<string, unknown>[] = []
    bridge.onApprovalResolvedExternal((r) => seen.push(r))
    FakeWebSocket.last!.emit('approval_resolved', { id: 'a1', approved: true })
    expect(seen).toEqual([{ id: 'a1', approved: true }])
  })

  it('respondApproval routes approve/reject and trust to DIFFERENT endpoints', async () => {
    const calls: string[] = []
    vi.stubGlobal(
      'fetch',
      vi.fn().mockImplementation((url: string) => {
        calls.push(url)
        return Promise.resolve({ ok: true, json: async () => ({}) })
      }),
    )
    await bridge.respondApproval('a1', 'approve')
    await bridge.respondApproval('a2', 'reject')
    await bridge.respondApproval('a3', 'trust', undefined, true)
    expect(calls[0]).toBe('/api/approvals/a1/approve')
    expect(calls[1]).toBe('/api/approvals/a2/reject')
    expect(calls[2]).toBe('/api/chat/slots/mochi/approve')
  })

  it('carries the coordinator target on an approval frame', () => {
    const seen: Record<string, unknown>[] = []
    bridge.onApprovalRequest((r) => seen.push(r))
    FakeWebSocket.last!.emit('approval', { slot: 'mochi', id: 'a1', tool: 'fs_write', instance: 'inst-a' })
    expect(seen[0].target).toEqual({ origin: 'coordinator', slot: 'mochi', instance: 'inst-a' })
  })

  it('carries the native target (row mid) on a permission frame', () => {
    const seen: Record<string, unknown>[] = []
    bridge.onApprovalRequest((r) => seen.push(r))
    const cls = JSON.stringify({ request_id: 'req-9', tool_title: 'fs_read' })
    FakeWebSocket.last!.emit('chat_message', {
      slot: 'mochi', role: 'permission', content: 'fs_read', cls, meta: { mid: 'mid-a' },
    })
    expect(seen[0].target).toEqual({ origin: 'native', requestMid: 'mid-a' })
  })

  describe('respondApproval with an owner-bound target', () => {
    let calls: { url: string; body: string }[]
    beforeEach(() => {
      calls = []
      vi.stubGlobal(
        'fetch',
        vi.fn().mockImplementation((url: string, init?: { body?: string }) => {
          calls.push({ url, body: String(init?.body ?? '') })
          return Promise.resolve({ ok: true, json: async () => ({}) })
        }),
      )
    })

    it('names the coordinator slot and instance on the approvals route', async () => {
      await bridge.respondApproval('a1', 'approve', undefined, false, {
        origin: 'coordinator', slot: 'mochi', instance: 'inst-a',
      })
      expect(calls[0].url).toBe('/api/approvals/a1/approve?origin=coordinator&slot=mochi&instance=inst-a')
    })

    it('sends a native decide to the slot route with its request_mid', async () => {
      await bridge.respondApproval('req-9', 'reject', undefined, false, { origin: 'native', requestMid: 'mid-a' })
      expect(calls[0].url).toBe('/api/chat/slots/mochi/approve')
      expect(JSON.parse(calls[0].body)).toEqual({
        action: 'rejected', request_id: 'req-9', origin: 'native', request_mid: 'mid-a',
      })
    })

    it('keeps the id-only slot form for a durable trust action', async () => {
      await bridge.respondApproval('req-9', 'trust', undefined, true, { origin: 'native', requestMid: 'mid-a' })
      expect(calls[0].url).toBe('/api/chat/slots/mochi/approve')
      expect(JSON.parse(calls[0].body)).toEqual({ action: 'trust', request_id: 'req-9' })
    })
  })

  it('respondApproval refuses durable trust without pending-card proof', async () => {
    const fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)

    await expect(bridge.respondApproval('a3', 'trust')).resolves.toMatchObject({ ok: false })
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('respondApproval reports failure instead of claiming success', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: false, status: 400 }))
    await expect(bridge.respondApproval('a1', 'approve')).resolves.toMatchObject({ ok: false })
  })

  it('localFileUrl points at core file-raw rather than base64 over IPC', () => {
    expect(bridge.localFileUrl('/tmp/a b.png')).toBe('/api/file-raw?path=%2Ftmp%2Fa%20b.png')
  })

  // clearCompleted is a permanent bulk delete, and the caller drops the rows from
  // its own list. Reporting a rejected request as success therefore looked like a
  // successful delete until the next refresh brought every item back.
  it('clearCompletedWatchItems reports a rejected request as failure', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: false, status: 500 }))
    await expect(bridge.clearCompletedWatchItems()).resolves.toBe(false)
  })

  it('clearCompletedWatchItems reports a network error as failure, not a throw', async () => {
    // The caller awaits this inside a click handler; an unhandled rejection there
    // leaves the dialog stuck on "working" with nothing said.
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('offline')))
    await expect(bridge.clearCompletedWatchItems()).resolves.toBe(false)
  })

  it('clearCompletedWatchItems reports success and still re-reads the list', async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ items: [] }) })
    vi.stubGlobal('fetch', fetchMock)

    await expect(bridge.clearCompletedWatchItems()).resolves.toBe(true)
    const posted = fetchMock.mock.calls.find(
      (c) => c[0] === '/api/apps/mochi/watchlist/clear-completed',
    )
    expect(posted).toBeTruthy()
  })

  it('setModel reports a successful switch', async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ ok: true }) })
    vi.stubGlobal('fetch', fetchMock)
    await expect(bridge.setModel('some-model')).resolves.toEqual({ ok: true })
    const posted = fetchMock.mock.calls.find((c) => String(c[0]).endsWith('/model'))
    expect(posted).toBeTruthy()
  })

  it('setModel propagates the turn_in_flight refusal code, not a bare false', async () => {
    // The gateway's real mid-turn refusal shape (chat_handlers.py): without
    // the code, a mochi-initiated switch during a turn silently reported a
    // generic failure and the settings panel could say nothing useful.
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
      ok: false,
      status: 409,
      json: async () => ({ error: 'a turn is in flight', code: 'turn_in_flight' }),
    }))
    await expect(bridge.setModel('some-model'))
      .resolves.toEqual({ ok: false, code: 'turn_in_flight' })
  })

  it('setModel keeps a code-less or non-JSON refusal a generic failure', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
      ok: false,
      status: 500,
      json: async () => { throw new Error('not json') },
    }))
    await expect(bridge.setModel('some-model')).resolves.toEqual({ ok: false })

    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
      ok: false,
      status: 400,
      json: async () => ({ error: 'bad model' }),
    }))
    await expect(bridge.setModel('some-model')).resolves.toEqual({ ok: false })
  })

  it('setModel reports a network error as failure, not a throw', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('offline')))
    await expect(bridge.setModel('some-model')).resolves.toEqual({ ok: false })
  })
})
