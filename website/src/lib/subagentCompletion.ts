/**
 * Parsing for injected sub-agent completion events.
 *
 * When a sub-agent finishes, the gateway injects its result into the parent
 * session as the next turn's input (see gateway._subagent_done). That text is
 * written for the model: a `[Subagent completion event]` header, spawn-discipline
 * instructions ("do NOT re-run completed agents"), and either one agent's full
 * output or a whole wave's digest. Two shapes exist — the per-agent event and
 * the batch digest that replaces N per-agent turns once a wave exceeds the
 * digest chunk size.
 *
 * The header facts a card needs — outcome, tallies, chunk index, agent id — are
 * stamped as structured fields on the message's `meta.subagentCompletion` at
 * composition time (gateway._subagent_done, subagent.py). This module reads
 * those first (`fromMeta`); the header regexes below are a LEGACY-SCROLLBACK
 * fallback for rows persisted before the meta was stamped. That inversion is
 * the point of #1792: a reword of the gateway's prose can no longer silently
 * break card rendering, because no live consumer parses the prose — the regexes
 * only run when the structured meta is absent.
 *
 * Kept separate from SubagentCompletionCard so the transcript grouping pass can
 * ask "does this render as a card?" without pulling a React component (and its
 * markdown renderer) into a pure module.
 */
import type { ChatMessage } from '../types'
import { normalizeModelKey } from './model'
import { canonicalKey, claudeFamily, isFamilyAliasOf, registryWindow } from '../providers/modelRegistry'

const SINGLE_PREFIX = '[Subagent completion event]'
const BATCH_PREFIX = '[Subagent batch completion event]'

/** Key under `message.meta` where the gateway stamps the structured header
 *  facts. Mirrors `SUBAGENT_COMPLETION_META_KEY` in src/kiro_crew/constants.py —
 *  the two names are one wire contract and must stay in lockstep. */
const META_KEY = 'subagentCompletion'

/** True when `content` opens with either sub-agent completion marker. Prefix-only:
 *  callers here classify a QUEUED entry, where nothing is being rendered yet and
 *  an unparseable header must still count as machine orchestration. */
export function hasSubagentCompletionPrefix(content: string): boolean {
  return content.startsWith(SINGLE_PREFIX) || content.startsWith(BATCH_PREFIX)
}

/**
 * Per-agent header. Current gateways lead the status with an outcome word, and
 * put a note after a colon on the restart-recovery and delivery-timeout paths:
 *
 *     Agent `53e3e5eb` (kirocrew) completed
 *     Agent `53e3e5eb` stopped by user
 *     Agent `53e3e5eb` completed: finished before gateway restart
 *     Agent `53e3e5eb` interrupted: cut off mid-turn by gateway restart
 *     Agent `53e3e5eb` failed: lost to gateway restart
 *
 * Older gateways marked the outcome with a glyph instead (U+2705 completed,
 * U+274C failed, U+23F9 stopped, U+26A0 interrupted), sometimes MID-line with
 * the explanation after it, so for that form everything after the id is
 * scanned for the first glyph. Saved history keeps those rows, so both forms are
 * read. The words beside the outcome are carried into the payload rather than
 * dropped, since on the restart / timeout shapes they are the only explanation
 * there is.
 */
