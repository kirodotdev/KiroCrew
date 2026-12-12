/**
 * The decision model behind "How approvals work" (Settings -> Security).
 *
 * It restates, as data, the order in which one tool call is decided: Kiro Agent
 * first (every scope compiled into one engine, strictest rule wins), then Kiro
 * Crew only when Kiro Agent asks. The rules are hypothetical: each case names
 * one rule per scope, and nothing here reads the user's real rules.
 *
 * The rule table this implements (S1-S12) and the code each row restates are in
 * `docs/system-specs/modules/security.md` § "How approvals work explainer".
 * `model.test.ts` pins every case's outcome and deciding layer, so a change to
 * the real decision chain that the explainer no longer matches fails a test
 * here rather than shipping a wrong picture.
 *
 * Steps carry ids and message keys, never English: the section translates them.
 */

export const SCOPES = ['kiro', 'organization', 'administration', 'user', 'workspace', 'agent', 'session', 'afm'] as const
export type Scope = typeof SCOPES[number]

/** A rule's effect. Pin height in the figure = strength: deny > ask > allow > evaluate > none. */
export type Effect = 'none' | 'evaluate' | 'allow' | 'ask' | 'deny'
export const LEVEL: Record<Effect, number> = { none: 0, evaluate: 1, allow: 2, ask: 3, deny: 4 }
export const EFFECTS: readonly Effect[] = ['none', 'evaluate', 'allow', 'ask', 'deny']

export const MODES = ['normal', 'trust_reads', 'trust', 'yolo', 'afm'] as const
export type Mode = typeof MODES[number]

export type Edition = 'oss' | 'lts'
export type Classifier = 'safe' | 'unsafe' | 'unsure'

/** One part of the machine. A step names the part it acts on. */
export type Part =
  | 'hopper' | 'rack' | 'afmpin' | 'beam' | 'diverter' | 'classifier' | 'cupKaRun' | 'cupKaRefused'
  | 'chute' | 'latch' | 'comb' | 'sorter' | 'press' | 'reject' | 'selector' | 'final'
  | 'cupCrewRun' | 'cupCrewRefused' | 'card'

export type Outcome = 'runs' | 'refused' | 'card'
/** Where the call stopped: inside Kiro Agent, or after reaching Kiro Crew. */
export type Where = 'ka' | 'crew'

/** Which layer decided. `scope` names a Kiro Agent scope; `mode` names a chat mode. */
export type DecidedBy =
  | { kind: 'scope'; scope: Scope }
  | { kind: 'classifier' }
  | { kind: 'crewDenyRows' }
  | { kind: 'hook' }
  | { kind: 'latch' }
  | { kind: 'readOnly' }
  | { kind: 'afm' }
  | { kind: 'mode'; mode: Mode }
  | { kind: 'hookAsk'; mode: Mode }

export interface Tool {
  /** Message key suffix for the tool's label, e.g. `write_app`. */
  label: string
  /** Matches a Kiro Crew deny row (a sensitive path, the deny floor). */
  sensitive?: boolean
  /** A provable read (read-only shell, a read or fetch call). */
  read?: boolean
}

export interface Case {
  id: string
  tool: Tool
  rules: Partial<Record<Scope, Effect>>
  /** A PreToolUse hook covers this tool. */
  hook?: 'pass' | 'block'
  mode: Mode
  edition: Edition
  /** LTS only: an approval-mode policy lists Approve for me. */
  ltsListsAfm?: boolean
  classifier?: Classifier
}

/** Message ids a step can carry. The section maps each to a catalog key. */
export type StepMsg =
  | 'call'
  | 'rules_some' | 'rules_none'
  | 'merge_none' | 'merge_win'
  | 'div_deny' | 'div_allow' | 'div_evaluate' | 'div_ask'
  | 'cls_unsafe' | 'cls_safe' | 'cls_unsure'
  | 'handoff' | 'handoff_auto' | 'handoff_consent' | 'handoff_both'
  | 'latch_locked' | 'latch_ignored' | 'latch_open'
  | 'deny_match' | 'deny_none'
  | 'read_approve' | 'read_locked' | 'read_pass'
  | 'hook_block' | 'hook_pass' | 'hook_none'
  | 'mode_locked' | 'mode_already' | 'mode_runs' | 'mode_afm_untagged' | 'mode_card'
  | 'end_ka_refused' | 'end_ka_blocked' | 'end_ka_runs'
  | 'end_crew_deny' | 'end_crew_hook' | 'end_crew_runs' | 'end_card'

export interface Step {
  part: Part
  /** The part's own verdict at this step (drives the figure's pose). */
  verdict: string
  msg: StepMsg
  /** Ids the message interpolates: scopes, effects, modes, the tool. */
  vars?: {
    rules?: { scope: Scope; effect: Effect }[]
    scope?: Scope
    effect?: Effect
    mode?: Mode
  }
  /** Set on the last step only. */
  outcome?: Outcome
  /** Handoff tags: `autoApproval` and the consent scope of a person-only ask. */
  auto?: 'classifier' | null
  consent?: Scope | null
  locked?: boolean
}

