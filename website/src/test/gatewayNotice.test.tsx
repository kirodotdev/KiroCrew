import { describe, it, expect, afterEach, vi } from 'vitest'
import { render, screen, cleanup } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import type { ReactElement } from 'react'

import type { ChatMessage } from '../types'
import { resolveGatewayNotice, toolLimitsHarnessIds, toolLimitsNamedText } from '../pages/chat/gatewayNotice'
import { defaultMessageRenderers, mergeRenderers, resolveRenderer, type MessageRenderContext } from '../app-sdk/messageRenderers'
import { createTranscriptRenderers } from '../pages/chat/transcriptRenderers'
import en from '../i18n/locales/en.json'
import '../i18n/all'
import { i18next } from '../i18n'

// The app loads the error card on first use (lazyErrorCard.tsx); these specs read the loaded card.
vi.mock('../pages/chat/lazyErrorCard', async () => ({ ErrorCard: (await import('../pages/chat/ErrorCard')).ErrorCard }))

/**
 * Frontend half of the gateway status-row notice contract, starting with the
 * transient-5xx family; the other families are pinned further down. The gateway appends an
 * `error` row per retry attempt carrying a `meta.notice` wire token (its English
 * content is only the channel/SSE fallback); the dashboard keys localized copy on
 * the token. Pinned here: token → copy; a pending retry renders as a soft
 * NoticeCard on BOTH registries (main transcript + app-sdk) and settles to
 * "Connection restored" once an assistant row follows WITHIN the same recovery,
 * or to the past-tense "Connection interrupted" when a non-ladder error row (the
 * give-up included) closes the window first (a later user turn stops the scan
 * and leaves it pending), so a
 * failed retry never reads "restored" off an unrelated later answer and never
 * stays "retrying…" above its own red give-up; the terminal shape stays a
 * red ErrorCard with the host's Continue affordance intact; token-less history
 * rows in the pre-token wording classify the way their gateway did (a
 * "recovering…" row without `kind = transient_retry` never re-queued, so it is
 * terminal). The final block pins the token table against the Python constants,
 * the way test_recovery_marker_parity.py does for RecoveryCard's PREFIXES.
 */

const COPY = en.pages.chat.transientNotice
const GN = en.pages.chat.gatewayNotice

const msg = (role: string, over: Partial<ChatMessage> = {}): ChatMessage =>
  ({ role, content: '', cls: '', ...over }) as ChatMessage

// Live rows: the English content is the channel/SSE fallback the dashboard never
// shows; the card is keyed on `meta.notice`. The content here is deliberately
// NOT the real wire text, to prove nothing keys on it.
const withNotice = (notice: string, kind?: string) =>
  msg('error', { content: `fallback prose for ${notice}`, meta: { notice, ...(kind ? { kind } : {}) } } as Partial<ChatMessage>)
const retrying = withNotice('transient_retrying', 'transient_retry')
const resuming = withNotice('transient_resuming', 'transient_retry')
const giveUp = withNotice('transient_give_up')
const legacyRetrying = msg('error', { content: '⟳ Backend hiccup — retrying…' })
// The pre-token gateway wrote "recovering…" for both outcomes and marked only the
// re-queued one with the retry kind.
const legacyResumingQueued = msg('error', { content: '⟳ Backend hiccup — recovering…', meta: { kind: 'transient_retry' } } as Partial<ChatMessage>)
const legacyResumingTerminal = msg('error', { content: '⟳ Backend hiccup — recovering…' })
const legacyGiveUp = msg('error', { content: '⟳ Backend hiccup — please retry.' })
const unrelated = msg('error', { content: '❌ Something else entirely' })

describe('resolveGatewayNotice', () => {
  it('maps the pending shapes to localized NoticeCard copy in the warn tone', () => {
    expect(resolveGatewayNotice(retrying, [retrying], 0)).toEqual({ text: COPY.retrying, card: 'notice', tone: 'warn' })
    expect(resolveGatewayNotice(resuming, [resuming], 0)).toEqual({ text: COPY.resuming, card: 'notice', tone: 'warn' })
  })

  it('keeps the terminal shape on the red ErrorCard, localized', () => {
    expect(resolveGatewayNotice(giveUp, [giveUp], 0)).toEqual({ text: COPY.give_up, card: 'error' })
  })

  it('classifies token-less history rows the way their gateway did', () => {
    // Persisted rows are re-read on every reload; no migration rewrites them.
    expect(resolveGatewayNotice(legacyRetrying, [legacyRetrying], 0)?.text).toBe(COPY.retrying)
    expect(resolveGatewayNotice(legacyResumingQueued, [legacyResumingQueued], 0)).toEqual({ text: COPY.resuming, card: 'notice', tone: 'warn' })
    // No retry kind = nothing was re-queued: terminal, never a pending notice.
    expect(resolveGatewayNotice(legacyResumingTerminal, [legacyResumingTerminal], 0)).toEqual({ text: COPY.give_up, card: 'error' })
    expect(resolveGatewayNotice(legacyGiveUp, [legacyGiveUp], 0)).toEqual({ text: COPY.give_up, card: 'error' })
  })

  it('settles a pending notice to "restored" once an assistant row follows it', () => {
    const list = [retrying, msg('assistant', { content: 'the answer' })]
    expect(resolveGatewayNotice(retrying, list, 0)).toEqual({ text: COPY.restored, card: 'notice', tone: 'info' })
    // A live stream counts too — the model is answering again.
    const live = [resuming, msg('streaming', { content: 'partial…' })]
    expect(resolveGatewayNotice(resuming, live, 0)?.text).toBe(COPY.restored)
  })

  const INTERRUPTED = { text: COPY.interrupted, card: 'notice', tone: 'info' }

  it('stays pending (present tense, warn) while nothing has closed the window', () => {
    // Only a tool row so far: the ladder may still be driving.
    const list = [retrying, msg('tool', { content: 'tool output' })]
    expect(resolveGatewayNotice(retrying, list, 0)).toEqual({ text: COPY.retrying, card: 'notice', tone: 'warn' })
    // An assistant row ABOVE it proves nothing: only later rows settle a recovery.
    const above = [msg('assistant', { content: 'earlier' }), retrying]
    expect(resolveGatewayNotice(retrying, above, 1)?.text).toBe(COPY.retrying)
  })

  it('settles to the past-tense "interrupted" when the ladder gives up', () => {
    // [retrying, giveUp]: the pending row above the red give-up does not read
    // as a retry still in progress — and never as "restored".
    expect(resolveGatewayNotice(retrying, [retrying, giveUp], 0)).toEqual(INTERRUPTED)
    expect(resolveGatewayNotice(resuming, [resuming, giveUp], 0)).toEqual(INTERRUPTED)
    // Every pending link of the same ladder settles together.
    const chain = [retrying, retrying, resuming, giveUp]
    for (const i of [0, 1, 2]) expect(resolveGatewayNotice(chain[i], chain, i)).toEqual(INTERRUPTED)
    // The give-up row itself stays the red ErrorCard.
    expect(resolveGatewayNotice(giveUp, chain, 3)).toEqual({ text: COPY.give_up, card: 'error' })
  })

  it('settles to "interrupted" when any other error closes the window', () => {
    // [retrying, ❌]: the recovery failed some other way.
    const list = [retrying, msg('error', { content: '❌ Internal error' })]
    expect(resolveGatewayNotice(retrying, list, 0)).toEqual(INTERRUPTED)
  })

  it('scans past another re-queued recovery row (a dead process) to the outcome it reaches', () => {
    // The replay lost its process: the gateway appends a token-less
    // `kind: transient_retry` row and re-queues again. That row is still
    // recovery, so it neither settles the notice nor hides the later outcome.
    const processLost = msg('error', { content: '⟳ Connection lost — retrying…', meta: { kind: 'transient_retry' } } as Partial<ChatMessage>)
    const PENDING = { text: COPY.retrying, card: 'notice', tone: 'warn' }
    expect(resolveGatewayNotice(retrying, [retrying, processLost], 0)).toEqual(PENDING)
    expect(resolveGatewayNotice(retrying, [retrying, processLost, msg('assistant', { content: 'ok' })], 0)?.text).toBe(COPY.restored)
    expect(resolveGatewayNotice(retrying, [retrying, processLost, giveUp], 0)).toEqual(INTERRUPTED)
  })

  it('leaves an ABANDONED recovery pending: a user row proves neither outcome', () => {
    // [retrying, user, assistant]: a message typed during the backoff is written
    // at send time while the pre-token replay is re-queued at the head and still
    // runs, so the user row does not prove the retry ended ("interrupted" would
    // be false), and the answer below may belong to the new turn ("restored"
    // would be unproven). The row keeps its present-tense pending copy.
    const PENDING = { text: COPY.retrying, card: 'notice', tone: 'warn' }
    const abandoned = [retrying, msg('user', { content: 'hello?' }), msg('assistant', { content: 'hi' })]
    expect(resolveGatewayNotice(retrying, abandoned, 0)).toEqual(PENDING)
    expect(resolveGatewayNotice(retrying, [retrying, msg('user', { content: 'still there?' })], 0)).toEqual(PENDING)
    expect(resolveGatewayNotice(resuming, [resuming, msg('user', { content: 'x' })], 0)?.text).toBe(COPY.resuming)
  })

  it('scopes the scan to THIS recovery: a failed retry never reads "restored" off a later turn', () => {
    // Recovery failed (❌), then the person asked something else and got an answer.
    // The pending row sits directly above its own red error and reads interrupted.
    const failedThenUnrelated = [
      retrying,
      msg('error', { content: '❌ Internal error' }),
      msg('user', { content: 'never mind, something else' }),
      msg('assistant', { content: 'answer to the unrelated turn' }),
    ]
    expect(resolveGatewayNotice(retrying, failedThenUnrelated, 0)).toEqual(INTERRUPTED)
    // The terminal give-up row closes the window the same way.
    const gaveUpThenUnrelated = [resuming, giveUp, msg('user', { content: 'again' }), msg('assistant', { content: 'ok' })]
    expect(resolveGatewayNotice(resuming, gaveUpThenUnrelated, 0)).toEqual(INTERRUPTED)
  })

  it('keeps one copy set for the pending pair: two states, two strings that name their object', () => {
    // `retrying` (nothing streamed, the whole turn re-sent) and `resuming` (a
    // partial answer is on screen and is being finished) are distinct gateway
    // states, so they keep distinct copy, and the resuming copy names the answer
    // it finishes. Pinned as a set so the pair cannot drift back into one idea
    // worded twice.
    expect(COPY.retrying).toBe('Connection unstable — retrying…')
    expect(COPY.resuming).toBe('Connection unstable — finishing this answer…')
    expect(COPY.resuming).not.toBe(COPY.retrying)
    // Both settle to the same two past-tense outcomes.
    expect(COPY.restored).toBe('Connection restored')
    expect(COPY.interrupted).toBe('Connection interrupted')
    // And the frontend draws each shape with its own string.
    expect(resolveGatewayNotice(retrying, [retrying], 0)?.text).toBe(COPY.retrying)
    expect(resolveGatewayNotice(resuming, [resuming], 0)?.text).toBe(COPY.resuming)
  })

  it('settles every link of one ladder together when the answer finally lands', () => {
    // Two 5xx attempts in a row append two pending rows before the answer; both
    // belong to the same recovery, so neither is stuck on "retrying…".
    const chain = [retrying, retrying, resuming, msg('assistant', { content: 'finally' })]
    expect(resolveGatewayNotice(retrying, chain, 0)?.text).toBe(COPY.restored)
    expect(resolveGatewayNotice(retrying, chain, 1)?.text).toBe(COPY.restored)
    expect(resolveGatewayNotice(resuming, chain, 2)?.text).toBe(COPY.restored)
    // Transparent rows (tool output) in between do not close the window.
    const withTool = [retrying, msg('tool', { content: 'tool output' }), msg('assistant', { content: 'done' })]
    expect(resolveGatewayNotice(retrying, withTool, 0)?.text).toBe(COPY.restored)
  })

  it('words a throttle retry as throttling, never as the connection or the provider', () => {
    // A throttle is an answer: the network was fine, so neither the pending card
    // nor either settled card may speak of a connection. The same token covers
    // Kiro's per-user request limit, so no card may blame the model provider.
    const throttled = withNotice('transient_throttle_retrying', 'transient_retry')
    expect(COPY.throttle_retrying).toBe('Requests are being throttled — retrying…')
    expect(resolveGatewayNotice(throttled, [throttled], 0)).toEqual({ text: COPY.throttle_retrying, card: 'notice', tone: 'warn' })
    const answered = [throttled, throttled, msg('assistant', { content: 'ok' })]
    for (const i of [0, 1]) {
      expect(resolveGatewayNotice(throttled, answered, i)).toEqual({ text: COPY.throttle_restored, card: 'notice', tone: 'info' })
    }
    expect(resolveGatewayNotice(throttled, [throttled, giveUp], 0)).toEqual({ text: COPY.throttle_interrupted, card: 'notice', tone: 'info' })
    // The terminal row of a throttle ladder is its own error card.
    const throttleGiveUp = withNotice('transient_throttle_give_up')
    expect(resolveGatewayNotice(throttleGiveUp, [throttled, throttleGiveUp], 1)).toEqual({ text: COPY.throttle_give_up, card: 'error' })
    expect(resolveGatewayNotice(throttled, [throttled, throttleGiveUp], 0)?.text).toBe(COPY.throttle_interrupted)
    // A throttle that cut off a streamed answer finishes it under the same wording.
    const throttleResuming = withNotice('transient_throttle_resuming', 'transient_retry')
    expect(resolveGatewayNotice(throttleResuming, [throttleResuming], 0)).toEqual({ text: COPY.throttle_resuming, card: 'notice', tone: 'warn' })
    expect(resolveGatewayNotice(throttleResuming, [throttleResuming, msg('assistant', { content: 'ok' })], 0)?.text).toBe(COPY.throttle_restored)
    expect(resolveGatewayNotice(throttleResuming, [throttleResuming, throttleGiveUp], 0)?.text).toBe(COPY.throttle_interrupted)
    for (const text of [COPY.throttle_retrying, COPY.throttle_restored, COPY.throttle_interrupted, COPY.throttle_give_up, COPY.throttle_resuming]) {
      expect(text).not.toMatch(/connection|provider/i)
    }
    // A plain 5xx in the same ladder keeps its own connection wording.
    const mixed = [throttled, retrying, msg('assistant', { content: 'ok' })]
    expect(resolveGatewayNotice(retrying, mixed, 1)?.text).toBe(COPY.restored)
    expect(resolveGatewayNotice(throttled, mixed, 0)?.text).toBe(COPY.throttle_restored)
  })

  it('never settles the terminal shape off an answer no Continue asked for', () => {
    const list = [giveUp, msg('assistant', { content: 'a later, unrelated turn' })]
    expect(resolveGatewayNotice(giveUp, list, 0)?.text).toBe(COPY.give_up)
  })

  it('leaves every other error row alone (verbatim prose is the contract)', () => {
    expect(resolveGatewayNotice(unrelated, [unrelated], 0)).toBeNull()
    // The token only means something on an `error` row.
    expect(resolveGatewayNotice(msg('notice', { meta: { notice: 'transient_retrying' } } as Partial<ChatMessage>), [], 0)).toBeNull()
    // An unknown token is not ours either.
    expect(resolveGatewayNotice(msg('error', { content: 'x', meta: { notice: 'something_else' } } as Partial<ChatMessage>), [], 0)).toBeNull()
  })
})

