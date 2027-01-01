/**
 * Contract for the dashboard's transcript row set.
 *
 * The registry's own defaults are store-free and therefore draw a REDUCED
 * transcript — a static pill for a tool call, and nothing at all for a thinking
 * trace, a sent file, an auto-nudge turn, a workflow or sub-agent launch or a
 * workflow completion. This module supplies the
 * store-connected set, so what is pinned here is that every one of those rows
 * resolves to an entry that actually DRAWS something, and that the narrow
 * entries win over the broad ones they refine.
 *
 * The ordering assertions are the load-bearing ones. `mergeRenderers`
 * guarantees that a shape-matched default (a stop event, a sub-agent
 * completion) outranks anything keyed only by role. This module still REPLACES
 * the sub-agent completion, so for that row the guarantee is carried by this
 * module's own array order instead, and reordering the returned array can
 * silently let a role claim swallow it. The stop event is no longer overridden
 * — the default entry draws the same StopEventCard — so it keeps the merge's
 * own guarantee. Both are pinned below.
 */
import { describe, it, expect, vi } from 'vitest'
import { cleanup, render as renderDom, screen } from '@testing-library/react'
import { readFileSync, readdirSync } from 'node:fs'
import { join } from 'node:path'
import type { ReactElement } from 'react'
import type { ChatMessage } from '../types'
import { mergeRenderers, resolveRenderer, type MessageRenderContext } from '../app-sdk/messageRenderers'
import { appAgentRefusalIsNewest, authRequiredIsNewest, contextOverflowIsNewest, createTranscriptRenderers, featureRequestRefusalIsNewest, newestErrorOwnsRecovery, sessionStartRepeatIsNewest } from '../pages/chat/transcriptRenderers'
import { ErrorCard } from '../pages/chat/ErrorCard'
import NoticeCard from '../pages/chat/NoticeCard'
import { i18nT } from '../i18n/t'
import type { KasLoginStatus } from '../api/client'
import { signedInNow } from '../pages/developer/kiroSignInState'
import { FEATURE_REQUEST_FORM_URL, FEATURE_REQUEST_ROW_META_KEY } from '../prompts/featureRequest'
import { isWorkflowRunTool } from '../pages/chat/WorkflowRunCard'
import { isSpawnRunTool } from '../pages/chat/SubagentRunCard'
import { isWorkflowCompletionMessage } from '../lib/workflowCompletion'
import { isSubagentCompletionMessage } from '../lib/subagentCompletion'
import { parseRecoveryMessage } from '../pages/chat/RecoveryCard'
import CrewmateMessage from '../pages/chat/CrewmateMessage'
import { CARD_ROLE } from '../cards/ConversationCard'

// The app loads the error card on first use (lazyErrorCard.tsx); these specs read the loaded card.
vi.mock('../pages/chat/lazyErrorCard', async () => ({ ErrorCard: (await import('../pages/chat/ErrorCard')).ErrorCard }))

const msg = (role: string, over: Partial<ChatMessage> = {}): ChatMessage =>
  ({ role, content: '', cls: '', ...over }) as ChatMessage

/** The registry a split-view pane actually renders through. */
const registry = (opts: Parameters<typeof createTranscriptRenderers>[0] = { slot: 's1' }) =>
  mergeRenderers(createTranscriptRenderers(opts))

const idFor = (m: ChatMessage, opts?: Parameters<typeof createTranscriptRenderers>[0]) =>
  resolveRenderer(m, registry(opts))?.id

/** Identity `row`/`wrapper` so a render returns the card element itself. */
const ctx = (over: Partial<MessageRenderContext> = {}): MessageRenderContext => ({
  index: 0,
  messages: [],
  running: false,
  key: 'k0',
  hideCardOwnedOAuth: false,
  autoDeniedIds: new Set<string>(),
  wrapper: (children) => children,
  row: (children) => children,
  ...over,
})

function render(m: ChatMessage, opts?: Parameters<typeof createTranscriptRenderers>[0], over?: Partial<MessageRenderContext>) {
  const entry = resolveRenderer(m, registry(opts))
  return entry?.render(m, ctx(over))
}

// Fixtures for the two launch rows, checked against the SHARED predicates the
// grouping logic uses — a fixture that stopped matching would otherwise make
// the ordering assertions below pass for the wrong reason.
const workflowLaunch = msg('tool', {
  content: '🔧 workflow_run',
  meta: { output: 'Started workflow run `wf_abc123`' },
})
const subagentLaunch = msg('tool', {
  content: '🔧 spawn_run',
  meta: { output: 'Spawned 2 subagent(s).\n  1a2b3c4d (kirocrew): read specs\n  5e6f7a8b (kirocrew): read code' },
})

describe('fixtures match the shared launch predicates', () => {
  it('is a workflow launch and a spawn launch respectively', () => {
    expect(isWorkflowRunTool(workflowLaunch)).toBe(true)
    expect(isSpawnRunTool(subagentLaunch)).toBe(true)
  })
})

describe('rows the default registry leaves undrawn', () => {
  it('draws a thinking trace, a sent file and an auto-nudge turn', () => {
    expect(idFor(msg('thinking', { content: 'weighing options' }))).toBe('thinking_block')
    expect(idFor(msg('nudge', { content: '[cycle 3]' }))).toBe('nudge')
    expect(idFor(msg('file', { content: '{"filename":"a.png"}' }))).toBe('file')
  })

  it('actually renders them, rather than resolving to an entry that draws nothing', () => {
    expect(render(msg('thinking', { content: 'weighing options' }))).toBeTruthy()
    expect(render(msg('nudge', { content: '[cycle 3]' }))).toBeTruthy()
    expect(render(msg('file', { content: '{"filename":"a.png"}' }))).toBeTruthy()
  })

  it('draws nothing for a thinking row with no content, matching the single-chat surface', () => {
    expect(render(msg('thinking', { content: '' }))).toBeNull()
  })

  it('survives a file row whose payload is not JSON', () => {
    expect(render(msg('file', { content: 'not json' }))).toBeNull()
  })
})

describe('narrow rows win over the broad row they refine', () => {
  it('routes the two tool launches to their cards, not the generic tool line', () => {
    expect(idFor(workflowLaunch)).toBe('workflow_run_tool')
    expect(idFor(subagentLaunch)).toBe('subagent_run_tool')
    expect(idFor(msg('tool', { content: '🔧 grep' }))).toBe('tool')
  })

  it('routes a recovery inject to its card and leaves a cron inject alone', () => {
    const recovery = msg('inject', { content: '[Stalled turn — automatic recovery]\nplease continue' })
    // Guard the fixture: a parse miss would make this pass as a plain inject.
    expect(parseRecoveryMessage(recovery.content)).not.toBeNull()
    expect(idFor(recovery)).toBe('recovery_inject')
    expect(idFor(msg('inject', { content: 'ordinary injection' }))).toBe('inject')
  })

  it('routes a gateway-stamped inject to the card and leaves speech-bearing ones alone', () => {
    const synthesis = msg('inject', {
      content: '[SYSTEM] Sub-agent synthesis: produce the consolidated write-up.',
      meta: { injectKind: 'synthesis' },
    })
    expect(idFor(synthesis)).toBe('recovery_inject')

    // A cron row's scheduled output is the user's own and owns a labelled bubble.
    expect(idFor(msg('inject', {
      content: 'nightly report: nothing regressed',
      meta: { injectKind: 'cron', cronLabel: 'nightly' },
    }))).toBe('inject')

    // build_recovery_requeue replays the user's ORIGINAL message verbatim when the
    // turn emitted nothing. That is speech and must never fold into a note.
    expect(idFor(msg('inject', {
      content: 'run the backend gates on the changed modules',
      meta: { injectKind: 'user_replay' },
    }))).toBe('inject')

    // A re-routed automation refusal is model-only machinery: the notice bar
    // already shows the person the same text, so the Sessions page suppresses
    // the inject row (renders nothing) rather than drawing a duplicate.
    expect(idFor(msg('inject', {
      content: '[Automation notice] ⚠️ Automation loop NOT updated — it kept its previous instruction.',
      meta: { injectKind: 'automation_notice' },
    }))).toBe('automation_notice_inject')
  })

  it('routes a workflow completion to its card and leaves a plain reply alone', () => {
    const completion = msg('assistant', {
      content: '[Workflow completion event]\nWorkflow `demo` (wf_abc123) → **finished**\nResult: ok\n',
    })
    expect(isWorkflowCompletionMessage(completion)).toBe(true)
    expect(idFor(completion)).toBe('workflow_completion')
    expect(idFor(msg('assistant', { content: 'hello' }))).toBe('assistant')
  })
})

describe('the tool row keeps the deny-sibling guard', () => {
  it('draws only the visible 🔧 message; the completion sibling resolves to a row that draws nothing', () => {
    // The hidden 🚫 / ✅ sibling shares the role and is read for the auto-denied
    // flag -- drawing it would double the row. It is CLAIMED (by
    // `tool_completion`) rather than left unclaimed, so no surface's
    // unclaimed-role fallback can print it.
    expect(idFor(msg('tool', { content: '🚫 denied by policy' }))).toBe('tool_completion')
    expect(idFor(msg('tool', { content: 'plain text' }))).toBe('tool_completion')
    const entry = resolveRenderer(msg('tool', { content: '✅ done' }), registry())!
    expect(entry.render(msg('tool', { content: '✅ done' }), ctx())).toBeNull()
  })

  it('does not treat a launch-shaped output as a launch without the 🔧 prefix', () => {
    const denied = msg('tool', { content: '🚫 denied', meta: { output: 'Started workflow run `wf_abc123`' } })
    expect(idFor(denied)).toBe('tool_completion')
  })
})

