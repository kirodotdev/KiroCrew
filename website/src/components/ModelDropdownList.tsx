import { useRef, useEffect } from 'react'
import { Check, LoaderCircle } from 'lucide-react'

import { JEV_ROUTE_MODEL } from '../lib/jevRoute'
import { Checkbox } from './ui'
import type { JevRangeEdit } from './useJevRange'
import { isPricedMultiplier } from '../providers/modelList'
import type { ModelInfo } from '../providers/types'
import { fmtNumber } from '../i18n/format'
import { i18nT } from '../i18n/t'

/**
 * A row this list can render. Derived from `ModelInfo` rather than re-declared,
 * so the field TYPES cannot drift from the provider contract.
 *
 * Note what this still does not buy: every field but `name` is optional, so
 * adding a field to `ModelInfo` is not a type error here — it simply never
 * reaches the row until someone widens this Pick. Reachability is a manual step;
 * only the shapes are pinned.
 */
export type ModelItem =
  Pick<ModelInfo, 'name'> & Partial<Pick<ModelInfo, 'displayName' | 'description' | 'rateMultiplier'>>

/** The multiplier Auto is pinned at, and the baseline the badges are relative to. */
const BASELINE = 1

/**
 * What a row SHOWS for its model when the backend gave it no name of its own.
 *
 * A row whose backend reported a display name (an advertised-selection harness's
 * own name, or the name kiro-cli prints beside an id) shows that name, followed by
 * its id in small monospace text, so the row still matches the composer chip and
 * the config file, which show the id. Every other real row shows its own id,
 * verbatim:
 * the id is what the user cross-references against `kiro-cli chat --list-models`,
 * the composer chip and the config file, so translating or prettifying it would
 * break that match.
 *
 * `auto:jev` is the one row that is not a model. It is a request to let Jev pick
 * one per turn, and its wire id exists only so the gateway can recognise the
 * choice — showing it would put an internal spelling where a user expects a name.
 * A catalog key resolved HERE rather than a label carried on the row, for the same
 * reason Auto's description is: a string baked in at fetch time would freeze the
 * language in the React Query cache.
 */
function rowLabel(name: string): string {
  return name === JEV_ROUTE_MODEL ? i18nT('components.modelDropdownList.auto_jev') : name
}

/**
 * ASCII 'x', not the multiplication sign U+00D7 (`×`).
 *
 * Two reasons, and the second is the decisive one. U+00D7 is a math operator
 * drawn to sit between operands in an equation, so fonts draw it at x-height or
 * below — measured in the shipped bundle it is 63% of a digit's ink height
 * against 73% for 'x', which next to bold lining figures reads as a typo rather
 * than a suffix. And kiro spells it 'x' everywhere itself: `kiro-cli chat
 * --list-models` prints `2.20x` and kiro.dev's comparison table writes `2.2x`.
 * Matching the product beats typographic correctness for a value users will
 * cross-reference against those surfaces.
 */
const SUFFIX = 'x'

/**
 * Render a credit multiplier the way kiro publishes its own rates: at least one
 * decimal, at most two. 1 -> "1.0", 2.2 -> "2.2", 0.25 -> "0.25", 0.05 -> "0.05".
 *
 * Minimum one decimal so the column reads as a consistent set of rates rather
 * than a mix of "1" and "2.2" — this matches kiro.dev's own comparison table,
 * which writes 1.0x / 2.2x / 0.25x / 0.05x.
 *
 * Routed through `fmtNumber`, NOT `toFixed`. The digits land inside translated
 * sentences (`credit_multiplier`, `credit_cost_legend`, …), and `toFixed` always
 * emits Latin digits — wrong for `bn`, which otherwise renders
 * `Auto-এর তুলনায় 2.2x ক্রেডিট খরচ` with a Latin numeral mid-sentence.
 * `website/AGENTS.md` makes the locale seam mandatory ("Never format a date,
 * number, or sort order without naming a locale"), and
 * `website/docs/i18n-catalog.md` names `toFixed` as the case no source scan can
 * detect. `utils/formatCost.ts` is the in-tree precedent.
 *
 * The sub-0.005 branch stays hand-rolled on purpose. `maximumFractionDigits: 2`
 * would flatten anything smaller to "0", and a "0x" badge reads as "this model
 * is free" — the exact misreading `isPricedMultiplier` rejects a literal 0 to
 * avoid. Today's cheapest rate is 0.01x so it is latent, but reading the rate
 * live is precisely an admission that kiro re-prices models. That branch pins
 * its own significant digits and still formats through the locale seam.
 */