/** Identity `row`/`wrapper` so a render returns the card element itself. */
const ctx = (over: Partial<MessageRenderContext> = {}): MessageRenderContext => ({
  index: 0,
  messages: [],
  running: false,
  key: 'k0',
  onFileOpen: () => {},
  hideCardOwnedOAuth: false,
  autoDeniedIds: new Set<string>(),
  wrapper: (children) => children,
  row: (children) => children,
  ...over,
})

const mainRegistry = mergeRenderers(createTranscriptRenderers({ slot: 's1', continuable: true, interrupted: true, onContinue: () => undefined }))

function renderWith(registry: typeof defaultMessageRenderers, m: ChatMessage, over?: Partial<MessageRenderContext>) {
  const entry = resolveRenderer(m, registry)
  expect(entry?.id).toBe(m.role)
  return render(<>{entry!.render(m, ctx({ messages: [m], ...over }))}</>)
}

describe.each([
  ['main transcript registry', mainRegistry],
  ['app-sdk default registry', defaultMessageRenderers],
])('%s', (_name, registry) => {
  it('draws a pending retry as a warn NoticeCard, not a red error card', () => {
    renderWith(registry, retrying)
    const card = screen.getByTestId('notice-card')
    expect(card).toHaveAttribute('data-tone', 'warn')
    expect(card).toHaveTextContent(COPY.retrying)
    expect(screen.queryByTestId('error-card')).toBeNull()
    // The raw gateway prose never reaches the screen.
    expect(screen.queryByText(/fallback prose/)).toBeNull()
    cleanup()
  })

  it('draws a settled retry as an info NoticeCard reading "restored"', () => {
    const list = [retrying, msg('assistant', { content: 'done' })]
    renderWith(registry, retrying, { index: 0, messages: list })
    const card = screen.getByTestId('notice-card')
    expect(card).toHaveAttribute('data-tone', 'info')
    expect(card).toHaveTextContent(COPY.restored)
    cleanup()
  })

  it('draws a given-up retry as an info NoticeCard reading "interrupted" above the red give-up', () => {
    const list = [retrying, giveUp]
    renderWith(registry, retrying, { index: 0, messages: list })
    const card = screen.getByTestId('notice-card')
    expect(card).toHaveAttribute('data-tone', 'info')
    expect(card).toHaveTextContent(COPY.interrupted)
    expect(card).not.toHaveTextContent(COPY.retrying)
    cleanup()
  })

  it('keeps the terminal shape on the ErrorCard with localized text', () => {
    renderWith(registry, giveUp)
    expect(screen.getByTestId('error-card')).toHaveTextContent(COPY.give_up)
    expect(screen.queryByTestId('notice-card')).toBeNull()
    cleanup()
  })

  it('renders a legacy "Backend hiccup" history row through the same card', () => {
    renderWith(registry, legacyRetrying)
    expect(screen.getByTestId('notice-card')).toHaveTextContent(COPY.retrying)
    expect(screen.queryByText(/hiccup/)).toBeNull()
    cleanup()
  })

  it('still renders an unrelated error verbatim', () => {
    renderWith(registry, unrelated)
    expect(screen.getByTestId('error-card')).toHaveTextContent('❌ Something else entirely')
    cleanup()
  })
})

describe('the terminal shape keeps the single-chat Continue affordance', () => {
  it('passes onContinue through for the newest error when the turn was interrupted', () => {
    const entry = resolveRenderer(giveUp, mainRegistry)
    const el = entry!.render(giveUp, ctx({ messages: [giveUp] })) as ReactElement
    expect(el.props.onContinue).toBeTypeOf('function')
    expect(el.props.content).toBe(COPY.give_up)
  })
})