describe('shape still beats role after the defaults are replaced', () => {
  it('draws a stop event as a stop event whatever role carries it', () => {
    expect(idFor(msg('assistant', { kind: 'stop_event' }))).toBe('stop_event')
    expect(idFor(msg('notice', { meta: { kind: 'stop_event' } }))).toBe('stop_event')
    // The regression this guards: `nudge`, `error` and `file` are claimed by
    // this module BY ROLE, and a stop event can travel on any of them.
    expect(idFor(msg('nudge', { kind: 'stop_event' }))).toBe('stop_event')
    expect(idFor(msg('error', { kind: 'stop_event' }))).toBe('stop_event')
  })

  it('leaves the stop row to the SDK default instead of keeping a second copy', () => {
    // The default entry already draws StopEventCard, so a host copy would only
    // be a second place for the same card to be wired — the drift this pins
    // shut. Resolution above proves the row still reaches the card.
    expect(createTranscriptRenderers({ slot: 's1' }).some(r => r.id === 'stop_event')).toBe(false)
  })

  it('keeps the sub-agent completion card ahead of the role rows', () => {
    const completion = msg('subagent', {
      content: '[Subagent completion event]\nAgent `1a2b3c4d` (kirocrew) ✅ completed\nTask: read specs\n',
    })
    expect(isSubagentCompletionMessage(completion)).toBe(true)
    expect(idFor(completion)).toBe('subagent_completion')
  })
})

describe('the error row offers Continue only where the single-chat surface does', () => {
  const errs = [msg('error', { content: 'first' }), msg('assistant', { content: 'x' }), msg('error', { content: 'last' })]
  const recoverable = { slot: 's1', continuable: true, interrupted: true, onContinue: () => undefined }

  it('renders a restored-answer notice as a warn NoticeCard, not a red error', () => {
    // The row the restore sites append: role 'notice' with NoticeCard's warn glyph.
    const notice = msg('notice', {
      content: '\u26A0\uFE0F ' + i18nT('components.pendingQuestionCard.answer_restored'),
      cls: '',
    })
    expect(idFor(notice)).toBe('notice')
    const el = render(notice, { slot: 's1' }, { messages: [notice] }) as ReactElement
    expect(el.type).toBe(NoticeCard)
    expect(el.type).not.toBe(ErrorCard)
    expect(el.props.content).toContain(i18nT('components.pendingQuestionCard.answer_restored'))
  })

  it('offers it on the last error only', () => {
    const last = render(errs[2], recoverable, { index: 2, messages: errs }) as ReactElement
    const first = render(errs[0], recoverable, { index: 0, messages: errs }) as ReactElement
    expect(last.props.onContinue).toBeTypeOf('function')
    expect(first.props.onContinue).toBeUndefined()
  })

  it('withholds it when the turn was not interrupted', () => {
    const el = render(errs[2], { ...recoverable, interrupted: false }, { index: 2, messages: errs }) as ReactElement
    expect(el.props.onContinue).toBeUndefined()
  })

  it('withholds it on a surface that cannot continue a turn', () => {
    const el = render(errs[2], { slot: 's1' }, { index: 2, messages: errs }) as ReactElement
    expect(el.props.onContinue).toBeUndefined()
  })
})

describe('a signed-out row offers Resume once the Kiro sign-in works again (#34690)', () => {
  const signedOut = msg('error', { content: 'Not signed in to Kiro.', meta: { kind: 'auth_required', notice: 'kas_signed_out' } })
  const rows = [msg('user', { content: 'What can you do for me today?' }), signedOut]
  const opts = { slot: 's1', continuable: true, interrupted: true, onContinue: () => undefined, onOpenSignIn: () => undefined }

  it('adds Resume beside the kept sign-in button, worded for it, only while signed in', () => {
    const out = render(signedOut, opts, { index: 1, messages: rows }) as ReactElement
    expect(out.props.onOpenSignIn).toBeTypeOf('function')
    expect(out.props.onContinue).toBeUndefined()
    expect(out.props.signInWorks).toBe(false)

    const back = render(signedOut, { ...opts, kiroSignedIn: true }, { index: 1, messages: rows }) as ReactElement
    expect(back.props.onContinue).toBe(opts.onContinue)
    expect(back.props.onOpenSignIn).toBe(opts.onOpenSignIn)
    expect(back.props.signInWorks).toBe(true)
    expect(back.props.resumeContent).toBe(i18nT('pages.chat.errorCard.retry_kas_signed_in'))

    const later = [...rows, msg('user', { content: 'And another thing.' })]
    const passed = render(signedOut, { ...opts, kiroSignedIn: true }, { index: 1, messages: later }) as ReactElement
    expect(passed.props.onContinue).toBeUndefined()
    expect(passed.props.signInWorks).toBe(false)
  })

  it('reads an expired token as not signed in, even one a stored refresh token keeps usable', () => {
    const live: KasLoginStatus = {
      authenticated: true, provider: 'Google', identity: 'social', transport: 'device',
      expires_at: '2099-01-01T00:00:00Z', expired: false, has_refresh_token: true, refresh_rejected: false, usable: true,
    }
    expect(signedInNow(live)).toBe(true)
    expect(signedInNow({ ...live, expires_at: '2000-01-01T00:00:00Z', expired: true })).toBe(false)
    expect(signedInNow({ ...live, refresh_rejected: true })).toBe(false)
  })

  it('shows a failed sign-in check on the row where no sign-in button or app notice reports it', () => {
    const failed = new Error('token_store_failed: could not read the stored sign-in')
    const frame = { ...opts, onOpenSignIn: undefined, kiroSignInCheckError: failed }
    const el = render(signedOut, frame, { index: 1, messages: rows }) as ReactElement
    expect(el.props.onContinue).toBeUndefined()
    renderDom(el)
    const notice = screen.getByTestId('error-card-sign-in-check-failed')
    expect(notice).toHaveTextContent(i18nT('components.kasLogin.sign_in_status_unavailable'))
    expect(notice).toHaveTextContent(failed.message)
    expect(notice).not.toHaveTextContent(i18nT('components.askAgent.ask_the_agent'))
    cleanup()
  })

  it("keeps the sign-in card on a row whose fix is kiro-cli's login, which Kiro's sign-in cannot clear", () => {
    const launcher = msg('error', {
      content: "KAS runs through kiro-cli's launcher. Run `kiro-cli login` in your terminal, then send your message again.",
      meta: { kind: 'auth_required' },
    })
    const el = render(launcher, { ...opts, kiroSignedIn: true }, { index: 1, messages: [rows[0], launcher] }) as ReactElement
    expect(el.props.onContinue).toBeUndefined()
    expect(el.props.onOpenSignIn).toBeTypeOf('function')
  })

  it("withholds Resume on the relay's kiro_cli_sign_in row, which keeps the kas_signed_out notice", () => {
    const relay = msg('error', { content: 'Not signed in to Kiro.', meta: { kind: 'kiro_cli_sign_in', crew_sign_in: true, notice: 'kas_signed_out' } })
    const el = render(relay, { ...opts, kiroSignedIn: true }, { index: 1, messages: [rows[0], relay] }) as ReactElement
    expect(el.props.onContinue).toBeUndefined()
    expect(el.props.signInWorks).toBe(false)
  })
})

