/**
 * <RestartRequiredBadge> — the one "restart required" pill in Settings.
 *
 * The badge is SCHEMA-DRIVEN, never hand-maintained. `GET /api/config/schema`
 * marks a field `requiresRestart: true` only when it genuinely cannot take
 * effect in a running gateway (a bound socket, a re-exec jail); every other
 * field hot-reloads and the flag is absent. So a field carries a restart hint
 * exactly when its schema entry says so, and a per-page list of "these need a
 * restart" cannot drift out of date with the backend.
 *
 * A field whose part restarts alone (`restartsComponent` in the schema) shows
 * "Changing this restarts <part>" instead, then one sentence on what the user notices,
 * and the whole of what that restart interrupts behind an info tip (focusable, so touch
 * and keyboard reach it), all in the catalog's words for that part (`partRestartWords`).
 *
 * `<SchemaRestartBadge configKey="...">` is the form pages use. It renders
 * nothing while the schema is still loading, so a slow fetch shows no hint
 * rather than a wrong one.
 */
import { RotateCcw } from 'lucide-react'
import type { SchemaEntry } from './resolveSettingRef'
import { useConfigSchemaQuery } from './useConfigSchema'
import ErrorNotice from '../ErrorNotice'
import InfoTip from '../InfoTip'
import { i18nT } from '../../i18n/t'

/** True when the backend declares this path boot-only. */
export function schemaRequiresRestart(
  configKey: string,
  schemaIndex?: Map<string, SchemaEntry>,
): boolean {
  return schemaIndex?.get(configKey)?.requiresRestart === true
}

/** The pill itself, for a caller that already knows the field is boot-only. */
export function RestartRequiredBadge() {
  return (
    <span
      className="inline-flex items-center gap-1 text-[10px] text-warn-text bg-warn-subtle px-1.5 py-0.5 rounded"
      title={i18nT('components.restartRequiredBadge.tooltip')}
      data-testid="restart-required-badge"
    >
      <RotateCcw className="lucide-inline" />
      {i18nT('components.restartRequiredBadge.label')}
    </span>
  )
}

/** What the badge says for one part: "Changing this restarts <part>", the one thing a
 *  user notices (`consequence`), and the whole of what that restart interrupts. */
export interface PartRestartWords {
  label: string
  consequence: string
  interrupts: string
}

/* Keyed by the backend's part names (`config/component_parts.py::PARTS`), each
 * key written out so `[key-refs]` checks it; `test_every_part_has_dashboard_words`
 * fails a part with no entry here. */
const PART_WORDS: Readonly<Record<string, () => PartRestartWords>> = {
  cron_pool: () => ({
    label: i18nT('components.restartRequiredBadge.parts.cron_pool.label'),
    consequence: i18nT('components.restartRequiredBadge.parts.cron_pool.consequence'),
    interrupts: i18nT('components.restartRequiredBadge.parts.cron_pool.interrupts'),
  }),
  kas_engines: () => ({
    label: i18nT('components.restartRequiredBadge.parts.kas_engines.label'),
    consequence: i18nT('components.restartRequiredBadge.parts.kas_engines.consequence'),
    interrupts: i18nT('components.restartRequiredBadge.parts.kas_engines.interrupts'),
  }),
  mcp_broker: () => ({
    label: i18nT('components.restartRequiredBadge.parts.mcp_broker.label'),
    consequence: i18nT('components.restartRequiredBadge.parts.mcp_broker.consequence'),
    interrupts: i18nT('components.restartRequiredBadge.parts.mcp_broker.interrupts'),
  }),
  mcp_subscriptions: () => ({
    label: i18nT('components.restartRequiredBadge.parts.mcp_subscriptions.label'),
    consequence: i18nT('components.restartRequiredBadge.parts.mcp_subscriptions.consequence'),
    interrupts: i18nT('components.restartRequiredBadge.parts.mcp_subscriptions.interrupts'),
  }),
}

/** The catalog's words for part *name*, or `undefined` for a name this bundle does not know. */
export function partRestartWords(name: string | undefined): PartRestartWords | undefined {
  if (!name || !Object.prototype.hasOwnProperty.call(PART_WORDS, name)) return undefined
  return PART_WORDS[name]()
}

/** What a part restart costs, as text: the one sentence a user notices, and the rest
 *  of what it interrupts behind an info tip a tap or Tab opens. */