describe('a red row whose turn already recovered', () => {
  const errorRow = (notice: string, args?: Record<string, unknown>) =>
    msg('error', { content: `fallback prose for ${notice}`, meta: { notice, ...(args ? { notice_args: args } : {}) } } as Partial<ChatMessage>)
  const resumed = msg('inject', { content: '[Continue — requested by the user]\nThe previous turn was interrupted' })
  const answer = msg('assistant', { content: 'the answer' })

  it.each([
    ['turn_interrupted_restart', GN.turn_interrupted_restart_recovered],
    ['turn_interrupted_close', GN.turn_interrupted_close_recovered],
    ['connection_lost_give_up', COPY.interrupted],
    ['transient_give_up', COPY.interrupted],
    ['transient_throttle_give_up', COPY.throttle_restored],
    ['session_busy_give_up', GN.session_busy_recovered],
    ['turn_stalled_give_up', GN.turn_stalled_recovered],
    ['tool_stalled_give_up', GN.tool_stalled_recovered],
    ['tools_not_ready', GN.tools_not_ready_recovered],
    ['kiro_no_answer', GN.kiro_no_answer_recovered],
    ['mcp_settings_unread', GN.mcp_settings_unread_recovered],
    ['sign_in_not_renewed', GN.sign_in_not_renewed_recovered],
    ['organization_blocked', GN.organization_blocked_recovered],
  ])('settles %s to a muted past-tense line once a later turn answers', (notice, text) => {
    const row = errorRow(notice)
    expect(resolveGatewayNotice(row, [row, resumed, answer], 0)).toEqual({ card: 'notice', text, tone: 'info' })
    // Tool rows and a retry the Continue itself rode out stand between them.
    const tool = msg('tool', { content: 'Tool: check the job' })
    const retry = withNotice('transient_retrying', 'transient_retry')
    expect(resolveGatewayNotice(row, [row, resumed, tool, retry, answer], 0)).toEqual({ card: 'notice', text, tone: 'info' })
  })

  it('settles a token-less history row by its wording too', () => {
    const legacy = msg('error', { content: 'This turn was interrupted when the app restarted. Review the partial output above, then resume to continue.' })
    expect(resolveGatewayNotice(legacy, [legacy, resumed, answer], 0)?.text).toBe(GN.turn_interrupted_restart_recovered)
  })

  it('settles it after a resume nobody pressed too', () => {
    const row = errorRow('turn_interrupted_restart')
    const auto = msg('inject', { content: '[Continue — automatic]\nThe previous turn was interrupted' })
    expect(resolveGatewayNotice(row, [row, auto, answer], 0)).toMatchObject({ card: 'notice', text: GN.turn_interrupted_restart_recovered })
  })

  it('names no partial output when the restart left none', () => {
    const row = errorRow('turn_interrupted_restart', { partial: 0 })
    expect(resolveGatewayNotice(row, [row], 0)).toMatchObject({ card: 'error', text: GN.turn_interrupted_restart_recovered })
  })

  it('reads past the sub-agent cards a restart left, before and after the Continue', () => {
    const row = errorRow('turn_interrupted_restart')
    const card = msg('assistant', { content: '[Subagent completion event]\nAgent `7c2e91ab` failed: lost to gateway restart' })
    expect(resolveGatewayNotice(row, [row, card, resumed, card], 0)).toMatchObject({ card: 'error' })
    expect(resolveGatewayNotice(row, [row, card, resumed, card, answer], 0)).toMatchObject({ card: 'notice' })
  })

  it('keeps the red ask until a Continue below it has answered', () => {
    const row = errorRow('turn_interrupted_restart')
    expect(resolveGatewayNotice(row, [row], 0)).toMatchObject({ card: 'error', text: GN.turn_interrupted_restart })
    expect(resolveGatewayNotice(row, [row, resumed], 0)).toMatchObject({ card: 'error' })
    // The person wrote something else: the cut turn was not resumed.
    expect(resolveGatewayNotice(row, [row, msg('user', { content: 'something else' }), answer], 0)).toMatchObject({ card: 'error' })
    // An answer with no Continue above it (a job's end, a check-in) is another turn.
    expect(resolveGatewayNotice(row, [row, answer], 0)).toMatchObject({ card: 'error' })
    expect(resolveGatewayNotice(row, [row, answer, resumed, answer], 0)).toMatchObject({ card: 'error' })
    // The Continue failed too.
    expect(resolveGatewayNotice(row, [row, resumed, unrelated, answer], 0)).toMatchObject({ card: 'error' })
  })

  it('judges a folded run of the same give-up by what followed its newest attempt', () => {
    const first = errorRow('connection_lost_give_up')
    const again = errorRow('connection_lost_give_up')
    const press = () => msg('inject', { content: '[Continue — requested by the user]\nThe previous turn was interrupted' })
    // One card, drawn on the first row (errorRuns.ts), for both attempts.
    expect(resolveGatewayNotice(first, [first, press(), again, press(), answer], 0)).toEqual({ card: 'notice', text: COPY.interrupted, tone: 'info' })
    expect(resolveGatewayNotice(first, [first, press(), again], 0)).toMatchObject({ card: 'error' })
    expect(resolveGatewayNotice(first, [first, press(), again, press()], 0)).toMatchObject({ card: 'error' })
    // A different failure ends the run: the first attempt's Continue failed.
    expect(resolveGatewayNotice(first, [first, press(), errorRow('turn_stalled_give_up'), press(), answer], 0)).toMatchObject({ card: 'error' })
  })

  it.each(['session_stuck'])(
    'leaves %s red after a Continue answered',
    notice => {
      // session_stuck asks for a new chat, not a resume.
      const row = errorRow(notice)
      expect(resolveGatewayNotice(row, [row, resumed, answer], 0)).toMatchObject({ card: 'error' })
    },
  )

  it.each([
    ['main transcript registry', mainRegistry],
    ['app-sdk default registry', defaultMessageRenderers],
  ])('%s draws the recovered row as a NoticeCard, not the red card', (_name, registry) => {
    const row = errorRow('turn_interrupted_restart')
    renderWith(registry, row, { index: 0, messages: [row, resumed, answer] })
    expect(screen.getByTestId('notice-card')).toHaveTextContent(GN.turn_interrupted_restart_recovered)
    expect(screen.queryByTestId('error-card')).toBeNull()
    cleanup()
  })
})

describe('the other gateway status-row families', () => {
  const errorRow = (notice: string, args?: Record<string, unknown>) =>
    msg('error', { content: `fallback prose for ${notice}`, meta: { notice, ...(args ? { notice_args: args } : {}) } } as Partial<ChatMessage>)
  const noticeRow = (notice: string, args?: Record<string, unknown>) =>
    msg('notice', { content: `fallback prose for ${notice}`, meta: { kind: 'empty_turn_notice', notice, ...(args ? { notice_args: args } : {}) } } as Partial<ChatMessage>)

  it('keeps a recovery row on the red ErrorCard with localized copy and its Resume wording', () => {
    expect(resolveGatewayNotice(errorRow('session_busy_give_up'), [], 0)).toEqual({
      card: 'error',
      text: GN.session_busy_give_up,
      resumeText: en.pages.chat.errorCard.retry_session_busy,
    })
    expect(resolveGatewayNotice(errorRow('signed_in_refused'), [], 0)).toEqual({
      card: 'error',
      text: GN.signed_in_refused,
      resumeText: en.pages.chat.errorCard.retry_signed_in_refused,
    })
    expect(resolveGatewayNotice(errorRow('session_stuck'), [], 0)).toEqual({ card: 'error', text: GN.session_stuck.replace('{{detail}}', '') })
  })

  it('interpolates the exit code a connection-lost row carries', () => {
    const row = errorRow('connection_lost_give_up', { exit_code: -9 })
    expect(resolveGatewayNotice(row, [row], 0)).toMatchObject({ card: 'error', text: 'Connection lost (exit -9) — please retry.' })
  })

  it('draws an empty-response or model-fallback row as a NoticeCard in its tone', () => {
    expect(resolveGatewayNotice(noticeRow('empty_turn_give_up'), [], 0)).toEqual({ card: 'notice', text: GN.empty_turn_give_up, tone: 'info' })
    expect(resolveGatewayNotice(noticeRow('empty_turn_continuing', { n: 2, max: 3 }), [], 0)?.text).toBe(
      'The model returned nothing — auto-continuing (recovery 2 of 3).',
    )
    expect(resolveGatewayNotice(noticeRow('empty_turn_continuing'), [], 0)?.text).toBe(GN.empty_turn_continuing)
    expect(resolveGatewayNotice(noticeRow('model_access_fallback', { rejected: 'big', model: 'small' }), [], 0)).toEqual({
      card: 'notice',
      text: 'Your account cannot use model big — running on small instead.',
      tone: 'warn',
    })
  })

  it('classifies pre-token history rows of every family by their wording', () => {
    const legacy = (role: string, content: string) => msg(role, { content })
    expect(resolveGatewayNotice(legacy('error', '⟳ Turn stalled — please retry.'), [], 0)?.text).toBe(GN.turn_stalled_give_up)
    expect(resolveGatewayNotice(legacy('error', '⟳ Connection lost (exit 1) — retrying...'), [], 0)?.text).toBe(
      'Connection lost (exit 1) — retrying…',
    )
    expect(resolveGatewayNotice(legacy('notice', 'ℹ The model returned nothing this turn. Just send your message again to continue.'), [], 0)?.text).toBe(
      GN.empty_turn_give_up,
    )
    expect(resolveGatewayNotice(legacy('notice', "⚠ Your account cannot use model 'a' — running on 'b' instead."), [], 0)?.text).toBe(
      'Your account cannot use model a — running on b instead.',
    )
    // A wording only means something on its own role.
    expect(resolveGatewayNotice(legacy('notice', '⟳ Turn stalled — please retry.'), [], 0)).toBeNull()
    // Any other notice keeps its own text.
    expect(resolveGatewayNotice(legacy('notice', 'ℹ Something else'), [], 0)).toBeNull()
  })

  it.each([
    ['main transcript registry', mainRegistry],
    ['app-sdk default registry', defaultMessageRenderers],
  ])('%s draws a gateway notice row with localized copy, never the fallback prose', (_name, registry) => {
    renderWith(registry, noticeRow('empty_turn_after_work'))
    expect(screen.getByTestId('notice-card')).toHaveTextContent(GN.empty_turn_after_work)
    expect(screen.queryByText(/fallback prose/)).toBeNull()
    cleanup()
  })
})