const AGENT_HEADER_RE = /^Agent `([^`\n]+)`(?: \(([^)\n]*)\))?([^\n]*)$/m
const OUTCOME_GLYPH_RE = /[\u2705\u274C\u23F9\u26A0]/
/** The plain form current gateways write: the outcome word leads the status,
 *  and a colon separates it from a note (`failed: lost to gateway restart`).
 *  The glyph form above is what saved history carries; both are read. */
const OUTCOME_WORD_RE = /^\s*(completed|failed|stopped|interrupted)\b(:\s*)?/
/** Status words this card already renders as a localized chip; repeating them in
 *  the payload would say the same thing twice in two languages. */
const REDUNDANT_STATUS_RE = /^(completed|failed|stopped by user)$/i
const TASK_RE = /^Task: (.*)$/m
/** Final digest of a wave: carries the terminal tallies. */
const WAVE_RE =
  /^Batch results (\d+)\/(\d+) — wave finished: (\d+) (?:\u2705|completed) · (\d+) (?:\u274C|failed) · (\d+) (?:\u23F9|stopped) of (\d+) agents\./mu
/** Mid-wave digest chunk: carries delivered/running progress, no tallies. */
const CHUNK_RE = /^Batch results (\d+)\/(\d+) — (\d+) of (\d+) delivered, (\d+) still running\./m

export type SubagentOutcome = 'ok' | 'failed' | 'stopped' | 'interrupted'

const OUTCOME_BY_GLYPH: Record<string, SubagentOutcome> = {
  '\u2705': 'ok',
  '\u274C': 'failed',
  '\u23F9': 'stopped',
  // A run a gateway restart cut off mid-turn: a fragment of its output is on
  // disk, so this is neither a success nor a plain failure.
  '\u26A0': 'interrupted',
}

const OUTCOME_BY_WORD: Record<string, SubagentOutcome> = {
  completed: 'ok',
  failed: 'failed',
  stopped: 'stopped',
  interrupted: 'interrupted',
}

/** The outcome and the words beside it from a header's status text, or null
 *  when it names no outcome this card understands. */
function headerOutcome(rest: string): { outcome: SubagentOutcome; note: string } | null {
  const glyph = OUTCOME_GLYPH_RE.exec(rest)
  if (glyph) {
    return {
      outcome: OUTCOME_BY_GLYPH[glyph[0]] || 'ok',
      note: rest.replace(OUTCOME_GLYPH_RE, ' ').replace(/\uFE0F/g, '').trim(),
    }
  }
  const word = OUTCOME_WORD_RE.exec(rest)
  if (!word) return null
  // `failed: <note>` keeps only the note; `stopped by user` is the whole status.
  const note = word[2] ? rest.slice(word[0].length).trim() : rest.trim()
  return { outcome: OUTCOME_BY_WORD[word[1]], note }
}

/**
 * True only when a model was BOTH requested and served, both ids are known, and
 * they name genuinely different models. The ``"auto"`` sentinel (no explicit
 * pin) and an unknown ("") id never count as a downgrade — a downgrade is a
 * broken PROMISE, and neither made one. `picked`, the id the run's backend chose
 * for a bare pin (`opus`), replaces the pin in the comparison; mirrors
 * `model_registry.is_model_downgrade`. On the `claude` backend a bare or absent
 * `picked` hides only the version: the served id's own family decides (`backend` arg).
 *
 * "Same model?" is decided by the shared ``normalizeModelKey`` (``lib/model.ts``,
 * mirroring the backend ``_normalize_model_key``), which routes both ids through
 * the canonical registry (#5339): a canonical key, an alias, or a
 * provider-prefixed id all fold to one key, so a config pin `claude-opus-4.8`
 * and a served `global.anthropic.claude-opus-4-8[1m]` are equal, while distinct
 * 1M/200K entries stay distinct. When both ids are in the registry, they name
 * the same model when their keys are equal, or when one side is a version-less
 * family alias (`opus`) that the other side's registry row lists: the claude
 * backend serves a `claude-opus-5-5` pin as `opus`, which the alias index files
 * under the older Opus 4.8 row.
 *
 * UNREGISTERED IDS (GPT/DeepSeek/Qwen, future models) are absent from the
 * Anthropic-only registry, so `normalizeModelKey` leaves them at the lossless
 * string fold — which does NOT peel a routing prefix or a version tail. For that
 * case only, we keep the interim heuristic: strip a KNOWN leading routing prefix
 * and fold a trailing version tail to MEET a tail-less side, then treat a whole
 * token-suffix match as INCONCLUSIVE (no amber) — a served id under an
 * unrecognized partition (`newvendor.gpt-…`) is not evidence of a different
 * model, and a false amber on an honored pin trains users to ignore the signal
 * (#5394). This heuristic is skipped when either side resolved through the
 * registry: there the canonical fold is authoritative, so a registered pin
 * served an unregistered id (or vice versa) is a genuine difference and flags.
 */
export function isModelDowngrade(requestedModel: string, resolvedModel: string, picked = '', backend = ''): boolean {
  const asked = requestedModel.trim()
  let res = resolvedModel.trim()
  if (!asked || !res) return false
  // `normalizeModelKey` folds `auto`/`default` to `"auto"` — no pin, so nothing
  // to downgrade from.
  if (normalizeModelKey(asked) === 'auto') return false
  // A bare `opus`/`sonnet` pin (a window suffix, `opus[1m]`, does not make it versioned) is the
  // only one a picked id stands in for.
  const windowSuffix = /\[\w+\]$/
  const askedFamily = asked.toLowerCase().replace(windowSuffix, '')
  const bareAlias = ['opus', 'sonnet'].includes(askedFamily)
  const bareOrNoPick = ['', 'opus', 'sonnet'].includes(picked.trim().toLowerCase().replace(windowSuffix, ''))
  // A `[1m]` suffix promises a window: a known smaller served window is a downgrade. It only adds
  // a note; otherwise the rules below answer as they would without the suffix.
  const promised = [asked, picked].some(s => s.trim().toLowerCase().endsWith('[1m]'))
  if (bareAlias && bareOrNoPick && promised && (registryWindow(res) ?? Infinity) < 1_000_000) return true
  // The window is settled: a bare served id (`opus[1m]`) is compared without its suffix, like the pin.
  if (bareAlias && ['opus', 'sonnet'].includes(res.toLowerCase().replace(windowSuffix, ''))) res = res.replace(windowSuffix, '')
  // The claude backend serves a bare `opus`/`sonnet` (or no pick) as its current version, so only
  // the served family can break the promise; an id naming no known model stays silent.
  if (backend === 'claude' && bareAlias && bareOrNoPick) {
    const family = claudeFamily(res)
    return family === null ? canonicalKey(res) !== null : family !== askedFamily
  }
  // The id the run's backend picked for a bare pin (`opus`) is the promise, so it
  // replaces the pin; with none (older rows), or a versioned pin, the pin itself is compared.
  // A bare pin or pick drops its window suffix: the window was settled above.
  const req = bareAlias ? (bareOrNoPick ? picked.trim().replace(windowSuffix, '') : picked.trim()) || askedFamily : asked
  const reqKey = normalizeModelKey(req)
  const resKey = normalizeModelKey(res)
  if (reqKey === resKey) return false
  // The registry fold is authoritative when it recognizes BOTH sides: two
  // different canonical keys name genuinely different models (a real 1M/200K or
  // kiro-distinct downgrade), bar the bare family alias handled below. When only
  // ONE side resolves, comparing the
  // registry canonical key against the other side's raw string fold would mix
  // normal forms and can never match (e.g. pin `opus-4.8-1m` vs served
  // `us-anthropic-claude-opus-4-8-v1:0`), turning an honored version-suffixed pin
  // into a FALSE downgrade amber (GPT review on #6280). So the registry decides
  // ONLY the both-registered case; otherwise fall through to the conservative
  // heuristic, which operates on the RAW string folds of both sides (one normal
  // form) — a missed downgrade is safer than a false one (#5394).
  const reqCanon = canonicalKey(req)
  const resCanon = canonicalKey(res)
  if (reqCanon !== null && resCanon !== null) {
    // A bare family alias (`opus`) resolves to the first row that lists it, so
    // a pin whose own row lists the served alias, or a bare pin served a row
    // that lists it, names the same model under two keys. The backend folds a
    // pin onto that alias on the wire (`resolve_wire_model_id`).
    if (isFamilyAliasOf(res, reqCanon) || isFamilyAliasOf(req, resCanon)) return false
    return reqCanon !== resCanon
  }
  // Raw string fold (lowercase, `.`->`-`), NOT the registry-canonical key, so
  // both sides share one normal form for the prefix/version-tail comparison.
  const rawFold = (s: string): string => s.toLowerCase().replace(/\./g, '-')
  const pReq = stripKnownRoutingPrefix(rawFold(req))
  const pRes = stripKnownRoutingPrefix(rawFold(res))
  // A version/date tail is folded only to MEET a side that has none — the
  // canonical-pin-vs-bare-alias shape. When BOTH sides carry a tail the tails
  // are kept and must agree: dated snapshot ids are first-class pins, and
  // stripping both tails would silently equate two different snapshots.
  const reqTail = VERSION_TAIL_RE.test(pReq)
  const resTail = VERSION_TAIL_RE.test(pRes)
  const bareReq = reqTail && !resTail ? pReq.replace(VERSION_TAIL_RE, '') : pReq
  const bareRes = resTail && !reqTail ? pRes.replace(VERSION_TAIL_RE, '') : pRes
  // A fold that consumed the whole id left nothing to compare — inconclusive.
  if (!bareReq || !bareRes) return false
  if (bareReq === bareRes) return false
  // One bare id is the token-suffix of the other: an unstripped routing prefix
  // (unknown partition/provider), not a demonstrably different model.
  if (isTokenSuffix(bareReq, bareRes)) return false
  return true
}

/** Trailing version/revision tail: `-v1:0`, `:0`, or a date like `-20250101`.
 *  No `g` flag — `$`-anchored, and a stateful `lastIndex` would poison
 *  `.test()` across calls. */
const VERSION_TAIL_RE = /(?::\d+|-v\d+(?::\d+)?|-\d{6,})$/

/** Drop a KNOWN leading provider/partition prefix from a normalized model key.
 *  Leading: `us-`/`eu-`/… region, `anthropic-`/`openai-`/`bedrock-`/`global-`. */
function stripKnownRoutingPrefix(key: string): string {
  return key.replace(/^(?:[a-z]{2}-)?(?:anthropic-|openai-|bedrock-|global-)+/, '')
}

/** True when the shorter of the two ids names the WHOLE tail of the longer one
 *  at a `-` token boundary — the shape an unrecognized routing prefix leaves
 *  behind (checked by length, so it is inconclusive in BOTH directions: an
 *  unknown prefix on the served id or on the pin). Anchored on the boundary so
 *  a version-family extension (`claude-opus-4` vs `claude-opus-4-1`) never
 *  matches: the longer id there ends in `-1`, not in `-claude-opus-4`. */
function isTokenSuffix(a: string, b: string): boolean {
  const [short, long] = a.length <= b.length ? [a, b] : [b, a]
  return long.endsWith('-' + short)
}


export interface ParsedSingleCompletion {
  kind: 'single'
  agentId: string
  /** Agent template the sub-agent ran as; empty when none was pinned. */
  agentName: string
  outcome: SubagentOutcome
  /** True for an `ok` run that ended without a final reply. Mirrors the backend
   *  `partial` meta key; absent on rows saved before it. */
  partial?: boolean
  /** True for a `stopped` run whose start card a person rejected: it never ran.
   *  Mirrors the backend `startRejected` meta key. */
  startRejected?: boolean
  task: string
  /** Model the spawn requested (pinned), '' when none was pinned. Mirrors the
   *  backend `requestedModel` meta key (#3582). */
  requestedModel: string
  /** Model the session actually served, '' when unknown/inconclusive. Mirrors
   *  the backend `resolvedModel` meta key; the card shows this and flags a
   *  downgrade when it differs from `requestedModel`. */
  resolvedModel: string
  /** Id the run's backend picked for a bare pin (`opus`), the side the downgrade
   *  check compares with. Absent when unknown. Mirrors the backend `pickedModel`
   *  meta key. */
  pickedModel?: string
  /** Backend the run executed on. Absent when unknown. Mirrors the backend
   *  `backend` meta key. */
  backend?: string
  /** Cumulative credits as accounted, unrounded. Absent means "not reported",
   *  not zero. Mirrors the backend `credits` meta key. */
  credits?: number
  /** Elapsed seconds, unrounded. Absent means "not reported". Mirrors the
   *  backend `elapsed` meta key. */
  elapsed?: number
  /** Summed dollar cost, unrounded. Absent means "not reported", not zero.
   *  Mirrors the backend `costUsd` meta key. */
  costUsd?: number
  /** Counts summed over the run's turns, each absent when the harness reports
   *  none. They mirror the backend meta keys of the same names. */
  inputTokens?: number
  outputTokens?: number
  cachedReadTokens?: number
  cachedWriteTokens?: number
  /** Everything after the header block — the agent's own output. */
  body: string
}

export interface ParsedBatchCompletion {
  kind: 'batch'
  /** 1-based chunk index and the expected chunk count for this wave. */
  chunk: number
  chunks: number
  /** True for the wave's final chunk, which is the only one carrying tallies. */
  final: boolean
  ok: number
  failed: number
  stopped: number
  /** Completed members that ended without a final reply, not counted in `ok`.
   *  Mirrors the backend `partial` meta key; absent when none. */
  partial?: number
  /** Members whose start a person rejected, also counted in `stopped`. Mirrors
   *  the backend `startRejected` meta key; absent when none. */
  startRejected?: number
  /** Wave size. Digests are only composed for waves of more than one agent. */
  total: number
  /** Results delivered so far (equals `total` on the final chunk). */
  delivered: number
  running: number
  /** Sum of credits for the members this chunk delivers, not the whole wave.
   *  Absent when no member reported a figure. A digest has no `elapsed`. */
  credits?: number
  /** The per-agent digest lines, failures first. */
  body: string
}

export type ParsedSubagentCompletion = ParsedSingleCompletion | ParsedBatchCompletion

/**
 * Split the machine-facing header block from the payload on the first blank line.
 *
 * A wave digest is composed as `header lines` + blank line + `digest`, so the
 * blank line is the structural boundary. Splitting there (rather than matching the
 * individual instruction sentences) drops the spawn-discipline guidance without
 * coupling this to its wording.
 */
function splitHeadBody(content: string): { head: string; body: string } {
  const i = content.indexOf('\n\n')
  if (i === -1) return { head: content, body: '' }
  return { head: content.slice(0, i), body: content.slice(i + 2).trim() }
}

/**
 * Split a PER-AGENT event into header and payload.
 *
 * The ordinary completion path separates them with a blank line, but the
 * restart-recovery and delivery-timeout paths in subagent.py do NOT — they run the
 * `Task:` line straight into the payload:
 *
 *     Agent `53e3e5eb` completed: finished before gateway restart
 *     Task: …
 *     Result saved at: `/…/result.txt`
 *     Use the read tool to retrieve it.
 *
 * Anchoring only on the blank line therefore threw away exactly the lines those
 * four shapes exist to deliver — the location of an orphaned result, and whether
 * a result was captured at all. So when no blank line is present, the boundary is
 * the END OF THE HEADER instead: the marker line, the `Agent …` line, and the
 * optional `Task:` line. The blank-line split stays primary, because the ordinary
 * path emits one and a task string may itself wrap across lines.
 */
function splitAgentHeadBody(content: string): { head: string; body: string } {
  const blank = content.indexOf('\n\n')
  if (blank !== -1) return { head: content.slice(0, blank), body: content.slice(blank + 2).trim() }
  const lines = content.split('\n')
  let end = 2
  // Reuses TASK_RE so "what a Task line looks like" has one definition. It is a
  // pattern match on a gateway-composed wire line, not user-visible copy.
  if (TASK_RE.test(lines[end] ?? '')) end += 1
  return { head: lines.slice(0, end).join('\n'), body: lines.slice(end).join('\n').trim() }
}

const OUTCOMES: ReadonlySet<string> = new Set<SubagentOutcome>(['ok', 'failed', 'stopped', 'interrupted'])
const isInt = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v)
const isStr = (v: unknown): v is string => typeof v === 'string'
/** The backend presence rule (`emit_credits` / `emit_elapsed`): `credits` is a
 *  finite number above zero, `elapsed` a finite number of zero or more. */
const emittedCredits = (v: unknown): number | undefined =>
  typeof v === 'number' && Number.isFinite(v) && v > 0 ? v : undefined
const emittedElapsed = (v: unknown): number | undefined =>
  typeof v === 'number' && Number.isFinite(v) && v >= 0 ? v : undefined
/** The single-completion count keys, kept under the backend `emit_tokens` rule:
 *  a whole number above zero. */
const COUNT_KEYS = ['inputTokens', 'outputTokens', 'cachedReadTokens', 'cachedWriteTokens'] as const
function emittedCounts(d: Record<string, unknown>): Partial<Record<(typeof COUNT_KEYS)[number], number>> {
  const counts: Partial<Record<(typeof COUNT_KEYS)[number], number>> = {}
  for (const key of COUNT_KEYS) {
    const value = d[key]
    if (typeof value === 'number' && Number.isInteger(value) && value > 0) counts[key] = value
  }
  return counts
}

/**
 * Reconstruct a parsed completion from the structured `meta.subagentCompletion`
 * the gateway stamps at composition time, or null when the meta is absent or
 * malformed (the caller then falls back to the header regexes).
 *
 * Only the fragile part — the header FACTS (outcome, tallies, indices, ids) —
 * comes from meta. The `body` still comes from the same structural blank-line
 * split the regex path uses, because that boundary is not prose: it is where
 * the gateway joins its machine-facing header block to the payload, and reusing
 * it keeps orphan/timeout result-path lines intact without re-parsing them.
 *
 * Every field is type-checked; a single wrong type collapses the whole parse to
 * null rather than rendering a card with a NaN tally or an undefined outcome. A
 * tampered or version-skewed meta therefore degrades to the legacy prose path,
 * never to a broken card.
 */
function fromMeta(content: string, meta: Record<string, unknown> | undefined): ParsedSubagentCompletion | null {
  const raw = meta?.[META_KEY]
  if (!raw || typeof raw !== 'object') return null
  const d = raw as Record<string, unknown>

  if (d.kind === 'single' && content.startsWith(SINGLE_PREFIX)) {
    if (!isStr(d.agentId) || !d.agentId) return null
    if (!isStr(d.outcome) || !OUTCOMES.has(d.outcome)) return null
    const { body } = splitAgentHeadBody(content)
    // Words beside the glyph (orphan/timeout explanation) live in meta.note; on
    // the ordinary path it is empty. Same redundant-status guard as the regex
    // path so a status word the chip already renders is not repeated in-body.
    const note = isStr(d.note) ? d.note.trim() : ''
    const keptNote = note && !REDUNDANT_STATUS_RE.test(note) ? note : ''
    const credits = emittedCredits(d.credits)
    const elapsed = emittedElapsed(d.elapsed)
    const costUsd = emittedCredits(d.costUsd)
    return {
      kind: 'single',
      agentId: d.agentId,
      agentName: isStr(d.agentName) ? d.agentName : '',
      outcome: d.outcome as SubagentOutcome,
      ...(d.partial === true ? { partial: true } : {}),
      ...(d.startRejected === true ? { startRejected: true } : {}),
      task: isStr(d.task) ? d.task.trim() : '',
      requestedModel: isStr(d.requestedModel) ? d.requestedModel : '',
      resolvedModel: isStr(d.resolvedModel) ? d.resolvedModel : '',
      ...(isStr(d.pickedModel) && d.pickedModel ? { pickedModel: d.pickedModel } : {}),
      ...(isStr(d.backend) && d.backend ? { backend: d.backend } : {}),
      ...(credits !== undefined ? { credits } : {}),
      ...(elapsed !== undefined ? { elapsed } : {}),
      ...(costUsd !== undefined ? { costUsd } : {}),
      ...emittedCounts(d),
      body: keptNote ? [keptNote, body].filter(Boolean).join('\n\n') : body,
    }
  }

  if (d.kind === 'batch' && content.startsWith(BATCH_PREFIX)) {
    if (!isInt(d.chunk) || !isInt(d.chunks) || !isInt(d.total)) return null
    if (typeof d.final !== 'boolean') return null
    const { body } = splitHeadBody(content)
    const chunkCredits = emittedCredits(d.credits)
    if (d.final) {
      if (!isInt(d.ok) || !isInt(d.failed) || !isInt(d.stopped)) return null
      return {
        kind: 'batch',
        chunk: d.chunk,
        chunks: d.chunks,
        final: true,
        ok: d.ok,
        failed: d.failed,
        stopped: d.stopped,
        ...(isInt(d.partial) && d.partial > 0 ? { partial: d.partial } : {}),
        ...(isInt(d.startRejected) && d.startRejected > 0 ? { startRejected: d.startRejected } : {}),
        total: d.total,
        delivered: d.total,
        running: 0,
        ...(chunkCredits !== undefined ? { credits: chunkCredits } : {}),
        body,
      }
    }
    if (!isInt(d.delivered) || !isInt(d.running)) return null
    return {
      kind: 'batch',
      chunk: d.chunk,
      chunks: d.chunks,
      final: false,
      ok: 0,
      failed: 0,
      stopped: 0,
      total: d.total,
      delivered: d.delivered,
      running: d.running,
      ...(chunkCredits !== undefined ? { credits: chunkCredits } : {}),
      body,
    }
  }

  return null
}

/** Parse a completion event, or null when neither the structured meta nor the
 *  header matches the expected shape (the caller then falls back to normal
 *  rendering). `meta` is read FIRST; the regexes below are a legacy fallback for
 *  rows persisted before the gateway stamped the structured fields. */
export function parseSubagentCompletion(
  content: string,
  meta?: Record<string, unknown>,
): ParsedSubagentCompletion | null {
  const viaMeta = fromMeta(content, meta)
  if (viaMeta) return viaMeta
  if (content.startsWith(BATCH_PREFIX)) {
    const { head, body } = splitHeadBody(content)
    const wave = WAVE_RE.exec(head)
    if (wave) {
      const total = Number(wave[6])
      return {
        kind: 'batch',
        chunk: Number(wave[1]),
        chunks: Number(wave[2]),
        final: true,
        ok: Number(wave[3]),
        failed: Number(wave[4]),
        stopped: Number(wave[5]),
        total,
        delivered: total,
        running: 0,
        body,
      }
    }
    const chunk = CHUNK_RE.exec(head)
    if (chunk) {
      return {
        kind: 'batch',
        chunk: Number(chunk[1]),
        chunks: Number(chunk[2]),
        final: false,
        ok: 0,
        failed: 0,
        stopped: 0,
        total: Number(chunk[4]),
        delivered: Number(chunk[3]),
        running: Number(chunk[5]),
        body,
      }
    }
    return null
  }
  if (!content.startsWith(SINGLE_PREFIX)) return null
  const { head, body } = splitAgentHeadBody(content)
  const m = AGENT_HEADER_RE.exec(head)
  if (!m) return null
  const parsed = headerOutcome(m[3] || '')
  // No outcome means this is not a shape this card understands; degrade to
  // normal rendering rather than guessing one.
  if (!parsed) return null
  // Words beside the outcome. On the restart / timeout shapes this is the ONLY
  // explanation the message carries, so it joins the payload instead of being
  // discarded with the rest of the header.
  const { outcome, note } = parsed
  const task = TASK_RE.exec(head)
  const keptNote = note && !REDUNDANT_STATUS_RE.test(note) ? note : ''
  return {
    kind: 'single',
    agentId: m[1],
    agentName: m[2] || '',
    outcome,
    task: (task?.[1] || '').trim(),
    // Legacy scrollback prose never carried a model; the meta path supplies it.
    requestedModel: '',
    resolvedModel: '',
    body: keptNote ? [keptNote, body].filter(Boolean).join('\n\n') : body,
  }
}

/** Per-message parse cache. The predicate below is called from ChatPage's render
 *  dispatch, from the transcript grouping pass (O(N) over every message on each
 *  update) and from TurnBlock's visibility test; a wave digest can reach 60 kB,
 *  so re-running the regexes on every render is real work. Keyed by the message
 *  object and invalidated by content identity. */
const parseCache = new WeakMap<
  ChatMessage,
  { content: string; parsed: ParsedSubagentCompletion | null }
>()

/** Cached `parseSubagentCompletion` for a message. Reads the structured
 *  `message.meta` first (see `fromMeta`) and falls back to the header regexes.
 *  Cache identity is the content string: a message's `meta` is set once at
 *  append and never mutated in place, so it does not need to key the cache. */
export function parseSubagentCompletionMessage(message: ChatMessage): ParsedSubagentCompletion | null {
  const content = message.content || ''
  const cached = parseCache.get(message)
  if (cached && cached.content === content) return cached.parsed
  const parsed = parseSubagentCompletion(content, message.meta)
  parseCache.set(message, { content, parsed })
  return parsed
}

/**
 * True when a message is an injected sub-agent completion event whose header
 * actually PARSES. Gating on a successful parse (not the prefix alone) is
 * deliberate: callers branch to the card on this predicate, and an unparseable
 * header must degrade to normal rendering rather than swallow the result the
 * user was waiting for.
 *
 * Role is checked loosely because the same event reaches the transcript under
 * three of them — `subagent` (the normal queue-drained injection), `assistant`
 * (the delivery-timeout variant), and `user` in scrollback persisted before
 * batch digests were classified as system injections.
 */
export function isSubagentCompletionMessage(message: ChatMessage): boolean {
  const role = message.role
  if (role !== 'subagent' && role !== 'assistant' && role !== 'user') return false
  const content = message.content || ''
  if (!hasSubagentCompletionPrefix(content)) return false
  return parseSubagentCompletionMessage(message) !== null
}

/**
 * True for a sub-agent card the gateway wrote under the assistant role: a run a
 * restart cut, or a report that could not be delivered. It is no reply and opens
 * no turn, so a scan for how the chat's newest turn ended reads past it. The
 * drained completion (role `subagent`) opens a turn and is not one. Twin of
 * `is_gateway_subagent_card` in `dashboard/system_notices.py`.
 */
export function isGatewaySubagentCard(message: ChatMessage): boolean {
  return message.role === 'assistant' && isSubagentCompletionMessage(message)
}

/**
 * True for an assistant row that reads as a sub-agent card but lacks the tag the
 * gateway puts on its own (`META_KEY`). The usage-limit wait takes such a row for the
 * agent's answer: `usage_limit_row` in `dashboard/limit_continue.py`.
 */
export function isUntaggedSubagentCard(message: ChatMessage): boolean {
  return isGatewaySubagentCard(message) && !(message.meta && META_KEY in message.meta)
}