describe('a usage-limit error row that refuses the seeded feature-request turn offers the issue form (#13342)', () => {
  const limitRow = msg('error', {
    content: '❌ The monthly usage limit has been reached. Retrying will not help until the limit resets.',
    meta: { kind: 'usage_limit' },
  })
  // The row the pill's flow seeded and sent. The flow stamps the marker on the
  // send's `meta` beside its `sendId`; the gateway persists a send's `meta`
  // verbatim on the user row and echoes it, so the row reads the same before
  // and after a reload and in a second tab -- the host passes nothing.
  const seedRow = msg('user', { content: 'I’d like to request a feature!', meta: { sendId: 's-fr-seed', mid: 'u-1', [FEATURE_REQUEST_ROW_META_KEY]: true } })
  const rows = [seedRow, limitRow]
  const recoverable = { slot: 's1', continuable: true, interrupted: true, onContinue: () => undefined }

  it('hands the card the form route and withholds Continue, which would replay the rejection', () => {
    const el = render(limitRow, recoverable, { index: 1, messages: rows }) as ReactElement
    expect(el.props.featureRequestFormUrl).toBe(FEATURE_REQUEST_FORM_URL)
    expect(el.props.onContinue).toBeUndefined()
  })

  it('reads the kind from the rebuilt carrier too', () => {
    const rebuilt = msg('error', { content: limitRow.content, kind: 'usage_limit' })
    const el = render(rebuilt, { slot: 's1' }, { index: 1, messages: [seedRow, rebuilt] }) as ReactElement
    expect(el.props.featureRequestFormUrl).toBe(FEATURE_REQUEST_FORM_URL)
  })

  it('still claims the refusal across the rows a turn writes between the seed and the error', () => {
    // Tool activity, an inject, a permission card: none of them is a message the
    // user composed, so the seed is still the nearest user row above the error.
    const between = [msg('tool_call', { content: 'read_file' }), msg('permission', { content: 'run x?' }), msg('inject', { content: 'continue' })]
    const messages = [seedRow, ...between, limitRow]
    const el = render(limitRow, recoverable, { index: messages.length - 1, messages }) as ReactElement
    expect(el.props.featureRequestFormUrl).toBe(FEATURE_REQUEST_FORM_URL)
  })

  it('offers nothing on the same row when the user row above carries no marker (not the pill’s turn)', () => {
    const typed = msg('user', { content: 'I’d like to request a feature!', meta: { sendId: 's-typed', mid: 'u-1' } })
    const el = render(limitRow, recoverable, { index: 1, messages: [typed, limitRow] }) as ReactElement
    expect(el.props.featureRequestFormUrl).toBeUndefined()
    // Today's behaviour, untouched: the newest error row of an interrupted turn still resumes.
    expect(el.props.onContinue).toBeTypeOf('function')
  })

  it('reads the marker only as the literal `true`: a truthy look-alike is not a claim', () => {
    // The key is client-stamped, so a shape check is the whole gate: a string
    // or an object under the key is not the flow's stamp.
    for (const value of ['true', 1, {}, 'feature-request']) {
      const odd = msg('user', { content: 'x', meta: { sendId: 's-odd', [FEATURE_REQUEST_ROW_META_KEY]: value } })
      const el = render(limitRow, recoverable, { index: 1, messages: [odd, limitRow] }) as ReactElement
      expect(el.props.featureRequestFormUrl).toBeUndefined()
    }
  })

  // ONE table for the boundary both scans walk, over the transcript's own
  // row-kind vocabulary rather than a role list: a row that OPENS a turn stops
  // the scan (the limit below it is THAT turn's, so the form would misdescribe
  // it and Resume is the retry that helps), and a row appended INTO the seeded
  // turn is walked past (the limit is still the request's own refusal, so the
  // form stays and Resume -- a retry that replays the rejection -- stays
  // withheld). Openers are `TURN_OPENER_ROLES` (typed row, auto-nudge cycle,
  // drained sub-agent completion) plus the inject kinds `INJECT_KIND_OPENS_TURN`
  // classifies as a prompt of their own: a cron notification is an unrelated
  // prompt with its own reply, a synthesis row leads the turn that folds a
  // fan-out. Continuations: a steer (a `user` row with `meta.steer`, persisted by
  // chat_delivery.py and appended optimistically by ChatPage `steer()` -- a
  // role-only scan stops at it and loses the form), a stall `recovery`, and a
  // `user_replay` (build_recovery_requeue re-queues the SAME request verbatim
  // when a turn emitted nothing -- an opener here would hand Resume back on the
  // runtime's own retry of the request). An inject row with no stamped kind is
  // passive: a /note rides the next turn's context, the policy-block notice and
  // the hook-halt marker are display-only rows that dispatch nothing.
  const OPENS = 'opens a turn, so a limit below it gets Resume back and no form'
  const CONTINUES = 'continues the seeded turn, so a limit below it keeps the form and Resume stays withheld'
  it.each<[string, typeof OPENS | typeof CONTINUES, ChatMessage]>([
    ['a typed user row', OPENS, msg('user', { content: 'now refactor the parser', meta: { sendId: 's-typed', mid: 'u-2' } })],
    ['an auto-nudge cycle', OPENS, msg('nudge', { content: '[auto-nudge cycle 3] check the PR' })],
    ['a drained sub-agent completion', OPENS, msg('subagent', { content: '[Subagent completion event]\nagent 1a2b3c4d finished' })],
    ['a cron notification (inject, injectKind cron)', OPENS, msg('inject', { content: '[Cron notification from "nightly"]\nSweep.\n[End of cron notification]', meta: { injectKind: 'cron', cronLabel: 'nightly' } })],
    ['a fan-out synthesis (inject, injectKind synthesis)', OPENS, msg('inject', { content: '[SYSTEM] Sub-agent synthesis: produce the consolidated write-up.', meta: { injectKind: 'synthesis' } })],
    ['a steer the user injected (user row, meta.steer)', CONTINUES, msg('user', { content: 'also mention dark mode', meta: { steer: true, steerState: 'consumed', sendId: 's-steer' } })],
    ['the optimistic steer bubble before its echo', CONTINUES, msg('user', { content: 'also mention dark mode', meta: { steer: true, optimistic: true, sendId: 's-steer' } })],
    ['a stall continuation (inject, injectKind recovery)', CONTINUES, msg('inject', { content: '[Interrupted turn — automatic recovery]\ncontinue from the last committed step', meta: { injectKind: 'recovery' } })],
    ['the runtime replaying the request verbatim (inject, injectKind user_replay)', CONTINUES, msg('inject', { content: 'I’d like to request a feature!', meta: { injectKind: 'user_replay' } })],
    ['a /note from another session (inject, meta.noteSession)', CONTINUES, msg('inject', { content: 'fyi: main moved', cls: 'reconcile-note', meta: { noteSession: 'chat-2' } })],
    ['the display-only policy-block notice (inject, no stamped kind)', CONTINUES, msg('inject', { content: 'a safety policy blocked the call\nthe reason was steered to the agent' })],
  ])('%s %s', (_label, verdict, row) => {
    const opens = verdict === OPENS
    // The row lands after the seeded turn's activity; the limit lands below it.
    const messages = [seedRow, msg('tool_call', { content: 'read_file' }), row, limitRow]
    const el = render(limitRow, recoverable, { index: 3, messages }) as ReactElement
    expect(el.props.featureRequestFormUrl).toBe(opens ? undefined : FEATURE_REQUEST_FORM_URL)
    if (opens) expect(el.props.onContinue).toBeTypeOf('function')
    else expect(el.props.onContinue).toBeUndefined()
    // The composer reads the same boundary, so the screen never argues with itself.
    expect(featureRequestRefusalIsNewest(messages)).toBe(!opens)
    // A continuation never rescues a limit in a LATER typed turn: the scan stops
    // at that turn's own opener first.
    if (!opens) {
      const typed = msg('user', { content: 'now refactor the parser', meta: { sendId: 's-typed', mid: 'u-2' } })
      const later = [seedRow, msg('assistant', { content: 'Filed as #13342.' }), typed, row, limitRow]
      const el2 = render(limitRow, recoverable, { index: 4, messages: later }) as ReactElement
      expect(el2.props.featureRequestFormUrl).toBeUndefined()
    }
  })

  it('offers nothing when the marked row is not in the window (paged out): evidence, never the slot alone', () => {
    const el = render(limitRow, recoverable, { index: 0, messages: [limitRow] }) as ReactElement
    expect(el.props.featureRequestFormUrl).toBeUndefined()
  })

  it('offers nothing on an ordinary failure in the feature-request slot (#4198 shapes keep their rows)', () => {
    // A refused send has no structural kind: the send never went out, so a
    // retry CAN help, and the fallback would misdescribe it as a capacity problem.
    const refused = msg('error', { content: 'Message could not be sent: slot agent mismatch' })
    const el = render(refused, recoverable, { index: 1, messages: [seedRow, refused] }) as ReactElement
    expect(el.props.featureRequestFormUrl).toBeUndefined()
    expect(el.props.onContinue).toBeTypeOf('function')
  })

  describe('featureRequestRefusalIsNewest — the composer stands down with the card', () => {
    it('is true when the seeded turn’s refusal is the newest row', () => {
      expect(featureRequestRefusalIsNewest(rows)).toBe(true)
    })
    it('is false once a later user or assistant row follows the refusal', () => {
      expect(featureRequestRefusalIsNewest([...rows, msg('user', { content: 'ok, plain text then', meta: { sendId: 's-typed' } })])).toBe(false)
    })
    it('is false for a limit hit in a later, user-composed turn', () => {
      const later = msg('user', { content: 'now refactor the parser', meta: { sendId: 's-typed' } })
      expect(featureRequestRefusalIsNewest([seedRow, later, limitRow])).toBe(false)
    })
    it('is false once any turn opener follows the refusal -- a typed row, a nudge, a cron notification, a synthesis -- and stays true past a passive note', () => {
      // Same boundary as the card's scan, walked forward: a later turn has begun
      // either way and the composer's Resume is that turn's. A /note dispatches
      // nothing, so the refusal is still the newest turn's terminal row.
      const openers = [
        msg('user', { content: 'ok, plain text then', meta: { sendId: 's-typed' } }),
        msg('nudge', { content: '[auto-nudge cycle 3] check the PR' }),
        msg('inject', { content: '[Cron notification from "nightly"]\nSweep.\n[End of cron notification]', meta: { injectKind: 'cron', cronLabel: 'nightly' } }),
        msg('inject', { content: '[SYSTEM] Sub-agent synthesis: produce the consolidated write-up.', meta: { injectKind: 'synthesis' } }),
      ]
      for (const opener of openers) expect(featureRequestRefusalIsNewest([...rows, opener]), opener.role + ':' + String(opener.meta?.injectKind ?? '')).toBe(false)
      expect(featureRequestRefusalIsNewest([...rows, msg('inject', { content: 'fyi: main moved', cls: 'reconcile-note', meta: { noteSession: 'chat-2' } })])).toBe(true)
    })
    it('stays true across a steer injected into the seeded turn: the composer must not urge a Resume that replays the rejection', () => {
      const steer = msg('user', { content: 'also mention dark mode', meta: { steer: true, sendId: 's-steer' } })
      expect(featureRequestRefusalIsNewest([seedRow, steer, limitRow])).toBe(true)
    })
    it('is false for a #4198 refused-send row and for a transcript with no error row', () => {
      expect(featureRequestRefusalIsNewest([seedRow, msg('error', { content: 'Message could not be sent: x' })])).toBe(false)
      expect(featureRequestRefusalIsNewest([seedRow])).toBe(false)
    })
  })
})

