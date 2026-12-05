/**
 * Per-kind card bodies: the parts of a card that differ by kind. Everything the
 * gateway computed (changes, scope, risk, reason) is drawn by the shell; these
 * add only what a kind needs on top — a schedule's time zone and
 * real next run (or, for a one-shot, the one time it runs), a note that only one crewmate changes.
 */
import { useId } from 'react'
import { Link } from 'react-router-dom'
import { Checkbox } from '../components/ui'
import { i18nT } from '../i18n/t'
import { fmtDateTime, fmtUnit } from '../i18n/format'
import type { Card, CardChange } from '../api/cards'
import { cardTimezone, isOneShot, oneShotWhen } from './oneShot'
import { useCardAuthor } from './cardAuthor'

export interface KindBodyProps {
  card: Card
  disabled: boolean
  /** Re-preview the card with new params (an editable field the person changed). */
  preview?: (params: Record<string, unknown>) => unknown
}

/** The `field` of a goal card's Heartbeat checkbox row (`GOAL_HEARTBEAT_FIELD`). */
export const GOAL_HEARTBEAT_FIELD = 'heartbeat_offer'

/** A goal card's Heartbeat checkbox row, when the gateway offered one. */
export function goalHeartbeatOffer(card: Pick<Card, 'kind' | 'changes'>): CardChange | null {
  if (card.kind !== 'crewmate.goal') return null
  return card.changes.find(c => c.field === GOAL_HEARTBEAT_FIELD) ?? null
}

/** "30 min" / "1 hr" in the active locale, the Schedules tab's wording. */
const intervalText = (minutes: number) =>
  minutes < 60 ? fmtUnit(minutes, 'minute', { unitDisplay: 'short' }) : fmtUnit(minutes / 60, 'hour', { unitDisplay: 'short' })

/**
 * A key-value row of the card grid; dividers come from the grid parent. It adds
 * no horizontal inset, so its label starts on the card's one left edge. A
 * narrow card stacks the label above its value; a wide one gives labels a fixed
 * column wide enough that a two-word label does not wrap, values on the label's
 * baseline.
 */
export function CardRow({ label, children, id, testId }: { label: string; children: React.ReactNode; id?: string; testId?: string }) {
  return (
    <div data-card-row="" data-testid={testId} className="grid grid-cols-1 @min-[480px]:grid-cols-[8.5rem_minmax(0,1fr)] gap-x-4 gap-y-0.5 items-baseline py-2">
      <div className="min-w-0 text-[12px] leading-5 text-muted break-words" id={id}>{label}</div>
      <div className="min-w-0 text-[13px] leading-5 text-text break-words">{children}</div>
    </div>
  )
}

export function ScheduleBody({ card }: KindBodyProps) {
  // A change row that already moves the time zone shows it; a second, static
  // row would repeat the new value under the same label.
  const tzChanged = card.changes.some(c => c.field === 'timezone')
  const tz = cardTimezone(card)
  if (isOneShot(card)) {
    // A one-shot has no recurrence and no "next" run: one row says when it
    // runs, unless the change rows already carry it.
    const shown = card.changes.some(c => c.field === 'at')
    const at = card.params.at
    const when = oneShotWhen(card) ?? (typeof at === 'string' && at.trim() ? at : null)
    return (
      <>
        {tz && !tzChanged && <CardRow label={i18nT('components.changeCards.schedule_timezone')}>{tz}</CardRow>}
        {!shown && when && (
          <CardRow label={i18nT('components.changeCards.schedule_once')}>
            <span data-testid="change-card-once">{when}</span>
          </CardRow>
        )}
      </>
    )
  }
  return (
    <>
      {tz && !tzChanged && <CardRow label={i18nT('components.changeCards.schedule_timezone')}>{tz}</CardRow>}
      {card.next_run_at != null && (
        <CardRow label={i18nT('components.changeCards.schedule_next_run')}>
          {fmtDateTime(card.next_run_at, tz ? { timeZone: tz } : undefined)}
        </CardRow>
      )}
    </>
  )
}