export interface Result {
  steps: Step[]
  outcome: Outcome
  where: Where
  decidedBy: DecidedBy
  /** The mode that actually applied (S12 may turn Approve for me into Normal). */
  mode: Mode
  /** Every scope's effect after S2/S3 added their rules. */
  rules: Record<Scope, Effect>
  /** The merged level the beam rests on. */
  level: number
}

export function run(c: Case): Result {
  const steps: Step[] = []
  const rules = Object.fromEntries(SCOPES.map(s => [s, c.rules[s] ?? 'none'])) as Record<Scope, Effect>
  // S12: Approve for me picked on LTS with no policy listing it -> Normal.
  let mode: Mode = c.mode
  if (mode === 'afm' && c.edition === 'lts' && !c.ltsListsAfm) mode = 'normal'
  // S2: a PreToolUse hook on this tool -> Crew projects an Agent-scope ask (P4).
  if (c.hook && LEVEL[rules.agent] < LEVEL.ask) rules.agent = 'ask'
  // S3: Approve for me adds a blanket evaluate (A2).
  if (mode === 'afm') rules.afm = 'evaluate'

  steps.push({ part: 'hopper', verdict: 'call', msg: 'call' })
  const lifted = SCOPES.filter(s => rules[s] !== 'none').map(s => ({ scope: s, effect: rules[s] }))
  steps.push(lifted.length
    ? { part: 'rack', verdict: 'read', msg: 'rules_some', vars: { rules: lifted } }
    : { part: 'rack', verdict: 'read', msg: 'rules_none' })

  // S4: merge, strictest wins. No match is an implicit ask.
  const level = Math.max(...SCOPES.map(s => LEVEL[rules[s]]))
  const winner = level > 0 ? SCOPES.find(s => LEVEL[rules[s]] === level) ?? null : null
  const effect: Effect | 'implicit' = winner ? rules[winner] : 'implicit'
  steps.push(winner
    ? { part: 'beam', verdict: effect, msg: 'merge_win', vars: { scope: winner, effect: rules[winner] } }
    : { part: 'beam', verdict: 'implicit', msg: 'merge_none' })

  const done = (step: Step, where: Where, decidedBy: DecidedBy): Result => {
    steps.push(step)
    return { steps, outcome: step.outcome as Outcome, where, decidedBy, mode, rules, level }
  }

  let auto: 'classifier' | null = null
  let consent: Scope | null = null
  if (effect === 'deny' && winner) {
    steps.push({ part: 'diverter', verdict: 'deny', msg: 'div_deny' })
    return done({ part: 'cupKaRefused', verdict: 'refused', msg: 'end_ka_refused', outcome: 'refused' }, 'ka', { kind: 'scope', scope: winner })
  }
  if (effect === 'allow' && winner) {
    steps.push({ part: 'diverter', verdict: 'allow', msg: 'div_allow' })
    return done({ part: 'cupKaRun', verdict: 'runs', msg: 'end_ka_runs', outcome: 'runs' }, 'ka', { kind: 'scope', scope: winner })
  }
  if (effect === 'evaluate') {
    steps.push({ part: 'diverter', verdict: 'evaluate', msg: 'div_evaluate' })
    // S5: the trust classifier.
    const verdict = c.classifier ?? 'unsure'
    if (verdict === 'unsafe') {
      steps.push({ part: 'classifier', verdict: 'unsafe', msg: 'cls_unsafe' })
      return done({ part: 'cupKaRefused', verdict: 'refused', msg: 'end_ka_blocked', outcome: 'refused' }, 'ka', { kind: 'classifier' })
    }
    if (verdict === 'safe') auto = 'classifier'
    steps.push({ part: 'classifier', verdict, msg: verdict === 'safe' ? 'cls_safe' : 'cls_unsure' })
  } else {
    steps.push({ part: 'diverter', verdict: 'ask', msg: 'div_ask' })
    if (effect === 'ask' && (winner === 'organization' || winner === 'administration')) consent = winner
  }

  // S6: the handoff, request_permission.
  const handoff: StepMsg = auto && consent ? 'handoff_both' : auto ? 'handoff_auto' : consent ? 'handoff_consent' : 'handoff'
  steps.push({ part: 'chute', verdict: 'ask', msg: handoff, auto, consent, vars: consent ? { scope: consent } : undefined })

  // S7: the person-only check. On LTS an org/admin ask is for a person.
  const locked = c.edition === 'lts' && !!consent
  steps.push({
    part: 'latch',
    verdict: locked ? 'locked' : 'pass',
    msg: locked ? 'latch_locked' : consent ? 'latch_ignored' : 'latch_open',
    vars: consent ? { scope: consent } : undefined,
    locked,
  })

  // S8: deny rows.
  if (c.tool.sensitive) {
    steps.push({ part: 'comb', verdict: 'deny', msg: 'deny_match' })
    return done({ part: 'cupCrewRefused', verdict: 'refused', msg: 'end_crew_deny', outcome: 'refused' }, 'crew', { kind: 'crewDenyRows' })
  }
  steps.push({ part: 'comb', verdict: 'pass', msg: 'deny_none' })

  // S9: read-only row, in every mode, unless a person must decide.
  const approved = !!c.tool.read && !locked
  steps.push({ part: 'sorter', verdict: approved ? 'approve' : 'pass', msg: approved ? 'read_approve' : c.tool.read ? 'read_locked' : 'read_pass' })

  // S10: PreToolUse hooks.
  if (c.hook === 'block') {
    steps.push({ part: 'press', verdict: 'block', msg: 'hook_block' })
    return done({ part: 'cupCrewRefused', verdict: 'refused', msg: 'end_crew_hook', outcome: 'refused' }, 'crew', { kind: 'hook' })
  }
  steps.push({ part: 'press', verdict: c.hook ? 'pass' : 'idle', msg: c.hook ? 'hook_pass' : 'hook_none' })

  // S11: chat mode.
  if (locked) {
    steps.push({ part: 'selector', verdict: 'card', msg: 'mode_locked', vars: { mode } })
    return done({ part: 'card', verdict: 'card', msg: 'end_card', outcome: 'card' }, 'crew', { kind: 'latch' })
  }
  if (approved) {
    steps.push({ part: 'selector', verdict: 'run', msg: 'mode_already', vars: { mode } })
    return done({ part: 'cupCrewRun', verdict: 'runs', msg: 'end_crew_runs', outcome: 'runs' }, 'crew', { kind: 'readOnly' })
  }
  const runs = mode === 'trust' || mode === 'yolo' || (mode === 'afm' && !!auto)
  const modeMsg: StepMsg = runs ? 'mode_runs' : mode === 'afm' ? 'mode_afm_untagged' : 'mode_card'
  steps.push({ part: 'selector', verdict: runs ? 'run' : 'card', msg: modeMsg, vars: { mode } })
  if (runs) {
    return done({ part: 'cupCrewRun', verdict: 'runs', msg: 'end_crew_runs', outcome: 'runs' }, 'crew', mode === 'afm' ? { kind: 'afm' } : { kind: 'mode', mode })
  }
  return done({ part: 'card', verdict: 'card', msg: 'end_card', outcome: 'card' }, 'crew', c.hook ? { kind: 'hookAsk', mode } : { kind: 'mode', mode })
}

