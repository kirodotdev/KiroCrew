import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import type { ReactElement } from 'react'
import type { ChatMessage } from '../types'
import { mergeRenderers, resolveRenderer, type MessageRenderContext, type MessageRenderer } from '../app-sdk/messageRenderers'
import { createCrewWindowRenderers } from '../pages/chat/crew-window/crewWindowRenderers'
import RecoveryCard, { INJECT_KIND_OPENS_TURN, injectOpensTurn, parseRecoveryMessage, resolveInjectCard } from '../pages/chat/RecoveryCard'

// Verbatim prefixes from src/kiro_crew/dashboard/state.py. The separator is an
// em dash, not a hyphen — a mismatch is exactly the drift this suite guards.
const REFUSAL = '[Tool refusal — automatic recovery]'
const STALLED = '[Stalled turn — automatic recovery]'
const TOOL_STALL = '[Tool stall — automatic recovery]'
const CONNECTION = '[Connection lost — automatic recovery]'
const POSTTOKEN = '[Interrupted turn — automatic recovery]'
const EMPTY = '[Empty response — automatic recovery]'
const BUSY = '[Session busy — automatic recovery]'
const HOOK = '[Hook continuation — automatic]'
const HALT = '[Stop-hook nudge cap reached]'
const PROMISE_ONLY = '[Unfinished action — automatic recovery]'
const COMPACTION = '[Context compacted — automatic recovery]'

/** A refusal body shaped the way build_refusal_recovery_prompt() emits it. */
function refusalBody(items: string[]): string {
  return [
    REFUSAL,
    'One or more tool calls in your previous turn were blocked by a Kiro Crew safety policy, which ended the turn early. This was NOT a user action — do not treat it as a cancellation or interruption by the user.',
    '',
    'Blocked:',
    ...items.map(i => `  - ${i}`),
    '',
    'Decide how to proceed: use an allowed alternative that does not reach the same effect (for a shell command, a read-only variant; for a publish, a branch and a pull request), or — if none is left — say what you tried, give the exact step a person would run, and continue with what you can do without it. Otherwise continue the task where you left off.',
  ].join('\n')
}

