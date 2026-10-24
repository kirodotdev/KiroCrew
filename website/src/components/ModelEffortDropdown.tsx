import { useEffect } from 'react'
import { Trans } from 'react-i18next'
import { Settings2, Pin, Check, Ban, ChevronRight, LoaderCircle } from 'lucide-react'
import { Btn, Input, Slider, Toggle } from './ui'
import ErrorNotice from './ErrorNotice'
import ModelDropdownList, { type ModelItem } from './ModelDropdownList'
import ReasoningEffortDropdown, { useEffortLevels } from './ReasoningEffortDropdown'
import EffortOffOnAutoNote from './EffortOffOnAutoNote'
import SessionSwitchToggle from './SessionSwitchToggle'
import { KiroCliModelsSignInNotice, type KiroCliSignIn } from './KiroCliSignInInTerminal'
import { EFFORT_LEVELS, effortLabel } from '../lib/effort'
import { useJevRange, type JevRangeEdit } from './useJevRange'
import { routeModelPickerKeys } from './modelPickerKeyRouting'

import { useImeGuard } from '../hooks/useImeGuard'
import { useScrollEdgesY } from '../hooks/useScrollEdges'
import { i18nT } from '../i18n/t'

/** Bottom fade for a model list whose last visible row would otherwise be cut
 *  mid-line by whatever sits under it -- the list ends at the effort block's
 *  top border, and a half row against that border read as overlap. The
 *  gradient ends at a third of full opacity, not at nothing: a row that faded
 *  out completely read as no row at all, and a reader took the model below it
 *  for filtered out. Apply only while `useScrollEdgesY` reports content below
 *  the fold: a fade on a list that is fully visible dims a real last row for
 *  nothing. Shared with ChatPane's picker, which renders the same list. */
export const MORE_BELOW_MASK =
  '[mask-image:linear-gradient(to_bottom,black_calc(100%-20px),rgba(0,0,0,0.35))] [-webkit-mask-image:linear-gradient(to_bottom,black_calc(100%-20px),rgba(0,0,0,0.35))]'