describe('a missing kiro-cli under the seeded feature-request turn offers the issue form too', () => {
  // "Request a Feature" is an agent turn, so a host with no kiro-cli refuses it
  // at session start. The backend tags that refusal `kiro_cli_missing`, and the
  // row offers the same form the usage-limit refusal does.
  const seedRow = msg('user', { content: 'I’d like to request a feature!', meta: { sendId: 's-fr-seed', mid: 'u-1', [FEATURE_REQUEST_ROW_META_KEY]: true } })
  const missingRow = msg('error', {
    content: '❌ kiro-cli not found (searched 3 directories: /a, /b, /c). Install it from https://kiro.dev/cli/, or point KIROCREW_KIRO_BIN at the binary.',
    meta: { kind: 'kiro_cli_missing' },
  })
  const rows = [seedRow, missingRow]
  const recoverable = { slot: 's1', continuable: true, interrupted: true, onContinue: () => undefined }

  it('hands the card the form route with the kiro-cli copy and withholds Continue', () => {
    const el = render(missingRow, recoverable, { index: 1, messages: rows }) as ReactElement
    expect(el.props.featureRequestFormUrl).toBe(FEATURE_REQUEST_FORM_URL)
    expect(el.props.kiroCliMissing).toBe(true)
    expect(el.props.onContinue).toBeUndefined()
    expect(featureRequestRefusalIsNewest(rows)).toBe(true)
    expect(newestErrorOwnsRecovery(rows)).toBe(true)
  })

  it('reads the kind from the rebuilt carrier too', () => {
    const rebuilt = msg('error', { content: missingRow.content, kind: 'kiro_cli_missing' })
    const el = render(rebuilt, { slot: 's1' }, { index: 1, messages: [seedRow, rebuilt] }) as ReactElement
    expect(el.props.featureRequestFormUrl).toBe(FEATURE_REQUEST_FORM_URL)
  })

  it('keeps the usage-limit copy on a usage-limit row', () => {
    const limitRow = msg('error', { content: '❌ The monthly usage limit has been reached.', meta: { kind: 'usage_limit' } })
    const el = render(limitRow, recoverable, { index: 1, messages: [seedRow, limitRow] }) as ReactElement
    expect(el.props.featureRequestFormUrl).toBe(FEATURE_REQUEST_FORM_URL)
    expect(el.props.kiroCliMissing).toBe(false)
  })

  it('leaves the row of an ordinary chat alone: no form, Resume kept', () => {
    const typed = msg('user', { content: 'hello', meta: { sendId: 's-typed', mid: 'u-1' } })
    const el = render(missingRow, recoverable, { index: 1, messages: [typed, missingRow] }) as ReactElement
    expect(el.props.featureRequestFormUrl).toBeUndefined()
    expect(el.props.kiroCliMissing).toBeUndefined()
    expect(el.props.onContinue).toBeTypeOf('function')
    expect(newestErrorOwnsRecovery([typed, missingRow])).toBe(false)
  })
})

describe('a session start that failed twice in a row swaps Resume for the restart remedy', () => {
  const TIMEOUT = 'Request session/new timed out after 90s (4/4 session-injected MCP server(s) reported)'
  const failed = () => msg('error', { content: TIMEOUT, meta: { kind: 'session_start_failed' } })
  // The `inject` row a Resume press lands as (the RecoveryCard row).
  const resumed = () => msg('inject', { content: '[Continue — requested by the user] …', meta: { injectKind: 'recovery' } })
  const recoverable = { slot: 's1', continuable: true, interrupted: true, onContinue: () => undefined }

  it('keeps the first failure exactly as today: Resume offered, no restart hint', () => {
    const rows = [msg('user', { content: 'hi' }), failed()]
    const el = render(rows[1], recoverable, { index: 1, messages: rows }) as ReactElement
    expect(el.props.onContinue).toBeTypeOf('function')
    expect(el.props.sessionStartRepeat).toBe(false)
  })

  it('withholds Resume on the second consecutive failure and flags the row for the restart hint', () => {
    const rows = [msg('user', { content: 'hi' }), failed(), resumed(), failed()]
    const el = render(rows[3], recoverable, { index: 3, messages: rows }) as ReactElement
    expect(el.props.onContinue).toBeUndefined()
    expect(el.props.sessionStartRepeat).toBe(true)
  })

  it('leaves the OLDER failure row as settled prose (no hint, no Resume)', () => {
    const rows = [msg('user', { content: 'hi' }), failed(), resumed(), failed()]
    const el = render(rows[1], recoverable, { index: 1, messages: rows }) as ReactElement
    expect(el.props.onContinue).toBeUndefined()
    expect(el.props.sessionStartRepeat).toBe(false)
  })

  it('a typed retry starts the count over, so one failure after it gets Resume back', () => {
    const rows = [msg('user', { content: 'hi' }), failed(), resumed(), failed(), msg('user', { content: 'again' }), failed()]
    const el = render(rows[5], recoverable, { index: 5, messages: rows }) as ReactElement
    expect(el.props.onContinue).toBeTypeOf('function')
    expect(el.props.sessionStartRepeat).toBe(false)
  })

  it('an untagged timeout row is never counted -- the kind decides, not the prose', () => {
    const untagged = () => msg('error', { content: TIMEOUT })
    const rows = [msg('user', { content: 'hi' }), untagged(), resumed(), untagged()]
    const el = render(rows[3], recoverable, { index: 3, messages: rows }) as ReactElement
    expect(el.props.onContinue).toBeTypeOf('function')
    expect(el.props.sessionStartRepeat).toBe(false)
  })

  it('reads the kind from the rebuilt carrier too', () => {
    const rebuilt = () => msg('error', { content: TIMEOUT, kind: 'session_start_failed' })
    const rows = [msg('user', { content: 'hi' }), rebuilt(), resumed(), rebuilt()]
    const el = render(rows[3], recoverable, { index: 3, messages: rows }) as ReactElement
    expect(el.props.sessionStartRepeat).toBe(true)
    expect(el.props.onContinue).toBeUndefined()
  })

  it('hands the restart action to the repeat row only (#13791)', () => {
    const onRestartGateway = () => Promise.resolve()
    const opts = { ...recoverable, onRestartGateway }
    const rows = [msg('user', { content: 'hi' }), failed(), resumed(), failed()]
    const repeat = render(rows[3], opts, { index: 3, messages: rows }) as ReactElement
    expect(repeat.props.onRestartGateway).toBe(onRestartGateway)
    // The older row is settled, and a single failure still has Resume: neither
    // may offer a restart that stops every running chat.
    const older = render(rows[1], opts, { index: 1, messages: rows }) as ReactElement
    expect(older.props.onRestartGateway).toBeUndefined()
    const first = [msg('user', { content: 'hi' }), failed()]
    const single = render(first[1], opts, { index: 1, messages: first }) as ReactElement
    expect(single.props.onRestartGateway).toBeUndefined()
  })


  it('hands the restart action to the newest install_removed row only when a restart can run', () => {
    const onRestartGateway = () => Promise.resolve()
    const opts = { ...recoverable, onRestartGateway }
    const removed = (restart: number) =>
      msg('error', { content: 'x', meta: { notice: 'install_removed', notice_args: { restart } } })
    const can = [msg('user', { content: 'hi' }), removed(1)]
    const card = render(can[1], opts, { index: 1, messages: can }) as ReactElement
    expect(card.props.onRestartGateway).toBe(onRestartGateway)
    expect(card.props.installRemovedRestart).toBe(true)
    const cannot = [msg('user', { content: 'hi' }), removed(0)]
    const quit = render(cannot[1], opts, { index: 1, messages: cannot }) as ReactElement
    expect(quit.props.onRestartGateway).toBeUndefined()
    expect(quit.props.installRemovedRestart).toBe(false)
    // A second send after the first refusal: the newest of the two carries it.
    const again = [msg('user', { content: 'hi' }), removed(1), msg('user', { content: 'hi' }), removed(1)]
    const second = render(again[3], opts, { index: 3, messages: again }) as ReactElement
    expect(second.props.installRemovedRestart).toBe(true)
    expect(second.props.onRestartGateway).toBe(onRestartGateway)
    const settled = [msg('user', { content: 'hi' }), removed(1), msg('assistant', { content: 'ok' })]
    const older = render(settled[1], opts, { index: 1, messages: settled }) as ReactElement
    expect(older.props.onRestartGateway).toBeUndefined()
  })

  describe('sessionStartRepeatIsNewest — the composer stands down with the card', () => {
    it('is true exactly when the newest card withholds Resume', () => {
      expect(sessionStartRepeatIsNewest([msg('user', { content: 'hi' }), failed()])).toBe(false)
      expect(sessionStartRepeatIsNewest([msg('user', { content: 'hi' }), failed(), resumed(), failed()])).toBe(true)
    })

    it('is false once a later turn opens or the assistant answers', () => {
      const base = [msg('user', { content: 'hi' }), failed(), resumed(), failed()]
      expect(sessionStartRepeatIsNewest([...base, msg('user', { content: 'again' })])).toBe(false)
      expect(sessionStartRepeatIsNewest([...base, msg('assistant', { content: 'ok' })])).toBe(false)
      expect(sessionStartRepeatIsNewest([...base, msg('inject', { content: 'cron', meta: { injectKind: 'cron' } })])).toBe(false)
    })

    it('never fires on an untagged timeout row', () => {
      const untagged = () => msg('error', { content: TIMEOUT })
      expect(sessionStartRepeatIsNewest([msg('user', { content: 'hi' }), untagged(), resumed(), untagged()])).toBe(false)
    })
  })
})