describe('the recovery, cancelled-replay, end-of-turn and admission rows', () => {
  const row = (role: string, notice: string, args?: Record<string, unknown>) =>
    msg(role, { content: `fallback prose for ${notice}`, meta: { notice, ...(args ? { notice_args: args } : {}) } } as Partial<ChatMessage>)

  it('keeps a reconnect, rebuild or admission row on the red ErrorCard, localized', () => {
    expect(resolveGatewayNotice(row('error', 'session_reconnect_give_up'), [], 0)).toEqual({ card: 'error', text: GN.session_reconnect_give_up })
    expect(resolveGatewayNotice(row('error', 'compaction_retrying'), [], 0)).toEqual({ card: 'error', text: GN.compaction_retrying })
    expect(resolveGatewayNotice(row('error', 'compaction_failed_turn_ended'), [], 0)).toEqual({ card: 'error', text: GN.compaction_failed_turn_ended })
    expect(resolveGatewayNotice(row('error', 'crew_name_undispatchable'), [], 0)).toEqual({ card: 'error', text: GN.crew_name_undispatchable })
    expect(resolveGatewayNotice(row('error', 'code_channel_worktree_not_ready'), [], 0)).toEqual({ card: 'error', text: GN.code_channel_worktree_not_ready })
  })

  it('draws a cancelled replay, end-of-turn or queue row as an info NoticeCard', () => {
    for (const token of ['auto_continue_cancelled_superseded', 'filter_retry_cancelled_superseded', 'deferred_followup', 'memory_preparing'] as const) {
      expect(resolveGatewayNotice(row('notice', token), [], 0)).toEqual({ card: 'notice', text: GN[token], tone: 'info' })
    }
  })

  it('interpolates the values a row carries', () => {
    expect(resolveGatewayNotice(row('notice', 'capacity_retrying', { delay_secs: 4, attempt: 2 }), [], 0)?.text).toBe(
      'The last tool call was refused because the gateway was at capacity — retrying it in 4s (attempt 2).',
    )
    expect(resolveGatewayNotice(row('notice', 'agent_switch_blocked_pinned', { agent: 'a', member: 'm' }), [], 0)?.text).toBe(
      'Switching to a was blocked — this thread is pinned to m. The next turn restarts on the pinned crew.',
    )
    expect(resolveGatewayNotice(row('notice', 'member_rebind_kept_agent', { bot: 'b', agent: 'n', recorded: 'r' }), [], 0)).toEqual({
      card: 'notice',
      text: 'b is now set to n, but this chat keeps running r, the agent it started with. Start a new chat with b to use n.',
      tone: 'info',
    })
    expect(
      resolveGatewayNotice(row('notice', 'member_harness_elsewhere', { bot: 'b', bot_harness: 'h', chat_harness: 'c' }), [], 0),
    ).toEqual({
      card: 'notice',
      text: "b runs on h in its own chat, and this chat stays on c. Open b's own chat to use h.",
      tone: 'info',
    })
    expect(resolveGatewayNotice(row('notice', 'model_throttled_fallback', { primary: 'p', fallback: 'f' }), [], 0)).toEqual({
      card: 'notice',
      text: 'p is throttled — running on f until p recovers.',
      tone: 'warn',
    })
    expect(resolveGatewayNotice(row('notice', 'model_server_error_fallback', { primary: 'p', fallback: 'f' }), [], 0)).toEqual({
      card: 'notice',
      text: 'p keeps returning server errors — running on f until p recovers.',
      tone: 'warn',
    })
    // A prompt stream that sent nothing for its first minute, worded from its seconds.
    expect(resolveGatewayNotice(row('notice', 'first_event_wait', { seconds: 60 }), [], 0)).toEqual({
      card: 'notice',
      text: 'The model sent nothing back for 60 s after the message was sent.',
      tone: 'info',
    })
    // Kiro's engine waiting to send a limited request again, worded by what is limiting it.
    for (const [token, args, text] of [
      ['engine_wait_user_limit', { seconds: 8 }, "You reached Kiro's rate limit. Trying again in 8 s."],
      ['engine_wait_model_load', { model: 'm' }, 'm is busy. Trying again.'],
      ['engine_wait_model_load_unnamed', undefined, 'The selected model is busy. Trying again.'],
      ['engine_wait_gateway', undefined, "Your organization's gateway is limiting requests. Trying again."],
    ] as const) {
      expect(resolveGatewayNotice(row('notice', token, args), [], 0)).toEqual({ card: 'notice', text, tone: 'warn' })
    }
    // A message that waits for another program to let the chat go, named when the engine knows it.
    for (const [holder, program] of [[' (node, pid 4242)', 'another program (node, pid 4242)'], ['', 'another program']] as const) {
      expect(resolveGatewayNotice(row('notice', 'session_held_elsewhere', { holder }), [], 0)).toEqual({
        card: 'notice',
        text: `This chat is open in ${program}. Your message waits up to 5 minutes for it to close there.`,
        tone: 'warn',
      })
    }
    // The background task the memory guard stopped, its size in the reader's own digits.
    expect(
      resolveGatewayNotice(row('notice', 'background_job_memory_stopped', { description: 'build', mb: 1024 }), [], 0),
    ).toEqual({
      card: 'notice',
      text: 'Memory is critically low, so Kiro Crew is stopping the background task "build" in this chat. It was one of the background tasks using the most memory (1,024 MB).',
      tone: 'warn',
    })
    // Where a harness behind the Windows mask can write, said before its first card.
    expect(resolveGatewayNotice(row('notice', 'harness_write_limit', { harness: 'OpenCode' }), [], 0)).toEqual({
      card: 'notice',
      text: "On Windows, OpenCode is set up to write in this chat's project folder. Approving can't make a protected folder, such as your user folder, writable. To put a file elsewhere, move it there yourself or pick another project folder.",
      tone: 'warn',
    })
    // The mode a harness's session moved to, by the name the session advertised.
    expect(resolveGatewayNotice(row('notice', 'harness_mode_changed', { mode: 'Plan' }), [], 0)).toEqual({
      card: 'notice',
      text: 'This session switched to Plan mode.',
      tone: 'info',
    })
    // A harness's background task that ended, with its own summary when it sent one.
    expect(
      resolveGatewayNotice(row('notice', 'harness_task_completed', { task: 'Sleep then echo', detail: 'exit code 0' }), [], 0),
    ).toEqual({ card: 'notice', text: 'Background task completed: Sleep then echo — exit code 0', tone: 'info' })
    expect(resolveGatewayNotice(row('notice', 'harness_task_failed', { task: 'npm test', detail: '' }), [], 0)).toEqual({
      card: 'notice',
      text: 'Background task failed: npm test',
      tone: 'warn',
    })
    expect(resolveGatewayNotice(row('notice', 'harness_task_stopped', { task: 'watch logs' }), [], 0)).toEqual({
      card: 'notice',
      text: 'Background task stopped: watch logs',
      tone: 'info',
    })
    // Claude Code retrying a request: the category it named, worded by the catalog.
    expect(
      resolveGatewayNotice(row('notice', 'harness_api_retry', { attempt: 2, max: 10, reason: 'overloaded', status: 529 }), [], 0),
    ).toEqual({ card: 'notice', text: 'Claude is retrying a failed request (overloaded), attempt 2 of 10.', tone: 'warn' })
    expect(resolveGatewayNotice(row('notice', 'harness_api_retry', { attempt: 1, max: 3, reason: 'rate_limit' }), [], 0)?.text).toBe(
      'Claude is retrying a failed request (rate limit), attempt 1 of 3.',
    )
    // A category this build does not word is its own token; no category, the HTTP status.
    expect(resolveGatewayNotice(row('notice', 'harness_api_retry', { attempt: 1, max: 3, reason: 'invalid_request' }), [], 0)?.text).toBe(
      'Claude is retrying a failed request (invalid request), attempt 1 of 3.',
    )
    expect(resolveGatewayNotice(row('notice', 'harness_api_retry', { attempt: 1, max: 3, reason: '', status: 503 }), [], 0)?.text).toBe(
      'Claude is retrying a failed request (HTTP 503), attempt 1 of 3.',
    )
    expect(resolveGatewayNotice(row('notice', 'harness_api_retry', { attempt: 1, max: 3, reason: '' }), [], 0)).toEqual({
      card: 'notice',
      text: 'Claude is retrying a failed request, attempt 1 of 3.',
      tone: 'warn',
    })
  })

  it('classifies pre-token history rows by their wording', () => {
    const legacy = (role: string, content: string) => msg(role, { content })
    expect(resolveGatewayNotice(legacy('notice', 'ℹ Auto-continue cancelled — your message takes over.'), [], 0)?.text).toBe(
      GN.auto_continue_cancelled_superseded,
    )
    expect(resolveGatewayNotice(legacy('notice', 'ℹ Content-filter retry cancelled — the turn was stopped.'), [], 0)?.text).toBe(
      GN.filter_retry_cancelled_stopped,
    )
    expect(resolveGatewayNotice(legacy('error', '⟳ Compaction failed — retrying…'), [], 0)?.text).toBe(GN.compaction_retrying)
    expect(
      resolveGatewayNotice(legacy('error', 'Send a message to continue. Compaction failed and ended this turn.'), [], 0)?.text,
    ).toBe(GN.compaction_failed_turn_ended)
    expect(
      resolveGatewayNotice(legacy('notice', '⟳ The last tool call was refused for lack of gateway capacity — retrying it in 9s (attempt 3).'), [], 0)?.text,
    ).toBe('The last tool call was refused because the gateway was at capacity — retrying it in 9s (attempt 3).')
    expect(
      resolveGatewayNotice(legacy('notice', '📌 Agent switch to x was blocked — this chat is in Crew Mode, which stays on its conductor. The next turn restarts on the conductor.'), [], 0)?.text,
    ).toBe('Switching to x was blocked — this chat is in conductor mode, which stays on its own agent. The next turn restarts on that agent.')
    expect(
      resolveGatewayNotice(legacy('notice', '📌 Agent switch to x was blocked — this chat is in conductor mode, which stays on its own agent. The next turn restarts on that agent.'), [], 0)?.text,
    ).toBe('Switching to x was blocked — this chat is in conductor mode, which stays on its own agent. The next turn restarts on that agent.')
    // A notice wording on an error row is not ours.
    expect(resolveGatewayNotice(legacy('error', 'ℹ Auto-continue cancelled — your message takes over.'), [], 0)).toBeNull()
  })

  it('localizes the resource-subscription budget pause from its token or its pre-token wording', () => {
    const args = { subscription: 'rsub_7', server: 'crux (fake)', limit: 48, day: '2026-11-01' }
    const text =
      'Resource subscription rsub_7 on crux (fake) reached its 48 wakes for 2026-11-01 (UTC) and is paused until the next UTC day. ' +
      'Updates meanwhile are folded into one wake after the pause.'
    expect(resolveGatewayNotice(row('notice', 'resource_wake_budget_paused', args), [], 0)).toEqual({ card: 'notice', text, tone: 'info' })
    const legacy = msg('notice', { content: text })
    expect(resolveGatewayNotice(legacy, [], 0)).toEqual({ card: 'notice', text, tone: 'info' })
  })
})