/**
 * The fixed cases the section tells. Their order is the case picker's order and
 * the 1-8 keyboard shortcuts.
 */
export const CASES: readonly Case[] = [
  // A User-scope allow on a file write, chat in Trust reads: Kiro Agent runs it; Crew is never asked.
  { id: 'user-allow', tool: { label: 'write_app' }, rules: { user: 'allow' }, mode: 'trust_reads', edition: 'oss' },
  // The same write with a PreToolUse hook on writes: Crew projects an ask, so it comes back to Crew.
  { id: 'hook', tool: { label: 'write_app' }, rules: { user: 'allow' }, hook: 'pass', mode: 'trust_reads', edition: 'oss' },
  // An organization deny beats a user allow, on OSS and LTS alike.
  { id: 'orgdeny', tool: { label: 'npm_publish' }, rules: { organization: 'deny', user: 'allow' }, mode: 'trust', edition: 'lts' },
  // An organization ask on OSS: the marker is ignored, Trust approves.
  { id: 'orgask-oss', tool: { label: 'npm_test' }, rules: { organization: 'ask' }, mode: 'trust', edition: 'oss' },
  // The same ask on LTS: only a person can answer it.
  { id: 'orgask-lts', tool: { label: 'npm_test' }, rules: { organization: 'ask' }, mode: 'trust', edition: 'lts' },
  // No rule, Approve for me on, classifier safe: tagged, then Crew's checks, then runs.
  { id: 'afm-safe', tool: { label: 'npm_test' }, rules: {}, mode: 'afm', classifier: 'safe', edition: 'oss' },
  // No rule, Approve for me on, classifier unsafe: Kiro Agent refuses it itself.
  { id: 'afm-unsafe', tool: { label: 'web_script' }, rules: {}, mode: 'afm', classifier: 'unsafe', edition: 'oss' },
  // No rule anywhere, Normal mode: an approval card.
  { id: 'normal', tool: { label: 'write_app' }, rules: {}, mode: 'normal', edition: 'oss' },
]
