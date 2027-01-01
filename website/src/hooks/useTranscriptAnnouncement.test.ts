/**
 * WHEN the transcript's live region speaks, which is the whole point of the hook.
 *
 * Each case here is a way the region used to say the wrong thing: on every
 * streaming flush, on a session switch, on first load, or forever after one
 * reply.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { renderHook, act } from '@testing-library/react'

import { i18next } from '../i18n/all'
import { ANNOUNCEMENT_HOLD_MS, announcementTail, assistantSpokenSource, pendingApprovalsOf, sentSpokenSource, useTranscriptAnnouncement } from './useTranscriptAnnouncement'

const streaming = { role: 'streaming', content: 'partial' }
const settled = (content: string) => ({ role: 'assistant', content })
const YOU = { speaker: 'You', own: true }

function useAnnouncement(
  lastMsg: Parameters<typeof useTranscriptAnnouncement>[0],
  isStreaming: boolean,
  assistantName?: string,
  sessionKey?: string | null,
  pendingApprovals?: Parameters<typeof useTranscriptAnnouncement>[4],
  rowCount = 0,
  tailUserSpeaker: Parameters<typeof useTranscriptAnnouncement>[6] = YOU,
  // Unless a case says otherwise, a transcript counts as loaded once it has a row.
  loaded = lastMsg != null,
) {
  return useTranscriptAnnouncement(lastMsg, isStreaming, assistantName, sessionKey, pendingApprovals, rowCount, tailUserSpeaker, loaded)
}

beforeEach(() => { vi.useFakeTimers(); vi.setSystemTime(new Date('2026-01-01T00:00:00Z')) })
afterEach(() => { vi.useRealTimers() })

describe('useTranscriptAnnouncement', () => {
  it('stays silent while a turn is streaming, however many flushes arrive', () => {
    const { result, rerender } = renderHook(
      ({ msg }) => useAnnouncement(msg, msg.role === 'streaming').announcement,
      { initialProps: { msg: streaming } },
    )
    expect(result.current).toBe('')
    rerender({ msg: { role: 'streaming', content: 'partial and more' } })
    expect(result.current).toBe('')
  })

  it('speaks the settled reply as text once the turn lands', () => {
    const { result, rerender } = renderHook(
      ({ msg }) => useAnnouncement(msg, msg.role === 'streaming').announcement,
      { initialProps: { msg: streaming } },
    )
    rerender({ msg: settled('## Done\n\nRan `npm ci` — see [the log](https://x/y).') })
    // Named like the transcript's heading for the reply, and the markdown
    // punctuation the bubble never shows is absent.
    expect(result.current).toBe('Kiro Crew: Done\nRan npm ci — see the log.')
  })

  it('speaks a reply that was never seen streaming when the turn flag drops', () => {
    // A polling host (the app embed) can miss the streaming row entirely: a
    // short reply goes from the user's row to the settled reply between two
    // polls. The host's turn flag still spans the turn, so its end is a landing.
    const { result, rerender } = renderHook(
      ({ msg, running }) => useAnnouncement(msg, msg.role === 'streaming' || running).announcement,
      { initialProps: { msg: { role: 'user', content: 'hi' } as { role: string, content: string }, running: true } },
    )
    expect(result.current).toBe('')
    rerender({ msg: settled('Hello'), running: false })
    expect(result.current).toBe('Kiro Crew: Hello')
  })

  it('says nothing on first load or a session switch, only on a landing', () => {
    // No streaming state preceded these, so the transcript merely ENDS in a
    // reply — reading it back would announce a conversation the user opened,
    // not one that just answered them.
    const { result, rerender } = renderHook(
      ({ msg }) => useAnnouncement(msg, msg.role === 'streaming').announcement,
      { initialProps: { msg: { ...settled('an old reply'), ts: 't-old' } } },
    )
    expect(result.current).toBe('')
    rerender({ msg: { ...settled('a different old reply'), ts: 't-old' } })
    expect(result.current).toBe('')
  })

  it('says nothing when a mid-stream session is left for one that ends in a reply', () => {
    // The chat page mounts the hook once for every session, so the running
    // state it saw belongs to the session left behind. The idle session's old
    // tail becomes its baseline, then its next turn remains eligible to speak.
    const { result, rerender } = renderHook(
      ({ msg, key, count }) => useAnnouncement(msg, msg.role === 'streaming', undefined, key, undefined, count).announcement,
      { initialProps: { msg: { ...streaming, meta: { mid: 'busy-stream' } }, key: 'busy', count: 1 } },
    )
    rerender({ msg: { ...settled('an old reply'), meta: { mid: 'idle-old' } }, key: 'idle', count: 1 })
    expect(result.current).toBe('')
    rerender({ msg: { ...streaming, meta: { mid: 'idle-turn' } }, key: 'idle', count: 2 })
    rerender({ msg: { ...settled('a new reply'), meta: { mid: 'idle-turn' } }, key: 'idle', count: 2 })
    expect(result.current).toBe('Kiro Crew: a new reply')
  })

  it('drops a held reply on a session switch, but keeps a held sent message', () => {
    const { result, rerender } = renderHook(
      ({ msg, key }) => useAnnouncement(msg, msg?.role === 'streaming', undefined, key),
      { initialProps: { msg: streaming as { role: string, content: string }, key: 'a' } },
    )
    rerender({ msg: settled('done in a'), key: 'a' })
    expect(result.current.announcement).toBe('Kiro Crew: done in a')
    rerender({ msg: settled('old in b'), key: 'b' })
    expect(result.current.announcement).toBe('')
    // A new chat can get its key on the send itself; the sent message stays.
    rerender({ msg: undefined as unknown as { role: string, content: string }, key: null as unknown as string })
    act(() => { result.current.announceSent('hello') })
    rerender({ msg: { role: 'user', content: 'hello' }, key: 'c' })
    expect(result.current.announcement).toBe('You: hello')
  })

  it('drops a held sent message when the reader switches to another session', () => {
    const { result, rerender } = renderHook(
      ({ msg, key }) => useAnnouncement(msg, false, undefined, key),
      { initialProps: { msg: settled('in a') as { role: string, content: string }, key: 'a' } },
    )
    act(() => { result.current.announceSent('for a only') })
    expect(result.current.announcement).toBe('You: for a only')
    rerender({ msg: settled('in b'), key: 'b' })
    expect(result.current.announcement).toBe('')
  })

  it('releases the text so it stops being a second copy of the reply', () => {
    const { result, rerender } = renderHook(
      ({ msg }) => useAnnouncement(msg, msg.role === 'streaming').announcement,
      { initialProps: { msg: streaming } },
    )
    rerender({ msg: settled('all done') })
    expect(result.current).toBe('Kiro Crew: all done')
    act(() => { vi.advanceTimersByTime(ANNOUNCEMENT_HOLD_MS - 1) })
    expect(result.current).toBe('Kiro Crew: all done')
    act(() => { vi.advanceTimersByTime(1) })
    expect(result.current).toBe('')
  })

  it('speaks a second identical reply, because it is a different tail', () => {
    const { result, rerender } = renderHook(
      ({ msg }) => useAnnouncement(msg, msg.role === 'streaming').announcement,
      { initialProps: { msg: { ...streaming, meta: { mid: 'turn-1' } } } },
    )
    rerender({ msg: { ...settled('same answer'), meta: { mid: 'turn-1' } } })
    expect(result.current).toBe('Kiro Crew: same answer')
    rerender({ msg: { ...streaming, meta: { mid: 'turn-2' } } })
    expect(result.current).toBe('')
    rerender({ msg: { ...settled('same answer'), meta: { mid: 'turn-2' } } })
    expect(result.current).toBe('Kiro Crew: same answer')
  })

  it('stays silent when a turn ends without a reply', () => {
    const { result, rerender } = renderHook(
      ({ msg }) => useAnnouncement(msg, msg.role === 'streaming').announcement,
      { initialProps: { msg: streaming } },
    )
    rerender({ msg: { role: 'stop_event', content: '' } })
    expect(result.current).toBe('')
  })

  it('speaks the sent message with the user label, and keeps it when the reply starts streaming', () => {
    const { result, rerender } = renderHook(
      ({ msg }) => useAnnouncement(msg, msg.role === 'streaming'),
      { initialProps: { msg: { ...settled('an old reply'), meta: { mid: 'old' } } } },
    )
    act(() => { result.current.announceSent('Run the **tests**') })
    expect(result.current.announcement).toBe('You: Run the tests')
    // The reply begins almost at once; clearing here would cut the sent message off.
    rerender({ msg: { ...streaming, meta: { mid: 'new-turn' } } })
    expect(result.current.announcement).toBe('You: Run the tests')
    rerender({ msg: { ...settled('They pass.'), meta: { mid: 'new-turn' } } })
    expect(result.current.announcement).toBe('Kiro Crew: They pass.')
  })

  it("speaks a reply under the host's speaker name when one is given", () => {
    // A crewmate's chat: the reply is the crewmate's, not the product's.
    const { result, rerender } = renderHook(
      ({ msg }) => useAnnouncement(msg, msg.role === 'streaming', 'Radar').announcement,
      { initialProps: { msg: streaming as { role: string, content: string } } },
    )
    rerender({ msg: settled('Done.') })
    expect(result.current).toBe('Radar: Done.')
  })

  it('releases the sent message after the hold, and ignores an empty send', () => {
    const { result } = renderHook(() => useAnnouncement(undefined, false))
    act(() => { result.current.announceSent('   ') })
    expect(result.current.announcement).toBe('')
    act(() => { result.current.announceSent('hello') })
    expect(result.current.announcement).toBe('You: hello')
    act(() => { vi.advanceTimersByTime(ANNOUNCEMENT_HOLD_MS) })
    expect(result.current.announcement).toBe('')
  })
})

describe('useTranscriptAnnouncement approvals', () => {
  type Row = { role: string, content: string, ts?: string, meta?: Record<string, unknown> }
  const now = () => String(Date.now() / 1000)
  const perm = (id: string, tool: string, ts: string, resolved?: string): Row =>
    ({ role: 'permission', content: `[agent] ${tool}`, ts, meta: { approval_id: id, ...(resolved ? { resolved } : {}) } })
  const render = (rows: Row[], key = 's1') => renderHook(
    ({ rows, key }) => useAnnouncement(rows[rows.length - 1], false, undefined, key, pendingApprovalsOf(rows), rows.length).announcement,
    { initialProps: { rows, key } },
  )

  it('speaks a new approval once, naming the operation', () => {
    const { result, rerender } = render([{ role: 'user', content: 'ship it' }])
    const rows = [{ role: 'user', content: 'ship it' }, perm('a1', 'npm publish', now())]
    rerender({ rows, key: 's1' })
    expect(result.current).toBe('Kiro Crew is waiting for your approval: npm publish')
    act(() => { vi.advanceTimersByTime(ANNOUNCEMENT_HOLD_MS) })
    rerender({ rows: [...rows, { role: 'tool', content: 'x' }], key: 's1' })
    expect(result.current).toBe('')
  })

  it('stays silent for an approval that was already waiting when the chat opened', () => {
    const old = String(Date.now() / 1000 - 3600)
    const { result, rerender } = render([])
    // The transcript loads after the hook mounts: new to the hook, old to the reader.
    rerender({ rows: [perm('old', 'rm -rf build', old)], key: 's1' })
    expect(result.current).toBe('')
  })

  // A host that reads loaded on an empty page (the main chat, a split pane, the
  // embed): the first rows into it are new, approvals included.
  const renderLoaded = (rows: Row[], key = 's1') => renderHook(
    ({ rows, key }) => useAnnouncement(rows[rows.length - 1], false, undefined, key, pendingApprovalsOf(rows), rows.length, YOU, true).announcement,
    { initialProps: { rows, key } },
  )

  it('speaks an approval that arrives with the first row of a chat that loaded empty', () => {
    const { result, rerender } = renderLoaded([])
    expect(result.current).toBe('')
    const rows = [{ role: 'user', content: 'ship it', meta: { mid: 'u1' } }, perm('a1', 'npm publish', now())]
    rerender({ rows, key: 's1' })
    expect(result.current).toBe('Kiro Crew is waiting for your approval: npm publish')
    act(() => { vi.advanceTimersByTime(ANNOUNCEMENT_HOLD_MS) })
    rerender({ rows: [...rows, { role: 'tool', content: 'x', meta: { mid: 't1' } }], key: 's1' })
    expect(result.current).toBe('')
  })

  it('speaks a re-requested approval after the first one in a chat that loaded empty is resolved', () => {
    const user = { role: 'user', content: 'ship it', meta: { mid: 'u1' } }
    const { result, rerender } = renderLoaded([])
    rerender({ rows: [user, perm('a1', 'npm publish', now())], key: 's1' })
    act(() => { vi.advanceTimersByTime(ANNOUNCEMENT_HOLD_MS) })
    rerender({ rows: [user, perm('a1', 'npm publish', now(), 'approved')], key: 's1' })
    expect(result.current).toBe('')
    rerender({ rows: [user, perm('a1', 'npm publish', now(), 'approved'), perm('a2', 'npm publish', now())], key: 's1' })
    expect(result.current).toBe('Kiro Crew is waiting for your approval: npm publish')
  })

  it('stays silent for an approval in the first page of a chat that loads with rows', () => {
    const { result } = renderLoaded([{ role: 'user', content: 'ship it', meta: { mid: 'u1' } }, perm('old', 'rm -rf build', now())])
    expect(result.current).toBe('')
  })

  it('stays silent for a waiting approval in a session switched to', () => {
    const { result, rerender } = render([{ role: 'assistant', content: 'hi' }], 'a')
    rerender({ rows: [perm('b1', 'deploy', now())], key: 'b' })
    expect(result.current).toBe('')
  })

  it('speaks a new approval whose timestamp is behind the browser clock', () => {
    // The gateway's clock and the browser's are never compared: a remote
    // dashboard whose clock runs ahead still hears a new request.
    const { result, rerender } = render([{ role: 'user', content: 'go' }])
    const gatewayBehind = String(Date.now() / 1000 - 3600)
    rerender({ rows: [{ role: 'user', content: 'go' }, perm('a9', 'deploy', gatewayBehind)], key: 's1' })
    expect(result.current).toBe('Kiro Crew is waiting for your approval: deploy')
  })

  it('speaks only the new request after an earlier one is resolved', () => {
    const { result, rerender } = render([perm('a1', 'ls', now())])
    act(() => { vi.advanceTimersByTime(ANNOUNCEMENT_HOLD_MS) })
    rerender({ rows: [perm('a1', 'ls', now(), 'approved'), perm('a2', 'npm publish', now())], key: 's1' })
    expect(result.current).toBe('Kiro Crew is waiting for your approval: npm publish')
  })

  it('takes over from a held sent message', () => {
    const hook = renderHook(
      ({ rows }) => useAnnouncement(rows[rows.length - 1], false, undefined, 's1', pendingApprovalsOf(rows), rows.length),
      { initialProps: { rows: [] as Row[] } },
    )
    act(() => { hook.result.current.announceSent('deploy please') })
    expect(hook.result.current.announcement).toBe('You: deploy please')
    const sent = { role: 'user', content: 'deploy please', meta: { clientTs: 'c1' } }
    hook.rerender({ rows: [sent] })
    hook.rerender({ rows: [sent, perm('d1', 'cdk deploy', now())] })
    expect(hook.result.current.announcement).toBe('Kiro Crew is waiting for your approval: cdk deploy')
  })

  it('does not read collapsed reasoning or option markers as the reply', () => {
    const { result, rerender } = renderHook(
      ({ msg }) => useAnnouncement(msg, msg.role === 'streaming').announcement,
      { initialProps: { msg: { role: 'streaming', content: '' } } },
    )
    rerender({ msg: { role: 'assistant', content: '<thinking>weigh it</thinking>Pick one.\n\n[OPTIONS: Yes | No]' } })
    expect(result.current).toBe('Kiro Crew: Pick one.')
  })
})

describe('useTranscriptAnnouncement rows that arrive finished', () => {
  type Row = { role: string, content: string, ts?: string, meta?: Record<string, unknown> }
  const now = () => String(Date.now() / 1000)
  const render = (rows: Row[], streamingNow = false) => renderHook(
    ({ rows, streamingNow }) => useAnnouncement(rows[rows.length - 1], streamingNow, undefined, 's1', pendingApprovalsOf(rows), rows.length).announcement,
    { initialProps: { rows, streamingNow } },
  )

  it('speaks a channel reply appended whole, with no streaming before it', () => {
    const { result, rerender } = render([{ role: 'user', content: 'status?' }])
    vi.advanceTimersByTime(1000)
    rerender({ rows: [{ role: 'user', content: 'status?' }, { role: 'assistant', content: 'All green.', ts: now(), meta: { mid: 'm2' } }], streamingNow: false })
    expect(result.current).toBe('Kiro Crew: All green.')
  })

  it('stays silent for a finished reply the first load brings in', () => {
    const { result, rerender } = render([])
    // The first non-empty transcript is the baseline, however recent its rows.
    rerender({ rows: [{ role: 'assistant', content: 'old answer', ts: now(), meta: { mid: 'm1' } }], streamingNow: false })
    expect(result.current).toBe('')
  })

  it('speaks the first message into a session that loaded empty', () => {
    // The empty transcript is the baseline once the host says it has loaded,
    // so a teammate's first message after it is new.
    type Msg = { role: string, content: string, ts?: string } | undefined
    const { result, rerender } = renderHook(
      ({ msg, loaded }: { msg: Msg, loaded: boolean }) => useAnnouncement(msg, false, undefined, 's1', undefined, msg ? 1 : 0, { speaker: 'Alex', own: false }, loaded).announcement,
      { initialProps: { msg: undefined as Msg, loaded: false } },
    )
    rerender({ msg: undefined, loaded: true })
    rerender({ msg: { role: 'user', content: 'can you check the build?', ts: 't1' }, loaded: true })
    expect(result.current).toBe('Alex: can you check the build?')
  })

  it('speaks the reply to a send made before the page loaded', () => {
    // A failed open leaves the chat selected and never loaded, and the reader
    // can still send into it; the send starts the baseline.
    type Msg = Row | undefined
    const { result, rerender } = renderHook(
      ({ msg, count }: { msg: Msg, count: number }) => useAnnouncement(msg, false, undefined, 's1', undefined, count, YOU, false),
      { initialProps: { msg: undefined as Msg, count: 0 } },
    )
    act(() => { result.current.announceSent('hi') })
    rerender({ msg: { role: 'user', content: 'hi', meta: { clientTs: 'c1' } }, count: 1 })
    expect(result.current.announcement).toBe('You: hi')
    act(() => { vi.advanceTimersByTime(ANNOUNCEMENT_HOLD_MS) })
    rerender({ msg: { role: 'assistant', content: 'Hello.', meta: { mid: 'a1' } }, count: 2 })
    expect(result.current.announcement).toBe('Kiro Crew: Hello.')
  })

  it('stays silent for rows a loading page brings in after a cached copy', () => {
    // A switch can show the session's cached rows while its page loads; the
    // loaded page, not the cache, is the baseline.
    const { result, rerender } = renderHook(
      ({ msg, loaded }) => useAnnouncement(msg, false, undefined, 's1', undefined, 1, YOU, loaded).announcement,
      { initialProps: { msg: { role: 'assistant', content: 'cached reply', meta: { mid: 'm1' } } as Row, loaded: false } },
    )
    rerender({ msg: { role: 'assistant', content: 'a reply from while you were away', meta: { mid: 'm2' } }, loaded: true })
    expect(result.current).toBe('')
  })

  it('speaks an app or scheduled task row under the label its bubble shows', () => {
    const app = { role: 'inject', content: '[MCP app message from "Notes"]\nStand-up in 5 minutes\n[End of MCP app message]', meta: { mid: 'i1', appLabel: 'Notes/notes-app', injectKind: 'mcp_app' } }
    const cron = { role: 'inject', content: '[Cron notification from "Daily digest"]\nSummarise the inbox\n[End of cron notification]', meta: { mid: 'i2', cronLabel: 'Daily digest', injectKind: 'cron' } }
    const first = { role: 'assistant', content: 'done', meta: { mid: 'a1' } }
    const { result, rerender } = render([first])
    rerender({ rows: [first, app], streamingNow: false })
    expect(result.current).toBe('Notes: Stand-up in 5 minutes')
    act(() => { vi.advanceTimersByTime(ANNOUNCEMENT_HOLD_MS) })
    rerender({ rows: [first, app, cron], streamingNow: false })
    expect(result.current).toBe('Daily digest: Summarise the inbox')
  })

  it('does not speak an app row again when an older page loads above it during a running turn', () => {
    const app = { role: 'inject', content: '[MCP app message from "Notes"]\nStand-up in 5 minutes\n[End of MCP app message]', meta: { mid: 'i1', appLabel: 'Notes/notes-app', injectKind: 'mcp_app' } }
    const first = { role: 'assistant', content: 'done', meta: { mid: 'a1' } }
    const older = { role: 'assistant', content: 'older', meta: { mid: 'o1' } }
    const { result, rerender } = render([first], true)
    rerender({ rows: [first, app], streamingNow: true })
    expect(result.current).toBe('Notes: Stand-up in 5 minutes')
    act(() => { vi.advanceTimersByTime(ANNOUNCEMENT_HOLD_MS) })
    rerender({ rows: [older, first, app], streamingNow: true })
    expect(result.current).toBe('')
  })

  it('speaks a new reply whose timestamp is behind the browser clock', () => {
    const { result, rerender } = render([{ role: 'user', content: 'status?' }])
    const gatewayBehind = String(Date.now() / 1000 - 3600)
    rerender({ rows: [{ role: 'user', content: 'status?' }, { role: 'assistant', content: 'Late clock.', ts: gatewayBehind, meta: { mid: 'm3' } }], streamingNow: false })
    expect(result.current).toBe('Kiro Crew: Late clock.')
  })

  it('speaks a local send failure that carries no id or time', () => {
    const { result, rerender } = render([{ role: 'user', content: 'hi', meta: { clientTs: 'c1' } }])
    rerender({ rows: [{ role: 'user', content: 'hi', meta: { clientTs: 'c1' } }, { role: 'error', content: 'Could not reach the gateway.' }], streamingNow: false })
    expect(result.current).toBe('Kiro Crew: Could not reach the gateway.')
  })

  it('speaks the error a streaming turn ended in', () => {
    const { result, rerender } = render([{ role: 'streaming', content: 'part' }], true)
    rerender({ rows: [{ role: 'error', content: 'The model refused the request.', ts: now(), meta: { mid: 'e1' } }], streamingNow: false })
    expect(result.current).toBe('Kiro Crew: The model refused the request.')
  })

  it('speaks an error that arrives before anything streamed', () => {
    const { result, rerender } = render([{ role: 'user', content: 'hi' }])
    vi.advanceTimersByTime(1000)
    rerender({ rows: [{ role: 'user', content: 'hi' }, { role: 'error', content: 'Session failed to start.', ts: now(), meta: { mid: 'e2' } }], streamingNow: false })
    expect(result.current).toBe('Kiro Crew: Session failed to start.')
  })

  it('does not speak a reply again when it later gets its server identity', () => {
    const { result, rerender } = render([{ role: 'streaming', content: 'x' }], true)
    const at = now()
    rerender({ rows: [{ role: 'assistant', content: 'Done.', ts: at }], streamingNow: false })
    expect(result.current).toBe('Kiro Crew: Done.')
    act(() => { vi.advanceTimersByTime(ANNOUNCEMENT_HOLD_MS) })
    rerender({ rows: [{ role: 'assistant', content: 'Done.', ts: at, meta: { mid: 'm9' } }], streamingNow: false })
    expect(result.current).toBe('')
  })

  it('does not speak a streamed reply again when the reload brings its server copy', () => {
    // The streamed row settles with no server ts or mid; the reload after the
    // turn brings the same reply with both.
    const { result, rerender } = render([{ role: 'streaming', content: 'x' }], true)
    rerender({ rows: [{ role: 'assistant', content: 'Done.' }], streamingNow: false })
    expect(result.current).toBe('Kiro Crew: Done.')
    act(() => { vi.advanceTimersByTime(1000) })
    rerender({ rows: [{ role: 'assistant', content: 'Done.\n', ts: now(), meta: { mid: 'm7' } }], streamingNow: false })
    expect(result.current).toBe('Kiro Crew: Done.')
  })

  it('speaks a second, different row that reads the same as the first', () => {
    const { result, rerender } = render([{ role: 'user', content: 'ping' }])
    vi.advanceTimersByTime(1000)
    const r1 = { role: 'assistant', content: 'pong', ts: now(), meta: { mid: 'r1' } }
    rerender({ rows: [r1], streamingNow: false })
    expect(result.current).toBe('Kiro Crew: pong')
    act(() => { vi.advanceTimersByTime(ANNOUNCEMENT_HOLD_MS) })
    rerender({ rows: [r1, { role: 'assistant', content: 'pong', ts: now(), meta: { mid: 'r2' } }], streamingNow: false })
    expect(result.current).toBe('Kiro Crew: pong')
  })

  it('says nothing for an invisible reply the renderer does not draw', () => {
    const { result, rerender } = render([{ role: 'user', content: 'tick', meta: { clientTs: 'c1' } }])
    rerender({ rows: [{ role: 'user', content: 'tick', meta: { clientTs: 'c1' } }, { role: 'assistant', content: '\u200b', meta: { mid: 'q1' } }], streamingNow: false })
    expect(result.current).toBe('')
  })

  it('speaks a later identical reply after an intervening turn', () => {
    // The first reply settles with no mid; then a user turn, then a finished
    // reply with the same text and a mid. That is a new row, not enrichment.
    const { result, rerender } = render([{ role: 'streaming', content: 'x', meta: { clientTs: 's1' } }], true)
    rerender({ rows: [{ role: 'assistant', content: 'OK.', meta: { clientTs: 's1' } }], streamingNow: false })
    expect(result.current).toBe('Kiro Crew: OK.')
    act(() => { vi.advanceTimersByTime(ANNOUNCEMENT_HOLD_MS) })
    const user = { role: 'user', content: 'again', meta: { clientTs: 'u2' } }
    rerender({ rows: [{ role: 'assistant', content: 'OK.', meta: { clientTs: 's1' } }, user], streamingNow: false })
    rerender({ rows: [{ role: 'assistant', content: 'OK.', meta: { clientTs: 's1' } }, user, { role: 'assistant', content: 'OK.', ts: now(), meta: { mid: 'm5' } }], streamingNow: false })
    expect(result.current).toBe('Kiro Crew: OK.')
  })

  it('keeps an approval raised mid-turn while the turn is still running', () => {
    // Hosts pass a flag that lasts the whole turn, so the approval row arrives
    // while it reads as streaming; the request must still be heard.
    const perm = (mid: string, tool: string): Row => ({ role: 'permission', content: `[agent] ${tool}`, ts: now(), meta: { mid, approval_id: mid } })
    const { result, rerender } = render([{ role: 'user', content: 'go', meta: { clientTs: 'c1' } }], true)
    rerender({ rows: [{ role: 'user', content: 'go', meta: { clientTs: 'c1' } }, perm('p1', 'npm ci')], streamingNow: true })
    expect(result.current).toBe('Kiro Crew is waiting for your approval: npm ci')
    rerender({ rows: [{ role: 'user', content: 'go', meta: { clientTs: 'c1' } }, perm('p1', 'npm ci'), { role: 'assistant', content: 'part one', meta: { mid: 'a1' } }], streamingNow: true })
    expect(result.current).toBe('Kiro Crew is waiting for your approval: npm ci')
  })

  it('names every approval that arrives at once', () => {
    const perm = (mid: string, tool: string): Row => ({ role: 'permission', content: `[agent] ${tool}`, ts: now(), meta: { mid, approval_id: mid } })
    const { result, rerender } = render([{ role: 'user', content: 'go', meta: { clientTs: 'c1' } }])
    rerender({ rows: [{ role: 'user', content: 'go', meta: { clientTs: 'c1' } }, perm('p1', 'npm ci'), perm('p2', 'npm publish')], streamingNow: false })
    expect(result.current).toBe('Kiro Crew is waiting for your approval: npm ci and npm publish')
  })

  it('does not speak a system notice such as a compaction as a reply', () => {
    const { result, rerender } = render([{ role: 'user', content: 'hi', meta: { clientTs: 'c1' } }])
    rerender({ rows: [{ role: 'user', content: 'hi', meta: { clientTs: 'c1' } }, { role: 'assistant', content: 'Compacted: a long hidden summary', meta: { mid: 'k1', kind: 'compaction' } }], streamingNow: false })
    expect(result.current).toBe('')
  })

  it("speaks someone else's message that arrives in the transcript", () => {
    const ann = { speaker: 'Ann', own: false }
    const { result, rerender } = renderHook(
      ({ rows }) => useAnnouncement(rows[rows.length - 1], false, undefined, 's1', [], rows.length, ann).announcement,
      { initialProps: { rows: [{ role: 'assistant', content: 'hi', meta: { mid: 'a1' } }] as Row[] } },
    )
    rerender({ rows: [{ role: 'assistant', content: 'hi', meta: { mid: 'a1' } }, { role: 'user', content: 'from Ann', meta: { mid: 'u9' } }] })
    expect(result.current).toBe('Ann: from Ann')
  })

  it("holds someone else's message when it arrives during a running turn", () => {
    const ann = { speaker: 'Ann', own: false }
    const { result, rerender } = renderHook(
      ({ msg, running, count }) => useAnnouncement(msg, running, undefined, 's1', [], count, ann).announcement,
      { initialProps: { msg: { role: 'assistant', content: 'old', meta: { mid: 'a1' } } as Row, running: true, count: 1 } },
    )
    rerender({ msg: { role: 'user', content: 'please also check this', meta: { mid: 'u2' } }, running: true, count: 2 })
    expect(result.current).toBe('Ann: please also check this')
    rerender({ msg: { role: 'assistant', content: 'partial', meta: { mid: 'a2' } }, running: true, count: 3 })
    expect(result.current).toBe('Ann: please also check this')
    rerender({ msg: { role: 'assistant', content: 'Done.', meta: { mid: 'a2' } }, running: false, count: 3 })
    expect(result.current).toBe('Kiro Crew: Done.')
  })

  it.each([['during a running turn', true], ['between turns', false]])("speaks a teammate's message once its sender resolves, %s", (_turn, running) => {
    const { result, rerender } = renderHook(
      ({ msg, running, count, speaker }) => useAnnouncement(msg, running, undefined, 's1', [], count, speaker).announcement,
      { initialProps: { msg: { role: 'assistant', content: 'old', meta: { mid: 'a1' } } as Row, running, count: 1, speaker: YOU } },
    )
    const teammate = { role: 'user', content: 'please also check this', meta: { mid: 'u2' } }
    rerender({ msg: teammate, running, count: 2, speaker: YOU })
    expect(result.current).toBe('')
    rerender({ msg: teammate, running, count: 2, speaker: { speaker: 'Ann', own: false } })
    expect(result.current).toBe('Ann: please also check this')
  })

  it("does not speak a user row whose heading resolves to You", () => {
    const { result, rerender } = renderHook(
      ({ rows }) => useAnnouncement(rows[rows.length - 1], false, undefined, 's1', [], rows.length, YOU).announcement,
      { initialProps: { rows: [{ role: 'assistant', content: 'hi', meta: { mid: 'a1' } }] as Row[] } },
    )
    rerender({ rows: [{ role: 'assistant', content: 'hi', meta: { mid: 'a1' } }, { role: 'user', content: 'from my phone', meta: { mid: 'u5' } }] })
    expect(result.current).toBe('')
  })

  it("speaks a reply that is only a proposal card as the card's question", () => {
    const grill = { q: 'Who writes the spec?', must: 'x', skip: 'y', who: [{ name: 'A', stance: 'a' }, { name: 'B', stance: 'b' }], minutes: 15 }
    const { result, rerender } = render([{ role: 'user', content: 'go', meta: { clientTs: 'c1' } }])
    rerender({ rows: [{ role: 'user', content: 'go', meta: { clientTs: 'c1' } }, { role: 'assistant', content: `[GRILL: ${JSON.stringify(grill)}]`, meta: { mid: 'g1' } }], streamingNow: false })
    expect(result.current).toBe('Kiro Crew: Who writes the spec?')
  })

  it("does not speak the reader's own optimistic send row again", () => {
    const { result, rerender } = render([{ role: 'assistant', content: 'hi', meta: { mid: 'a1' } }])
    rerender({ rows: [{ role: 'assistant', content: 'hi', meta: { mid: 'a1' } }, { role: 'user', content: 'mine', meta: { sendId: 's1', optimistic: true } }], streamingNow: false })
    expect(result.current).toBe('')
  })

  it("speaks a teammate's message regardless of its send id", () => {
    const ann = { speaker: 'Ann', own: false }
    const { result, rerender } = renderHook(
      ({ rows }) => useAnnouncement(rows[rows.length - 1], false, undefined, 's1', [], rows.length, ann).announcement,
      { initialProps: { rows: [{ role: 'assistant', content: 'hi', meta: { mid: 'a1' } }] as Row[] } },
    )
    rerender({ rows: [{ role: 'assistant', content: 'hi', meta: { mid: 'a1' } }, { role: 'user', content: 'from Ann', meta: { mid: 'u9', sendId: 's-ann-1' } }] })
    expect(result.current).toBe('Ann: from Ann')
  })

  it('speaks a notice row that arrives, as its text alone', () => {
    const { result, rerender } = render([{ role: 'user', content: 'hi', meta: { clientTs: 'c1' } }])
    rerender({ rows: [{ role: 'user', content: 'hi', meta: { clientTs: 'c1' } }, { role: 'notice', content: 'Delivery not confirmed yet.' }], streamingNow: false })
    expect(result.current).toBe('Delivery not confirmed yet.')
  })

  it('speaks a pinned-memory change card as a notice, and no other card', () => {
    const user = { role: 'user', content: 'hi', meta: { clientTs: 'c1' } }
    const { result, rerender } = render([user])
    rerender({ rows: [user, { role: 'card', content: 'Pinned: reply in Chinese', meta: { card: { surface: 'pinned' } } }], streamingNow: false })
    expect(result.current).toBe('Pinned: reply in Chinese')
    const lesson = render([user])
    lesson.rerender({ rows: [user, { role: 'card', content: 'Lesson saved: use pnpm', meta: { card: { surface: 'lesson' } } }], streamingNow: false })
    expect(lesson.result.current).not.toBe('Lesson saved: use pnpm')
  })

  it('holds a notice and a gateway status row that arrive during a running turn, and speaks each once', () => {
    const user = { role: 'user', content: 'go', meta: { clientTs: 'c1' } }
    const notice = { role: 'notice', content: 'Switched to a fallback model.', ts: 't-n' }
    const retry = { role: 'error', content: 'Retrying after a server error.', ts: 't-e', meta: { notice: 'transient_retrying' } }
    const { result, rerender } = render([user], true)
    rerender({ rows: [user, notice], streamingNow: true })
    expect(result.current).toBe('Switched to a fallback model.')
    rerender({ rows: [user, notice, { role: 'streaming', content: 'part' }], streamingNow: true })
    expect(result.current).toBe('Switched to a fallback model.')
    act(() => { vi.advanceTimersByTime(ANNOUNCEMENT_HOLD_MS) })
    rerender({ rows: [user, notice, retry], streamingNow: true })
    expect(result.current).toBe('Kiro Crew: Retrying after a server error.')
    act(() => { vi.advanceTimersByTime(ANNOUNCEMENT_HOLD_MS) })
    rerender({ rows: [user, notice, retry], streamingNow: false })
    expect(result.current).toBe('')
  })

  it('does not speak a failure with no identity again when an older page loads above it', () => {
    const user = { role: 'user', content: 'hi', meta: { clientTs: 'c1' } }
    const fail = { role: 'error', content: 'Could not reach the gateway.' }
    const { result, rerender } = render([user])
    rerender({ rows: [user, fail], streamingNow: false })
    expect(result.current).toBe('Kiro Crew: Could not reach the gateway.')
    act(() => { vi.advanceTimersByTime(ANNOUNCEMENT_HOLD_MS) })
    rerender({ rows: [{ role: 'assistant', content: 'older', meta: { mid: 'o1' } }, user, fail], streamingNow: false })
    expect(result.current).toBe('')
  })

  it('speaks a new approval that reuses an earlier request id', () => {
    const perm = (mid: string, tool: string, resolved?: string): Row =>
      ({ role: 'permission', content: `[agent] ${tool}`, ts: now(), meta: { mid, approval_id: 'req-1', ...(resolved ? { resolved } : {}) } })
    const { result, rerender } = render([perm('p1', 'ls')])
    act(() => { vi.advanceTimersByTime(ANNOUNCEMENT_HOLD_MS) })
    rerender({ rows: [perm('p1', 'ls', 'approved'), perm('p2', 'npm publish')], streamingNow: false })
    expect(result.current).toBe('Kiro Crew is waiting for your approval: npm publish')
  })
})

describe('useTranscriptAnnouncement sent messages', () => {
  it('changes the region when the same message is sent twice inside the hold', () => {
    const { result } = renderHook(() => useAnnouncement(undefined, false))
    act(() => { result.current.announceSent('yes') })
    const first = result.current.announcement
    act(() => { result.current.announceSent('yes') })
    expect(first).toBe('You: yes')
    expect(result.current.announcement).not.toBe(first)
    expect(result.current.announcement.trim()).toBe('You: yes')
  })

  it('keeps a backslash in a POSIX file name, as the attachment card does', () => {
    expect(sentSpokenSource('[attached_file 1] /tmp/foo\\bar')).toBe('foo\\bar')
    expect(sentSpokenSource('[attached_file 1] C:\\Users\\me\\report.pdf')).toBe('report.pdf')
  })

  it('reads a gateway status row as its localized card copy, not its raw content', () => {
    const row = { role: 'error', content: 'RAW ENGLISH FALLBACK', cls: '', meta: { notice: 'connection_lost_give_up' } }
    const tail = announcementTail([row])
    expect(tail?.content).not.toBe('RAW ENGLISH FALLBACK')
    expect(announcementTail([{ role: 'assistant', content: 'plain', cls: '' }])?.content).toBe('plain')
  })

  it('reads a pinned-memory change in the reader\'s language, not its English content', async () => {
    const card = { surface: 'pinned', id: 'p1', slot: 's', text: 'reply in Chinese', status: 'unpinned' }
    const row = { role: 'card', content: 'Unpinned: reply in Chinese', meta: { card } }
    await i18next.changeLanguage('de')
    try {
      expect(announcementTail([row])?.content).toBe('Entpinnt: reply in Chinese')
    } finally {
      await i18next.changeLanguage('en')
    }
  })

  describe('rows a poll adds above the tail', () => {
    type Tail = Parameters<typeof useTranscriptAnnouncement>[0]
    type Priors = NonNullable<Parameters<typeof useTranscriptAnnouncement>[8]>
    const bo = { speaker: 'Bo', own: false }
    const user = (mid: string, content: string, speaker = bo) => ({ row: { role: 'user', content, meta: { mid } }, speaker })
    const reply = (mid: string, content: string) => ({ row: { ...settled(content), meta: { mid } }, speaker: YOU })
    function mount(tail: Tail, priors: Priors, running = false) {
      return renderHook(
        ({ tail, priors, running, count }) => useTranscriptAnnouncement(tail, running, undefined, 'embed', undefined, count, YOU, true, priors),
        { initialProps: { tail, priors, running, count: priors.length + 1 } },
      )
    }

    it('speaks another sender\'s message that arrived with its reply, once', () => {
      const { result, rerender } = mount({ ...settled('old reply'), meta: { mid: 'r0' } }, [user('u0', 'old ask')])
      expect(result.current.announcement).toBe('')
      const page = { tail: { ...settled('Here it is'), meta: { mid: 'r1' } }, priors: [user('u0', 'old ask'), reply('r0', 'old reply'), user('u1', 'Send the plan')], running: false }
      rerender({ ...page, count: 4 })
      expect(result.current.announcement).toBe('Bo: Send the plan\nKiro Crew: Here it is')
      // The next page, and the reader's own send that follows, never repeat it.
      rerender({ ...page, count: 5 })
      act(() => { result.current.announceSent('thanks') })
      expect(result.current.announcement).toBe('You: thanks')
    })

    it('speaks every new row of a larger batch in order, a reply above the tail included', () => {
      const { result, rerender } = mount({ ...settled('old reply'), meta: { mid: 'r0' } }, [])
      rerender({
        tail: { ...settled('Second answer'), meta: { mid: 'r2' } },
        priors: [user('u1', 'First ask'), reply('r1', 'First answer'), user('u2', 'Second ask', { speaker: 'Ann', own: false })],
        running: false, count: 5,
      })
      expect(result.current.announcement)
        .toBe('Bo: First ask\nKiro Crew: First answer\nAnn: Second ask\nKiro Crew: Second answer')
    })

    it('waits on a row read as the reader\'s own, and speaks it once it names a teammate', () => {
      const { result, rerender } = mount({ ...streaming, meta: { mid: 's0' } }, [], true)
      rerender({ tail: { ...streaming, meta: { mid: 's0' } }, priors: [user('u1', 'from Bo', YOU)], running: true, count: 2 })
      expect(result.current.announcement).toBe('')
      rerender({ tail: { ...streaming, meta: { mid: 's0' } }, priors: [user('u1', 'from Bo')], running: true, count: 2 })
      // Held through the turn, so the streaming tail does not clear it.
      expect(result.current.announcement).toBe('Bo: from Bo')
    })

    it('speaks every row of a batch of any size, and a row that waited behind many later ones', () => {
      const asks = Array.from({ length: 6 }, (_, i) => user(`u${i + 1}`, `ask ${i + 1}`))
      const { result, rerender } = mount({ ...settled('old'), meta: { mid: 'r0' } }, [])
      rerender({ tail: { ...settled('done'), meta: { mid: 'r1' } }, priors: [user('w', 'pending', YOU), ...asks], running: false, count: 8 })
      expect(result.current.announcement).toBe(`${asks.map(a => `Bo: ${a.row.content}`).join('\n')}\nKiro Crew: done`)
      rerender({ tail: { ...settled('done'), meta: { mid: 'r1' } }, priors: [user('w', 'pending'), ...asks], running: false, count: 8 })
      expect(result.current.announcement).toBe('Bo: pending')
    })

    it('never speaks the reader\'s own rows or the rows of the loaded page', () => {
      const { result, rerender } = mount({ ...settled('old'), meta: { mid: 'r0' } }, [user('u0', 'old ask')])
      rerender({ tail: { ...settled('done'), meta: { mid: 'r1' } }, priors: [user('u0', 'old ask'), user('u1', 'mine', YOU)], running: false, count: 3 })
      expect(result.current.announcement).toBe('Kiro Crew: done')
    })

    it('never speaks older history a wider window adds above the rows already seen', () => {
      const tail = { ...settled('answer'), meta: { mid: 'r1' } }
      const { result, rerender } = mount(tail, [user('u1', 'ask')])
      rerender({ tail, priors: [user('u0', 'old ask'), reply('r0', 'old reply'), user('u1', 'ask')], running: false, count: 4 })
      expect(result.current.announcement).toBe('')
      // A row appended after them is still new.
      rerender({ tail: { ...settled('next'), meta: { mid: 'r2' } }, priors: [user('u0', 'old ask'), reply('r0', 'old reply'), user('u1', 'ask'), reply('r1', 'answer')], running: false, count: 5 })
      expect(result.current.announcement).toBe('Kiro Crew: next')
    })

    it('never speaks older history a wider window adds above a one-row page', () => {
      const tail = { ...settled('answer'), meta: { mid: 'r1' } }
      const { result, rerender } = mount(tail, [])
      rerender({ tail, priors: [user('u0', 'old ask'), reply('r0', 'old reply')], running: false, count: 3 })
      expect(result.current.announcement).toBe('')
    })

    it('speaks a settled reply above a later turn that is still streaming, in order', () => {
      const { result, rerender } = mount({ ...settled('old'), meta: { mid: 'r0' } }, [])
      rerender({
        tail: { ...streaming, meta: { mid: 's2' } },
        priors: [user('u1', 'First ask'), reply('r1', 'First answer'), user('u2', 'Second ask')],
        running: true, count: 5,
      })
      expect(result.current.announcement).toBe('Bo: First ask\nKiro Crew: First answer\nBo: Second ask')
    })

    it('keeps a running turn\'s segments silent, and speaks the turn when it lands', () => {
      const { result, rerender } = mount({ ...settled('old'), meta: { mid: 'r0' } }, [user('u0', 'old ask')])
      const segment = reply('a1', 'Let me look at the logs.')
      rerender({ tail: { role: 'tool', content: 'read logs', meta: { mid: 't1' } }, priors: [user('u0', 'old ask'), reply('r0', 'old'), user('u1', 'Check the logs'), segment], running: true, count: 5 })
      expect(result.current.announcement).toBe('Bo: Check the logs')
      rerender({ tail: { ...settled('Found it'), meta: { mid: 'r2' } }, priors: [user('u0', 'old ask'), reply('r0', 'old'), user('u1', 'Check the logs'), segment, { row: { role: 'tool', content: 'read logs', meta: { mid: 't1' } }, speaker: YOU }], running: false, count: 6 })
      expect(result.current.announcement).toBe('Kiro Crew: Found it')
    })

    it('keeps a segment silent when a steer, not a new turn, follows it', () => {
      const { result, rerender } = mount({ ...settled('old'), meta: { mid: 'r0' } }, [user('u0', 'old ask')])
      const steer = { row: { role: 'user', content: 'also check the config', meta: { mid: 'u2', steer: true } }, speaker: bo }
      rerender({ tail: { ...streaming, meta: { mid: 's1' } }, priors: [user('u0', 'old ask'), reply('r0', 'old'), user('u1', 'Check the logs'), reply('a1', 'Let me look at the logs.'), steer], running: true, count: 6 })
      expect(result.current.announcement).toBe('Bo: Check the logs\nBo: also check the config')
    })

    it('speaks each turn of a batch by its last reply, never its segments', () => {
      const { result, rerender } = mount({ ...settled('old'), meta: { mid: 'r0' } }, [])
      const tool = { row: { role: 'tool', content: 'read logs', meta: { mid: 't1' } }, speaker: YOU }
      rerender({ tail: { ...settled('Second answer'), meta: { mid: 'r2' } }, priors: [user('u1', 'First ask'), reply('a1', 'Looking.'), tool, reply('r1', 'First answer'), user('u2', 'Second ask')], running: false, count: 7 })
      expect(result.current.announcement).toBe('Bo: First ask\nKiro Crew: First answer\nBo: Second ask\nKiro Crew: Second answer')
    })

    it('keeps a segment silent when a notice that opens no turn follows it', () => {
      const { result, rerender } = mount({ ...settled('old'), meta: { mid: 'r0' } }, [user('u0', 'old ask')])
      const tool = { row: { role: 'tool', content: 'deploy', meta: { mid: 't1' } }, speaker: YOU }
      rerender({ tail: { role: 'inject', content: 'That command was blocked.', meta: { mid: 'i1' } }, priors: [user('u0', 'old ask'), reply('r0', 'old'), user('u1', 'Run the deploy'), reply('a1', 'I will run the deploy script.'), tool], running: true, count: 6 })
      expect(result.current.announcement).toBe('Bo: Run the deploy')
    })

    it('speaks a turn\'s last reply when a notice follows it after the turn ended', () => {
      const { result, rerender } = mount({ ...settled('old'), meta: { mid: 'r0' } }, [user('u0', 'old ask')])
      rerender({ tail: { role: 'notice', content: 'Delivery delayed', meta: { mid: 'n1' } }, priors: [user('u0', 'old ask'), reply('r0', 'old'), user('u1', 'Ask'), reply('r1', 'Answer')], running: false, count: 5 })
      expect(result.current.announcement).toBe('Bo: Ask\nKiro Crew: Answer\nDelivery delayed')
    })

    it('speaks a pinned-memory change card above the tail as a notice', () => {
      const { result, rerender } = mount({ ...settled('old'), meta: { mid: 'r0' } }, [user('u0', 'old ask')])
      const pinned = { row: { role: 'card', content: 'Pinned: run the related tests', meta: { mid: 'p1', card: { surface: 'pinned' } } }, speaker: YOU }
      rerender({ tail: { ...settled('Done.'), meta: { mid: 'r1' } }, priors: [user('u0', 'old ask'), reply('r0', 'old'), pinned], running: false, count: 4 })
      expect(result.current.announcement).toContain('Pinned: run the related tests')
    })

    it('speaks a pinned-memory change above the tail in the reader\'s language', async () => {
      await i18next.changeLanguage('de')
      try {
        const { result, rerender } = mount({ ...settled('old'), meta: { mid: 'r0' } }, [user('u0', 'old ask')])
        const card = { surface: 'pinned', id: 'p1', slot: 's', text: 'run the related tests', status: 'pinned' }
        const pinned = { row: { role: 'card', content: 'Pinned: run the related tests', meta: { mid: 'p1', card } }, speaker: YOU }
        rerender({ tail: { ...settled('Done.'), meta: { mid: 'r1' } }, priors: [user('u0', 'old ask'), reply('r0', 'old'), pinned], running: false, count: 4 })
        expect(result.current.announcement).toContain('Angepinnt: run the related tests')
        expect(result.current.announcement).not.toContain('Pinned: run the related tests')
      } finally {
        await i18next.changeLanguage('en')
      }
    })

    it('speaks a turn\'s last reply when a workflow result another writer appends follows it', () => {
      const { result, rerender } = mount({ ...settled('old'), meta: { mid: 'r0' } }, [user('u0', 'old ask')])
      // Written under the assistant role, but never as the turn's reply.
      const envelope = { role: 'assistant', content: 'Workflow finished: 3 checks passed.', meta: { mid: 'w1', kind: 'workflow_result' } }
      rerender({ tail: envelope, priors: [user('u0', 'old ask'), reply('r0', 'old'), user('u1', 'Run the checks'), reply('r1', 'All green.')], running: false, count: 5 })
      expect(result.current.announcement).toBe('Bo: Run the checks\nKiro Crew: All green.\nKiro Crew: Workflow finished: 3 checks passed.')
    })

    it('speaks a turn that ends in an error by its error, never its earlier text', () => {
      const { result, rerender } = mount({ ...settled('old'), meta: { mid: 'r0' } }, [user('u0', 'old ask')])
      const tool = { row: { role: 'tool', content: 'read logs', meta: { mid: 't1' } }, speaker: YOU }
      // The runner stamps the turn's stats on its last reply however the turn ended.
      const left = { row: { ...settled('Let me look at the logs.'), meta: { mid: 'a1', turn_stats: { elapsed_ms: 2600 } } }, speaker: YOU }
      rerender({ tail: { role: 'error', content: 'The model failed.', meta: { mid: 'e1' } }, priors: [user('u0', 'old ask'), reply('r0', 'old'), user('u1', 'Check the logs'), left, tool], running: false, count: 6 })
      expect(result.current.announcement).toBe('Bo: Check the logs\nKiro Crew: The model failed.')
    })

    it('never speaks the text a stopped turn left', () => {
      const { result, rerender } = mount({ ...settled('old'), meta: { mid: 'r0' } }, [user('u0', 'old ask')])
      const stop = { role: 'system', content: '', kind: 'stop_event', meta: { mid: 'x1', kind: 'stop_event' } }
      // The reader's own send parked behind the turn, and the stamped text the
      // stop left: the stop card reports that end, so the parked turn has not begun.
      const queued = { row: { role: 'user', content: 'and a summary', meta: { mid: 'u2', queuedEntryId: 'q1', human: true } }, speaker: YOU }
      const left = { row: { ...settled('Here is the first half'), meta: { mid: 'a1', turn_stats: { elapsed_ms: 2600 } } }, speaker: YOU }
      rerender({ tail: stop, priors: [user('u0', 'old ask'), reply('r0', 'old'), user('u1', 'Write the plan'), queued, left], running: false, count: 6 })
      expect(result.current.announcement).toBe('Bo: Write the plan')
    })

    it('speaks a turn\'s last reply when a queued send\'s turn follows it', () => {
      const { result, rerender } = mount({ ...settled('old'), meta: { mid: 'r0' } }, [user('u0', 'old ask')])
      // A send that waits behind a running turn is written where it was sent,
      // above the rest of that turn, and its own turn starts at the stamped reply.
      const queued = { row: { role: 'user', content: 'Then deploy it', meta: { mid: 'u2', queuedEntryId: 'q1', human: true } }, speaker: { speaker: 'Ann', own: false } }
      const last = { row: { ...settled('The logs are clean.'), meta: { mid: 'r1', turn_stats: { elapsed_ms: 4200, credits: 0.2 } } }, speaker: YOU }
      rerender({ tail: { ...settled('Deployed.'), meta: { mid: 'r2', turn_stats: { elapsed_ms: 3100 } } }, priors: [user('u0', 'old ask'), reply('r0', 'old'), user('u1', 'Check the logs'), reply('a1', 'Looking.'), queued, last], running: false, count: 7 })
      expect(result.current.announcement).toBe('Bo: Check the logs\nAnn: Then deploy it\nKiro Crew: The logs are clean.\nKiro Crew: Deployed.')
    })

    it('never speaks a notice that was the newest row of the loaded page', () => {
      const notice = { role: 'notice', content: 'Retrying the model', meta: { mid: 'n0' } }
      const { result, rerender } = mount(notice, [user('u0', 'old ask')], true)
      rerender({ tail: { ...streaming, meta: { mid: 's1' } }, priors: [user('u0', 'old ask'), { row: notice, speaker: YOU }], running: true, count: 3 })
      expect(result.current.announcement).toBe('')
    })

    it('never speaks the history page that loads after a send took the baseline', () => {
      const { result, rerender } = renderHook(
        ({ tail, priors, loaded }: { tail: Tail; priors: Priors; loaded: boolean }) =>
          useTranscriptAnnouncement(tail, false, undefined, 'embed', undefined, priors.length + 1, YOU, loaded, priors),
        { initialProps: { tail: undefined as Tail, priors: [] as Priors, loaded: false } },
      )
      act(() => { result.current.announceSent('hi') })
      rerender({ tail: { role: 'user', content: 'hi', meta: { mid: 'u9' } }, priors: [user('u0', 'old ask'), reply('r0', 'old reply')], loaded: true })
      expect(result.current.announcement).toBe('You: hi')
    })
  })

  it('covers a credential that a steering note stood inside', () => {
    expect(assistantSpokenSource('Use AKIAIOSF[STEERING steer-1a: ok]ODNN7EXAMPLE.')).toBe('Use [REDACTED].')
  })

  it('names an attachment by its file name, never its marker or path', () => {
    expect(sentSpokenSource('review this\n[attached_file 1] /home/u/docs/report.pdf\n[attached_dir 2] /home/u/src/'))
      .toBe('review this\nreport.pdf\nsrc')
  })
})
