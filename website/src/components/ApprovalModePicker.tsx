import { useContext, useEffect, useId, useRef, useState } from 'react'
import { offlineProps } from '../utils/offline'
import { usePaneOnline } from '../lib/offlineReading'
import { useNavigate } from 'react-router-dom'
import { QueryClientContext } from '@tanstack/react-query'
import { ShieldCheck, BookOpen, Handshake, Rocket, Check, BadgeCheck } from 'lucide-react'
import { DropdownMenu, DropdownMenuTrigger, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator } from './ui/dropdown-menu'
import { Popover, PopoverAnchor, PopoverContent } from './ui/popover'
import { useAppDispatch, useAppSelector } from '../store'
import { changeApprovalMode } from '../store/dashboardSlice'
import { api } from '../api/client'
import { ApiError } from '../api/apiError'
import { useCanSetApprovalModes, useChatYoloGate } from './approvalModeGate'
import { safeSetItem } from '../utils/safeStorage'
import { settingsPath } from './settingsPath'
import ErrorNotice, { ErrorNoticeMenuItem } from './ErrorNotice'

import { i18nT } from '../i18n/t'
import { uiLocation } from '../uiLocations/uiLocation'
import { activeElementIsEditable } from '../utils/editableTarget'
import { pickRefusalNotice, slotTrustIsScoped } from '../utils/slotApprovalMode'
import { guideTrustRoot, GuideTrustRootProvider } from '../guide/trustRoot'
import TrustDefaultTip from './TrustDefaultTip'
import { recordManualTrustPick } from './trustDefaultTipRecord'
import { APPROVAL_MODES_ANCHOR } from './approvalModeLinks'

/** Single source of truth for approval-mode presentation.
 *
 *  Only the language-INDEPENDENT metadata (key, icon, colour) lives at module
 *  scope. Human-readable strings are resolved through `i18nT` at RENDER time via
 *  `segmentText()` — a module-level constant would freeze them in whichever
 *  language was active at import and never re-translate on a language switch. */
export const APPROVAL_SEGMENTS = [
  { key: 'normal' as const, icon: <ShieldCheck size={13} />, color: '' },
  { key: 'trust_reads' as const, icon: <BookOpen size={13} />, color: 'text-accent' },
  // Offered only while the slot's KAS session offers it (the `approveForMe` prop).
  // Placed by how much it lets through: past Reads, before Trust.
  { key: 'approve_for_me' as const, icon: <BadgeCheck size={13} />, color: 'text-warn' },
  { key: 'trust' as const, icon: <Handshake size={13} />, color: 'text-ok' },
  { key: 'yolo' as const, icon: <Rocket size={13} />, color: 'text-danger' },
]

export type ApprovalModeKey = (typeof APPROVAL_SEGMENTS)[number]['key']

/** Localized label / tooltip / description for a segment, read at call time.
 *  Static literal keys (no runtime assembly) keep the dead-key and dynamic-key
 *  i18n guards happy. */
export function segmentText(key: ApprovalModeKey): { label: string; desc: string } {
  switch (key) {
    case 'trust_reads':
      return {
        label: i18nT('components.approvalModePicker.reads_label'),
        desc: i18nT('components.approvalModePicker.reads_desc'),
      }
    case 'trust':
      return {
        label: i18nT('components.approvalModePicker.trust_label'),
        desc: i18nT('components.approvalModePicker.trust_desc'),
      }
    case 'yolo':
      return {
        label: i18nT('components.approvalModePicker.yolo_label'),
        desc: i18nT('components.approvalModePicker.yolo_desc'),
      }
    case 'approve_for_me':
      return {
        label: i18nT('components.approvalModePicker.approve_for_me_label'),
        desc: i18nT('components.approvalModePicker.approve_for_me_desc'),
      }
    case 'normal':
    default:
      return {
        label: i18nT('components.approvalModePicker.normal_label'),
        desc: i18nT('components.approvalModePicker.normal_desc'),
      }
  }
}