interface Props {
  anchorRect: DOMRect
  dropdownRef: React.Ref<HTMLDivElement>
  inputRef: React.Ref<HTMLInputElement>
  models: ModelItem[]
  activeModel: string
  onSelectModel: (name: string) => void
  /** True while the model list's source is still being fetched (a remote-bound
   *  session's peer capability read in flight or re-polling). Forwarded to the
   *  list so an empty picker shows a loading row rather than "No matches". */
  modelsLoading?: boolean
  /** True when the model list's source READ failed outright (the peer
   *  capability request errored, not a per-field miss inside a good reply).
   *  Renders an `ErrorNotice` row: without it the failure would wear the
   *  empty list's "No matches" clothes and read as "this crew has no models". */
  modelsFailed?: boolean
  /** The failure row's text, when the list that failed is not a peer crew's. */
  modelsFailedMessage?: string
  /** In-place retry for that failure; omit to hide the button. */
  onRetryModels?: () => void
  /** True while that retry is in flight. The failed state persists until the
   *  refetch settles, so the Retry button disables and spins instead of
   *  sitting apparently dead under the unchanged error row. */
  retryingModels?: boolean
  /** Set while the list is short because kiro-cli itself is signed out
   *  (`/api/models` answered `kiro_prerequisite_required`): the picker says so
   *  and its button signs kiro-cli in. Omit for no such row. */
  kiroCliSignIn?: KiroCliSignIn
  filter: string
  setFilter: (v: string) => void
  onClose: () => void
  modelVisibilityError?: boolean
  onRetryModelVisibility?: () => void
  hasEffort: boolean
  /** No effort control because the session is on `auto`: say so where the
   *  slider would be (#11546). Ignored while `hasEffort` is true. */
  effortOffOnAuto?: boolean
  slot: string | null
  currentEffort: string
  /** Configured default effort for new sessions. Shown in the footer when the
   *  slot carries no override, so the row reflects what a turn would run at. */
  defaultEffort?: string
  /** Effort levels to offer instead of this machine's — set for a session whose
   *  turns run on a peer crew. Forwarded verbatim to the slider; see
   *  `ReasoningEffortDropdown`'s `levelsOverride`. */
  effortLevelsOverride?: string[]
  /** See ReasoningEffortDropdown's `writeEffort`. */
  writeEffort?: (level: string) => Promise<{ reasoning_effort?: string; model?: string } | undefined>
  /** See ReasoningEffortDropdown's `onWriteError`. */
  onWriteError?: (message: string) => void
  /** This gateway's slot's ultracode switch, when its session advertises one
   *  (`SessionSwitchToggle`). Omitted, no switch renders: a crew window's peer slot
   *  is not this gateway's to write. */
  ultracode?: boolean
  /** The same for the slot's Fast mode switch (the `fast` field). */
  fastMode?: boolean
  /** Why that switch cannot be turned on (the `fast_unavailable` field). */
  fastUnavailable?: string
  /** The same for the slot's Auto mode switch (the `auto_mode` field): it only
   *  turns off, and reads off, disabled, until the session restarts. */
  autoMode?: boolean
  onListKeyDown: (e: React.KeyboardEvent) => void
  /** Deep-link to the Settings row that sets the GLOBAL fallback model — the
   *  tier that applies to agents pinning no model of their own. Optional so
   *  call sites that have no router (or don't want the link) are unaffected —
   *  the row is simply not rendered. */
  onSetDefault?: () => void
  /** First-use shortcut to the persistent visible-model setting. */
  onManageModels?: () => void
  /** Pin the currently-active model as this agent's own default, in place. Omit
   *  to hide the row (e.g. surfaces with no agent in scope). */
  onPinToAgent?: () => void
  /** KiroCrew agent the pin row acts on; shown in its label. */
  agentName?: string
  /** Model the pin row would WRITE, named in its label. This is the slot's real
   *  model, which is not always the one the composer displays: when a pin is
   *  withheld (the account cannot run it) every display surface reads `auto`
   *  while the write still carries the pin, deliberately, so a degraded model
   *  list cannot clobber a valid pin. Naming it here is what keeps that split
   *  honest — the row states what it persists instead of letting the user assume
   *  it matches the chip. */
  pinModelName?: string
  /** True when the pinned model is withheld, so the row explains that instead of
   *  offering a write. Setting an agent default to a model the account cannot run
   *  has no upside and surfaces later as an unexplained switch, so the action is
   *  withdrawn rather than merely warned about. */
  pinModelUnavailable?: boolean
  /** True when that agent already pins the active model, so the row reports the
   *  state instead of offering a no-op write. */
  pinnedToAgent?: boolean
}

