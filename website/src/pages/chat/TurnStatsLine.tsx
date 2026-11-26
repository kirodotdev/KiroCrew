/**
 * The meta line under a finished turn's reply: the model that served it, what
 * it cost and how long it took ("claude-sonnet-4.6 · 2.50 credits · 1m 24s").
 * A chat reply draws it (`AssistantMessage`), and so does a workflow step's
 * chat under the step's latest work (`KasStepChat`), so both read the same.
 */
import { Clock } from 'lucide-react'

import InfoTip from '../../components/InfoTip'
import { i18nT } from '../../i18n/t'
import { ROUTING_PREFIX_RE } from '../../providers/modelRegistry'
import { fmtCredits, fmtCurrency, fmtElapsed } from '../../i18n/format'
import { formatCost } from '../../utils/formatCost'

/** Per-turn stats attached by the backend to the last assistant message of a
 *  completed turn (chat_runner._attach_turn_stats). Parity with the end-of-turn
 *  line kiro-cli prints natively: elapsed wall clock + credits (kiro) or
 *  API cost (claude_code). Zero fields are omitted by the backend. */
export interface TurnStats { elapsed_ms: number; credits?: number; cost_usd?: number; model?: string; cache?: 'rewrite' | 'likely' }

/** Trim a served model id to a compact footer label: drop region/vendor
 *  routing prefixes ("global.anthropic.claude-opus-4-8[1m]" → "claude-opus-4-8[1m]").
 *  The full untrimmed id stays available in the footer tooltip, so this only
 *  affects the inline label. Unknown shapes pass through unchanged. Shares the
 *  one routing-prefix pattern with the registry fold (providers/modelRegistry.ts). */
export function fmtTurnModel(id: string): string {
  return id.replace(ROUTING_PREFIX_RE, '')
}

/** "8.4s" under 10s, "42s" under a minute, "2m 34s" under an hour, "1h 7m 11s"
 *  beyond. The shared `fmtElapsed`, so a turn and a subagent run of the same
 *  length read the same. */
export function fmtTurnElapsed(ms: number): string {
  return fmtElapsed(ms)
}

// Four whole-sentence keys, one per combination of the two optional clauses,
// rather than a base sentence with ` and used …` / ` (… API cost)` appended.
// A translator handed those two fragments cannot place them: the credit clause
// and the cost parenthetical bind to different parts of the sentence in other
// languages, and several put the duration last. Interpolated values are
// already locale-formatted by the `format.ts` seam.
function turnStatsTitle(turnStats: TurnStats): string {
  const elapsed = fmtTurnElapsed(turnStats.elapsed_ms)
  const hasCredits = (turnStats.credits ?? 0) > 0
  const hasCost = (turnStats.cost_usd ?? 0) > 0
  const credits = hasCredits ? fmtCredits(turnStats.credits!) : ''
  const cost = hasCost
    ? fmtCurrency(turnStats.cost_usd!, 'USD', { maximumFractionDigits: 4, minimumFractionDigits: 4 })
    : ''
  const base = hasCredits && hasCost ? i18nT('pages.chat.assistantMessage.turn_took_credits_cost', { elapsed, credits, cost })
    : hasCredits ? i18nT('pages.chat.assistantMessage.turn_took_credits', { elapsed, credits })
    : hasCost ? i18nT('pages.chat.assistantMessage.turn_took_cost', { elapsed, cost })
    : i18nT('pages.chat.assistantMessage.turn_took', { elapsed })
  // The tooltip carries the FULL untrimmed model id (the inline label is
  // shortened by fmtTurnModel), so the profile/region routing detail stays
  // one hover away instead of widening the footer line.
  return turnStats.model ? `${base} · ${i18nT('pages.chat.assistantMessage.turn_model', { model: turnStats.model })}` : base
}

/** The line for one turn's stats; draws nothing for a turn with no elapsed time. */
export function TurnStatsLine({ turnStats }: { turnStats: TurnStats }) {
  if (!(turnStats.elapsed_ms > 0)) return null
  const credits = turnStats.credits ?? 0
  const cost = turnStats.cost_usd ?? 0
  const billed = credits > 0
    ? i18nT('pages.chat.assistantMessage.turn_credits', { credits: fmtCredits(credits) })
    : cost > 0 ? formatCost(cost) : ''
  return (
    /* No `font-mono`: "1.98 credits · 59s" is a labelled measurement, not
       code, and Tailwind's `font-mono` pins `var(--mono)` — a token the Font
       Family setting never writes, so this line ignored the user's choice.
       `tabular-nums` stays: fixed-width digits are what the mono was earning
       here, and it works in a proportional face too. Full `text-muted`, no
       `/60`: at 60% the line read 2.3:1 on the card, under the 4.5:1 text
       floor (mutedTextContrast.test.ts). The smaller size keeps it below the
       timestamp. */
    <div className="flex items-center gap-1 mt-1 text-[11px] leading-4 text-muted tabular-nums" data-testid="turn-stats" title={turnStatsTitle(turnStats)}>
      {/* Cost leads, elapsed trails: credits are the scarce resource users
          actually budget, so they read first. The clock icon travels WITH the
          elapsed value (never leads the line) so it never appears to label
          the credit figure. Model leads (what served), then cost (what it
          took), then time. Trimmed for width; the untrimmed id is in the
          footer tooltip. */}
      {turnStats.model && <span className="font-mono" data-testid="turn-model">{fmtTurnModel(turnStats.model)} ·</span>}
      {billed && <span>{billed} ·</span>}
      <Clock size={11} aria-hidden="true" />
      <span>{fmtTurnElapsed(turnStats.elapsed_ms)}</span>
      {/* Only a turn the gateway marked as one that rebuilt the prompt cache;
          the hint says why it cost more than its neighbours. */}
      {(turnStats.cache === 'rewrite' || turnStats.cache === 'likely') && (<>
        <span aria-hidden="true">·</span>
        {/* Plain footer text, then the app's one help-tip pattern: the
            glyph shows the reason on hover, on keyboard focus and on a
            tap, and gives it to a screen reader as a description. The
            empty `title` stops the footer's own title from applying
            here: an open tip drops its glyph's title, and the browser
            would otherwise show the footer summary as a second tooltip. */}
        <span className="inline-flex shrink-0 items-center gap-0.5" data-testid={turnStats.cache === 'likely' ? 'turn-cache-likely' : 'turn-cache-rewrite'} title="">
          {turnStats.cache === 'likely' ? i18nT('pages.chat.assistantMessage.turn_cache_likely') : i18nT('pages.chat.assistantMessage.turn_cache_rewritten')}
          <InfoTip text={turnStats.cache === 'likely' ? i18nT('pages.chat.assistantMessage.turn_cache_likely_hint') : i18nT('pages.chat.assistantMessage.turn_cache_rewritten_hint')} />
        </span>
      </>)}
    </div>
  )
}