describe('parseRecoveryMessage', () => {
  it('returns null for ordinary injected content', () => {
    expect(parseRecoveryMessage('Just some injected text')).toBeNull()
    expect(parseRecoveryMessage('')).toBeNull()
    // A hyphen instead of an em dash is NOT a recovery row.
    expect(parseRecoveryMessage('[Tool refusal - automatic recovery]\nbody')).toBeNull()
  })

  it('titles a single refusal as the event, not as a completed recovery', () => {
    const p = parseRecoveryMessage(
      refusalBody(['Running: mypy src/…: Blocked by security policy: .*env.*grep.*AWS.*']),
    )
    expect(p?.kind).toBe('refusal')
    expect(p?.title).toBe('Tool call blocked')
    // The attempt is hedged in the detail line; the title never claims success.
    expect(p?.title).not.toMatch(/recover/i)
    expect(p?.detail).toBe('safety policy blocked the call · continuation sent automatically')
  })

  it('surfaces the single deny pattern as the chip', () => {
    const p = parseRecoveryMessage(
      refusalBody(['Running: mypy src/…: Blocked by security policy: .*env.*grep.*AWS.*']),
    )
    expect(p?.chip).toBe('.*env.*grep.*AWS.*')
  })

  it('counts multiple blocked calls in the title', () => {
    const p = parseRecoveryMessage(
      refusalBody([
        'Running: a: Blocked by security policy: .*env.*grep.*AWS.*',
        'Running: b: Blocked by security policy: .*env.*grep.*AWS.*',
        'Running: c: Blocked by security policy: .*env.*grep.*AWS.*',
      ]),
    )
    expect(p?.title).toBe('3 tool calls blocked')
    // One distinct pattern across three calls still shows the pattern itself.
    expect(p?.chip).toBe('.*env.*grep.*AWS.*')
  })

  it('collapses several distinct patterns to a count', () => {
    const p = parseRecoveryMessage(
      refusalBody([
        'Running: a: Blocked by security policy: .*env.*grep.*AWS.*',
        'Running: b: Blocked by security policy: rm -rf /.*',
      ]),
    )
    expect(p?.chip).toBe('2 patterns')
  })

  it('omits the chip when the refusal carries no policy pattern', () => {
    // The read-only bash gate refuses without naming a deny pattern.
    const p = parseRecoveryMessage(refusalBody(['Running: git push: read-only mode']))
    expect(p?.chip).toBe('')
    expect(p?.title).toBe('Tool call blocked')
  })

  it('labels a stalled turn and a stalled tool distinctly', () => {
    const stalled = parseRecoveryMessage(`${STALLED}\nYour previous turn was interrupted…`)
    expect(stalled?.kind).toBe('stalled')
    expect(stalled?.title).toBe('Turn stalled')
    expect(stalled?.chip).toBe('')

    const tool = parseRecoveryMessage(`${TOOL_STALL}\nA tool call stopped producing output…`)
    expect(tool?.kind).toBe('tool_stall')
    expect(tool?.title).toBe('Tool stopped responding')
  })

  it('strips the prefix line from the body', () => {
    const p = parseRecoveryMessage(`${STALLED}\nYour previous turn was interrupted.`)
    expect(p?.body).toBe('Your previous turn was interrupted.')
    expect(p?.body.startsWith('[')).toBe(false)
  })

  it('labels connection loss as a routine interrupted-turn recovery', () => {
    const connection = parseRecoveryMessage(
      `${CONNECTION}\nYour previous turn was interrupted by a lost backend connection.`,
    )
    expect(connection?.kind).toBe('connection')
    expect(connection?.title).toBe('Turn interrupted')
    expect(connection?.detail).toBe('backend error · continuation sent automatically')
    expect(connection?.chip).toBe('')
  })

  it('names a busy session as the cause without attributing it to a backend error', () => {
    // Same shape as the connection card and the same routine severity, but the detail
    // must name the cause that DID happen and not one that did not: nothing was lost
    // or errored, the session was occupied. Distinguishing the two is why this kind
    // exists, so the collapsed card carries it rather than only the expandable body.
    const busy = parseRecoveryMessage(
      `${BUSY}\nYour previous turn was interrupted because the backend session was still busy.`,
    )
    expect(busy?.kind).toBe('busy')
    expect(busy?.title).toBe('Turn interrupted')
    expect(busy?.detail).toBe('session busy · continuation sent automatically')
    expect(busy?.detail).not.toContain('backend error')
    expect(busy?.chip).toBe('')
    expect(busy?.body).toContain('still busy')
  })

  it('labels a transient-backend interruption and an empty generation', () => {
    // Verbatim bodies from chat_utils._POSTTOKEN_RECOVER_MSG /
    // _EMPTY_AUTO_CONTINUE_MSG. Without the recovery card both render as a
    // full-width bubble of machine prose.
    const interrupted = parseRecoveryMessage(
      `${POSTTOKEN}\nThe previous response was interrupted partway through by a transient backend error.`,
    )
    expect(interrupted?.kind).toBe('posttoken')
    expect(interrupted?.title).toBe('Turn interrupted')
    expect(interrupted?.detail).toBe('backend error · continuation sent automatically')
    expect(interrupted?.chip).toBe('')
    expect(interrupted?.body.startsWith('[')).toBe(false)

    const empty = parseRecoveryMessage(
      `${EMPTY}\nYour previous turn produced no output (the model returned an empty response twice).`,
    )
    expect(empty?.kind).toBe('empty')
    expect(empty?.title).toBe('No response returned')
    expect(empty?.detail).toBe('agent returned no output · continuation sent automatically')
  })

  it('names the hook as the cause and does not claim the turn was interrupted', () => {
    // A Stop hook returned {"decision":"block","reason":...}; the reason becomes
    // the body. The turn RAN TO COMPLETION, so any interruption or recovery
    // wording here would describe an event that never happened.
    const hook = parseRecoveryMessage(
      `${HOOK}\nYour previous turn ended by offering a trivial read-only option. Perform it now.`,
    )
    expect(hook?.kind).toBe('hook')
    expect(hook?.chip).toBe('')
    expect(hook?.body.startsWith('[')).toBe(false)
    expect(hook?.body).toContain('trivial read-only option')

    for (const text of [hook?.title, hook?.detail]) {
      expect(text?.toLowerCase()).not.toContain('interrupt')
      expect(text?.toLowerCase()).not.toContain('recover')
      expect(text?.toLowerCase()).not.toContain('stall')
    }
  })

  it('names the hook once and never says the finished turn is still running', () => {
    // The card stays in the transcript after the continued turn is over, so a
    // present-tense "continuing" reads as live work that is not happening.
    const hook = parseRecoveryMessage(`${HOOK}\nKeep going.`)
    const line = `${hook?.title} · ${hook?.detail}`.toLowerCase()
    expect(line).not.toContain('recoverycard.')
    expect(line.match(/hook/g)).toHaveLength(1)
    expect(line).not.toMatch(/continuing|\bin progress\b|running/)
  })

  it('words the user Continue detail in past tense, true after a clean finish too', () => {
    // Continue after a clean finish injects the same prefix as after an
    // interruption, so the detail must not claim either happened.
    const manual = parseRecoveryMessage('[Continue — requested by the user]\nKeep going.')
    const detail = manual?.detail.toLowerCase() ?? ''
    expect(manual?.kind).toBe('manual')
    expect(detail).not.toBe('')
    expect(detail).not.toContain('recoverycard.')
    expect(detail).not.toMatch(/\b\w+ing\b|\bin progress\b/)
    expect(detail).not.toMatch(/interrupt|cut short|fail/)
    expect(detail).not.toMatch(/continu|resum|request/)
  })

  it('does not say the reader asked for a resume nobody pressed', () => {
    const auto = parseRecoveryMessage('[Continue — automatic]\nKeep going.')
    const manual = parseRecoveryMessage('[Continue — requested by the user]\nKeep going.')
    expect(auto).toMatchObject({ kind: 'auto_resume', body: 'Keep going.', detail: manual?.detail })
    expect(auto?.title).not.toBe(manual?.title)
    expect(auto?.title).not.toMatch(/you|request/i)
  })

  it('does not attribute a hook continuation to the user', () => {
    // `manual` is the user-pressed Continue row and reads "Continued at your
    // request". A hook continuation is machine-driven, so it must not borrow it.
    const hook = parseRecoveryMessage(`${HOOK}\nKeep going.`)
    const manual = parseRecoveryMessage('[Continue — requested by the user]\nKeep going.')

    expect(hook?.kind).toBe('hook')
    expect(manual?.kind).toBe('manual')
    expect(hook?.title).not.toBe(manual?.title)
  })

  it('surfaces the nudge-cap halt as its own card with the reached depth', () => {
    // The run hit agent.max_stop_hook_nudges; no turn was dispatched. The card
    // reports the halt and carries the depth as a #N chip; the marker line and
    // its count are stripped from the body.
    const halt = parseRecoveryMessage(
      `${HALT} #100\nA Stop hook asked to continue, but this run already took 100 consecutive hook nudges.`,
    )
    expect(halt?.kind).toBe('hook_halted')
    expect(halt?.chip).toBe('#100')
    expect(halt?.title).toBeTruthy()
    expect(halt?.detail).toBeTruthy()
    expect(halt?.body.startsWith('[')).toBe(false)
    expect(halt?.body).not.toContain('#100')
    expect(halt?.body).toContain('already took 100')
  })

  it('labels a promise-only turn (announced an action, never made the call)', () => {
    // Verbatim opener from chat_utils._PROMISE_ONLY_CONTINUE_MSG (#2686).
    const promise = parseRecoveryMessage(
      `${PROMISE_ONLY}\nYour previous turn ended right after you said you would perform an action immediately.`,
    )
    expect(promise?.kind).toBe('promise_only')
    expect(promise?.title).toBe('Action not taken')
    expect(promise?.detail).toBe('announced but not done · continuation sent automatically')
    expect(promise?.chip).toBe('')
    expect(promise?.body.startsWith('[')).toBe(false)
  })

  it('labels the prompt that passes on a late approval answer', () => {
    const answered = parseRecoveryMessage('[Approval answered]\nThe person approved the call that was waiting for approval:\nmake deploy')
    expect(answered?.kind).toBe('approval_answered')
    expect(answered?.title).toBe('Approved')
    expect(answered?.chip).toBe('make deploy')
    expect(answered?.body.startsWith('[')).toBe(false)
    const refused = parseRecoveryMessage('[Approval answered]\nThe person rejected the call that was waiting for approval:\nmake deploy')
    expect(refused?.title).toBe('Rejected')
    const closed = parseRecoveryMessage('[Approval answered]\nThe approval card for this call closed when Kiro Crew restarted:\nmake deploy')
    expect(closed?.title).toBe('Approval card closed')
    expect(closed?.chip).toBe('make deploy')
  })

  it('opens a late approval answer on the call and the note, not on the words for the agent', () => {
    const refused = parseRecoveryMessage(
      '[Approval answered]\nThe person rejected the call that was waiting for approval:\nList Directory\n'
      + 'It is a further question about this call: make deploy\n{"command": "make deploy"}\n\n'
      + 'It did not run.\nThey wrote: use staging\nnot production\nDo not make it again.',
    )
    expect(refused?.body).toBe('List Directory\nmake deploy\nuse staging\nnot production')
    const approved = parseRecoveryMessage(
      '[Approval answered]\nThe person approved the call that was waiting for approval:\nmake deploy\n\nIt has not run.',
    )
    expect(approved?.body).toBe('make deploy')
  })

  it('labels a post-compaction continuation without blaming a backend fault', () => {
    // Verbatim opener from chat_utils._COMPACTION_CONTINUE_MSG.
    const compaction = parseRecoveryMessage(
      `${COMPACTION}\nThe conversation above was summarized mid-turn because the context window filled up.`,
    )
    expect(compaction?.kind).toBe('compaction')
    expect(compaction?.title).toBe('Context compacted')
    // Its own copy rather than the posttoken pair: nothing errored and nothing
    // was lost, so a "backend error" detail would send the reader hunting a
    // fault that does not exist.
    expect(compaction?.detail).toBe('summarized mid-turn · continuation sent automatically')
    expect(compaction?.detail).not.toContain('error')
    expect(compaction?.chip).toBe('')
    expect(compaction?.body.startsWith('[')).toBe(false)
  })

  it('does not claim an ordinary mention of compacting', () => {
    // The ACP layer matches the adapter's notice on an exact literal for the
    // same reason: model prose about compaction is not a control frame.
    expect(parseRecoveryMessage('The context was compacted, so here is a summary.')).toBeNull()
    // Hyphen instead of em dash — not the wire value.
    expect(parseRecoveryMessage('[Context compacted - automatic recovery]\nbody')).toBeNull()
  })

  it('names the content filter and the fallback model, not a fault or the user', () => {
    // Verbatim opener from chat_utils._REFUSAL_FALLBACK_RESUME_MSG: the active
    // model's filter declined a turn that had already run tools, so the gateway
    // moved the session to agent.refusal_fallback_model and asked it to carry
    // on. Nothing errored and nobody pressed Continue, so neither sibling copy
    // is true of it.
    const fallback = parseRecoveryMessage(
      '[Content filter — continuing on the fallback model]\nThe previous turn ended before it finished. Look at the conversation above.',
    )
    const manual = parseRecoveryMessage('[Continue — requested by the user]\nKeep going.')
    expect(fallback?.kind).toBe('refusal_fallback')
    expect(fallback?.title).toBe('Content filter declined the turn')
    expect(fallback?.detail).toBe(
      'switched to the fallback model · continuation sent automatically',
    )
    expect(fallback?.chip).toBe('')
    expect(fallback?.body.startsWith('[')).toBe(false)
    expect(fallback?.body).toContain('Look at the conversation above')
    expect(fallback?.title).not.toBe(manual?.title)
    for (const text of [fallback?.title, fallback?.detail]) {
      expect(text?.toLowerCase()).not.toContain('error')
      expect(text?.toLowerCase()).not.toContain('your request')
    }
  })
})