const WIDTH = 340
/** Model picker with reasoning effort embedded below the searchable model list. */
export default function ModelEffortDropdown({
  anchorRect, dropdownRef, inputRef, models, activeModel, onSelectModel,
  filter, setFilter, onClose, hasEffort, effortOffOnAuto = false, slot, currentEffort, onListKeyDown, onSetDefault, onManageModels,
  modelVisibilityError = false, onRetryModelVisibility,
  defaultEffort = '', effortLevelsOverride, onPinToAgent, agentName = '', pinModelName = '',
  pinModelUnavailable = false, pinnedToAgent = false, modelsLoading = false,
  modelsFailed = false, modelsFailedMessage, onRetryModels, retryingModels = false, kiroCliSignIn,
  writeEffort, onWriteError, ultracode, fastMode, fastUnavailable, autoMode,
}: Props) {
  const ime = useImeGuard()
  const jevRange = useJevRange(slot, models, activeModel, filter)
  const [attachList, listEdges, remeasureList] = useScrollEdgesY<HTMLDivElement>()
  // A filter narrowing `models` changes the list's scroll height without a
  // scroll or a box resize once the box sits at its max height, so re-measure
  // on every render as well.
  useEffect(remeasureList)
  // Right-align the dropdown to the button's right edge (clamped to viewport).
  const width = Math.min(WIDTH, window.innerWidth - 16)
  const left = Math.max(8, Math.min(anchorRect.right - width, window.innerWidth - width - 8))
  const maxHeight = Math.max(0, anchorRect.top - 12)

  return (
    // The dialog delegates list navigation from its filter and option rows, but
    // leaves the nested slider/switch to their native keyboard handlers (see
    // routeModelPickerKeys).
    // eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions
    <div
      ref={dropdownRef}
      role="dialog"
      aria-label={i18nT('components.modelEffortDropdown.model_list')}
      tabIndex={-1}
      onKeyDown={event => routeModelPickerKeys(event, ime.claimKey, onListKeyDown)}
      className="fixed z-[9999] flex flex-col bg-bg-elevated border border-border rounded-xl shadow-xl overflow-hidden animate-slide-up"
      style={{ width, maxHeight, bottom: window.innerHeight - anchorRect.top + 4, left }}
    >
          {/* Body column scrolls once the cap (space above the chip) drops
              below the fixed rows' own height, so the effort block is reached
              rather than clipped; the list is still the primary shrinking
              region (flex-1), floored at about two rows so a chip that sits
              high in a short pane never opens a picker with no model in it
              (the fixed rows scroll in this column instead). */}
          <div className="flex min-h-0 flex-1 flex-col overflow-y-auto p-1">
            <div className="shrink-0 px-1.5 pt-1.5 pb-1">
              <Input
                ref={inputRef}
                type="text"
                aria-label={i18nT('components.modelEffortDropdown.filter_models')}
                placeholder={i18nT('components.modelEffortDropdown.type_to_filter')}
                value={filter}
                {...ime.bindComposition<HTMLInputElement>()}
                onChange={e => setFilter(e.target.value)}
                className="w-full px-2 py-1 text-[13px]"
              />
            </div>
            {modelVisibilityError && (
              <div className="flex shrink-0 items-center gap-2 px-1.5 py-1">
                {/* No hand-off: the chat composer may contain an unsent draft.
                    Retrying in place preserves it. */}
                <ErrorNotice
                  className="min-w-0 flex-1"
                  variant="inline"
                  message={i18nT('pages.settings.chatPanel.failed_to_load_dashboard_config')}
                />
                {onRetryModelVisibility && (
                  <Btn type="button" className="shrink-0" onClick={onRetryModelVisibility}>
                    {i18nT('pages.settings.chatPanel.retry')}
                  </Btn>
                )}
              </div>
            )}
            {modelsFailed && (
              <div className="flex shrink-0 items-center gap-2 px-1.5 py-1">
                {/* No hand-off: the chat composer may contain an unsent draft.
                    Retrying in place preserves it. */}
                <ErrorNotice
                  className="min-w-0 flex-1"
                  variant="inline"
                  message={modelsFailedMessage ?? i18nT('components.modelEffortDropdown.models_failed')}
                />
                {onRetryModels && (
                  <Btn type="button" className="shrink-0" onClick={onRetryModels} disabled={retryingModels}>
                    {retryingModels && <LoaderCircle className="lucide-inline animate-spin" aria-hidden />}
                    {i18nT('pages.settings.chatPanel.retry')}
                  </Btn>
                )}
              </div>
            )}
            {kiroCliSignIn && <KiroCliModelsSignInNotice signIn={kiroCliSignIn} />}
            {/* Fade the list's bottom edge only while it has more rows below:
                a row half-hidden under the effort block's border read as
                overlap (see MORE_BELOW_MASK). */}
            <div ref={attachList} role="listbox" aria-label={i18nT('components.modelEffortDropdown.model_list')} className={`min-h-[96px] flex-1 max-h-[240px] overflow-y-auto ${listEdges.bottom ? MORE_BELOW_MASK : ''}`}>
              <ModelDropdownList models={models} activeModel={activeModel} onSelect={onSelectModel} loading={modelsLoading} failed={modelsFailed} jevRange={jevRange} />
            </div>
            {jevRange && <JevRangeError jevRange={jevRange} />}
            {onManageModels && <ManageModelsFooter onManage={onManageModels} />}
            {/* Room between the list's faded last row and this border: with
                the two touching, a row cut by the fold read as the effort block
                sitting ON the list. */}
            {hasEffort && slot && (
              <div className="mt-2 shrink-0 border-t border-border">
                <ReasoningEffortDropdown slot={slot} currentEffort={currentEffort} defaultEffort={defaultEffort} onClose={onClose} embedded levelsOverride={effortLevelsOverride} writeEffort={writeEffort} onWriteError={onWriteError} />
                {jevRange && <JevEffortSpan slot={slot} levelsOverride={effortLevelsOverride} jevRange={jevRange} />}
              </div>
            )}
            {!hasEffort && effortOffOnAuto && <EffortOffOnAutoNote />}
            {typeof ultracode === 'boolean' && slot && <SessionSwitchToggle key={`ultracode:${slot}`} slot={slot} option="ultracode" enabled={ultracode} />}
            {typeof fastMode === 'boolean' && slot && <SessionSwitchToggle key={`fast:${slot}`} slot={slot} option="fast" enabled={fastMode} unavailable={fastUnavailable} />}
            {typeof autoMode === 'boolean' && slot && <SessionSwitchToggle key={`auto_mode:${slot}`} slot={slot} option="auto_mode" enabled={autoMode} />}
            {onPinToAgent && agentName && (
              <Btn
                type="button"
                onClick={pinnedToAgent || pinModelUnavailable ? undefined : onPinToAgent}
                disabled={pinnedToAgent || pinModelUnavailable}
                aria-pressed={pinnedToAgent}
                className="w-full shrink-0 justify-between rounded-none border-x-0 border-b-0 px-3 py-2 text-[12px] text-muted disabled:hover:bg-transparent"
              >
                {/* Wraps rather than truncates. The label's whole job is to name
                    WHICH agent and WHICH model the write targets, and both
                    identifiers sit at the ends — an ellipsis eats exactly the
                    part that carries the meaning. English fits on one line, but
                    the disambiguating word costs 8-14 characters in the Romance
                    locales ("modelo predeterminado", "modèle par défaut"), so
                    those overflow 340px. The popover grows with its content, so
                    a second line is free. min-w-0 lets
                    the flex item shrink below its content; break-words is the
                    backstop for a model id longer than one line. */}
                <span className="min-w-0 text-left break-words">
                  {pinModelUnavailable
                    ? <Trans
                        i18nKey="components.modelEffortDropdown.pin_model_unavailable"
                        components={{ model: <span className="font-mono">{pinModelName}</span> }}
                      />
                    : pinnedToAgent
                    ? <Trans
                        i18nKey="components.modelEffortDropdown.default_for_agent"
                        components={{ agent: <span className="font-mono">{agentName}</span> }}
                      />
                    : <Trans
                        i18nKey="components.modelEffortDropdown.set_default_for_agent"
                        components={{
                          model: <span className="font-mono">{pinModelName}</span>,
                          agent: <span className="font-mono">{agentName}</span>,
                        }}
                      />}
                </span>
                {pinnedToAgent ? <Check className="lucide-inline text-accent" /> : pinModelUnavailable ? <Ban className="lucide-inline" /> : <Pin className="lucide-inline" />}
              </Btn>
            )}
            {onSetDefault && (
              <Btn
                type="button"
                onClick={onSetDefault}
                className="w-full shrink-0 justify-between rounded-b-lg rounded-t-none border-x-0 border-b-0 px-3 py-2 text-[12px] text-muted"
              >
                <span>{i18nT('components.modelEffortDropdown.set_default_for_new_sessions')}</span>
                <Settings2 className="lucide-inline" />
              </Btn>
            )}
          </div>
    </div>
  )
}