/** The one short line under a mode's name. The full text of each mode lives in
 *  Settings > Security > How approvals work, which the menu links to. */
export function segmentLine(key: ApprovalModeKey): string {
  switch (key) {
    case 'trust_reads': return i18nT('components.approvalModePicker.reads_line')
    case 'approve_for_me': return i18nT('components.approvalModePicker.approve_for_me_line')
    case 'trust': return i18nT('components.approvalModePicker.trust_line')
    case 'yolo': return i18nT('components.approvalModePicker.yolo_line')
    case 'normal':
    default: return i18nT('components.approvalModePicker.normal_line')
  }
}

/** One mode row: icon, name, the check when picked, and one short line under
 *  the name, with the icon centred on both lines. The line is row text, so it
 *  is read with the row. A row the policy blocks says why in place of the line. */
function ModeRow({ segment, selected, blocked, locked = false, offline = false, onSelect }: {
  segment: (typeof APPROVAL_SEGMENTS)[number]
  selected: boolean
  blocked: boolean
  /** Whole-gateway YOLO holds every chat: the row is shown, not picked. */
  locked?: boolean
  /** The pane went offline with the menu open: the row dims and names why. */
  offline?: boolean
  onSelect: (e: Event) => void
}) {
  const t = segmentText(segment.key)
  const accent = segment.key === 'yolo' ? 'text-danger' : 'text-accent'
  return (
    <DropdownMenuItem
      disabled={blocked || locked}
      {...(offline ? offlineProps(false, i18nT('utils.offline.change_approval_modes')) : {})}
      offline={offline || undefined}
      onSelect={onSelect}
      data-testid={`approval-mode-row-${segment.key}`}
    >
      {/* The row's own spacing lives on this wrapper, not the item: the item keeps
          its py-1.5, and py-0.5 here makes the two-line row's 8px. */}
      <span className="flex w-full min-w-0 items-center gap-2.5 py-0.5">
        {/* Plain like the other rows; only YOLO keeps its color here. The footer
            trigger still shows Approve for me in its own color. */}
        <span className={`shrink-0 ${segment.key === 'yolo' ? segment.color : ''}`}>{segment.icon}</span>
        <span className="flex flex-col min-w-0 flex-1">
          <span className="flex items-center gap-1.5">
            <span className={`font-medium ${segment.key === 'yolo' ? 'text-danger' : selected ? 'text-accent' : ''}`}>{t.label}</span>
            {selected && <Check size={12} className={`shrink-0 ${accent}`} />}
          </span>
          <span className="text-[11.5px] font-normal text-muted leading-snug">
            {blocked ? i18nT('components.approvalModePicker.mode_disabled_by_policy') : segmentLine(segment.key)}
          </span>
        </span>
      </span>
    </DropdownMenuItem>
  )
}

/** Approval-mode picker (Normal / Reads / Approve for me / Trust) for the chat footer.
 *
 *  Self-contained Radix DropdownMenu using the standard shadcn panel and item
 *  styling: renders its own trigger pill and dispatches changeApprovalMode
 *  itself. Radix supplies positioning, outside-click + Escape dismiss,
 *  arrow-key roving and focus return.
 *
 *  A row sets this chat's mode, and only this chat's. The mode new chats start
 *  on (`dashboard.default_approval_mode`) is set in Settings > Chat > Sessions,
 *  which the "Change default mode" link at the bottom opens (the owner's, local
 *  chats only). "View mode details" opens the full text of every mode.
 *
 *  YOLO is set in Settings > Security. Per chat, a red YOLO row under a
 *  separator turns it on for this chat (Settings already asked the YOLO
 *  confirmation). Whole gateway, the menu is locked and links to Settings. */
/** Set once the user has ever OPENED the approval-mode picker (any route:
 *  trigger click, the approval bar's hint link, or the nudge). The approval
 *  bar's discoverability hint keys off this: discoverability is achieved the
 *  moment the picker opens, so a user who saw the options and deliberately
 *  stayed on Normal is not nagged on every later approval. */