describe('the status rows composed outside the dashboard', () => {
  const row = (role: string, notice: string, args?: Record<string, unknown>) =>
    msg(role, { content: `fallback prose for ${notice}`, meta: { notice, ...(args ? { notice_args: args } : {}) } } as Partial<ChatMessage>)

  it('draws a dropped/discarded queue row as a warn NoticeCard with its detail inside the frame', () => {
    expect(resolveGatewayNotice(row('notice', 'queued_message_dropped', { change: 'the mirror became unverified' }), [], 0)?.text).toBe(
      GN.queued_message_dropped.replace('{{change}}', 'the mirror became unverified'),
    )
    expect(
      resolveGatewayNotice(row('notice', 'send_dropped', { target: 's2', change: 'a constraint changed', excerpt: ' Text: "hi"' }), [], 0),
    ).toEqual({
      card: 'notice',
      tone: 'warn',
      text: GN.send_dropped.replace('{{target}}', 's2').replace('{{change}}', 'a constraint changed').replace('{{excerpt}}', ' Text: "hi"'),
    })
  })

  it('wraps a BARE excerpt in the localized label, and drops the label when there is none', () => {
    // New rows pass the bare (redacted) excerpt; the frontend owns the label.
    const withExcerpt = resolveGatewayNotice(
      row('notice', 'send_dropped', { target: 's2', change: 'a constraint changed', excerpt: 'hello world' }),
      [],
      0,
    )?.text
    expect(withExcerpt).toContain('hello world')
    expect(withExcerpt).toContain(GN.send_excerpt.replace('{{excerpt}}', 'hello world'))
    // Empty excerpt => no label.
    const noExcerpt = resolveGatewayNotice(
      row('notice', 'send_discarded', { target: 's2', reason: 'it was cancelled', excerpt: '' }),
      [],
      0,
    )?.text
    expect(noExcerpt).not.toContain('Text')
    expect(noExcerpt).toBe(
      GN.send_discarded.replace('{{target}}', 's2').replace('{{reason}}', 'it was cancelled').replace('{{excerpt}}', ''),
    )
    // A legacy row whose excerpt IS the English ` Text: "…"` suffix is left verbatim.
    const legacy = resolveGatewayNotice(
      row('notice', 'send_dropped', { target: 's2', change: 'c', excerpt: ' Text: "legacy"' }),
      [],
      0,
    )?.text
    expect(legacy).toContain(' Text: "legacy"')
  })

  it('words the turn-limit from a number + unit, and picks the hint from the scope', () => {
    // Minutes, global scope.
    const g = resolveGatewayNotice(
      row('error', 'turn_timeout', { limit_value: 30, limit_unit: 'minute', limit_scope: 'global' }),
      [],
      0,
    )?.text
    expect(g).toBe(
      GN.turn_timeout
        .replace('{{limit}}', GN.turn_limit_minutes_other.replace('{{count}}', '30'))
        .replace('{{hint}}', ` ${GN.turn_timeout_hint_global}`),
    )
    // Fractional hours, session scope, native-pending variant.
    const s = resolveGatewayNotice(
      row('error', 'turn_timeout_native_pending', { limit_value: 1.5, limit_unit: 'hour', limit_scope: 'session' }),
      [],
      0,
    )?.text
    expect(s).toBe(
      GN.turn_timeout_native_pending
        .replace('{{limit}}', GN.turn_limit_hours_other.replace('{{count}}', '1.5'))
        .replace('{{hint}}', ` ${GN.turn_timeout_hint_session}`),
    )
    // Singular minute uses the _one form in English.
    const one = resolveGatewayNotice(
      row('error', 'turn_timeout', { limit_value: 1, limit_unit: 'minute', limit_scope: 'global' }),
      [],
      0,
    )?.text
    expect(one).toContain(GN.turn_limit_minutes_one.replace('{{count}}', '1'))
  })

  it('words the never-started wait from a minute count', () => {
    const many = resolveGatewayNotice(row('error', 'background_turn_abandoned', { waited_minutes: 5 }), [], 0)?.text
    expect(many).toBe(GN.background_turn_abandoned.replace('{{waited}}', GN.background_turn_waited_other.replace('{{count}}', '5')))
    const one = resolveGatewayNotice(row('error', 'background_turn_abandoned', { waited_minutes: 1 }), [], 0)?.text
    expect(one).toBe(GN.background_turn_abandoned.replace('{{waited}}', GN.background_turn_waited_one.replace('{{count}}', '1')))
  })

  it('keeps the error-family rows on the red ErrorCard, localized, with their args', () => {
    expect(resolveGatewayNotice(row('error', 'turn_interrupted_restart'), [], 0)).toEqual({ card: 'error', text: GN.turn_interrupted_restart })
    expect(resolveGatewayNotice(row('error', 'crew_turn_no_permit'), [], 0)).toEqual({ card: 'error', text: GN.crew_turn_no_permit })
    // A turn the backend cut at its request cap: a red card, so the chat offers Continue.
    expect(resolveGatewayNotice(row('error', 'turn_step_limit'), [], 0)).toEqual({ card: 'error', text: GN.turn_step_limit })
    expect(resolveGatewayNotice(row('error', 'eager_spawn_stopped', { failures: 3, detail: 'BootError' }), [], 0)?.text).toBe(
      GN.eager_spawn_stopped_other.replace('{{count}}', '3').replace('{{detail}}', 'BootError'),
    )
    // A message another session sent: its sender is told elsewhere, so this
    // chat's line has no resend step; a message typed here keeps it.
    expect(resolveGatewayNotice(row('notice', 'queued_message_dropped', { change: 'the mirror changed', from_session: 1 }), [], 0)?.text).toBe(
      GN.queued_message_dropped_other_session.replace('{{change}}', 'the mirror changed'),
    )
    expect(resolveGatewayNotice(row('notice', 'queued_message_dropped', { change: 'the mirror changed' }), [], 0)?.text).toBe(
      GN.queued_message_dropped.replace('{{change}}', 'the mirror changed'),
    )
    // The earlier-call count picks the plural form, so one call reads as one.
    expect(resolveGatewayNotice(row('notice', 'tool_call_as_text_partial', { tool_calls: 1 }), [], 0)?.text).toBe(
      GN.tool_call_as_text_partial_one.replace('{{count}}', '1'),
    )
    expect(resolveGatewayNotice(row('notice', 'tool_call_as_text_partial', { tool_calls: 3 }), [], 0)?.text).toBe(
      GN.tool_call_as_text_partial_other.replace('{{count}}', '3'),
    )
    // A chat that picked its own harness is told to start on one that can.
    expect(resolveGatewayNotice(row('error', 'capability_tool_limits_unsupported', { setting: 'Codex', picked: 1 }), [], 0)?.text).toBe(
      GN.capability_tool_limits_unsupported_picked.replace('{{setting}}', 'Codex'),
    )
    expect(resolveGatewayNotice(row('error', 'turn_timeout', { limit: '10-minute', hint: ' Raise it in Settings.' }), [], 0)?.text).toBe(
      GN.turn_timeout.replace('{{limit}}', '10-minute').replace('{{hint}}', ' Raise it in Settings.'),
    )
    expect(resolveGatewayNotice(row('error', 'local_command_failed_before_start', { command: '/status' }), [], 0)?.text).toBe(
      GN.local_command_failed_before_start.replace('{{command}}', '/status'),
    )
  })

  it('names no harness in the row\'s own copy; the card names the ones it lists', () => {
    const harnesses = JSON.stringify(['claude', 'kas'])
    // The transcript copy names none, whatever ids the row carries.
    const bot = msg('error', { content: 'x', meta: { notice: 'capability_tool_limits_unsupported', notice_args: { setting: 'Codex', harnesses }, member: 'reviewer' } })
    expect(resolveGatewayNotice(bot, [], 0)?.text).toBe(GN.capability_tool_limits_unsupported.replace('{{setting}}', 'Codex'))
    // A row that names no bot, a main-era one included (no `picked`, no `member`), gets the Agent Harness step.
    expect(resolveGatewayNotice(row('error', 'capability_tool_limits_unsupported', { setting: 'Codex' }), [], 0)?.text).toBe(
      GN.capability_tool_limits_unsupported_picked.replace('{{setting}}', 'Codex'),
    )
    const meta = (args: Record<string, unknown>, member?: string) => ({ notice: 'capability_tool_limits_unsupported', notice_args: { setting: 'Codex', ...args }, ...(member ? { member } : {}) }) as ChatMessage['meta']
    expect(toolLimitsHarnessIds(meta({ harnesses }))).toEqual(['claude', 'kas'])
    const three = ['Claude Code', 'Kiro Agent', 'Kiro CLI']
    expect(toolLimitsNamedText(meta({ picked: 1, harnesses }), three)).toBe(
      'Codex can\u2019t apply this bot\u2019s tool limits. Pick Claude Code, Kiro Agent, or Kiro CLI as the Agent Harness, then start a new chat.',
    )
    expect(toolLimitsNamedText(meta({ harnesses }, 'reviewer'), ['Claude Code', 'Kiro Agent'])).toBe(
      GN.capability_tool_limits_unsupported_named.replace('{{setting}}', 'Codex').replace('{{harnesses}}', 'Claude Code or Kiro Agent'),
    )
    // No names left: the card keeps the row's copy.
    expect(toolLimitsNamedText(meta({ harnesses }), [])).toBeUndefined()
    // A row saved before the list, or with an empty or unreadable one, carries no ids.
    for (const extra of [{}, { harnesses: '[]' }, { harnesses: 'not json' }]) {
      expect(toolLimitsHarnessIds(meta(extra))).toEqual([])
    }
    expect(toolLimitsHarnessIds({ notice: 'turn_timeout', notice_args: { harnesses } } as ChatMessage['meta'])).toEqual([])
  })

  it('classifies pre-token history rows of these families by their wording', () => {
    const legacy = (role: string, content: string) => msg(role, { content })
    expect(
      resolveGatewayNotice(legacy('error', 'This turn was interrupted when its chat was closed. Review the partial output above, then resume to continue.'), [], 0)?.text,
    ).toBe(GN.turn_interrupted_close)
    expect(
      resolveGatewayNotice(legacy('error', '⚠️ `/status` failed. The gateway log has the details.'), [], 0)?.text,
    ).toBe(GN.local_command_failed_before_start.replace('{{command}}', '/status'))
    expect(
      resolveGatewayNotice(
        legacy('notice', '⚠️ Queued message dropped: the mirror became unverified after it was queued, so the authorization that admitted it no longer holds.'),
        [],
        0,
      )?.text,
    ).toBe(GN.queued_message_dropped.replace('{{change}}', 'the mirror became unverified'))
  })

  it('recovers the setting name from a pre-token capability row, so its copy is never left with a bare {{setting}}', () => {
    const legacyCapability =
      "capability_tool_limits_unsupported: This crew member's saved capabilities turn off single tools on an MCP server. The backend its chats run on (agent.member_acp_backend) cannot turn off single tools, so they would be on. On the member's Capabilities page, turn the whole server off or turn those tools back on, then start a new chat."
    const resolved = resolveGatewayNotice(msg('error', { content: legacyCapability }), [], 0)
    expect(resolved?.text).toBe(
      GN.capability_tool_limits_unsupported_picked.replace('{{setting}}', 'agent.member_acp_backend'),
    )
    expect(resolved?.text).not.toContain('{{setting}}')
    expect(resolved?.text).toContain('agent.member_acp_backend')
  })

  it("recovers a newer pre-token capability row that opens with \"This Bot's\", the wording the backend persists today", () => {
    const legacyCapability =
      "capability_tool_limits_unsupported: This Bot's saved capabilities turn off single tools on an MCP server. The backend its chats run on (agent.member_acp_backend) cannot turn off single tools, so they would be on. On the member's Capabilities page, turn the whole server off or turn those tools back on, then start a new chat."
    const resolved = resolveGatewayNotice(msg('error', { content: legacyCapability }), [], 0)
    expect(resolved?.text).toBe(
      GN.capability_tool_limits_unsupported_picked.replace('{{setting}}', 'agent.member_acp_backend'),
    )
    expect(resolved?.text).not.toContain('{{setting}}')
    expect(resolved?.text).toContain('agent.member_acp_backend')
  })
})