export function OneCrewmateBody({ card }: KindBodyProps) {
  // The gateway's scope wins when it sends one; otherwise say what is true of
  // these kinds by construction.
  if (card.scope) return null
  return <p className="m-0 py-2 text-[12px] leading-5 text-muted">{i18nT('components.changeCards.scope_only_this')}</p>
}

/**
 * A goal card's Heartbeat option: while the mate's Heartbeat is off and was
 * never declined, a checkbox (checked by default) that turns it on with the
 * goal. It is an option of the Set goal press, so the card draws it after the
 * reason, just above the buttons (`CardKindSpec.Option`). Flipping it
 * re-previews the card with `heartbeat`, so the plan the gateway runs is always
 * the one the box shows.
 */
export function GoalHeartbeatOption({ card, disabled, preview }: KindBodyProps) {
  const id = useId()
  const offer = goalHeartbeatOffer(card)
  if (!offer) return null
  const minutes = typeof offer.interval === 'number' ? offer.interval : 60
  const editable = card.status === 'pending' || card.status === 'failed'
  return (
    <div className="mt-2" data-testid="change-card-goal-heartbeat">
      {/* One unit, the SettingsToggle label/description pattern: the note sits
          mt-0.5 under the label text, inside the same 44px tap target. */}
      <label htmlFor={`${id}-heartbeat`} className="flex min-h-11 items-start gap-2 cursor-pointer text-[13px] leading-5 text-text">
        {/* The shared Checkbox at its own size, centred on the label's first line. */}
        <span className="flex h-5 shrink-0 items-center">
          <Checkbox
            id={`${id}-heartbeat`}
            aria-label={i18nT('components.changeCards.goal_heartbeat_label')}
            data-testid="change-card-goal-heartbeat-box"
            checked={offer.after === true}
            disabled={disabled || !editable || !preview}
            aria-describedby={`${id}-heartbeat-note`}
            onChange={e => { void preview?.({ ...card.params, heartbeat: e.target.checked }) }}
          />
        </span>
        <span className="min-w-0">
          <span className="block">{i18nT('components.changeCards.goal_heartbeat_label')}</span>
          <span id={`${id}-heartbeat-note`} className="mt-0.5 block text-[12px] leading-5 text-muted" data-testid="change-card-goal-heartbeat-note">
            {i18nT('components.changeCards.goal_heartbeat_note', { interval: intervalText(minutes) })}
          </span>
        </span>
      </label>
    </div>
  )
}

/** The `field` of an `mcp.server` card's sharing offer row (`SHARE_OFFER_FIELD`). */
export const MCP_SHARE_OFFER_FIELD = 'share_offer'

/** An `mcp.server` card's sharing offer, when the gateway made one. */
export function mcpShareOffer(card: Pick<Card, 'kind' | 'changes'>): CardChange | null {
  if (card.kind !== 'mcp.server') return null
  return card.changes.find(c => c.field === MCP_SHARE_OFFER_FIELD) ?? null
}

/** One checkbox row of an option block: the shared Checkbox inside a 44px tap target. */
function OptionBox({ id, label, checked, disabled, testId, onChange, after }: {
  id: string; label: string; checked: boolean; disabled: boolean; testId: string
  onChange: (checked: boolean) => void; after?: React.ReactNode
}) {
  return (
    <div className="flex min-h-11 items-center gap-2 text-[13px] leading-5 text-text">
      <Checkbox id={id} aria-label={label} data-testid={testId} checked={checked} disabled={disabled}
        onChange={e => onChange(e.target.checked)} />
      <label htmlFor={id} className="cursor-pointer">{label}</label>
      {after}
    </div>
  )
}