describe('RecoveryCard', () => {
  const parsed = parseRecoveryMessage(
    refusalBody(['Running: mypy src/…: Blocked by security policy: .*env.*grep.*AWS.*']),
  )!

  it('renders collapsed with the title, detail and pattern chip', () => {
    render(<RecoveryCard parsed={parsed} />)
    expect(screen.getByTestId('recovery-card')).toHaveAttribute('data-kind', 'refusal')
    expect(screen.getByText('Tool call blocked')).toBeInTheDocument()
    expect(screen.getByText('safety policy blocked the call · continuation sent automatically')).toBeInTheDocument()
    expect(screen.getByTestId('recovery-card-chip')).toHaveTextContent('.*env.*grep.*AWS.*')
    // The machine-facing prose is folded away until asked for.
    expect(screen.queryByTestId('recovery-card-body')).toBeNull()
    expect(screen.getByTestId('recovery-card-toggle')).toHaveAttribute('aria-expanded', 'false')
  })

  it('expands to the verbatim injected prompt and collapses again', async () => {
    const user = userEvent.setup()
    render(<RecoveryCard parsed={parsed} />)
    const toggle = screen.getByTestId('recovery-card-toggle')

    await user.click(toggle)
    expect(toggle).toHaveAttribute('aria-expanded', 'true')
    const body = screen.getByTestId('recovery-card-body')
    expect(body).toHaveTextContent('Decide how to proceed')
    expect(body).toHaveTextContent('Blocked:')

    await user.click(toggle)
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByTestId('recovery-card-body')).toBeNull()
  })

  it('names the toggle with the card content, not a generic label', () => {
    // An aria-label here would REPLACE the accessible name, leaving AT users
    // with "Show recovery details" and no way to learn what was blocked without
    // expanding the raw machine prose. Pin the announced name to the digest.
    render(<RecoveryCard parsed={parsed} />)
    const toggle = screen.getByTestId('recovery-card-toggle')
    expect(toggle).not.toHaveAttribute('aria-label')
    const name = screen.getByRole('button', { name: /Tool call blocked/ })
    expect(name).toBe(toggle)
    expect(toggle).toHaveAccessibleName(/safety policy/)
    expect(toggle).toHaveAccessibleName(/env/)
  })

  it('exposes the toggle as a keyboard-reachable button', async () => {
    const user = userEvent.setup()
    render(<RecoveryCard parsed={parsed} />)
    const toggle = screen.getByRole('button', { name: /Tool call blocked/ })
    await user.tab()
    expect(toggle).toHaveFocus()
    await user.keyboard('{Enter}')
    expect(screen.getByTestId('recovery-card-body')).toBeInTheDocument()
  })

  it('drops the chip for kinds that have no deny pattern', () => {
    const stalled = parseRecoveryMessage(`${STALLED}\nInterrupted by a system stall.`)!
    render(<RecoveryCard parsed={stalled} />)
    expect(screen.queryByTestId('recovery-card-chip')).toBeNull()
    expect(screen.getByTestId('recovery-card')).toHaveAttribute('data-kind', 'stalled')
  })

  it('marks infrastructure hiccups routine and blocks/stalls as needing attention', () => {
    // A deny-pattern block may need the user to act; a transient 5xx or an empty
    // generation is noise the gateway absorbs on its own. The severity split is
    // what keeps the routine case from reading as urgently as the blocked case.
    const { unmount } = render(
      <RecoveryCard parsed={parseRecoveryMessage(`${POSTTOKEN}\nContinue from where it stopped.`)!} />,
    )
    expect(screen.getByTestId('recovery-card')).toHaveAttribute('data-severity', 'routine')
    unmount()

    render(<RecoveryCard parsed={parseRecoveryMessage(`${EMPTY}\nRespond now.`)!} />)
    expect(screen.getByTestId('recovery-card')).toHaveAttribute('data-severity', 'routine')
    expect(screen.getByText('No response returned')).toBeInTheDocument()
  })

  it('marks a busy-session reset routine, like the other transient causes', () => {
    render(<RecoveryCard parsed={parseRecoveryMessage(`${BUSY}\nContinue from where it stopped.`)!} />)
    const card = screen.getByTestId('recovery-card')
    expect(card).toHaveAttribute('data-kind', 'busy')
    expect(card).toHaveAttribute('data-severity', 'routine')
  })

  it('keeps the attention severity for a refusal', () => {
    render(<RecoveryCard parsed={parsed} />)
    expect(screen.getByTestId('recovery-card')).toHaveAttribute('data-severity', 'attention')
  })

  it('gives a hook continuation its own glyph, not the retry arrow', () => {
    // Nothing was retried: the turn ended and a hook asked for another, so the
    // recovery kinds' circular arrow would read as retry or refresh.
    const { container, unmount } = render(<RecoveryCard parsed={parseRecoveryMessage(`${CONNECTION}\nContinue.`)!} />)
    const retryGlyph = container.querySelector('[data-testid="recovery-card-toggle"] svg:nth-of-type(2)')?.getAttribute('class')
    unmount()

    render(<RecoveryCard parsed={parseRecoveryMessage(`${HOOK}\nKeep going.`)!} />)
    const card = screen.getByTestId('recovery-card')
    expect(card).toHaveAttribute('data-severity', 'routine')
    const hookGlyph = card.querySelector('[data-testid="recovery-card-toggle"] svg:nth-of-type(2)')?.getAttribute('class')
    expect(retryGlyph).toContain('lucide-rotate-ccw')
    expect(hookGlyph).toContain('lucide-anchor')
  })
})