describe('a run of identical failures draws as one card (#38910)', () => {
  const notReady = (ts: string) => msg('error', {
    content: 'The agent could not start because its built-in tools were not ready in time.',
    ts,
    meta: { notice: 'tools_not_ready' },
  })
  // The `inject` row a Resume press lands as (the RecoveryCard row).
  const resumed = () => msg('inject', { content: '[Continue — requested by the user]\nplease carry on', meta: { injectKind: 'recovery' } })
  // A red notice row too, so only its `kind` keeps two of them apart.
  const denied = (ts: string) => msg('error', { content: 'Access denied. Please check your authentication.', ts, meta: { kind: 'auth_required', notice: 'kas_signed_out' } })
  const recoverable = { slot: 's1', continuable: true, interrupted: true, onContinue: () => undefined }
  const drawn = (rows: ChatMessage[]) => rows.map((m, i) => render(m, recoverable, { index: i, messages: rows }))

  it('draws nine Resume-separated failures as one card on the first row, which offers Resume', () => {
    const rows: ChatMessage[] = [msg('user', { content: 'hi' })]
    for (let i = 0; i < 9; i++) {
      if (i > 0) rows.push(resumed())
      rows.push(notReady(`2026-11-18T20:5${i}:00Z`))
    }
    const out = drawn(rows)
    const card = out[1] as ReactElement
    expect(card.type).toBe(ErrorCard)
    expect(card.props.attempts).toEqual(rows.filter(m => m.role === 'error'))
    expect(card.props.onContinue).toBeTypeOf('function')
    // Every later failure, and every Resume press between two of them, draws nothing.
    expect(out.slice(2).every(o => o === null)).toBe(true)
  })

  it('keeps a different failure as its own card, which ends the run on each side of it', () => {
    const rows = [
      msg('user', { content: 'hi' }),
      notReady('2026-11-18T20:50:00Z'), resumed(), notReady('2026-11-18T20:51:00Z'), resumed(),
      denied('2026-11-18T20:52:00Z'), resumed(),
      notReady('2026-11-18T20:53:00Z'), resumed(), notReady('2026-11-18T20:54:00Z'),
    ]
    const out = drawn(rows)
    expect(out.map(o => o !== null)).toEqual([true, true, false, false, true, true, true, true, false, false])
    expect((out[1] as ReactElement).props.attempts).toEqual([rows[1], rows[3]])
    expect((out[5] as ReactElement).props.attempts).toBeUndefined()
    expect((out[7] as ReactElement).props.attempts).toEqual([rows[7], rows[9]])
    // Resume only on the card whose run holds the chat's newest error.
    expect((out[1] as ReactElement).props.onContinue).toBeUndefined()
    expect((out[7] as ReactElement).props.onContinue).toBeTypeOf('function')
  })

  it('never folds a row that is a card of its own, nor across a reply', () => {
    const twice = [msg('user', { content: 'hi' }), denied('2026-11-18T20:50:00Z'), resumed(), denied('2026-11-18T20:51:00Z')]
    expect(drawn(twice).every(o => o !== null)).toBe(true)
    const answered = [msg('user', { content: 'hi' }), notReady('2026-11-18T20:50:00Z'), msg('assistant', { content: 'Still here.' }), notReady('2026-11-18T20:51:00Z')]
    const out = drawn(answered)
    expect(out.every(o => o !== null)).toBe(true)
    expect((out[1] as ReactElement).props.attempts).toBeUndefined()
  })

  it('leaves a lone failure, and the Resume press after it, as they are', () => {
    const rows = [msg('user', { content: 'hi' }), notReady('2026-11-18T20:50:00Z'), resumed()]
    const out = drawn(rows)
    expect(out.every(o => o !== null)).toBe(true)
    expect((out[1] as ReactElement).props.attempts).toBeUndefined()
  })
})

describe('a context overflow swaps Resume for a fresh session', () => {
  const TOO_LONG = 'Input is too long: this conversation does not fit in one request to the model.'
  const overflow = () => msg('error', { content: TOO_LONG, meta: { kind: 'context_overflow' } })
  const onFreshSession = () => undefined
  const recoverable = { slot: 's1', continuable: true, interrupted: true, onContinue: () => undefined, onFreshSession }

  it('offers the fresh session and never Resume on the newest overflow row', () => {
    const rows = [msg('user', { content: 'hi' }), overflow()]
    const el = render(rows[1], recoverable, { index: 1, messages: rows }) as ReactElement
    expect(el.props.onContinue).toBeUndefined()
    expect(el.props.onFreshSession).toBe(onFreshSession)
  })

  it('leaves an older overflow row as settled prose', () => {
    const rows = [msg('user', { content: 'hi' }), overflow(), msg('user', { content: 'again' }), overflow()]
    const el = render(rows[1], recoverable, { index: 1, messages: rows }) as ReactElement
    expect(el.props.onFreshSession).toBeUndefined()
    expect(el.props.onContinue).toBeUndefined()
  })

  it('stops offering it once a later turn answered past the row', () => {
    const rows = [msg('user', { content: 'hi' }), overflow(), msg('user', { content: 'again' }), msg('assistant', { content: 'ok' })]
    const el = render(rows[1], recoverable, { index: 1, messages: rows }) as ReactElement
    expect(el.props.onFreshSession).toBeUndefined()
  })

  it('reads the kind from the rebuilt carrier too, and never from the prose', () => {
    const rebuilt = msg('error', { content: TOO_LONG, kind: 'context_overflow' })
    const rows = [msg('user', { content: 'hi' }), rebuilt]
    expect((render(rows[1], recoverable, { index: 1, messages: rows }) as ReactElement).props.onFreshSession).toBe(onFreshSession)
    const untagged = [msg('user', { content: 'hi' }), msg('error', { content: TOO_LONG })]
    const el = render(untagged[1], recoverable, { index: 1, messages: untagged }) as ReactElement
    expect(el.props.onFreshSession).toBeUndefined()
    expect(el.props.onContinue).toBeTypeOf('function')
  })

  it('contextOverflowIsNewest: the composer stands down until a later turn opens', () => {
    const base = [msg('user', { content: 'hi' }), overflow()]
    expect(contextOverflowIsNewest(base)).toBe(true)
    expect(contextOverflowIsNewest([...base, msg('user', { content: 'again' })])).toBe(false)
    expect(contextOverflowIsNewest([...base, msg('assistant', { content: 'ok' })])).toBe(false)
    expect(contextOverflowIsNewest([msg('user', { content: 'hi' }), msg('error', { content: TOO_LONG })])).toBe(false)
  })

  it('contextOverflowIsNewest: a compaction line leaves the overflow standing, a replaced session does not', () => {
    const after = (kind: string) => [msg('user', { content: 'hi' }), overflow(), msg('assistant', { content: 'notice', meta: { kind } })]
    expect(contextOverflowIsNewest(after('compaction'))).toBe(true)
    expect(contextOverflowIsNewest(after('session_switch'))).toBe(false)
    expect(contextOverflowIsNewest(after('session_reload'))).toBe(false)
  })
})

describe('a refused app-owned agent turn offers no Resume', () => {
  const REFUSAL = "Release Notes can't run: its agent \"notes-writer\" isn't installed. Re-enable Release Notes in Apps › Library, then run the command again from the command palette."
  const refused = () => msg('error', { content: REFUSAL, meta: { kind: 'app_agent_refused' } })
  const recoverable = { slot: 's1', continuable: true, interrupted: true, onContinue: () => undefined }

  it('withholds Resume on the refusal row, from either carrier', () => {
    for (const row of [refused(), msg('error', { content: REFUSAL, kind: 'app_agent_refused' })]) {
      const rows = [msg('user', { content: 'hi' }), row]
      const el = render(rows[1], recoverable, { index: 1, messages: rows }) as ReactElement
      expect(el.props.onContinue).toBeUndefined()
    }
  })

  it('an untagged error row keeps Resume -- the kind decides, not the prose', () => {
    const rows = [msg('user', { content: 'hi' }), msg('error', { content: REFUSAL })]
    const el = render(rows[1], recoverable, { index: 1, messages: rows }) as ReactElement
    expect(el.props.onContinue).toBeTypeOf('function')
  })

  it('appAgentRefusalIsNewest stands the composer down until a new turn opens', () => {
    const base = [msg('user', { content: 'hi' }), refused()]
    expect(appAgentRefusalIsNewest(base)).toBe(true)
    expect(appAgentRefusalIsNewest([...base, msg('user', { content: 'again' })])).toBe(false)
    expect(appAgentRefusalIsNewest([...base, msg('assistant', { content: 'ok' })])).toBe(false)
    expect(appAgentRefusalIsNewest([msg('user', { content: 'hi' }), msg('error', { content: REFUSAL })])).toBe(false)
  })
})

