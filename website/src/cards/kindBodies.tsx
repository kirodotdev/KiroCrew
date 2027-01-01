/**
 * Per-kind card bodies: the parts of a card that differ by kind. Everything the
 * gateway computed (changes, scope, risk, reason) is drawn by the shell; these
 * add only what a kind needs on top — a schedule's time zone and
 * real next run (or, for a one-shot, the one time it runs), a note that only one crewmate changes.
 */
import { useId, useRef } from 'react'
import { Link } from 'react-router-dom'
import { Trans } from 'react-i18next'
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
 *
 * Under them, a cost line when Apply restarts open chats whatever that box says:
 * the plan shares the server (its stub step resets the chats that need it) or stops
 * sharing it (the plan then restarts chats with the box unticked).
 */
export function McpServerOptions({ card, disabled, preview }: KindBodyProps) {
  const id = useId()
  const editable = card.status === 'pending' || card.status === 'failed'
  const off = disabled || !editable || !preview
  const offer = mcpShareOffer(card)
  const set = (patch: Record<string, unknown>) => { void preview?.({ ...card.params, ...patch }) }
  const restartsChats = card.plan.apply.some(s => s.method === 'POST' && (
    (s.path === '/api/mcp-gateway/servers/stub' && (s.body as { stub?: unknown } | undefined)?.stub === true)
    || (s.path === '/api/sessions/restart' && card.params.use_now === false)))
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
      {restartsChats && (
        <p className="m-0 text-[13px] leading-5 text-text" data-testid="change-card-mcp-restart-cost">
          {i18nT('components.changeCards.mcp_server_restart_cost')}
        </p>
      )}
    </div>
  )
}

/** One row of the hook card's scope list: 28px tall (`py-1` on a 20px line), so the
 *  rows read as one group and each stays over the 24px touch-target floor; the
 *  whole row is a label, so a finger hits it anywhere across the card. */
function ScopeRow({ id, label, checked, disabled, testId, onChange }: {
  id: string; label: string; checked: boolean; disabled: boolean; testId: string
  onChange: (checked: boolean) => void
}) {
  return (
    <li>
      <label htmlFor={id} className={`flex items-start gap-2 py-1 text-[13px] leading-5 [overflow-wrap:anywhere] ${disabled ? 'cursor-default text-muted' : 'cursor-pointer text-text'}`}>
        <span className="flex h-5 shrink-0 items-center">
          <Checkbox id={id} aria-label={label} data-testid={testId} checked={checked} disabled={disabled}
            onChange={e => onChange(e.target.checked)} />
        </span>
        <span className="min-w-0">{label}</span>
      </label>
    </li>
  )
}

/** The `field` of a `hook.create` card's scope offer row (`SCOPE_OFFER_FIELD`). */
export const HOOK_SCOPE_OFFER_FIELD = 'hook_scope_offer'

interface HookScopeOffer { bot: string; bot_name: string; folder: string; after: { bot: string; folder: string } }

function hookScopeOffer(card: Pick<Card, 'kind' | 'changes'>): HookScopeOffer | null {
  if (card.kind !== 'hook.create') return null
  const row = card.changes.find(c => c.field === HOOK_SCOPE_OFFER_FIELD) as unknown as HookScopeOffer | undefined
  return row && typeof row.after === 'object' && row.after ? row : null
}

/**
 * A `hook.create` card's scope: one box per place the gateway offered (this bot and
 * its tasks, this chat's folder) and one for every chat. Each tick re-previews the
 * card with `scope_bot` / `scope_folder`, so Create stores the scope the boxes show.
 * Every chat is ticked exactly when neither offered place is.
 */
/** The hook card's warning, with the Hooks page one press away: that is where the
 *  hook is turned off later, so the card names it as a link, not as a path. */
export function HookRiskNote() {
  return (
    <Trans
      i18nKey="components.changeCards.risk_hook"
      values={{ runs_before: i18nT('components.changeCards.field_hook_matcher') }}
      components={{ hooks: <Link to="/hooks" className="text-accent underline" data-testid="change-card-hooks-link" /> }}
    />
  )
}