export function formatMultiplier(value: number): string {
  // Rounding, NOT formatting — the result is re-rendered through fmtNumber
  // below and never reaches the DOM as a string. Deliberately not
  // `Number(value.toFixed(2))`: that reads as a formatting call at a glance,
  // which is precisely what the locale rule forbids and what a reviewer will
  // stop on.
  const rounded = Math.round(value * 100) / 100
  const digits = rounded === 0
    // Keep enough precision to stay non-zero, then let the locale render it.
    ? fmtNumber(value, { maximumSignificantDigits: 1 })
    : fmtNumber(rounded, { minimumFractionDigits: 1, maximumFractionDigits: 2 })
  return `${digits}${SUFFIX}`
}

/**
 * Cost tier, used ONLY to pick the badge's border colour.
 *
 * Thresholds are set against the real served spread (0.01x to 4.4x as of
 * 2026-08): 'standard' brackets the two multipliers a default user actually sits
 * on (Auto/Terra at 1.0x, Sonnet at 1.3x), so the coloured tiers mean "cheaper
 * than your default" and "dearer than your default" rather than an arbitrary cut.
 */
export function costTier(value: number): 'budget' | 'standard' | 'premium' {
  if (value < BASELINE) return 'budget'
  return value > 1.5 ? 'premium' : 'standard'
}

/** Border-only tint per tier. The digits stay `text-text` in every tier, so the
 *  badge's text contrast is the same guaranteed-legible pair the model name
 *  already uses — the hue never has to carry a contrast minimum, which is what
 *  lets one rule hold across all 22 themes instead of needing per-theme hues.
 *
 *  The tier hue identifies a state, so the BORDER still owes WCAG 1.4.11's 3:1
 *  against the badge surface. `--border-strong` — the obvious neutral, and what
 *  the approved mockup used — measures 1.8:1 dark and 1.48:1 light, i.e. the
 *  standard-tier badge reads as having no outline at all and so is hard to tell
 *  from the no-badge case. `--muted` is the next token up and clears the bar in
 *  both (5.24:1 / 6.78:1) while staying visibly quieter than the ok/warn hues. */
const TIER_BORDER: Record<ReturnType<typeof costTier>, string> = {
  budget: 'border-ok',
  standard: 'border-muted',
  premium: 'border-warn',
}