describe('a changed member agent file routes to Capabilities, never Resume', () => {
  const row = msg('error', { content: 'materialization_changed: changed', meta: { code: 'materialization_changed', member: 'reviewer' } })
  const recoverable = { slot: 's1', continuable: true, interrupted: true, onContinue: () => undefined }

  it('opens the named member and withholds Continue', () => {
    const opened: string[] = []
    const el = render(row, { ...recoverable, onOpenCapabilities: name => { opened.push(name) } }, { index: 0, messages: [row] }) as ReactElement
    expect(el.props.onContinue).toBeUndefined()
    el.props.onOpenCapabilities()
    expect(opened).toEqual(['reviewer'])
  })

  it('still offers Capabilities when the member name is empty', () => {
    const emptyMemberRow = msg('error', {
      content: 'materialization_changed: changed',
      meta: { code: 'materialization_changed', member: '' },
    })
    const opened: string[] = []
    const el = render(
      emptyMemberRow,
      { ...recoverable, onOpenCapabilities: name => { opened.push(name) } },
      { index: 0, messages: [emptyMemberRow] },
    ) as ReactElement
    expect(el.props.onContinue).toBeUndefined()
    expect(el.props.onOpenCapabilities).toBeTypeOf('function')
    el.props.onOpenCapabilities()
    expect(opened).toEqual([''])
  })

  it('still withholds Continue on a surface with no crew editor', () => {
    const el = render(row, recoverable, { index: 0, messages: [row] }) as ReactElement
    expect(el.props.onContinue).toBeUndefined()
    expect(el.props.onOpenCapabilities).toBeUndefined()
  })
})

describe('a tool-limits refusal opens the bot\'s settings', () => {
  const row = msg('error', {
    content: 'capability_tool_limits_unsupported: x',
    meta: { notice: 'capability_tool_limits_unsupported', notice_args: { setting: 'Codex' }, member: 'reviewer' },
  })

  it('opens the named bot on its Profile tab', () => {
    const opened: Array<[string, string]> = []
    const el = render(row, { slot: 's1', onOpenCapabilities: (name, fix) => { opened.push([name, fix]) } }, { index: 0, messages: [row] }) as ReactElement
    el.props.onOpenToolLimits()
    expect(opened).toEqual([['reviewer', 'profile']])
  })

  it('opens Settings → Agent Harness for a row main wrote before `picked` and `member`', () => {
    // The row main's turn_failures wrote: its own English text and `notice_args.setting` alone.
    const mainEra = msg('error', {
      content: "capability_tool_limits_unsupported: This Bot's saved capabilities turn off single tools on an MCP server. The backend its chats run on (Codex) cannot turn off single tools, so they would be on. On the member's Capabilities page, turn the whole server off or turn those tools back on, then start a new chat.",
      meta: { notice: 'capability_tool_limits_unsupported', notice_args: { setting: 'Codex' } },
    })
    const opened: Array<[string, string]> = []
    const el = render(mainEra, { slot: 's1', onOpenCapabilities: (name, fix) => { opened.push([name, fix]) } }, { index: 0, messages: [mainEra] }) as ReactElement
    el.props.onOpenToolLimits()
    expect(opened).toEqual([['', 'harness']])
    expect(el.props.content).toBe(i18nT('pages.chat.gatewayNotice.capability_tool_limits_unsupported_picked', { setting: 'Codex' }))
  })

  it('opens Settings → Agent Harness for a row from before the notice token', () => {
    // No `meta.notice` at all: the row is read from its English text alone.
    const preToken = msg('error', {
      content: "capability_tool_limits_unsupported: This Bot's saved capabilities turn off single tools on an MCP server. The backend its chats run on (Codex) cannot turn off single tools, so they would be on. On the member's Capabilities page, turn the whole server off or turn those tools back on, then start a new chat.",
    })
    const opened: Array<[string, string]> = []
    const el = render(preToken, { slot: 's1', onOpenCapabilities: (name, fix) => { opened.push([name, fix]) } }, { index: 0, messages: [preToken] }) as ReactElement
    el.props.onOpenToolLimits()
    expect(opened).toEqual([['', 'harness']])
    expect(el.props.content).toBe(i18nT('pages.chat.gatewayNotice.capability_tool_limits_unsupported_picked', { setting: 'Codex' }))
  })

  it('opens the bot\'s own settings for a row from before `member`, shown in that bot\'s chat', () => {
    const errorCardOf = (e: ReactElement): ReactElement => (e.type === ErrorCard ? e : errorCardOf((e.props as { children: ReactElement }).children))
    const preToken = msg('error', {
      content: "capability_tool_limits_unsupported: This Bot's saved capabilities turn off single tools on an MCP server. The backend its chats run on (Codex) cannot turn off single tools, so they would be on. On the member's Capabilities page, turn the whole server off or turn those tools back on, then start a new chat.",
    })
    const preMember = msg('error', {
      content: 'capability_tool_limits_unsupported: x',
      meta: { notice: 'capability_tool_limits_unsupported', notice_args: { setting: 'Codex' } },
    })
    for (const row of [preToken, preMember]) {
      const opened: Array<[string, string]> = []
      const el = errorCardOf(render(row, { slot: 's1', crewmate: { name: 'reviewer', label: 'Reviewer' }, onOpenCapabilities: (name, fix) => { opened.push([name, fix]) } }, { index: 0, messages: [row] }) as ReactElement)
      el.props.onOpenToolLimits()
      expect(opened).toEqual([['reviewer', 'profile']])
      expect(el.props.meta.member).toBe('reviewer')
      expect(el.props.content).toBe(i18nT('pages.chat.gatewayNotice.capability_tool_limits_unsupported', { setting: 'Codex' }))
    }
  })

  it('opens Settings → Agent Harness for a chat that is not a bot\'s, where the host can navigate', () => {
    const picked = msg('error', {
      content: 'capability_tool_limits_unsupported: x',
      meta: { notice: 'capability_tool_limits_unsupported', notice_args: { setting: 'Codex', picked: 1 } },
    })
    const opened: Array<[string, string]> = []
    const el = render(picked, { slot: 's1', onOpenCapabilities: (name, fix) => { opened.push([name, fix]) } }, { index: 0, messages: [picked] }) as ReactElement
    el.props.onOpenToolLimits()
    expect(opened).toEqual([['', 'harness']])
    // Embed and popout pass no opener: no button.
    const bare = render(picked, { slot: 's1' }, { index: 0, messages: [picked] }) as ReactElement
    expect(bare.props.onOpenToolLimits).toBeUndefined()
  })
})

describe('a capability refusal as the newest state owns recovery', () => {
  for (const code of ['materialization_changed', 'parent_identity_changed', 'foreign_private_copy', 'project_identity_changed', 'private_template_shadowed']) {
    it(`${code}: the composer withholds Resume until a new turn opens`, () => {
      const row = msg('error', { content: `${code}: x`, meta: { code, member: 'reviewer' } })
      expect(newestErrorOwnsRecovery([msg('user'), row])).toBe(true)
      expect(newestErrorOwnsRecovery([msg('user'), row, msg('assistant', { content: 'ok' })])).toBe(false)
    })
  }
  it('leaves an ordinary error row to Resume', () => {
    expect(newestErrorOwnsRecovery([msg('user'), msg('error', { content: 'boom' })])).toBe(false)
  })
})

describe('the crewmate-editor fix needs a crewmate to open', () => {
  it('offers no button when the row names no member', () => {
    const row = msg('error', { content: 'foreign_private_copy: x', meta: { code: 'foreign_private_copy', member: '' } })
    const el = render(row, { slot: 's1', onOpenCapabilities: () => undefined }, { index: 0, messages: [row] }) as ReactElement
    expect(el.props.onOpenCapabilities).toBeUndefined()
  })
})

describe('a shadowing project agent file opens from its card', () => {
  const shadowed = (project: string) => msg('error', {
    content: 'private_template_shadowed: x',
    meta: { code: 'private_template_shadowed', member: 'reviewer', file: 'reviewer.json', project },
  })

  it('opens <project>/.kiro/agents/<file> in the side panel', () => {
    const row = shadowed('/work/proj')
    const opened: string[] = []
    const el = render(row, { slot: 's1', onFileOpen: p => { opened.push(p) } }, { index: 0, messages: [row] }) as ReactElement
    el.props.onOpenFile()
    expect(opened).toEqual(['/work/proj/.kiro/agents/reviewer.json'])
  })

  it('offers nothing when the project is not an absolute path', () => {
    const row = shadowed('proj')
    const el = render(row, { slot: 's1', onFileOpen: () => undefined }, { index: 0, messages: [row] }) as ReactElement
    expect(el.props.onOpenFile).toBeUndefined()
  })
})

describe('each sibling capability refusal routes to its own fix, never Resume', () => {
  const recoverable = { slot: 's1', continuable: true, interrupted: true, onContinue: () => undefined }
  const cases = [
    ['parent_identity_changed', 'member'],
    ['foreign_private_copy', 'member'],
    ['project_identity_changed', null],
    ['private_template_shadowed', null],
  ] as const

  for (const [code, fix] of cases) {
    it(`${code}: ${fix ?? 'no in-app fix'}`, () => {
      const row = msg('error', { content: `${code}: x`, meta: { code, member: 'reviewer' } })
      const opened: [string, string][] = []
      const el = render(row, { ...recoverable, onOpenCapabilities: (name, f) => { opened.push([name, f]) } }, { index: 0, messages: [row] }) as ReactElement
      expect(el.props.onContinue).toBeUndefined()
      if (fix) {
        el.props.onOpenCapabilities()
        expect(opened).toEqual([['reviewer', fix]])
      } else {
        expect(el.props.onOpenCapabilities).toBeUndefined()
      }
    })
  }
})