export function PartRestartConsequence({ words }: { words: PartRestartWords }) {
  return (
    // inline-flex: the tip's button is a flex box and would drop onto a line of its own.
    <span className="inline-flex items-center gap-1 text-[12px] leading-4 text-text" data-testid="restarts-part-consequence">
      <span>{words.consequence}</span>
      <InfoTip text={words.interrupts} />
    </span>
  )
}

/** The pill alone: the restart icon and "Changing this restarts <part>", in the accent tint. */
export function PartRestartPill({ words }: { words: PartRestartWords }) {
  return (
    <span
      className="inline-flex items-center gap-1 text-[10px] text-accent bg-accent-subtle px-1.5 py-0.5 rounded"
      data-testid="restarts-part-badge"
    >
      <RotateCcw className="lucide-inline" />
      {words.label}
    </span>
  )
}

/** The pill for a field whose part restarts alone, with what that restart costs beside it. */
export function RestartsPartBadge({ words }: { words: PartRestartWords }) {
  return (
    <span className="inline-flex flex-wrap items-center gap-x-1.5 gap-y-0.5">
      <PartRestartPill words={words} />
      <PartRestartConsequence words={words} />
    </span>
  )
}

/** A press that restarts a part, before the press: the part, the one thing a user
 *  notices, the rest behind an info tip, and, for a change to one Bot that restarts
 *  something every chat shares (`wide`), that it reaches every chat. */
export function PartRestartNote({ words, wide = false, testId = 'part-restart-note' }: {
  words: PartRestartWords
  wide?: boolean
  testId?: string
}) {
  return (
    <div data-card-row="" data-testid={testId} className="py-2">
      <p className="m-0 text-[13px] leading-5 font-medium text-text">
        <RotateCcw className="lucide-inline" aria-hidden="true" /> {words.label}
      </p>
      <p className="m-0 flex items-center gap-1 text-[13px] leading-5 text-text">
        <span>{words.consequence}</span>
        <InfoTip text={words.interrupts} />
      </p>
      {wide && (
        <p className="m-0 text-[13px] leading-5 text-text" data-testid={`${testId}-scope`}>
          {i18nT('components.restartRequiredBadge.gateway_wide')}
        </p>
      )}
    </div>
  )
}

/** A preview's part-restart rows (`restarts_part`, `restart_interrupts`, `restart_scope`)
 *  as the note's input, or `null` when they name no part this bundle has words for. */
export function partRestartFromRows(
  rows: ReadonlyArray<{ field?: string; part?: string }> | undefined,
): { words: PartRestartWords; wide: boolean } | null {
  const head = rows?.find(r => r.field === 'restarts_part')
  const words = partRestartWords(head?.part)
  if (!words) return null
  return { words, wide: !!rows?.some(r => r.field === 'restart_scope' && r.part === head?.part) }
}

export interface SchemaRestartBadgeProps {
  /** Dotted config path, e.g. `dashboard.url`. */
  configKey: string
  /** Schema index override; tests pass a Map instead of mounting a QueryClient. */
  schemaIndex?: Map<string, SchemaEntry>
}

/**
 * Renders the badge only when the schema entry for `configKey` is boot-only.
 * Returns `null` for a hot field, an unknown path, and a schema that has not
 * loaded yet.
 */
export function SchemaRestartBadge({ configKey, schemaIndex: schemaIndexProp }: SchemaRestartBadgeProps) {
  // The hook must run unconditionally; its result is used only when no prop came in.
  const { schema: hookSchema, error } = useConfigSchemaQuery()
  const schemaIndex = schemaIndexProp !== undefined ? schemaIndexProp : hookSchema
  if (schemaIndexProp === undefined && error) {
    // A failed schema fetch is not "no restart needed": without the schema the
    // badge cannot answer, and the user is told so instead of shown nothing.
    return (
      <>
        {/* No hand-off: this badge renders beside editable fields whose unsaved
            draft the hand-off's navigation would destroy — the Slack panel's
            `draft.command` and the Knowledge panel's `localPoolSize`. */}
        <ErrorNotice
          variant="inline"
          message={i18nT('components.restartRequiredBadge.schema_unavailable')}
          testId="restart-required-badge-error"
        />
      </>
    )
  }
  // A part this bundle has no words for shows nothing rather than a wrong hint; the
  // bundle ships with the backend, and the test above pins one entry per part.
  const component = schemaIndex?.get(configKey)?.restartsComponent
  if (component) {
    const words = partRestartWords(component)
    return words ? <RestartsPartBadge words={words} /> : null
  }
  if (!schemaRequiresRestart(configKey, schemaIndex)) return null
  return <RestartRequiredBadge />
}