export const APPROVAL_MODE_ADJUSTED_LS_KEY = 'mc-approval-mode-adjusted'

/** How long the spotlight ring stays on the trigger after an external
 *  open request, so the user's eye lands on where the control lives. */
const SPOTLIGHT_MS = 2000

/** A session on ANOTHER machine (the crew window): the picker reads and writes
 *  that machine's slot, never this gateway's. Only the per-session modes are
 *  offered: YOLO is the other machine's own app-wide switch. That machine's
 *  policy, not this one's, answers the write; this one's hides no row. */
export interface ApprovalModeRemote {
  /** Rejects only on THAT machine's policy refusal, which the menu shows as
   *  it shows a local one; the host reports every other failure itself. */
  write: (mode: 'normal' | 'trust_reads' | 'trust') => Promise<unknown>
  /** The slot's Trust comes from an app's expiring grant, not the person's flag. */
  trustScoped: boolean
  /** Shown, in place of the rows, while that machine is in YOLO. */
  note: string
}

type ApprovalModePickerProps = {
  mode: string; slotKey: string; compact?: boolean
  remote?: ApprovalModeRemote
  /** Where focus goes after a PICK closes the menu. Radix's default returns
   *  focus to the trigger, which is right for a cancel (Escape, outside click:
   *  the user goes back to where they were) but wrong for a pick: the trigger
   *  is a button, so the Enter the user means as "send" re-opens the menu
   *  (#18313). The host owns the composer, so it decides; returning `true`
   *  means it took focus (and Radix's trigger return is suppressed), `false`
   *  (e.g. on touch, where focusing the box pops the keyboard) keeps the
   *  default. Cancels never consult this. */
  onPicked?: () => boolean
  /** A2: increment to open the menu from outside (the approval bar's
   *  "adjust approval mode" hint) and flash a spotlight ring on the trigger,
   *  teaching where the control lives. 0 / undefined = inert. */
  openSignal?: number
  /** B2: render a one-time anchored callout above the trigger nudging the
   *  user toward the mode picker after repeated manual approvals. */
  nudge?: boolean
  /** Called when the nudge is dismissed for good — by its buttons or ANY
   *  menu open (the user has answered the callout's question either way). */
  onNudgeDismiss?: () => void
  /** Called on Escape instead of onNudgeDismiss: a reflexive Escape aimed at
   *  the composer should hide the one-time callout for this sitting, not
   *  spend it forever unseen. Falls back to onNudgeDismiss when unset. */
  onNudgeHide?: () => void
  /** The slot's KAS approve-for-me read-back. `undefined` while its session
   *  offers no such option, which keeps the row out of the menu. */
  approveForMe?: boolean
}

/** The approval mode is the agent's own ceiling: the picker and what it portals are a trust-root region. */
export default function ApprovalModePicker(props: ApprovalModePickerProps) {
  return <GuideTrustRootProvider><ApprovalModePickerBody {...props} /></GuideTrustRootProvider>
}