describe('the row for a webhook message that waits', () => {
  const WAITING = "A webhook message is waiting because the webhook settings can't be read. It runs when they can be read again."

  it('is drawn from its token and from its words alone', () => {
    const drawn = { card: 'notice', tone: 'warn', text: WAITING }
    const tokened = msg('notice', { content: 'fallback prose', meta: { notice: 'webhook_message_waiting' } } as Partial<ChatMessage>)
    expect(resolveGatewayNotice(tokened, [], 0)).toEqual(drawn)
    expect(resolveGatewayNotice(msg('notice', { content: WAITING }), [], 0)).toEqual(drawn)
  })
})

describe('the row for a stopped worker that is not saved', () => {
  const UNSAVED = 'A worker was stopped, but this is not saved yet. If its work starts again after a restart, stop it.'

  it('is drawn from its token and from its words alone', () => {
    const drawn = { card: 'notice', tone: 'warn', text: UNSAVED }
    const tokened = msg('notice', { content: 'fallback prose', meta: { notice: 'worker_stop_unsaved' } } as Partial<ChatMessage>)
    expect(resolveGatewayNotice(tokened, [], 0)).toEqual(drawn)
    expect(resolveGatewayNotice(msg('notice', { content: UNSAVED }), [], 0)).toEqual(drawn)
  })
})

describe('the row for a queue removal that is not saved', () => {
  const UNSAVED = 'A queued message was removed, but this is not saved yet. If it runs after a restart, stop it.'

  it('is drawn from its token and from its words alone', () => {
    const drawn = { card: 'notice', tone: 'warn', text: UNSAVED }
    const tokened = msg('notice', { content: 'fallback prose', meta: { notice: 'queue_removal_unsaved' } } as Partial<ChatMessage>)
    expect(resolveGatewayNotice(tokened, [], 0)).toEqual(drawn)
    expect(resolveGatewayNotice(msg('notice', { content: UNSAVED }), [], 0)).toEqual(drawn)
  })
})

describe('the row for a chat whose new messages are not saved', () => {
  it.each([
    ['chat_not_saved', 'New messages in this chat are not saved. Start a new chat to write messages that are saved.'],
    ['bot_chat_not_saved', 'New messages in this chat are not saved. Copy what you want to keep.'],
  ])('%s is drawn from its token and from its words alone', (token, words) => {
    const drawn = { card: 'notice', tone: 'warn', text: words }
    const tokened = msg('notice', { content: 'fallback prose', meta: { notice: token } } as Partial<ChatMessage>)
    expect(resolveGatewayNotice(tokened, [], 0)).toEqual(drawn)
    expect(resolveGatewayNotice(msg('notice', { content: words }), [], 0)).toEqual(drawn)
    expect(resolveRenderer(tokened, defaultMessageRenderers)?.id).toBe('notice')
  })
})

describe('the row for a program wake that is not run again', () => {
  const FAILED = "This bot failed your program's request (ref: msg_1) and won't retry. Check what it already did, then have your program send it again."
  const row = (role: string, notice: string) => msg(role, { content: `fallback prose for ${notice}`, meta: { notice, notice_args: { ref: 'msg_1' } } } as Partial<ChatMessage>)
  const legacy = (role: string, content: string) => msg(role, { content })

  it.each([
    ['error', 'program_wake_failed', FAILED, { card: 'error', text: FAILED }],
  ] as const)('draws %s %s from its token and from its words alone', (role, token, words, drawn) => {
    expect(resolveGatewayNotice(row(role, token), [], 0)).toEqual(drawn)
    expect(resolveGatewayNotice(legacy(role, words), [], 0)).toEqual(drawn)
  })

  it('ends the wait of the retry row above a failed wake', () => {
    const retrying = row('error', 'transient_retrying')
    const rows = [retrying, row('error', 'program_wake_failed')]
    expect(resolveGatewayNotice(retrying, rows, 0)?.tone).toBe('info')
    expect(resolveGatewayNotice(retrying, [retrying], 0)?.tone).toBe('warn')
  })
})

describe('the row for a decision card that is not back yet', () => {
  const WORDS = "Your answer to “Raise the limit?” did not reach this bot, and this chat could not be saved. Check free disk space in Settings > Developer > System, then answer again when the card is back."

  it('draws it from its token and from its words alone', () => {
    const named = msg('error', { content: 'fallback prose', meta: { notice: 'decision_card_save_failed', notice_args: { title: 'Raise the limit?' } } } as Partial<ChatMessage>)
    expect(resolveGatewayNotice(named, [], 0)).toEqual({ card: 'error', text: WORDS })
    expect(resolveGatewayNotice(msg('error', { content: WORDS }), [], 0)).toEqual({ card: 'error', text: WORDS })
  })
})