export function HookScopeOptions({ card, disabled, preview }: KindBodyProps) {
  const id = useId()
  const before = useRef<{ bot: string; folder: string } | null>(null)
  const offer = hookScopeOffer(card)
  if (!offer) return null
  const editable = card.status === 'pending' || card.status === 'failed'
  const off = disabled || !editable || !preview
  const { bot, folder } = offer.after
  const all = !bot && !folder
  // The places ticked before All chats, so unticking it brings them back. While All
  // chats is ticked the places are shown unticked and locked: the card shows what
  // Create stores, and that is every chat.
  if (!all) before.current = { bot, folder }
  else before.current ??= { bot: offer.bot, folder: offer.bot ? '' : offer.folder }
  const restore = before.current
  const set = (patch: { scope_bot?: string; scope_folder?: string }) => {
    void preview?.({ ...card.params, scope_bot: bot, scope_folder: folder, ...patch })
  }
  return (
    <div className="mt-2" data-testid="change-card-hook-scope">
      <div className="text-[12px] leading-5 text-muted">{i18nT('components.changeCards.hook_scope_label')}</div>
      <ul className="m-0 list-none p-0">
        {offer.bot && (
          <ScopeRow id={`${id}-bot`} testId="change-card-hook-scope-bot"
            label={i18nT('components.changeCards.hook_scope_bot', { name: offer.bot_name })}
            checked={bot === offer.bot} disabled={off || all}
            onChange={checked => set({ scope_bot: checked ? offer.bot : '' })} />
        )}
        {offer.folder && (
          <ScopeRow id={`${id}-folder`} testId="change-card-hook-scope-folder"
            label={i18nT('components.changeCards.hook_scope_folder', { folder: offer.folder })}
            checked={folder === offer.folder} disabled={off || all}
            onChange={checked => set({ scope_folder: checked ? offer.folder : '' })} />
        )}
        <ScopeRow id={`${id}-all`} testId="change-card-hook-scope-all"
          label={i18nT('components.changeCards.hook_scope_all')}
          checked={all} disabled={off}
          onChange={checked => checked
            ? set({ scope_bot: '', scope_folder: '' })
            : set({ scope_bot: restore.bot, scope_folder: restore.folder })} />
      </ul>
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

/** Whether an `owner.action` card hands the Kiro API key saved for pods to the pods it
 * starts: switching pods to it (`pod_sign_in.set_mode`, mode `api_key`) or typing it. */
function handsOverKey(kind: unknown, facts: { mode?: unknown }): boolean {
  return kind === 'pod_sign_in.set_key' || (kind === 'pod_sign_in.set_mode' && facts.mode === 'api_key')
}

/**
 * The attach risk sentence of an `owner.action` card, in the dashboard's language. The
 * gateway names the sentence by its stable id (`facts.notice_id`, `attach_engine`'s
 * `ATTACH_NOTICE_ID` / `ATTACH_KEY_NOTICE_ID`) and gives the remote user; the title keeps
 * its English line. An id this build does not know shows no sentence. A card that hands
 * over the pods' key says what each pod keeps and what a pod is. Both say how to take the
 * yes back.
 */
function ownerActionNotice(kind: unknown, facts: unknown): { text: string; hint: string } {
  const none = { text: '', hint: '' }
  if (!facts || typeof facts !== 'object') return none
  if (handsOverKey(kind, facts as { mode?: unknown })) {
    return { text: '', hint: `${i18nT('components.changeCards.owner_action_key_hint')} ${i18nT('components.changeCards.owner_action_undo_key')}` }
  }
  const { notice_id: id, user } = facts as { notice_id?: unknown; user?: unknown }
  if (typeof user !== 'string' || !user) return none
  const values = { user }
  const text = id === 'attach_key_notice'
    ? i18nT('components.changeCards.owner_action_notice.attach_key_notice', values)
    : id === 'attach_notice'
      ? i18nT('components.changeCards.owner_action_notice.attach_notice', values)
      : ''
  const hint = `${i18nT('components.changeCards.owner_action_pod_hint', values)} ${i18nT('components.changeCards.owner_action_undo_attach')}`
  return text ? { text, hint } : none
}

/** The attach sentence and what a pod is, when the card has one, and what an unanswered
 * card does. */
export function OwnerActionNoticeBody({ card }: KindBodyProps) {
  const { text, hint } = ownerActionNotice(card.params.kind, card.params.facts)
  return (
    <>
      {text && <p className="m-0 pt-2 text-[12px] leading-5" data-testid="owner-action-notice">{text}</p>}
      {hint && <p className="m-0 pb-2 text-[12px] leading-5 text-muted" data-testid="owner-action-pod-hint">{hint}</p>}
      <p className="m-0 pb-2 text-[12px] leading-5 text-muted" data-testid="owner-action-unanswered">
        {i18nT('components.changeCards.owner_action_unanswered')}
      </p>
    </>
  )
}