/**
 * An `mcp.server` card's options, each a re-preview with its param flipped, so the
 * plan the gateway runs is the one the boxes show:
 *
 * - **Share this server with other chats and Bots**, with a Learn more link to the
 *   MCP page's Sharing view. The gateway offers it (the offer row) only for a server
 *   that is safe to share: one that does not use the chat's folder. It starts
 *   ticked on an add card: sharing is an optimization people would not find
 *   otherwise. Checked, Apply also turns
 *   sharing on for this Kiro Crew when it is off.
 * - **Restart open chats to use it** (`use_now`), checked by default. A remove
 *   card says **Restart open chats to stop using it**.
 */
export function McpServerOptions({ card, disabled, preview }: KindBodyProps) {
  const id = useId()
  const editable = card.status === 'pending' || card.status === 'failed'
  const off = disabled || !editable || !preview
  const offer = mcpShareOffer(card)
  const set = (patch: Record<string, unknown>) => { void preview?.({ ...card.params, ...patch }) }
  return (
    <div className="mt-2" data-testid="change-card-mcp-options">
      {offer && (
        <OptionBox id={`${id}-share`} testId="change-card-mcp-share-box"
          label={i18nT('components.changeCards.mcp_server_share')}
          checked={offer.after === true} disabled={off} onChange={checked => set({ share: checked })}
          after={
            <Link to="/mcp?view=sharing" className="text-[13px] text-accent hover:underline" data-testid="change-card-mcp-share-learn-more">
              {i18nT('components.changeCards.mcp_server_learn_more')}
            </Link>
          } />
      )}
      <OptionBox id={`${id}-use-now`} testId="change-card-mcp-use-now-box"
        label={card.params.action === 'remove'
          ? i18nT('components.changeCards.mcp_server_use_now_remove')
          : i18nT('components.changeCards.mcp_server_use_now')}
        checked={card.params.use_now !== false} disabled={off} onChange={checked => set({ use_now: checked })} />
    </div>
  )
}

/**
 * A `theme.install` card's one option: whether the press also selects the
 * installed pack. Default off — installing must not change the theme the
 * person is looking at unless they ask for it here.
 */
export function ThemeInstallOption({ card, disabled, preview }: KindBodyProps) {
  const id = useId()
  const editable = card.status === 'pending' || card.status === 'failed'
  return (
    <div className="mt-2" data-testid="change-card-theme-install-options">
      <OptionBox
        id={`${id}-select`}
        testId="change-card-theme-install-select"
        label={i18nT('components.changeCards.theme_install_select')}
        checked={card.params.select === true}
        disabled={disabled || !editable || !preview}
        onChange={checked => { void preview?.({ ...card.params, select: checked }) }}
      />
    </div>
  )
}

/**
 * The values a plan's `user` fills need, typed by the person (a secret's value).
 * They live only in the card's local state, are written only into the declared
 * fill field of the step that names them, and are cleared once that step is
 * sent. Never part of a preview, the cache or a log.
 */
export function UserInputs({ fields, values, onChange, disabled }: {
  fields: string[]
  values: Record<string, string>
  onChange: (field: string, v: string) => void
  disabled: boolean
}) {
  const id = useId()
  const author = useCardAuthor()
  return (
    <>
      {fields.map(field => (
        <div key={field} className="flex flex-col gap-1 py-2">
          <label htmlFor={`${id}-${field}`} className="text-[12px] text-muted">{i18nT('components.changeCards.secret_label')}</label>
          <input
            id={`${id}-${field}`}
            aria-label={i18nT('components.changeCards.secret_label')}
            type="password"
            autoComplete="new-password"
            spellCheck={false}
            value={values[field] ?? ''}
            disabled={disabled}
            onChange={e => onChange(field, e.target.value)}
            data-testid={`change-card-input-${field}`}
            className="min-h-11 w-full rounded-md border border-border bg-bg px-3 text-[13px] text-text focus:outline-none focus:border-accent disabled:opacity-50"
          />
          <p className="m-0 text-[12px] text-muted">{i18nT('components.changeCards.secret_hint', { name: author })}</p>
        </div>
      ))}
    </>
  )
}

export function NoBody() {
  return null
}