describe('recovery card in the shared row registry', () => {
  const HOOK = '[Hook continuation — automatic]\nSTOP-HOOK BLOCK — fix the options line.'
  const row = (content: string, meta: Record<string, unknown> = {}): ChatMessage =>
    ({ role: 'inject', content, ts: 't1', meta } as ChatMessage)
  const ctx = {
    index: 0, messages: [], running: false, key: 'k1', autoDeniedIds: new Set<string>(),
    row: (c: unknown) => c, wrapper: (c: unknown) => c,
  } as unknown as MessageRenderContext
  // Claims `inject` by role, as ChatPage's own bubble does.
  const hostBubble: MessageRenderer = { id: 'host_bubble', roles: ['user', 'assistant', 'inject'], render: () => 'bubble' }

  it('folds a hook continuation with no host renderers, as ChatEmbed mounts it', () => {
    const m = row(HOOK, { injectKind: 'recovery' })
    const entry = resolveRenderer(m, mergeRenderers(undefined))
    expect(entry?.id).toBe('recovery_inject')
    const el = entry!.render(m, ctx) as ReactElement
    expect(el.type).toBe(RecoveryCard)
    expect((el.props as { parsed: { kind: string } }).parsed.kind).toBe('hook')
  })

  it('folds it ahead of a host entry that claims the inject role', () => {
    expect(resolveRenderer(row(HOOK), mergeRenderers([hostBubble]))?.id).toBe('recovery_inject')
  })

  it('folds a wake-up, a user row, and shows the reminder without the gateway line', () => {
    const line = '[Wake-up this chat scheduled for itself, due 2026-12-28 20:01:54 UTC] '
    const wake = { role: 'user', content: `${line}Water the plants.`, ts: 't1', meta: { wake: { envelope: [[0, line.length]] } } } as unknown as ChatMessage
    const crewWindow = createCrewWindowRenderers({ instanceId: 'i', key: 'k', name: 'n', canRewind: () => false, onRewind: () => {}, regenerateRow: null, onRegenerate: () => {} })
    for (const list of [mergeRenderers(undefined), mergeRenderers([hostBubble]), mergeRenderers(crewWindow)]) {
      const entry = resolveRenderer(wake, list)
      expect(entry?.id).toBe('recovery_inject')
      const { parsed } = (entry!.render(wake, ctx) as ReactElement).props as { parsed: { kind: string; detail: string; body: string } }
      expect(parsed).toMatchObject({ kind: 'wake', detail: 'Water the plants.', body: wake.content })
    }
    // Typed text that only looks like one stays the person's bubble.
    const typed = { ...wake, meta: {} } as ChatMessage
    expect(resolveRenderer(typed, mergeRenderers([hostBubble]))?.id).toBe('host_bubble')
  })

  it('draws nothing for a re-routed automation refusal on either mount', () => {
    const m = row('[Automation notice] loop NOT updated.', { injectKind: 'automation_notice' })
    for (const list of [mergeRenderers(undefined), mergeRenderers([hostBubble])]) {
      const entry = resolveRenderer(m, list)
      expect(entry?.id).toBe('automation_notice_inject')
      expect(entry!.render(m, ctx)).toBeNull()
    }
  })

  it('leaves a cron delivery to the inject bubble on either mount', () => {
    const m = row('nightly report', { injectKind: 'cron', cronLabel: 'nightly' })
    expect(resolveRenderer(m, mergeRenderers(undefined))?.id).toBe('inject')
    expect(resolveRenderer(m, mergeRenderers([hostBubble]))?.id).toBe('host_bubble')
  })
})