describe('the project switch is offered only on the newest unresolved project-changed row', () => {
  const opts = { slot: 's1', onSwitchProject: () => undefined, onOpenProjectPicker: () => undefined }
  const card = () => msg('error', { content: 'project_identity_changed: x', meta: { code: 'project_identity_changed', member: 'reviewer', project: '/work/p' } })

  it('offers both fixes on the newest unresolved row', () => {
    const row = card()
    const messages = [msg('user'), row]
    const el = render(row, opts, { index: 1, messages }) as ReactElement
    expect(el.props.onSwitchProject).toBeTypeOf('function')
    expect(el.props.onOpenProjectPicker).toBeTypeOf('function')
  })

  it('withholds them once a later turn answered past the row', () => {
    const row = card()
    const messages = [msg('user'), row, msg('user', { content: 'again' }), msg('assistant', { content: 'ok' })]
    const el = render(row, opts, { index: 1, messages }) as ReactElement
    expect(el.props.onSwitchProject).toBeUndefined()
    expect(el.props.onOpenProjectPicker).toBeUndefined()
  })

  it('withholds them on an older row when a newer error row follows', () => {
    const older = card()
    const messages = [msg('user'), older, msg('user', { content: 'again' }), card()]
    const el = render(older, opts, { index: 1, messages }) as ReactElement
    expect(el.props.onSwitchProject).toBeUndefined()
    expect(el.props.onOpenProjectPicker).toBeUndefined()
  })
})

describe('rows the defaults already draw correctly are left to them', () => {
  it('keeps the default entry for the rows this module does not claim', () => {
    expect(idFor(msg('user'))).toBe('user')
    expect(idFor(msg('streaming'))).toBe('assistant')
    expect(idFor(msg('notice'))).toBe('notice')
    expect(idFor(msg('mcp_oauth'))).toBe('mcp_oauth')
    expect(idFor(msg('tool_call'))).toBe('tool_lifecycle')
    expect(idFor(msg('tool_result'))).toBe('tool_lifecycle')
    // Still deliberately undrawn, and still resolving to an ENTRY that says so.
    expect(idFor(msg('queued'))).toBe('undrawn')
    expect(idFor(msg('system'))).toBe('undrawn')
  })
})