/** First-use shortcut; the permanent visibility control lives in Settings. */
export function ManageModelsFooter({ onManage }: { onManage: () => void }) {
  return (
    <Btn
      type="button"
      onClick={onManage}
      data-model-picker-manage
      data-option
      aria-label={i18nT('components.modelEffortDropdown.manage_visible_models')}
      className="w-full shrink-0 justify-between rounded-none border-x-0 border-b-0 px-3 py-2 text-[12px] text-muted"
    >
      <span className="flex items-center gap-2 text-left">
        <Settings2 className="lucide-inline shrink-0" />
        {i18nT('components.modelEffortDropdown.manage_visible_models')}
      </span>
      <span className="flex items-center gap-0.5 text-right text-[10px]">
        {i18nT('components.modelEffortDropdown.manage_in_settings')}
        <ChevronRight className="lucide-inline shrink-0" />
      </span>
    </Btn>
  )
}

/** A refused Jev range save; the picker already shows the stored range again. */
export function JevRangeError({ jevRange }: { jevRange: JevRangeEdit }) {
  if (!jevRange.error) return null
  return (
    <div className="shrink-0 px-1.5 py-1">
      <ErrorNotice
        variant="inline"
        askAgent
        title={i18nT('components.modelEffortDropdown.jev_range_save_failed')}
        message={jevRange.error.message}
      />
    </div>
  )
}