/** Verbatim from SUBAGENT_SYNTHESIS_PREFIX in src/kiro_crew/dashboard/state_parts/injected_turns.py. */
const SYNTHESIS = '[SYSTEM] Sub-agent synthesis:'

describe('parseRecoveryMessage – sub-agent synthesis', () => {
  // Unlike every sibling marker, this one ends in a colon and the instruction
  // continues on the SAME line. Shaped as SUBAGENT_SYNTHESIS_PROMPT emits it.
  const full =
    `${SYNTHESIS} all sub-agents you spawned have completed and each result was processed above. ` +
    'Produce a single consolidated synthesis as your reply for the user: (1) restate the original goal.'

  it('recognises the synthesis marker', () => {
    const p = parseRecoveryMessage(full)
    expect(p?.kind).toBe('synthesis')
  })

  it('names the fan-out rather than reporting an interruption', () => {
    const p = parseRecoveryMessage(full)
    expect(p?.title).toBe('Sub-agents finished')
    // Nothing failed, stalled or was blocked — the copy must not imply otherwise.
    expect(p?.title).not.toMatch(/stall|block|interrupt|error|fail/i)
    expect(p?.detail).not.toMatch(/recover/i)
  })

  it('strips the marker from the body and keeps the instruction', () => {
    const p = parseRecoveryMessage(full)
    expect(p?.body.startsWith('[SYSTEM]')).toBe(false)
    expect(p?.body).toMatch(/^all sub-agents you spawned have completed/)
  })

  it('carries no chip', () => {
    expect(parseRecoveryMessage(full)?.chip).toBe('')
  })

  it('renders collapsed as routine, and expands to the verbatim prompt', async () => {
    const p = parseRecoveryMessage(full)!
    render(<RecoveryCard parsed={p} />)
    const card = screen.getByTestId('recovery-card')
    expect(card).toHaveAttribute('data-kind', 'synthesis')
    // Routine: this is orchestration, not a fault the user must act on.
    expect(card).toHaveAttribute('data-severity', 'routine')
    expect(screen.queryByTestId('recovery-card-body')).toBeNull()
    await userEvent.click(screen.getByTestId('recovery-card-toggle'))
    expect(screen.getByTestId('recovery-card-body').textContent).toMatch(
      /^all sub-agents you spawned have completed/,
    )
  })
})