describe('the single-chat surface renders from THIS row set', () => {
  // Until chat-core P5-b the single-chat surface rendered from its own inline
  // role chain, so this module was a SECOND row set that had to agree with it,
  // and the guard here pinned that agreement role by role. ChatPage now
  // dispatches through the app-sdk registry and SPREADS this factory into its
  // host list (RFC chat-core extraction, P5), so agreement is by construction:
  // a row added here reaches the page and every pane at once, and a page-only
  // row is an explicit entry AFTER the spread. What can still drift is the
  // spread itself -- so pin that, not the roles.
  // The page composes owners under pages/chat/page/ (and its useChatPage* siblings), so the pins read the page and those owners.
  const PAGES = join(__dirname, '..', 'pages')
  const OWNERS = join(PAGES, 'chat', 'page')
  const chatPageSrc = [
    readFileSync(join(PAGES, 'ChatPage.tsx'), 'utf8'),
    ...readdirSync(OWNERS).filter(f => /\.tsx?$/.test(f) && !/\.test\./.test(f)).sort().map(f => readFileSync(join(OWNERS, f), 'utf8')),
    ...readdirSync(PAGES).filter(f => /^useChatPage.*\.ts$/.test(f) && !/\.test\./.test(f)).sort().map(f => readFileSync(join(PAGES, f), 'utf8')),
  ].join('\n')

  it('ChatPage spreads createTranscriptRenderers into its host list, ahead of its page-only rows', () => {
    expect(chatPageSrc).toMatch(/import \{ createTranscriptRenderers \} from '\.\.\/transcriptRenderers'/)
    const list = chatPageSrc.indexOf('const renderers = mergeRenderers([')
    const spread = chatPageSrc.indexOf('...shared,', list)
    const bubble = chatPageSrc.indexOf('\n      bubble,\n    ])', list)
    expect(list).toBeGreaterThanOrEqual(0)
    expect(spread).toBeGreaterThan(list)
    expect(bubble).toBeGreaterThan(spread)
    expect(chatPageSrc).toMatch(/const shared = createTranscriptRenderers\(\{/)
  })

  it('ChatPage keeps no private copy of a row this set draws', () => {
    // A page entry reusing one of this set's ids would shadow the shared row
    // on the page only -- the fork the spread exists to end. Zero exceptions:
    // the page's one behavioural difference (an unparseable file row falls to
    // its bubble) is a factory OPTION, not a shadowing entry.
    const list = chatPageSrc.indexOf('const renderers = mergeRenderers([')
    const end = chatPageSrc.indexOf('return { renderers, fallback: bubble }', list)
    const pageIds = [...chatPageSrc.slice(list, end).matchAll(/^\s+id: '([a-z_]+)',?$/gm)].map(m => m[1])
    const shared = createTranscriptRenderers({ slot: 's1' }).map(r => r.id)
    const duplicated = pageIds.filter(id => shared.includes(id))
    expect(duplicated).toEqual([])
  })

  // A note's author is shown through the SAME app-label pill an app inject row
  // uses: the backend stamps the authenticated caller (`request_app`) onto
  // `meta.appLabel`, and the ChatPage inject branch renders it via
  // `components.mcpApp.from_app` — there is no note-only `noteSource` meta key
  // or `from_note` pill. The trust fix is backend-side (the handler stamps
  // `request_app`, not `body.source`), so the frontend guard is that the inject
  // branch derives no client-side note author and reuses the app-label pill.
  it('ChatPage note attribution rides the appLabel pill, with no noteSource/from_note', () => {
    expect(chatPageSrc).toMatch(/i18nT\('components\.mcpApp\.from_app', \{ app: appLabel\.split\('\/'\)\[0\] \}\)/)
    expect(chatPageSrc).not.toMatch(/noteSource/)
    expect(chatPageSrc).not.toMatch(/from_note/)
  })
})

describe("a change card in a mate's chat", () => {
  const mate = { name: 'mate', label: 'Mate' }
  const card = msg(CARD_ROLE, { meta: { card_id: 'c1' } })

  it("is the mate's own message, opening the run when it comes first", () => {
    const messages = [msg('user', { content: 'hi' }), card, msg('assistant', { content: 'Press Apply change.' })]
    const el = render(card, { slot: 's1', crewmate: mate }, { index: 1, messages }) as ReactElement<{ pos: string }>
    expect(el.type).toBe(CrewmateMessage)
    // The author line belongs to the card: it is the first bubble of the run.
    expect(el.props.pos).toBe('start')
  })

  it("continues the run its acknowledgement opened, so there is one author line", () => {
    const messages = [msg('user', { content: 'hi' }), msg('assistant', { content: 'Checking.' }), card, msg('assistant', { content: 'Ready.' })]
    const el = render(card, { slot: 's1', crewmate: mate }, { index: 2, messages }) as ReactElement<{ pos: string }>
    expect(el.type).toBe(CrewmateMessage)
    expect(el.props.pos).toBe('cont')
  })

  // #30200: as wide as a mate's bubble, the content column; never a fixed measure.
  it('takes the content column, like a mate bubble', () => {
    const el = render(card, { slot: 's1', crewmate: mate }, { index: 0, messages: [card] }) as ReactElement<{ children: ReactElement<{ className?: string }> }>
    expect(el.type).toBe(CrewmateMessage)
    const cls = el.props.children.props.className ?? ''
    expect(cls).toMatch(/(^|\s)max-w-full(\s|$)/)
    expect(cls).not.toMatch(/(^|\s)max-w-(?!full(\s|$))/)
  })

  it('stays a plain card outside a mate chat', () => {
    const el = render(card, { slot: 's1' }, { index: 0, messages: [card] }) as ReactElement
    expect(el.type).not.toBe(CrewmateMessage)
  })
})

describe('a turn that hit its time limit links to the setting', () => {
  const onOpenTurnLimit = () => undefined
  const opts = { slot: 's1', continuable: true, interrupted: true, onContinue: () => undefined, onOpenTurnLimit }

  it('hands the settings link to a turn_timeout row, and keeps Resume', () => {
    const live = msg('error', { content: '⏱️ This turn hit the 4-hour limit.', kind: 'turn_timeout' } as Partial<ChatMessage>)
    const el = render(live, opts, { index: 0, messages: [live] }) as ReactElement
    expect(el.type).toBe(ErrorCard)
    expect(el.props.onOpenTurnLimit).toBe(onOpenTurnLimit)
    expect(el.props.onContinue).toBeTypeOf('function')
  })

  it('reads the kind from a rebuilt transcript row too', () => {
    const restored = msg('error', { content: '⏱️ limit', meta: { kind: 'turn_timeout' } })
    const el = render(restored, opts, { index: 0, messages: [restored] }) as ReactElement
    expect(el.props.onOpenTurnLimit).toBe(onOpenTurnLimit)
  })

  it('withholds the link from every other error row', () => {
    const other = msg('error', { content: '⏱️ This turn hit the 4-hour limit.' })
    const el = render(other, opts, { index: 0, messages: [other] }) as ReactElement
    expect(el.props.onOpenTurnLimit).toBeUndefined()
  })
})

describe('newestErrorOwnsRecovery -- one rule for the composer beneath the remedy cards', () => {
  const user = () => msg('user', { content: 'hi' })
  const failed = () => msg('error', { content: 'Request session/new timed out after 90s', meta: { kind: 'session_start_failed' } })
  const resumed = () => msg('inject', { content: '[Continue -- requested by the user]', meta: { injectKind: 'recovery' } })
  const owners: Array<[string, ChatMessage[]]> = [
    ['a refused feature request', [
      msg('user', { content: 'I would like to request a feature!', meta: { sendId: 's-fr-seed', [FEATURE_REQUEST_ROW_META_KEY]: true } }),
      msg('error', { content: 'The monthly usage limit has been reached.', meta: { kind: 'usage_limit' } }),
    ]],
    ['a session start that failed twice', [user(), failed(), resumed(), failed()]],
    ['a context overflow', [user(), msg('error', { content: 'Input is too long.', meta: { kind: 'context_overflow' } })]],
    ['a refused app agent', [user(), msg('error', { content: 'Release Notes cannot run.', meta: { kind: 'app_agent_refused' } })]],
  ]

  it.each(owners)('holds under %s, and lets go once a later turn opens', (_label, rows) => {
    expect(newestErrorOwnsRecovery(rows)).toBe(true)
    expect(newestErrorOwnsRecovery([...rows, msg('user', { content: 'again' })])).toBe(false)
  })

  // The text-less row a turn's file changes ride on, which lands after the turn's error row.
  const fileChanges = () => msg('assistant', { content: '', meta: { file_changes: [{ path: 'notes.md' }] } })
  const everyRemedyCard: Array<[string, ChatMessage[]]> = [
    ...owners,
    ['an image repair', [user(), msg('error', { content: 'Image too large.', meta: { kind: 'image_repair' } })]],
    ['a capability refusal', [user(), msg('error', { content: 'Capabilities changed.', meta: { code: 'materialization_changed' } })]],
    ['a host with no sandbox', [user(), msg('error', { content: 'No sandbox.', meta: { code: 'host_sandbox_unavailable' } })]],
    ['a removed install', [user(), msg('error', { content: 'Restart Kiro Crew.', meta: { notice: 'install_removed' } })]],
  ]

  it.each(everyRemedyCard)('holds under %s with the row its file changes ride on below it', (_label, rows) => {
    expect(newestErrorOwnsRecovery(rows)).toBe(true)
    expect(newestErrorOwnsRecovery([...rows, fileChanges()])).toBe(true)
    expect(newestErrorOwnsRecovery([...rows, fileChanges(), msg('assistant', { content: 'ok' })])).toBe(false)
    // A later turn with no opener row (an agent-started one) that ran tools.
    expect(newestErrorOwnsRecovery([...rows, msg('tool', { content: 'fs_write a.py' }), fileChanges()])).toBe(false)
  })

  it('holds under an image repair with a status notice between it and the row its file changes ride on', () => {
    // The image repair card reads past status notices; one is no turn row either.
    const notice = msg('assistant', { content: 'Task run finished.', meta: { kind: 'taskrunner_notice' } })
    const repair = msg('error', { content: 'Image too large.', meta: { kind: 'image_repair' } })
    expect(newestErrorOwnsRecovery([user(), repair, notice, fileChanges()])).toBe(true)
    expect(newestErrorOwnsRecovery([user(), repair, fileChanges(), notice])).toBe(true)
  })

  it('does not hold for an error with no remedy of its own, such as a throttle, nor for no error', () => {
    expect(newestErrorOwnsRecovery([user(), msg('error', { content: 'Bedrock is throttling requests.' })])).toBe(false)
    expect(newestErrorOwnsRecovery([user(), failed()])).toBe(false)
    expect(newestErrorOwnsRecovery([user(), msg('assistant', { content: 'ok' })])).toBe(false)
  })
})

describe('authRequiredIsNewest -- the composer keeps Resume under a sign-in error and names the sign-in first (#32065)', () => {
  const user = () => msg('user', { content: 'hello' })
  const live = () => msg('error', { content: 'Not signed in to Kiro.', kind: 'auth_required' })
  const rebuilt = () => msg('error', { content: 'Not signed in to Kiro.', meta: { kind: 'auth_required' } })

  it('holds while a sign-in error is the newest row, on the live and the rebuilt carrier, and never joins the Resume-withholding set', () => {
    for (const rows of [[user(), live()], [user(), rebuilt()]]) {
      expect(authRequiredIsNewest(rows)).toBe(true)
      // Resume works once the sign-in lands, so the composer keeps it.
      expect(newestErrorOwnsRecovery(rows)).toBe(false)
    }
  })

  it('holds under a row that asks for kiro-cli’s own sign-in too', () => {
    const kiroCli = msg('error', { content: 'Not signed in.', meta: { kind: 'kiro_cli_sign_in' } })
    expect(authRequiredIsNewest([user(), kiroCli])).toBe(true)
  })

  it('lets go once a later turn opens or answers, and under a newer error of another kind', () => {
    expect(authRequiredIsNewest([user(), live(), msg('user', { content: 'again' })])).toBe(false)
    expect(authRequiredIsNewest([user(), live(), msg('assistant', { content: 'ok' })])).toBe(false)
    expect(authRequiredIsNewest([user(), live(), user(), msg('error', { content: 'Bedrock is throttling requests.' })])).toBe(false)
    expect(authRequiredIsNewest([user(), msg('error', { content: 'Bedrock is throttling requests.' })])).toBe(false)
  })
})

describe('a usage-limit row hands the card its chat, so the card can offer one continue after the reset', () => {
  const limit = (over: Partial<ChatMessage> = {}) =>
    msg('error', { content: 'You have hit your session limit · resets soon.', meta: { kind: 'usage_limit' }, ...over })
  const recoverable = { slot: 's1', continuable: true, interrupted: true, onContinue: () => undefined }

  it('names the chat on a usage-limit row and on no other kind', () => {
    const row = limit()
    const el = render(row, recoverable, { index: 0, messages: [row] }) as ReactElement
    expect(el.props.limitContinueSlot).toBe('s1')
    const other = msg('error', { content: 'Connection lost.' })
    const el2 = render(other, recoverable, { index: 0, messages: [other] }) as ReactElement
    expect(el2.props.limitContinueSlot).toBeUndefined()
  })

  it('names nothing on a surface that cannot name the chat', () => {
    const row = limit()
    const el = render(row, {}, { index: 0, messages: [row] }) as ReactElement
    expect(el.props.limitContinueSlot).toBeUndefined()
  })

  it('names nothing on an older row, so the button never sits on settled history', () => {
    const older = limit()
    const newer = msg('error', { content: 'Connection lost.' })
    const el = render(older, recoverable, { index: 0, messages: [older, newer] }) as ReactElement
    expect(el.props.limitContinueSlot).toBeUndefined()
  })

  it('names nothing past an answer worded like a sub-agent card, as the gateway refuses the wait there', () => {
    const row = limit()
    const content = '[Subagent completion event]\nAgent `7c2e91ab` failed: lost to gateway restart'
    const slotAfter = (meta?: ChatMessage['meta']) => {
      const card = msg('assistant', { content, meta })
      return (render(row, recoverable, { index: 0, messages: [row, card] }) as ReactElement).props.limitContinueSlot
    }
    expect(slotAfter()).toBeUndefined()
    expect(slotAfter({ subagentCompletion: { kind: 'single', agentId: '7c2e91ab', outcome: 'failed' } })).toBe('s1')
  })

  it('still names the chat while it cannot be resumed, so a wait already held keeps its Cancel', () => {
    const row = limit()
    for (const blocked of [{ continuable: false }, { interrupted: false }]) {
      const el = render(row, { ...recoverable, ...blocked }, { index: 0, messages: [row] }) as ReactElement
      expect(el.props.limitContinueSlot).toBe('s1')
      // No Resume, so the card offers no new wait (ErrorCard.limitContinue.test.tsx).
      expect(el.props.onContinue).toBeUndefined()
    }
  })
})

describe('the kiro-cli sign-in row reads this gateway, so only its own surface draws it', () => {
  const row = msg('error', { content: 'Not signed in.', meta: { kind: 'kiro_cli_sign_in', crew_sign_in: true } })

  it('is drawn where the surface offers this gateway\u2019s sign-in', () => {
    const own = render(row, { slot: 's1', onOpenSignIn: () => {} }, { messages: [row], index: 0 }) as ReactElement<{ kiroCliSignIn?: boolean; kiroCliCrewSignIn?: boolean }>
    expect(own.props.kiroCliSignIn).toBe(true)
    expect(own.props.kiroCliCrewSignIn).toBe(true)
  })

  it('keeps the row text in a crew window, which passes no sign-in', () => {
    const peer = render(row, { slot: 's1' }, { messages: [row], index: 0 }) as ReactElement<{ kiroCliSignIn?: boolean; kiroCliCrewSignIn?: boolean }>
    expect(peer.props.kiroCliSignIn).toBe(false)
    expect(peer.props.kiroCliCrewSignIn).toBe(false)
  })

  it('withholds Continue in a pane that offers no sign-in, as on its own surface', () => {
    const recoverable = { slot: 's1', continuable: true, interrupted: true, onContinue: () => undefined }
    const pane = render(row, recoverable, { messages: [row], index: 0 }) as ReactElement<{ kiroCliSignIn?: boolean; onContinue?: unknown }>
    expect(pane.props.kiroCliSignIn).toBe(false)
    expect(pane.props.onContinue).toBeUndefined()
  })
})

describe('a host that cannot build an OS sandbox withholds the composer Resume', () => {
  const user = msg('user', { content: 'hi', meta: { sendId: 's-h', mid: 'u-h' } })
  it('owns recovery while the refusal is not momentary', () => {
    const row = msg('error', { content: 'host_sandbox_unavailable: x', meta: { code: 'host_sandbox_unavailable' } })
    expect(newestErrorOwnsRecovery([user, row])).toBe(true)
  })
  it('leaves Resume for a momentary refusal', () => {
    const row = msg('error', { content: 'host_sandbox_unavailable: x', meta: { code: 'host_sandbox_unavailable', retryable: true } })
    expect(newestErrorOwnsRecovery([user, row])).toBe(false)
  })
})