/** The lowest and highest effort Jev may route to, over the levels the range
 *  endpoint accepts. Each bound's "Use my level" switch stores '' (no bound) and
 *  disables its slider, and a move stops at the other slider's level. */
export function JevEffortSpan({ slot, levelsOverride, jevRange }: { slot: string; levelsOverride?: string[]; jevRange: JevRangeEdit }) {
  const levels = useEffortLevels(slot, levelsOverride)
  const { range, set } = jevRange
  // A stored bound the session does not offer stays on the axis, so it shows and can be moved off.
  const axis: string[] = EFFORT_LEVELS.filter(l => l && (levels.includes(l) || l === range.effort_min || l === range.effort_max))
  if (!axis.some(l => levels.includes(l))) return null
  const top = axis.length - 1
  const yours = i18nT('components.modelEffortDropdown.jev_your_level')
  const lowestMine = i18nT('components.modelEffortDropdown.jev_lowest_mine')
  const highestMine = i18nT('components.modelEffortDropdown.jev_highest_mine')
  const lo = axis.indexOf(range.effort_min)
  const hi = axis.indexOf(range.effort_max)
  return (
    <div className="flex flex-col gap-2.5 px-3 pb-2.5">
      <Slider
        label={i18nT('components.modelEffortDropdown.jev_lowest_effort')}
        showValue
        formatValue={v => (lo < 0 ? yours : effortLabel(axis[v]))}
        min={0}
        max={top}
        value={Math.max(lo, 0)}
        disabled={lo < 0}
        onChange={v => {
          const next = hi < 0 ? v : Math.min(v, hi)
          if (next !== lo) set({ ...range, effort_min: axis[next] })
        }}
      />
      <div className="flex items-center justify-between gap-2">
        <span className="text-[12px] text-text">{lowestMine}</span>
        <Toggle checked={lo < 0} onChange={on => set({ ...range, effort_min: on ? '' : axis[0] })} label={lowestMine} />
      </div>
      <Slider
        label={i18nT('components.modelEffortDropdown.jev_highest_effort')}
        showValue
        formatValue={v => (hi < 0 ? yours : effortLabel(axis[v]))}
        min={0}
        max={top}
        value={hi < 0 ? top : hi}
        disabled={hi < 0}
        onChange={v => {
          const next = Math.max(v, lo)
          if (next !== hi) set({ ...range, effort_max: axis[next] })
        }}
      />
      <div className="flex items-center justify-between gap-2">
        <span className="text-[12px] text-text">{highestMine}</span>
        <Toggle checked={hi < 0} onChange={on => set({ ...range, effort_max: on ? '' : axis[top] })} label={highestMine} />
      </div>
    </div>
  )
}