describe('RecoveryCard – generic system notice', () => {
  // The catch-all the render site constructs for an inject shape this build has
  // no prefix for. parseRecoveryMessage never produces it.
  const parsed = {
    kind: 'generic' as const,
    title: 'System notice',
    detail: 'injected by the gateway',
    chip: '',
    body: '[Some future marker] machine-facing prose',
  }

  it('renders as a folded note, not a bubble', async () => {
    render(<RecoveryCard parsed={parsed} />)
    const card = screen.getByTestId('recovery-card')
    expect(card).toHaveAttribute('data-kind', 'generic')
    expect(card).toHaveAttribute('data-severity', 'routine')
    // Collapsed by default: the prose is folded away, not shown inline.
    expect(screen.queryByTestId('recovery-card-body')).toBeNull()
    await userEvent.click(screen.getByTestId('recovery-card-toggle'))
    expect(screen.getByTestId('recovery-card-body').textContent).toContain('machine-facing prose')
  })
})

describe('resolveInjectCard – which inject rows become notes', () => {
  // Behavioural, not a source scan. The previous guards asserted ChatPage's raw
  // text contained `if (!m.meta?.cronLabel)`, which pinned the MECHANISM rather
  // than the behaviour — and that mechanism was wrong, because an inject row's
  // `cls` (where cronLabel actually lives) is not persisted, so the guard failed
  // on every restored row while the test still passed. Assert outcomes instead.
  const row = (content: string, meta?: Record<string, unknown>) => ({ content, meta })

  it('folds a gateway-stamped synthesis prompt into a note', () => {
    const card = resolveInjectCard(row(`${SYNTHESIS} produce the write-up.`, { injectKind: 'synthesis' }))
    expect(card?.kind).toBe('synthesis')
  })

  it("folds the gateway's workflow follow-up into a note, never a bubble", () => {
    const card = resolveInjectCard(row('[Workflow `nightly` finished: finished] Its result was just posted above.', { injectKind: 'workflow' }))
    expect(card?.kind).toBe('generic')
  })

  it("folds a heartbeat task's prompt into a note, never a bubble", () => {
    const card = resolveInjectCard(row('💓 Heartbeat\n\nTwo CRs have new comments.', { injectKind: 'heartbeat' }))
    expect(card?.kind).toBe('generic')
  })

  it("folds an MCP resource-subscription wake into a note, never a bubble", () => {
    const card = resolveInjectCard(row('[Webhook wake]\nSubscription "reviews" (rsub_1): 1 event, 1 subject.\n[End of webhook wake]', { injectKind: 'resource' }))
    expect(card?.kind).toBe('generic')
  })

  it('folds a stamped row whose marker this build does not know', () => {
    const card = resolveInjectCard(row('[Some future marker] machine prose', { injectKind: 'recovery' }))
    expect(card?.kind).toBe('generic')
  })

  it('does not fold a re-routed automation refusal — it is suppressed by the renderer, not carded', () => {
    // `automation_notice` is hidden by the registry's
    // `automation_notice_inject` row (and in the crewmate DM by
    // MACHINERY_ROLES), because the refusal's notice bar already shows it. So
    // resolveInjectCard returns null for it — it never becomes a note card.
    const card = resolveInjectCard(row('[Automation notice] ⚠️ Automation loop NOT updated.', { injectKind: 'automation_notice' }))
    expect(card).toBeNull()
  })

  it('leaves a cron row to its own labelled bubble, stamped OR restored-legacy', () => {
    // Stamped (durable, survives a flush):
    expect(resolveInjectCard(row('nightly report', { injectKind: 'cron', cronLabel: 'nightly' }))).toBeNull()
    // Legacy live row: cls-derived cronLabel with no injectKind yet.
    expect(resolveInjectCard(row('nightly report', { cronLabel: 'nightly' }))).toBeNull()
  })

  it('leaves a replay of the user OWN words as speech', () => {
    // The case a content-sniffing fallback cannot see: build_recovery_requeue
    // re-queues the user's original message verbatim, with no marker in it.
    expect(resolveInjectCard(row('run the backend gates', { injectKind: 'user_replay' }))).toBeNull()
  })

  it('leaves an UNMARKED row exactly as it rendered before', () => {
    // A row persisted by a gateway older than the field. Folding it away would
    // change history's rendering under the user, so absent provenance must mean
    // "not mine" rather than "machine prose".
    expect(resolveInjectCard(row('ordinary injection'))).toBeNull()
    expect(resolveInjectCard(row('ordinary injection', {}))).toBeNull()
  })

  it('still prefers the content marker, which is durable', () => {
    // Recovery copy is per-kind and no structural tag reproduces it, so a
    // recognised marker wins even when the stamp says something coarser.
    const card = resolveInjectCard(row('[Stalled turn — automatic recovery]\ngo on', { injectKind: 'recovery' }))
    expect(card?.kind).toBe('stalled')
  })
})