function ApprovalModePickerBody({ mode, slotKey, compact, openSignal, nudge, onNudgeDismiss, onNudgeHide, onPicked, remote, approveForMe }: ApprovalModePickerProps) {
  const policyRefusedId = useId()
  const paneOnline = usePaneOnline()
  const dispatch = useAppDispatch()
  const navigate = useNavigate()
  const yoloScope = useAppSelector(s => s.dashboard.status?.yolo_scope)
  // Auto-approve modes the `approval_modes` policy scope forbids (a subset of
  // trust_reads/trust/yolo). Absent/empty => every mode selectable, so the
  // solo-operator default is unchanged. `normal` is the interactive floor and
  // is never in this list. Denied modes are HIDDEN from the menu below rather
  // than shown disabled — server-side enforcement remains the source of truth.
  // A remote session follows ITS machine's policy, which answers the write.
  const localDisabledModes = useAppSelector(s => s.dashboard.status?.disabled_approval_modes)
  const disabledModes = (remote ? undefined : localDisabledModes) ?? []
  const isModeBlocked = (k: string) => disabledModes.includes(k)
  // A mode ALREADY selected when the policy lands is the one exception to
  // hiding. The trigger renders `mode` unfiltered, so hiding its row too would
  // put "Trust" on the button with no Trust row and no checkmark anywhere in the
  // menu — the control would contradict itself with no explanation. The row
  // stays, disabled and labelled, until the user picks something else.
  // Remotely, YOLO is never a row, and while the other machine is IN YOLO no
  // row is offered: a Normal pick there would end YOLO for all its sessions.
  // Approve for me is a local KAS session's own option: never a remote row, and
  // drawn only while the session offers it (or still reads it on).
  // YOLO is never one of these rows: per chat it has its own row below.
  const isModeVisible = (k: string) => k !== 'yolo' && (k !== 'approve_for_me' || (!remote && (approveForMe !== undefined || mode === k)))
    && (!remote || mode !== 'yolo') && (!isModeBlocked(k) || k === mode)
  // The "Change default mode" link and the per-chat YOLO row: the same gate as
  // the Default Approval Mode setting (`useCanSetApprovalModes`).
  const ownerControls = useCanSetApprovalModes(!!remote)
  // A Shared Crew teammate in a session gets this chat's own YOLO row too.
  const gate = useChatYoloGate(!!remote, slotKey)
  const gateCheckFailedId = useId()
  // Whole-gateway YOLO holds every chat until Settings turns it off.
  const gatewayLocked = !remote && yoloScope === 'gateway'
  const chatYoloOffered = gate.can && yoloScope === 'chat' && !isModeBlocked('yolo')
  // Absent outside a QueryClientProvider (a bare picker in a test): nothing to refresh.
  const queryClient = useContext(QueryClientContext)
  // Set when the gateway refuses a pick with 403 `mode_disabled_by_policy`.
  // Reachable in the load race before the first status frame arrives, when
  // `disabled_approval_modes` is still undefined and every mode renders: without
  // this the click does nothing at all, silently.
  const [policyRefused, setPolicyRefused] = useState('')
  // Why a pick failed (Approve for me on a running turn, this chat's YOLO, the
  // network): shown in the menu, which re-opens, so the click never does nothing.
  const [pickFailed, setPickFailed] = useState('')
  const pickFailedId = useId()
  const [open, setOpen] = useState(false)
  const [spotlight, setSpotlight] = useState(false)
  const spotlightTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  // Focus home for the nudge callout's dismissal, and the read the popover's
  // close-focus handler needs (state would be stale inside Radix's callback).
  const triggerBtnRef = useRef<HTMLButtonElement>(null)
  const openRef = useRef(false)
  // Set by `pick` just before it closes, read once by the menu's
  // onCloseAutoFocus: that callback cannot tell a pick-close from a cancel-close
  // on its own, and only the pick hands focus to the composer.
  const closingFromPickRef = useRef(false)
  openRef.current = open

  // Any open counts as discovery (and answers an active nudge) — route
  // through onOpenChange so every open path shares one semantics.
  const openMenu = () => onOpenChange(true)
  const spotlightNow = () => {
    setSpotlight(true)
    if (spotlightTimer.current) clearTimeout(spotlightTimer.current)
    spotlightTimer.current = setTimeout(() => setSpotlight(false), SPOTLIGHT_MS)
  }

  // External open request (approval-bar hint): open the real menu and flash
  // a ring on the trigger. Skip the initial mount value so a remount (slot
  // switch) does not replay a stale signal.
  const lastSignal = useRef(openSignal ?? 0)
  useEffect(() => {
    if (openSignal === undefined || openSignal === lastSignal.current) return
    lastSignal.current = openSignal
    if (openSignal > 0) {
      openMenu()
      spotlightNow()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [openSignal])
  useEffect(() => () => { if (spotlightTimer.current) clearTimeout(spotlightTimer.current) }, [])

  const display = APPROVAL_SEGMENTS.find(s => s.key === mode) || APPROVAL_SEGMENTS[0]
  const displayText = segmentText(display.key)
  // Trust that comes from an app's expiring grant, not the person's own flag.
  const slot = useAppSelector(s => s.dashboard.slots?.find(x => x.key === slotKey))
  const scopedTrust = mode === 'trust' && (remote ? remote.trustScoped : slotTrustIsScoped(slot))
  const scopedTooltip = scopedTrust ? i18nT('components.approvalModePicker.trust_scope_tooltip') : ''

  // Settings > Chat > Sessions, its Default Approval Mode row highlighted.
  const openDefaultMode = () => { navigate(settingsPath({ tab: 'chat', sub: 'sessions', highlight: 'key:dashboard.default_approval_mode' })) }

  const onOpenChange = (o: boolean) => {
    setOpen(o)
    // A teammate's access check that failed is read again on each open.
    if (o && gate.checkFailed) void gate.retry()
    if (o) {
      // Opening by any route (trigger click included) is discovery — see
      // APPROVAL_MODE_ADJUSTED_LS_KEY. Writing here also covers keyboard opens.
      safeSetItem(APPROVAL_MODE_ADJUSTED_LS_KEY, '1')
      // And it answers an active callout: without this, a trigger-click open
      // only HID the callout (open gates its render), so closing the menu
      // without picking resurrected the "one interruption total" nudge.
      if (nudge) onNudgeDismiss?.()
    }
  }

  const failureCode = (e: unknown): string => {
    const body = e instanceof ApiError ? e.body : ''
    try { return JSON.parse(body || '{}')?.code ?? '' } catch { return '' }
  }

  const pick = (m: ApprovalModeKey) => {
    // A menu left open as the pane went offline: the trigger is marked, its rows
    // are not, so refuse the write here.
    if (!paneOnline) return
    setPolicyRefused('')
    setPickFailed('')
    if (remote) {
      // YOLO is never offered remotely. Every other pick is written, even one
      // matching the shown mode: an earlier pick may still be on its way.
      if (m !== 'yolo' && m !== 'approve_for_me') {
        remote.write(m).catch(() => { setPolicyRefused(m); onOpenChange(true) })
      }
      closingFromPickRef.current = true
      onOpenChange(false)
      return
    }
    // The slot's selection-capabilities read carries approve-for-me: refresh it so
    // the trigger shows what the session reads back after this pick.
    const refreshSession = () => { void queryClient?.invalidateQueries({ queryKey: ['slot-selection-capabilities', slotKey] }) }
    if (m === 'approve_for_me') {
      api.chatSlotApproveForMe(slotKey, true).then(refreshSession, (e: unknown) => {
        const code = failureCode(e)
        if (code === 'mode_disabled_by_policy') setPolicyRefused(m)
        else if (pickRefusalNotice({ code })) setPickFailed(pickRefusalNotice({ code }))
        else if (code === 'turn_in_flight') setPickFailed(i18nT('components.approvalModePicker.approve_for_me_busy'))
        else if (code === 'approve_for_me_not_owners') setPickFailed(i18nT('components.approvalModePicker.approve_for_me_not_owners'))
        else setPickFailed(i18nT('components.approvalModePicker.approve_for_me_failed'))
        onOpenChange(true)
        refreshSession()
      })
      closingFromPickRef.current = true
      onOpenChange(false)
      return
    }
    void dispatch(changeApprovalMode({ mode: m, slot: slotKey })).then(r => {
      if (approveForMe !== undefined) refreshSession()
      if (m === 'trust' && mode !== 'trust' && r.meta.requestStatus === 'fulfilled') recordManualTrustPick(slotKey)
      // Only a POLICY refusal is held open and reported here. Any other failure
      // keeps the existing close-and-move-on behaviour: it is transient and
      // retrying the same click is the natural response, whereas a policy denial
      // will never succeed and the user needs to be told why.
      if (r.meta.requestStatus === 'rejected'
          && (r.payload as { code?: string } | undefined)?.code === 'mode_disabled_by_policy') {
        // Re-open so the note below is actually on screen: the menu was closed
        // optimistically, and the refusal renders inside it.
        setPolicyRefused(m)
        onOpenChange(true)
      } else if (r.meta.requestStatus === 'rejected' && pickRefusalNotice(r.payload)) {
        // The mode was not saved, or a newer pick in this chat replaced it: the chat
        // kept its mode, so say so and keep the menu open to try again.
        setPickFailed(pickRefusalNotice(r.payload))
        onOpenChange(true)
      } else if (r.meta.requestStatus === 'rejected' && m === 'yolo') {
        // This chat's YOLO was refused (not offered here, or not armed): say so.
        setPickFailed(i18nT('components.approvalModePicker.chat_yolo_failed'))
        onOpenChange(true)
      }
    })
    // Close optimistically for the overwhelmingly common success case — a menu
    // that lingered on every pick while a round-trip completed would feel broken
    // — and re-open only on the policy refusal above.
    closingFromPickRef.current = true
    onOpenChange(false)
  }

  return (
    // B2 callout: a Radix Popover anchored to the picker, portalled and
    // collision-clamped by Radix itself (the composer's scrollable control
    // row clips absolute children, and hand-rolled fixed positioning had to
    // re-derive the clamping Radix already owns — this component already
    // trusts the same machinery for its own menu).
    <>
    <TrustDefaultTip anchorRef={triggerBtnRef} slotKey={slotKey} remote={!!remote} busy={open || !!nudge} onOpen={openDefaultMode} />
    <Popover open={!!nudge && !open}>
      <PopoverAnchor asChild>
        <div className="inline-flex shrink-0">
    <DropdownMenu open={open} onOpenChange={onOpenChange}>
      <DropdownMenuTrigger asChild>
        {/* Chrome type ("Normal" / "Reads" / "Trust" / "YOLO" are labels), so no
            `font-mono` — that pinned `var(--mono)`, which the Font Family
            setting never writes. */}
        <button className={`h-7 px-2 rounded-lg text-[12px] text-muted hover:text-text hover:bg-bg-hover flex items-center gap-1 cursor-pointer transition-all bg-transparent border-none shrink-0 whitespace-nowrap outline-hidden focus-visible:outline-solid focus-visible:outline-2 focus-visible:outline-accent/50 focus-visible:-outline-offset-2 ${spotlight || (nudge && !open) ? 'ring-2 ring-accent/60 bg-bg-hover text-text' : ''}`} title={scopedTooltip || i18nT('components.approvalModePicker.approval_mode')} aria-label={i18nT('components.approvalModePicker.approval_mode_aria', { mode: displayText.label })} {...(paneOnline ? {} : offlineProps(false, i18nT('utils.offline.change_approval_modes')))} {...uiLocation('composer.approval-mode', triggerBtnRef)} {...guideTrustRoot}>
          <span className={`shrink-0 ${display.color}`}>{display.icon}</span>
          {!compact && <span className={display.key === 'yolo' ? 'text-danger' : ''}>{displayText.label}</span>}
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent
        side="top"
        align="start"
        collisionPadding={8}
        className="w-[min(320px,calc(100vw-16px))]"
        {...guideTrustRoot}
        onCloseAutoFocus={e => {
          // See `onPicked`. The flag is consumed here so a later cancel-close
          // (or the policy-refusal re-open followed by Escape) falls back to
          // Radix's return-to-trigger.
          const fromPick = closingFromPickRef.current
          closingFromPickRef.current = false
          if (fromPick && onPicked?.()) e.preventDefault()
        }}
      >
        {/* Modes the `approval_modes` policy denies are hidden outright — a
            hidden control can't be probed or asked about, and `normal` (the
            interactive floor) is never deniable, so the list is never empty.
            The ONE exception is a denied mode that is still the active one:
            the trigger renders it regardless, so its row stays (disabled, with
            the reason) rather than leaving the button label unexplained.
            Server-side enforcement (api_chat_mode 403, the slot-approve gate,
            safety_override arming) stays the source of truth. */}
        {gatewayLocked && (
          <>
            <div className="px-2 py-1.5 text-[12px] text-danger" data-testid="approval-mode-gateway-yolo">
              {i18nT('components.approvalModePicker.gateway_yolo_locked')}
            </div>
            <DropdownMenuItem
              onSelect={() => { navigate(settingsPath({ tab: 'security', sub: 'approval' })) }}
            >
              <span className="text-[12px] text-accent">{i18nT('components.approvalModePicker.open_settings')}</span>
            </DropdownMenuItem>
            <DropdownMenuSeparator />
          </>
        )}
        {APPROVAL_SEGMENTS.filter(s => isModeVisible(s.key)).map(s => {
          const blocked = isModeBlocked(s.key)
          return (
            <ModeRow
              key={s.key}
              segment={s}
              selected={s.key === mode}
              blocked={blocked}
              locked={gatewayLocked}
              offline={!paneOnline}
              onSelect={e => {
                // Belt-and-braces with `disabled`: a denied mode must never reach
                // `pick()`, whose PUT the gateway answers with 403.
                if (blocked || gatewayLocked || !paneOnline) { e.preventDefault(); return }
                pick(s.key)
              }}
            />
          )
        })}
        {chatYoloOffered && (
          <>
            <DropdownMenuSeparator />
            <ModeRow
              segment={APPROVAL_SEGMENTS[APPROVAL_SEGMENTS.length - 1]}
              selected={mode === 'yolo'}
              blocked={false}
              offline={!paneOnline}
              onSelect={e => {
                if (mode === 'yolo' || !paneOnline) { e.preventDefault(); return }
                pick('yolo')
              }}
            />
          </>
        )}
        {/* The shared error surface, not a hand-written line. A 403 from the
            policy gate is a rejected request like any other, and rolling our own
            <div> here dropped the agent hand-off the rest of the dashboard
            offers. `inline` because this sits inside the menu's own flow rather
            than as a boxed banner. */}
        {remote && mode === 'yolo' && <div className="px-2 py-1.5 text-[11px] text-muted" data-testid="approval-mode-remote-note">{remote.note}</div>}
        {policyRefused && (
          <>
            <ErrorNotice
              id={policyRefusedId}
              variant="inline"
              className="px-2 py-1.5"
              message={i18nT('components.approvalModePicker.mode_disabled_by_policy')}
            />
            <ErrorNoticeMenuItem
              Item={DropdownMenuItem}
              message={i18nT('components.approvalModePicker.mode_disabled_by_policy')}
              describedBy={policyRefusedId}
            />
          </>
        )}
        {gate.checkFailed && (
          <>
            <ErrorNotice
              id={gateCheckFailedId}
              variant="inline"
              className="px-2 py-1.5"
              message={i18nT('components.approvalModePicker.access_check_failed')}
            />
            {/* The same retry Settings offers; the menu stays open for its answer. */}
            <DropdownMenuItem
              aria-describedby={gateCheckFailedId}
              onSelect={event => { event.preventDefault(); void gate.retry() }}
            >
              {i18nT('pages.settings.chatPanel.retry')}
            </DropdownMenuItem>
            <ErrorNoticeMenuItem
              Item={DropdownMenuItem}
              message={i18nT('components.approvalModePicker.access_check_failed')}
              describedBy={gateCheckFailedId}
            />
          </>
        )}
        {pickFailed && (
          <>
            <ErrorNotice
              id={pickFailedId}
              variant="inline"
              className="px-2 py-1.5"
              message={pickFailed}
            />
            <ErrorNoticeMenuItem
              Item={DropdownMenuItem}
              message={pickFailed}
              describedBy={pickFailedId}
            />
          </>
        )}
        {/* The full text of every mode, and the mode new chats start on, live in
            Settings. Remotely both belong to the other machine. */}
        {!remote && (
          <>
            <DropdownMenuSeparator />
            <div className="flex items-center justify-between gap-2">
              <DropdownMenuItem
                data-testid="approval-mode-how-link"
                onSelect={() => { navigate(`${settingsPath({ tab: 'security', sub: 'approvalFlow' })}#${APPROVAL_MODES_ANCHOR}`) }}
              >
                <span className="text-[12px] text-accent underline underline-offset-2">{i18nT('components.approvalModePicker.how_approvals_work_link')}</span>
              </DropdownMenuItem>
              {ownerControls && (
                <DropdownMenuItem
                  data-testid="approval-mode-default-link"
                  onSelect={openDefaultMode}
                >
                  <span className="text-[12px] text-accent underline underline-offset-2">{i18nT('components.approvalModePicker.change_default_mode_link')}</span>
                </DropdownMenuItem>
              )}
            </div>
          </>
        )}
      </DropdownMenuContent>
    </DropdownMenu>
        </div>
      </PopoverAnchor>
      <PopoverContent
        side="top"
        align="start"
        sideOffset={10}
        collisionPadding={8}
        role="dialog"
        aria-label={i18nT('components.approvalModePicker.nudge_title')}
        className="w-[300px] max-w-[80vw] p-3 rounded-lg bg-card border-border-strong shadow-lg"
        // Focus steal guard: the callout mounts from an async approval
        // completion, so the user may already be typing in the composer —
        // leave their caret alone and let the callout sit passively.
        onOpenAutoFocus={e => {
          if (activeElementIsEditable()) e.preventDefault()
        }}
        // Return focus to the picker trigger on dismissal instead of dropping
        // it on <body> — unless the dismissal opened the menu, which manages
        // its own focus (openRef: state would be stale in Radix's callback), or the
        // person is typing: a card that arrives closes the callout by itself.
        onCloseAutoFocus={e => {
          e.preventDefault()
          if (!openRef.current && !activeElementIsEditable()) triggerBtnRef.current?.focus()
        }}
        onEscapeKeyDown={() => (onNudgeHide ?? onNudgeDismiss)?.()}
        // Dismissal semantics, complete: buttons and ANY menu open dismiss
        // FOREVER (the callout answered); Escape and outside interaction hide
        // for the SITTING (reflexive gestures must not spend the one-time
        // teaching moment unseen). Without this, the callout kept covering
        // transcript content until an explicit interaction.
        onInteractOutside={() => (onNudgeHide ?? onNudgeDismiss)?.()}
      >
        <p className="text-[12.5px] font-medium text-text-strong">{i18nT('components.approvalModePicker.nudge_title')}</p>
        <p className="text-[11.5px] text-muted leading-snug mt-0.5">{i18nT('components.approvalModePicker.nudge_body')}</p>
        <div className="flex items-center gap-1.5 mt-2">
          <button
            className="px-2.5 py-1 rounded-md bg-accent text-accent-fg text-[12px] font-medium cursor-pointer border-none hover:bg-accent-hover"
            onClick={() => {
              // openMenu -> onOpenChange(true) both retires the nudge and
              // writes the discovery flag; no separate dismiss call needed.
              openMenu()
              spotlightNow()
            }}
          >
            {i18nT('components.approvalModePicker.nudge_view_options')}
          </button>
          <button className="px-2.5 py-1 rounded-md text-[12px] text-muted hover:text-text hover:bg-bg-hover cursor-pointer bg-transparent border border-border" onClick={() => onNudgeDismiss?.()}>
            {i18nT('components.approvalModePicker.nudge_dismiss')}
          </button>
        </div>
      </PopoverContent>
    </Popover>
    </>
  )
}