describe('wire parity with the gateway constants', () => {
  // `TRANSIENT_NOTICE_<NAME>` in chat_utils.py and `GATEWAY_NOTICE_<NAME>` in
  // gateway_notice.py, at column 0, its value bare or in parentheses (the META_KEY
  // / ARGS_KEY entries name meta fields, not tokens); every token must be known to
  // the frontend on exactly one row role, or its row falls back to raw English on
  // every locale.
  const read = (file: string) => readFileSync(join(__dirname, '../../../src/kiro_crew/dashboard', file), 'utf8')
  const sources = [read('chat_utils.py'), read('gateway_notice.py')]
  const backend = sources.flatMap((py) =>
    [...py.matchAll(/^(?:TRANSIENT|GATEWAY)_NOTICE_(?!META_KEY|ARGS_KEY)[A-Z_]+\s*=\s*\(?\s*"([^"]+)"/gm)].map((m) => m[1]),
  )
  const metaKeys = sources.flatMap((py) => [...py.matchAll(/^(?:TRANSIENT|GATEWAY)_NOTICE_META_KEY\s*=\s*"([^"]+)"/gm)].map((m) => m[1]))
  // Every column-0 assignment of a token name, whatever its right-hand side: the
  // strict scan above must read each one, or a token written in another shape
  // (an annotation, single quotes) drops out of the per-token check below. Compared
  // with this scan rather than a stored total, which every PR adding a token edits.
  const assigned = sources.flatMap((py) => [...py.matchAll(/^(?:TRANSIENT|GATEWAY)_NOTICE_(?!META_KEY|ARGS_KEY)[A-Z_]+\b\s*[:=]/gm)])

  it('finds every backend token and the one meta field name the frontend reads', () => {
    expect(backend.length).toBeGreaterThan(0)
    expect(backend).toHaveLength(assigned.length)
    expect(new Set(backend).size).toBe(backend.length)
    expect(new Set(metaKeys)).toEqual(new Set(['notice']))
  })

  it.each(backend)('the frontend resolves token %s on exactly one role', (token) => {
    const resolvedOn = ['error', 'notice'].filter(
      (role) => resolveGatewayNotice(msg(role, { content: 'x', meta: { notice: token } } as Partial<ChatMessage>), [], 0) !== null,
    )
    expect(resolvedOn).toHaveLength(1)
  })
})

describe('the composed cards carry no English fragment in a non-English locale', () => {
  // The defect buluoray flagged: the turn-limit and never-started rows handed
  // the frontend a pre-worded English `limit` / `waited` / hint, so the zh-CN
  // card read "30-minute limit" and "5 minutes" in the middle of Chinese prose.
  // RED on origin/main (the row carried the English words); GREEN here (the
  // number + unit + scope are worded by the catalog).
  const row = (role: string, notice: string, args?: Record<string, unknown>) =>
    msg(role, { content: `fallback prose for ${notice}`, meta: { notice, ...(args ? { notice_args: args } : {}) } } as Partial<ChatMessage>)

  afterEach(async () => { await i18next.changeLanguage('en') })

  it('renders the turn-limit and never-started rows with no English minute/hour words in zh-CN', async () => {
    await i18next.changeLanguage('zh-CN')
    expect(i18next.resolvedLanguage).toBe('zh-CN')

    const limit = resolveGatewayNotice(
      row('error', 'turn_timeout', { limit_value: 30, limit_unit: 'minute', limit_scope: 'global' }),
      [],
      0,
    )?.text ?? ''
    // The Chinese unit is present and no English unit word leaks through.
    expect(limit).toContain('\u5206\u949f')
    expect(limit).not.toMatch(/-minute|minutes?|hours?/)
    // The remedy hint is localized, not the English sentence naming the menu path.
    expect(limit).not.toContain('Settings → Chat → Advanced')
    expect(limit).not.toContain(en.pages.chat.gatewayNotice.turn_timeout_hint_global)

    const waited = resolveGatewayNotice(row('error', 'background_turn_abandoned', { waited_minutes: 5 }), [], 0)?.text ?? ''
    expect(waited).toContain('\u5206\u949f')
    expect(waited).not.toMatch(/minutes?/)
  })

  it('words a retry\'s error category in zh-CN', async () => {
    await i18next.changeLanguage('zh-CN')
    const retry = resolveGatewayNotice(row('notice', 'harness_api_retry', { attempt: 2, max: 10, reason: 'rate_limit' }), [], 0)?.text ?? ''
    expect(retry).toContain('\u901f\u7387\u9650\u5236')
    expect(retry).not.toMatch(/rate|limit/)
  })
})

describe('the KAS signed-out row', () => {
  const TAIL = 'Not signed in to Kiro. Sign in from Settings → Agent Harness → Kiro sign-in, then start a new chat.'
  const RELAY_WIRE = `KAS runs through kiro-cli's relay. ${TAIL}`
  const lead = (route: string, message: string) => GN.kas_route_lead.replace('{{route}}', route).replace('{{message}}', message)
  const RELAY = GN.kas_route_relay
  const BUNDLE = GN.kas_route_bundle.replace('{{productName}}', 'Kiro Crew')
  const row = (args?: { route: string }) =>
    msg('error', {
      content: RELAY_WIRE,
      meta: { kind: 'auth_required', notice: 'kas_signed_out', ...(args ? { notice_args: args } : {}) },
    } as Partial<ChatMessage>)

  it('shows one line and a Sign in button when the card has one', () => {
    renderWith(mergeRenderers(createTranscriptRenderers({ slot: 's1', onOpenSignIn: () => undefined })), row({ route: 'bundle' }))
    const card = screen.getByTestId('error-card')
    expect(card).toHaveAttribute('data-auth-required', 'true')
    expect(card).toHaveTextContent('Sign in to Kiro to keep chatting')
    // Plain words: no engine jargon or Settings path reaches the reader.
    expect(card).not.toHaveTextContent(/relay|KAS|Settings/)
    expect(screen.getByTestId('kiro-sign-in-open')).toBeInTheDocument()
    cleanup()
  })

  it.each([
    ['a finished turn with text', 'Hello again', { turn_stats: { elapsed_ms: 1 } }, false],
    ['only the file changes of its own turn', '', { turn_stats: { elapsed_ms: 1 } }, true],
    ['the reply of a local command', 'Commands: /help', { localCommand: true }, true],
  ])('keeps its Sign in button until a later answer: %s', (_name, content, meta, keeps) => {
    const r = row({ route: 'bundle' })
    const later = [msg('user', { content: 'hi' }), msg('assistant', { content, meta })]
    renderWith(mergeRenderers(createTranscriptRenderers({ slot: 's1', onOpenSignIn: () => undefined })), r, { messages: [r, ...later] })
    if (keeps) {
      expect(screen.getByTestId('kiro-sign-in-open')).toBeInTheDocument()
    } else {
      expect(screen.queryByTestId('kiro-sign-in-open')).toBeNull()
      expect(screen.getByTestId('notice-card')).toHaveTextContent('Kiro was signed out at this point. Later messages were answered.')
    }
    cleanup()
  })

  it('names the route and the Settings path on a surface with no sign-in button', () => {
    const r = row({ route: 'bundle' })
    expect(resolveGatewayNotice(r, [r], 0)).toEqual({ text: lead(BUNDLE, GN.kas_signed_out), card: 'error' })
    renderWith(defaultMessageRenderers, r)
    expect(screen.getByTestId('error-card')).toHaveTextContent(lead(BUNDLE, GN.kas_signed_out))
    expect(screen.queryByTestId('kiro-sign-in-open')).toBeNull()
    cleanup()
  })

  it('has no route lead when no spawn chose a route', () => {
    const r = row()
    expect(resolveGatewayNotice(r, [r], 0)?.text).toBe(GN.kas_signed_out)
  })

  it('recognises each sentence written before the token existed, route included', () => {
    const bare = msg('error', { content: TAIL })
    const relay = msg('error', { content: RELAY_WIRE })
    const bundle = msg('error', { content: `KAS runs on Kiro Crew's own engine because kiro-cli is not installed. ${TAIL}` })
    expect(resolveGatewayNotice(bare, [bare], 0)?.text).toBe(GN.kas_signed_out)
    expect(resolveGatewayNotice(relay, [relay], 0)?.text).toBe(lead(RELAY, GN.kas_signed_out))
    expect(resolveGatewayNotice(bundle, [bundle], 0)?.text).toBe(lead(BUNDLE, GN.kas_signed_out))
    // The launcher form names `kiro-cli login`, which the copy does not: it keeps its English.
    const launcher = msg('error', {
      content: "KAS runs through kiro-cli's relay, which needs kiro-cli's own sign-in. Run `kiro-cli login` in your terminal, then start a new chat.",
    })
    expect(resolveGatewayNotice(launcher, [launcher], 0)).toBeNull()
  })

  it.each([
    'Settings → Kiro account',
    'Settings → Agent Harness → Kiro Agent → Kiro sign-in',
    'Settings → Agent Harness → Kiro sign-in',
  ])('recognises the current "send your message again" ending on a token-less row naming %s, as the side panel writes it', card => {
    const tail = `Not signed in to Kiro. Sign in from ${card}, then send your message again.`
    const bare = msg('error', { content: tail })
    const relay = msg('error', { content: `KAS runs through kiro-cli's relay. ${tail}` })
    const bundle = msg('error', { content: `KAS runs on Kiro Crew's own engine because kiro-cli is not installed. ${tail}` })
    expect(resolveGatewayNotice(bare, [bare], 0)?.text).toBe(GN.kas_signed_out)
    expect(resolveGatewayNotice(relay, [relay], 0)?.text).toBe(lead(RELAY, GN.kas_signed_out))
    expect(resolveGatewayNotice(bundle, [bundle], 0)?.text).toBe(lead(BUNDLE, GN.kas_signed_out))
  })
})

describe('the row for an agent whose built-in tools were not ready', () => {
  // The wire content is the readiness timeout's own message, kept for the log.
  const row = msg('error', {
    content: 'KAS managed MCP readiness timed out after 90s: kirocrew-core: unreported',
    meta: { notice: 'tools_not_ready' },
  } as Partial<ChatMessage>)

  it('reads plainly, and names Resume only on the card that offers it', () => {
    renderWith(mainRegistry, row)
    expect(screen.getByTestId('error-card')).toHaveTextContent(en.pages.chat.errorCard.retry_tools_not_ready)
    expect(screen.getByTestId('error-card-continue')).toBeInTheDocument()
    expect(screen.getByTestId('error-card')).not.toHaveTextContent(/KAS|MCP|readiness/)
    cleanup()
    renderWith(defaultMessageRenderers, row)
    expect(screen.getByTestId('error-card')).toHaveTextContent(GN.tools_not_ready)
    expect(screen.queryByTestId('error-card-continue')).toBeNull()
    cleanup()
  })
})

describe.each([
  ['kiro_no_answer', 'retry_kiro_no_answer', { kind: 'session_start_failed', notice_args: { seconds: 40 } }, false],
  ['mcp_settings_unread', 'retry_mcp_settings_unread', {}, true],
] as const)('the row for a chat start that failed on Kiro: %s', (notice, besideButton, meta, resumesTwice) => {
  const row = msg('error', {
    content: 'This chat could not start: Kiro gave no answer. Check it, then send again.',
    meta: { ...meta, notice },
  } as Partial<ChatMessage>)
  const besideResume = en.pages.chat.errorCard[besideButton]
  const worded = (text: string) => text.replace('{{seconds}}', '40')

  it('ends on the word of the button beside it, and on a new send where there is none', () => {
    renderWith(mainRegistry, row)
    const button = screen.getByTestId('error-card-continue')
    expect(button).toHaveTextContent(en.pages.chat.errorCard.resume)
    expect(screen.getByTestId('error-card')).toHaveTextContent(worded(besideResume))
    expect(besideResume).toContain(`press ${en.pages.chat.errorCard.resume}.`)
    cleanup()
    renderWith(defaultMessageRenderers, row)
    expect(screen.getByTestId('error-card')).toHaveTextContent(worded(GN[notice]))
    expect(screen.queryByTestId('error-card-continue')).toBeNull()
    cleanup()
  })

  it('names Resume after two starts in a row failed only where the card still has it', () => {
    const again = { ...row, ts: '2026-01-01T00:01:00Z' } as ChatMessage
    // A row with no kind folds its run into one card, on the run's first row.
    const index = 'kind' in meta ? 1 : 0
    renderWith(mainRegistry, [row, again][index], { messages: [row, again], index })
    expect(!!screen.queryByTestId('error-card-continue')).toBe(resumesTwice)
    expect(screen.getByTestId('error-card')).toHaveTextContent(worded(resumesTwice ? besideResume : GN[notice]))
    cleanup()
  })
})

describe('the row for a sign-in that could not be renewed', () => {
  const row = msg('error', {
    content: "Couldn't renew your Kiro sign-in.",
    meta: { notice: 'sign_in_not_renewed' },
  } as Partial<ChatMessage>)

  it('says so with Resume, and offers no sign-in', () => {
    renderWith(mainRegistry, row)
    const card = screen.getByTestId('error-card')
    expect(card).toHaveTextContent(GN.sign_in_not_renewed)
    expect(card).not.toHaveTextContent(/not signed in/i)
    expect(screen.getByTestId('error-card-continue')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /^sign in/i })).toBeNull()
    cleanup()
  })
})