describe('injectOpensTurn – which inject rows begin a turn of their own', () => {
  // The row-kind vocabulary's OTHER half: resolveInjectCard says how a stamped
  // row is drawn, this says whether the rows below it belong to a new turn.
  // Both key on the persisted `meta.injectKind`, never on the row's text.
  const row = (meta?: Record<string, unknown>) => ({ role: 'inject', content: 'x', meta })

  it('classifies every stamped kind, and the table is the union', () => {
    // A kind missing here fails to compile, so this pins the VALUES only.
    expect(INJECT_KIND_OPENS_TURN).toEqual({ cron: true, mcp_app: true, resource: true, synthesis: true, recovery: false, user_replay: false, automation_notice: true, workflow: true, heartbeat: true, subagent_health: true, terminal_run: true, card_result: true, approval_answered: true, webhook: true })
    for (const [kind, opens] of Object.entries(INJECT_KIND_OPENS_TURN)) expect(injectOpensTurn(row({ injectKind: kind })), kind).toBe(opens)
  })

  it('reads an unstamped row, a kind this build does not know, and a non-inject role as "not an opener"', () => {
    // A note, the policy-block notice and the hook-halt marker carry no kind and
    // dispatch nothing; a newer gateway's kind reads the same way, the fail-
    // passive direction resolveInjectCard takes for an unmarked row; a `user`
    // row is the caller's business (TURN_OPENER_ROLES), not this predicate's.
    expect(injectOpensTurn(row())).toBe(false)
    expect(injectOpensTurn(row({ noteSession: 'chat-2' }))).toBe(false)
    expect(injectOpensTurn(row({ injectKind: 'some_future_kind' }))).toBe(false)
    expect(injectOpensTurn(row({ injectKind: 'toString' }))).toBe(false)
    expect(injectOpensTurn({ role: 'user', content: 'x', meta: { injectKind: 'cron' } })).toBe(false)
  })
})