/** Shared model list used in dropdown portals across AgentsPage and ChatPage */
export default function ModelDropdownList({ models, activeModel, onSelect, loading = false, failed = false, jevRange = null }: {
  models: ModelItem[]; activeModel: string; onSelect: (name: string) => void
  /** Draws a "The decision model may use" check on each real model row (`useJevRange`). */
  jevRange?: JevRangeEdit | null
  /** True while the list's SOURCE is still being fetched — a remote-bound
   *  session whose peer capability read is in flight or being re-polled. An
   *  empty list then renders as a loading row rather than "No matches": empty
   *  claims the peer offers no models, which is not what a still-pending read
   *  says, and the misread is sticky — the user closes the picker and stops
   *  trying. Filter no-match on a POPULATED list is unaffected. */
  loading?: boolean
  /** True when the list's SOURCE read errored. The wrapper renders its own
   *  ErrorNotice + Retry, so an empty failed list renders NOTHING here:
   *  "No matches" beside "couldn't load" is two contradictory messages for
   *  one state. `failed` wins over `loading`; a POPULATED list still renders
   *  its rows. */
  failed?: boolean
}) {
  const activeRef = useRef<HTMLButtonElement>(null)
  useEffect(() => {
    activeRef.current?.scrollIntoView({ block: 'center', behavior: 'instant' })
  }, [])
  return (
    <div className="overflow-y-auto flex flex-col gap-0.5">
      {/* Hidden from screen readers: each tick already names itself. */}
      {jevRange && <div aria-hidden className="px-2.5 pt-1 text-right text-[10px] text-muted">{i18nT('components.modelDropdownList.jev_may_use_label')}</div>}
      {models.map(m => {
        const active = activeModel === m.name
        const named = !!m.displayName && m.displayName !== m.name
        const mult = m.rateMultiplier
        return (
          <div key={m.name} className="flex items-center">
            <button ref={active ? activeRef : undefined} role="option" aria-selected={active} tabIndex={-1} className={`min-w-0 flex-1 text-left px-2.5 py-2 flex flex-col gap-0.5 rounded-md cursor-pointer transition-all border-none bg-transparent ${active ? 'bg-accent-subtle' : 'hover:bg-bg-hover'}`} onClick={() => onSelect(m.name)}>
              <div className="flex items-center gap-2">
                {/* `data-model-id` carries the ID, not the label: the harnesses and
                    the keyboard-nav tests select rows by the value that is sent, and a
                    translated label would make that selector locale-dependent. The
                    VISIBLE text prefers the backend's native label (e.g. "Opus 5.5"
                    for the id `opus`), in the sans font, followed by the id in small
                    monospace; without one the row shows the id via rowLabel.
                    Name and id WRAP, never truncate: two rows often differ only at
                    the end ("Opus 4.8 (1M context)" vs "Opus 4.8", or a Bedrock id's
                    `[1m]` suffix), which is exactly what an ellipsis cuts. The id
                    drops to its own line when it does not fit beside the name, and
                    break-all splits an id longer than the row. The label is capped
                    at two lines: real names fit in one, and the gateway's 400-char
                    label bound (ADVERTISED_LABEL_MAX_CHARS) must not grow a row
                    past that. */}
                <span className="flex min-w-0 flex-1 flex-wrap items-baseline gap-x-2">
                  <span data-model-name data-model-id={m.name} className={`min-w-0 text-[13px] ${named ? 'break-words' : 'font-mono break-all'} line-clamp-2 font-semibold ${active ? 'text-accent' : 'text-text'}`}>{named ? m.displayName : rowLabel(m.name)}</span>
                  {named && <span data-model-id-hint className="min-w-0 text-[11px] font-mono text-muted break-all">{m.name}</span>}
                  {active && <span className="text-accent text-[12px]"><Check className="lucide-inline" /></span>}
                </span>
                {/* Credit multiplier. Rendered only when the backend reported a
                    usable one — a cold-start or pre-feature cached row has none,
                    and an absent badge is the honest state (see
                    ModelInfo.rateMultiplier).
                    min-w + centred + tabular-nums: without a floor the pills size
                    to their content, so "1.0×" is visibly narrower than "0.05×"
                    and the column gets a ragged left edge instead of reading as a
                    column.
                    bg-bg-elevated, not transparent: on the active row the
                    popover's accent-subtle wash would otherwise show through and
                    muddy the border hue that carries the tier. */}
                {isPricedMultiplier(mult) && (
                  <span className={`shrink-0 min-w-[2.9rem] text-center px-1.5 py-[3px] rounded-full border bg-bg-elevated font-mono font-semibold tabular-nums text-[10.5px] leading-none text-text ${TIER_BORDER[costTier(mult)]}`}>
                    <span aria-hidden="true">{formatMultiplier(mult)}</span>
                    {/* The visible glyph alone reads as a bare "2.2 times" to a
                        screen reader. The option's accessible name is built from
                        its contents, so the explanation goes in the tree as
                        sr-only text rather than a title= tooltip. Auto gets its
                        own phrasing — "1.0× the credit cost of Auto" on the Auto
                        row compares it to itself. */}
                    <span className="sr-only">{i18nT(
                      m.name === 'auto'
                        ? 'components.modelDropdownList.credit_multiplier_baseline'
                        : 'components.modelDropdownList.credit_multiplier',
                      { value: formatMultiplier(mult) },
                    )}</span>
                  </span>
                )}
              </div>
              {/* Auto's label is a catalog key resolved HERE, not a literal carried
                  on the row: kiro's own Auto description is long enough to unbalance
                  the list, and translating it at fetch time would freeze the language
                  in the React Query cache. Static key, so it stays statically
                  resolvable for check-i18n-keys. */}
              {m.name === 'auto'
                ? <span className="text-[12px] text-muted leading-tight">{i18nT('components.modelDropdownList.auto_default')}</span>
                : m.description && <span className="text-[12px] text-muted leading-tight break-words">{m.description}</span>}
            </button>
            {jevRange && m.name !== 'auto' && m.name !== JEV_ROUTE_MODEL && (
              <Checkbox
                aria-label={i18nT('components.modelDropdownList.jev_may_use', { model: m.name })}
                title={i18nT('components.modelDropdownList.jev_may_use', { model: m.name })}
                checked={jevRange.allows(m.name)}
                disabled={jevRange.locked(m.name)}
                onChange={() => jevRange.toggle(m.name)}
                className="mx-2.5 shrink-0"
              />
            )}
          </div>
        )
      })}
      {models.length === 0 && !failed && (
        loading
          ? (
            /* aria-busy marks the region as still populating, and the polite
               live region announces the wait once instead of leaving a screen
               reader with a silent empty listbox. */
            <div
              aria-busy="true"
              aria-live="polite"
              className="flex items-center gap-2 px-3 py-2 text-[13px] text-muted italic"
            >
              <LoaderCircle className="lucide-inline shrink-0 animate-spin" aria-hidden />
              {i18nT('components.modelDropdownList.loading_models')}
            </div>
          )
          : <div className="px-3 py-2 text-[13px] text-muted italic">{i18nT('components.modelDropdownList.no_matches')}</div>
      )}
    </div>
  )
}