describe('the row of a Kiro the organization blocks', () => {
  afterEach(async () => { await i18next.changeLanguage('en') })

  it.each([
    ['by its token', msg('error', { content: 'x', meta: { notice: 'organization_blocked' } } as Partial<ChatMessage>)],
    ['by the fixed sentence of a send refused before its turn', msg('error', { content: GN.organization_blocked })],
  ])('names the admin, %s', async (_name, row) => {
    await i18next.changeLanguage('ja')
    expect(resolveGatewayNotice(row, [row], 0)).toEqual({
      card: 'error',
      text: i18next.t('pages.chat.gatewayNotice.organization_blocked'),
    })
  })
})

describe('a blocked row after a new message, not a Resume', () => {
  const row = msg('error', { content: 'x', meta: { notice: 'organization_blocked' } } as Partial<ChatMessage>)
  const user = msg('user', { content: 'again' })
  it.each([
    ['settles once it is answered', msg('assistant', { content: 'done', meta: { turn_stats: { duration: 1 } } } as Partial<ChatMessage>), GN.organization_blocked_recovered],
    ['stays while it is refused', row, GN.organization_blocked],
  ])('%s', (_name, next, text) => {
    expect(resolveGatewayNotice(row, [row, user, next], 0)?.text).toBe(text)
  })
})

describe('the auto-rejected sub-agent permission row', () => {
  // The ACP handle refuses a sub-agent's request on its own and says why. The
  // dashboard words the reason in the reader's language; the tool title the
  // gateway reported stays exactly as it was, symbols and line breaks and all.
  const TOOL = 'Running: sha256sum x && echo "<ok>"\necho done'
  afterEach(async () => { await i18next.changeLanguage('en') })

  it.each([
    ['permission_auto_rejected_stranded', 'stranded between turns'],
    ['permission_auto_rejected_no_security_context', 'missing security context'],
  ] as const)('draws %s localized, with the tool verbatim, from a token or from the English row on disk', async (token, phrase) => {
    await i18next.changeLanguage('de')
    expect(i18next.resolvedLanguage).toBe('de')
    const english = `Blocked: permission auto-rejected (${phrase}): ${TOOL}`
    const expected = {
      card: 'notice',
      tone: 'blocked',
      text: i18next.t(`pages.chat.gatewayNotice.${token}`, { tool: TOOL }),
    }
    expect(expected.text).toContain(TOOL)
    expect(expected.text).not.toContain('auto-rejected')
    const tokenized = msg('notice', { content: english, meta: { notice: token, notice_args: { tool: TOOL } } } as Partial<ChatMessage>)
    expect(resolveGatewayNotice(tokenized, [tokenized], 0)).toEqual(expected)
    // A row on disk carries the word lead current handles write, or the glyph older ones did.
    for (const content of [english, `⛔ permission auto-rejected (${phrase}): ${TOOL}`]) {
      const legacy = msg('notice', { content })
      expect(resolveGatewayNotice(legacy, [legacy], 0)).toEqual(expected)
    }
  })
})

describe('the rows for refused or unloadable cloud credentials', () => {
  // The provider's sentence is English and stays verbatim as the detail; the
  // card around it is read in the dashboard's language.
  const DETAIL =
    'AWS authentication failed · refresh your AWS credentials (SSO sign-in, access keys, API key or proxy token) and retry · if credentials are current, check AWS permissions and model access · API Error: 403 The security token included in the request is expired'
  afterEach(async () => { await i18next.changeLanguage('en') })

  it.each(['credentials_refused', 'credentials_reload_failed'] as const)('draws %s in Japanese, with the provider text as its detail', async token => {
    await i18next.changeLanguage('ja')
    expect(i18next.resolvedLanguage).toBe('ja')
    const row = msg('error', {
      content: 'Error: the English fallback',
      meta: { kind: 'sign_in_required', notice: token, notice_args: { detail: DETAIL } },
    } as Partial<ChatMessage>)
    const shown = resolveGatewayNotice(row, [row], 0)
    expect(shown).toEqual({ card: 'error', text: i18next.t(`pages.chat.gatewayNotice.${token}`, { detail: DETAIL }) })
    expect(shown?.text).toContain(DETAIL)
    expect(shown?.text).toContain('認証情報')
    expect(shown?.text).not.toContain('English fallback')
  })

  it('reads a give-up row stored before its token in the reader\'s language', async () => {
    await i18next.changeLanguage('ja')
    const provider =
      'API Error: Could not load AWS credentials · Could not load credentials from any providers. Check or refresh your AWS credentials and try again.'
    const legacy = msg('error', {
      content: `Error: The agent still could not load its cloud credentials after a restart. Fix them first. The provider said: ${provider} Then send your message again.`,
    })
    expect(resolveGatewayNotice(legacy, [legacy], 0)).toEqual({
      card: 'error',
      text: i18next.t('pages.chat.gatewayNotice.credentials_reload_failed', { detail: provider }),
    })
  })
})

describe('the notice for batch items a restart left unstarted', () => {
  // The gateway sends the count and a reason from a closed set; the card words both
  // in the reader's language and names no tool syntax. A reason whose start is
  // refused for the conductor too names closing alone.
  const row = (args?: Record<string, unknown>) =>
    msg('notice', {
      // The English the gateway also writes, for channel mirrors and the model.
      content:
        'Kiro Crew restarted and did not start 3 work items this chat dispatched: a rule denies work_dispatch in this chat. ' +
        'To start them, ask this chat to run work_dispatch with retry_unbound=true, or close them on the Crew board.',
      meta: { kind: 'batch_restart_unstarted', notice: 'batch_restart_unstarted', ...(args ? { notice_args: args } : {}) },
    } as Partial<ChatMessage>)
  afterEach(async () => { await i18next.changeLanguage('en') })

  it('words the count and the reason in a warn NoticeCard, with a start or close remedy', () => {
    expect(resolveGatewayNotice(row({ count: 3, reason: 'needs_person' }), [], 0)).toEqual({
      card: 'notice',
      tone: 'warn',
      text:
        'Kiro Crew restarted before 3 work items started (your approval is needed, and neither YOLO nor Trust all tools is on in this chat). ' +
        'Ask this chat to start them again, or close them on the Crew board.',
    })
    expect(resolveGatewayNotice(row({ count: 1, reason: 'hook' }), [], 0)?.text).toBe(
      'Kiro Crew restarted before 1 work item started (a PreToolUse hook has to run first). ' +
        'Ask this chat to start it again, or close it on the Crew board.',
    )
  })

  it.each(['denied', 'close_only'])('names closing alone for the close-only reason %s', reason => {
    const text = resolveGatewayNotice(row({ count: 2, reason }), [], 0)?.text ?? ''
    expect(text).toMatch(/^Kiro Crew restarted before 2 work items started \(.+\)\. Close them on the Crew board\.$/u)
    expect(text).not.toContain('Ask this chat')
  })

  it('reads a reason this build does not know as "other", never as raw text', () => {
    const text = resolveGatewayNotice(row({ count: 2, reason: 'something_new' }), [], 0)?.text ?? ''
    expect(text).toBe(
      'Kiro Crew restarted before 2 work items started (a start check refused). Ask this chat to start them again, or close them on the Crew board.',
    )
  })

  it('shows no tool syntax for any reason', () => {
    for (const reason of ['needs_person', 'hook', 'denied', 'held', 'gate_error', 'close_only', 'other']) {
      const text = resolveGatewayNotice(row({ count: 4, reason }), [], 0)?.text ?? ''
      expect(text).toMatch(/^Kiro Crew restarted before 4 work items started \(/u)
      expect(text).not.toMatch(/work_dispatch|retry_unbound|=|\{\{/)
    }
  })

  it('words the count and the reason in Japanese', async () => {
    await i18next.changeLanguage('ja')
    const text = resolveGatewayNotice(row({ count: 3, reason: 'denied' }), [], 0)?.text ?? ''
    expect(text).toContain('3')
    expect(text).toContain('クルーボード')
    expect(text).not.toMatch(/restarted|work item|Crew board|denies/)
  })
})
