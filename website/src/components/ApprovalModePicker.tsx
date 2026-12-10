import { useContext, useEffect, useId, useRef, useState, type FocusEvent, type SyntheticEvent } from 'react'
import { motion } from 'framer-motion'
import { useNavigate } from 'react-router-dom'
import { QueryClientContext, useQuery } from '@tanstack/react-query'
import { ShieldCheck, BookOpen, Handshake, Rocket, Check, Clock, BadgeCheck, Info } from 'lucide-react'
import { DropdownMenu, DropdownMenuTrigger, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator } from './ui/dropdown-menu'
import { Popover, PopoverAnchor, PopoverContent } from './ui/popover'
import { useAppDispatch, useAppSelector } from '../store'
import { changeApprovalMode } from '../store/dashboardSlice'
import { api } from '../api/client'
import { ApiError } from '../api/apiError'
import { safeSetItem } from '../utils/safeStorage'
import { queryClient as dashboardQueryClient } from '../api/queryClient'
import { useViewerIsNotOwner } from '../hooks/sharedCrew/useSharedCrew'
import { settingsPath } from './settingsPath'
import ErrorNotice, { ErrorNoticeMenuItem } from './ErrorNotice'
import { InstantTip, useInstantTip } from './InstantTip'
import { lastInputIsPointer } from '../lib/quietFocusReturn'

import { i18nT } from '../i18n/t'
import { uiLocation } from '../uiLocations/uiLocation'
import { activeElementIsEditable } from '../utils/editableTarget'
import { slotTrustIsScoped } from '../utils/slotApprovalMode'
import { guideTrustRoot, GuideTrustRootProvider } from '../guide/trustRoot'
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

/** The caveats the Approve for me row lists under its description, in order. */
function approveForMeDetails(): string[] {
  return [
    i18nT('components.approvalModePicker.approve_for_me_detail_skip'),
    i18nT('components.approvalModePicker.approve_for_me_detail_direct'),
    i18nT('components.approvalModePicker.approve_for_me_detail_kept'),
    i18nT('components.approvalModePicker.approve_for_me_detail_blocked'),
    i18nT('components.approvalModePicker.approve_for_me_detail_off'),
    i18nT('components.approvalModePicker.approve_for_me_detail_logged'),
  ]
}

/** Localized name for a configured ad-hoc duration, so no raw config token
 *  reaches user-facing copy. Static literal keys keep the dead-key and
 *  dynamic-key i18n guards happy. */
function durationLabel(token: string | undefined): string {
  switch (token) {
    case '30m': return i18nT('pages.settings.securityPanel.yolo_duration_30m')
    case '1h': return i18nT('pages.settings.securityPanel.yolo_duration_1h')
    case '12h': return i18nT('pages.settings.securityPanel.yolo_duration_12h')
    case '24h': return i18nT('pages.settings.securityPanel.yolo_duration_24h')
    default: return i18nT('pages.settings.securityPanel.yolo_duration_6h')
  }
}

/** Localized label / tooltip / description for a segment, read at call time.
 *  Static literal keys (no runtime assembly) keep the dead-key and dynamic-key
 *  i18n guards happy. */
function segmentText(key: ApprovalModeKey): { label: string; desc: string } {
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

const stopAtMark = (e: SyntheticEvent) => { e.stopPropagation() }

/** One mode row: icon, name, the check when picked, and an info mark.
 *
 *  The description is not row text. The row is described by a `hidden` copy
 *  that is always in the DOM, and the same words open in a bubble at the mark
 *  while the row has keyboard focus, while a mouse rests on the mark, or once
 *  a finger taps it. The mark is not a control: Tab does not move inside a
 *  menu, and a button in a menu item is a control inside a control. A release
 *  or click on it stops at the mark, so it never picks the row.
 *
 *  Approve for me lists its caveats under its description, so every one of
 *  them is read with the row and shows on the same three gestures.
 *
 *  A row the policy blocks takes no pointer, so it has no mark: its reason
 *  stays row text. */
function ModeRow({ segment, selected, blocked, onSelect }: {
  segment: (typeof APPROVAL_SEGMENTS)[number]
  selected: boolean
  blocked: boolean
  onSelect: (e: Event) => void
}) {
  const t = segmentText(segment.key)
  const descId = useId()
  const markRef = useRef<HTMLSpanElement>(null)
  // The menu focuses the row a mouse moves onto. That focus is not the keyboard's.
  const mouseMovedOn = useRef(false)
  const { tip, tipHandlers, tipId } = useInstantTip({ openOnTouchRelease: true })
  // The spaces keep the lines apart where the description is read as one string.
  const description = (
    <>
      {t.desc}
      {segment.key === 'approve_for_me' && (
        <ul className="mt-1 list-disc space-y-0.5 pl-4">
          {approveForMeDetails().map(line => <li key={line}>{' '}{line}</li>)}
        </ul>
      )}
    </>
  )
  return (
    <>
      <DropdownMenuItem
        disabled={blocked}
        onSelect={onSelect}
        className={selected ? 'text-accent' : ''}
        aria-describedby={blocked ? undefined : descId}
        // Only a focus the keyboard gave: a press focuses the row too, and so
        // does a mouse moving onto it, and the bubble must not follow the
        // mouse down the rows. Opened at the mark, not at the row: a bubble
        // that starts at the row's left edge lies over the rows next to it.
        onPointerMove={e => { mouseMovedOn.current = e.pointerType === 'mouse' }}
        onFocus={() => {
          const mark = markRef.current
          const byMouse = mouseMovedOn.current || lastInputIsPointer()
          if (mark && !byMouse) tipHandlers.onFocus({ currentTarget: mark } as FocusEvent<HTMLElement>)
        }}
        onBlur={() => { mouseMovedOn.current = false; tipHandlers.onBlur() }}
      >
        <span className={segment.key === 'approve_for_me' ? `shrink-0 ${segment.color}` : 'shrink-0'}>{segment.icon}</span>
        <span className="flex flex-col min-w-0 flex-1">
          <span className="font-medium">{t.label}</span>
          {blocked && (
            <span className="text-[11px] font-normal text-muted leading-snug">
              {i18nT('components.approvalModePicker.mode_disabled_by_policy')}
            </span>
          )}
        </span>
        {selected && <Check size={12} className="shrink-0 text-accent" />}
        {!blocked && (
          // As tall as the row and wider than the glyph, so a finger can hit it.
          // The release and the click stop here, so neither picks the row. The
          // press goes on up: the menu's outside-press check has to see it end.
          <span
            ref={markRef}
            role="presentation"
            data-testid="approval-mode-info"
            className="-my-1.5 -mr-3 flex shrink-0 items-center self-stretch pl-1.5 pr-3 text-muted"
            onPointerEnter={tipHandlers.onPointerEnter}
            onPointerDown={tipHandlers.onPointerDown}
            onPointerUp={e => { tipHandlers.onPointerUp(e); stopAtMark(e) }}
            onMouseEnter={tipHandlers.onMouseEnter}
            onMouseLeave={tipHandlers.onMouseLeave}
            onClick={stopAtMark}
          >
            <Info size={12} aria-hidden="true" />
          </span>
        )}
      </DropdownMenuItem>
      {!blocked && (
        <>
          <div id={descId} hidden>{description}</div>
          <InstantTip tip={tip} tipId={tipId} arrow className="w-max max-w-[min(18rem,calc(100vw-1rem))] whitespace-normal break-words">
            {/* The bubble itself takes no pointer, so a press on it would land
                on what lies under it: another row, or the page, which closes
                the menu. This layer takes the press and leaves focus alone;
                the hint stays open for a press inside its own bubble. */}
            <div
              role="presentation"
              className="pointer-events-auto -mx-2.5 -my-1.5 px-2.5 py-1.5"
              onMouseDown={e => e.preventDefault()}
            >
              {description}
            </div>
          </InstantTip>
        </>
      )}
    </>
  )
}

/** Approval-mode picker (Normal / Reads / Trust / YOLO) for the chat footer.
 *
 *  Self-contained Radix DropdownMenu using the standard shadcn panel and item
 *  styling: renders its own trigger pill and dispatches changeApprovalMode
 *  itself. Radix supplies positioning, outside-click + Escape dismiss,
 *  arrow-key roving and focus return.
 *
 *  The app-wide YOLO confirm gate is preserved: switching to YOLO without a
 *  stored `mc-yolo-ack` keeps the menu open (onSelect preventDefault) and
 *  reveals a confirm section below a separator in the same panel.
 *  `mc-yolo-ack` is committed ONLY when the user confirms via Enable with
 *  the checkbox ticked — never on checkbox change, so check-then-Cancel
 *  cannot silently disable the confirm. For the machine owner the same Enable
 *  also records the acknowledgement on the gateway (`/api/chat/yolo-ack`, an
 *  owner-only record the agent cannot write), so a fresh browser profile skips
 *  the confirm too; a teammate keeps the per-browser copy only. */
/** Set once the user has ever OPENED the approval-mode picker (any route:
 *  trigger click, the approval bar's hint link, or the nudge). The approval
 *  bar's discoverability hint keys off this: discoverability is achieved the
 *  moment the picker opens, so a user who saw the options and deliberately
 *  stayed on Normal is not nagged on every later approval. */
export const APPROVAL_MODE_ADJUSTED_LS_KEY = 'mc-approval-mode-adjusted'

/** How long the spotlight ring stays on the trigger after an external
 *  open request, so the user's eye lands on where the control lives. */
const SPOTLIGHT_MS = 2000

/** The owner's YOLO acknowledgement as the gateway holds it. */
const YOLO_ACK_QUERY_KEY = ['chat-yolo-ack'] as const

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
  const dispatch = useAppDispatch()
  const navigate = useNavigate()
  const yoloDuration = useAppSelector(s => s.dashboard.status?.yolo_duration)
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
  const isModeVisible = (k: string) => (k !== 'approve_for_me' || (!remote && (approveForMe !== undefined || mode === k)))
    && (!remote || (k !== 'yolo' && mode !== 'yolo')) && (!isModeBlocked(k) || k === mode)
  // Absent outside a QueryClientProvider (a bare picker in a test): nothing to refresh.
  const queryClient = useContext(QueryClientContext)
  // Set when the gateway refuses a pick with 403 `mode_disabled_by_policy`.
  // Reachable in the load race before the first status frame arrives, when
  // `disabled_approval_modes` is still undefined and every mode renders: without
  // this the click does nothing at all, silently.
  const [policyRefused, setPolicyRefused] = useState('')
  // Why turning Approve for me on failed (a running turn, a refused write, the
  // network): shown in the menu, which re-opens, so the click never does nothing.
  const [approveForMeFailed, setApproveForMeFailed] = useState('')
  const approveForMeFailedId = useId()
  // The machine owner's acknowledgement kept on the gateway, read once per page
  // load. Until it answers, and on any failure, it counts as absent, so the
  // confirmation shows. The write skips only a known teammate and a remote
  // session: an unanswered owner check leaves it to the gateway's owner gate. The
  // explicit client is the dashboard's one cache, so the picker also renders
  // outside the provider.
  const { owner, notOwner, failed: ownerCheckFailed } = useViewerIsNotOwner(dashboardQueryClient)
  const ownerRecord = owner && !remote
  const yoloAckFailureId = useId()
  const [yoloAckSaveFailed, setYoloAckSaveFailed] = useState(false)
  const yoloAckRecord = useQuery({
    queryKey: YOLO_ACK_QUERY_KEY,
    queryFn: () => api.yoloAck(),
    enabled: ownerRecord,
    staleTime: Infinity,
    retry: false,
    retryOnMount: false,
    refetchOnMount: false,
    refetchOnWindowFocus: false,
  }, dashboardQueryClient)
  // Read from the cache at pick time, so a click right after the answer sees it.
  const yoloAcknowledged = () => !!localStorage.getItem('mc-yolo-ack')
    || (ownerRecord && dashboardQueryClient.getQueryData<{ acknowledged?: unknown }>(YOLO_ACK_QUERY_KEY)?.acknowledged === true)
  const rememberYoloAck = () => {
    safeSetItem('mc-yolo-ack', '1')
    if (notOwner || remote) return
    // A background write: the browser copy above still skips the confirmation
    // here, so the switch neither waits on it nor undoes itself; a failure
    // re-opens the menu to report it, as a policy refusal does.
    api.setYoloAck(true)
      .then(answer => { setYoloAckSaveFailed(false); dashboardQueryClient.setQueryData(YOLO_ACK_QUERY_KEY, answer) })
      .catch(() => { setYoloAckSaveFailed(true); onOpenChange(true) })
  }
  const [open, setOpen] = useState(false)
  const [yoloConfirm, setYoloConfirm] = useState(0)
  const [yoloDontAsk, setYoloDontAsk] = useState(false)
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

  const onOpenChange = (o: boolean) => {
    setOpen(o)
    if (o) {
      // Opening by any route (trigger click included) is discovery — see
      // APPROVAL_MODE_ADJUSTED_LS_KEY. Writing here also covers keyboard opens.
      safeSetItem(APPROVAL_MODE_ADJUSTED_LS_KEY, '1')
      // And it answers an active callout: without this, a trigger-click open
      // only HID the callout (open gates its render), so closing the menu
      // without picking resurrected the "one interruption total" nudge.
      if (nudge) onNudgeDismiss?.()
    }
    if (!o) { setYoloConfirm(0); setYoloDontAsk(false) }
  }

  const pick = (m: ApprovalModeKey) => {
    setPolicyRefused('')
    setApproveForMeFailed('')
    setYoloAckSaveFailed(false)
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
        const body = e instanceof ApiError ? e.body : ''
        let code = ''
        try { code = JSON.parse(body || '{}')?.code ?? '' } catch { /* not JSON */ }
        if (code === 'mode_disabled_by_policy') setPolicyRefused(m)
        else if (code === 'turn_in_flight') setApproveForMeFailed(i18nT('components.approvalModePicker.approve_for_me_busy'))
        else if (code === 'approve_for_me_not_owners') setApproveForMeFailed(i18nT('components.approvalModePicker.approve_for_me_not_owners'))
        else setApproveForMeFailed(i18nT('components.approvalModePicker.approve_for_me_failed'))
        onOpenChange(true)
        refreshSession()
      })
      closingFromPickRef.current = true
      onOpenChange(false)
      return
    }
    void dispatch(changeApprovalMode({ mode: m, slot: slotKey })).then(r => {
      if (approveForMe !== undefined) refreshSession()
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
      }
    })
    // Close optimistically for the overwhelmingly common success case — a menu
    // that lingered on every pick while a round-trip completed would feel broken
    // — and re-open only on the policy refusal above.
    closingFromPickRef.current = true
    onOpenChange(false)
  }
  // A failed read only matters while the confirmation it would have skipped is
  // showing; a failed owner check is a failed read of the record there. The
  // notice names what failed in our own words, never the raw error.
  const yoloAckReadFailed = yoloConfirm > 0 && ((ownerRecord && yoloAckRecord.isError) || ownerCheckFailed)
  const yoloAckFailure = yoloAckSaveFailed
    ? i18nT('components.approvalModePicker.yolo_ack_save_failed')
    : yoloAckReadFailed ? i18nT('components.approvalModePicker.yolo_ack_read_failed') : ''

  return (
    // B2 callout: a Radix Popover anchored to the picker, portalled and
    // collision-clamped by Radix itself (the composer's scrollable control
    // row clips absolute children, and hand-rolled fixed positioning had to
    // re-derive the clamping Radix already owns — this component already
    // trusts the same machinery for its own menu).
    <Popover open={!!nudge && !open}>
      <PopoverAnchor asChild>
        <div className="inline-flex shrink-0">
    <DropdownMenu open={open} onOpenChange={onOpenChange}>
      <DropdownMenuTrigger asChild>
        {/* Chrome type ("Normal" / "Reads" / "Trust" / "YOLO" are labels), so no
            `font-mono` — that pinned `var(--mono)`, which the Font Family
            setting never writes. */}
        <button className={`h-7 px-2 rounded-lg text-[12px] text-muted hover:text-text hover:bg-bg-hover flex items-center gap-1 cursor-pointer transition-all bg-transparent border-none shrink-0 whitespace-nowrap outline-hidden focus-visible:outline-solid focus-visible:outline-2 focus-visible:outline-accent/50 focus-visible:-outline-offset-2 ${spotlight || (nudge && !open) ? 'ring-2 ring-accent/60 bg-bg-hover text-text' : ''}`} title={scopedTooltip || i18nT('components.approvalModePicker.approval_mode')} aria-label={i18nT('components.approvalModePicker.approval_mode_aria', { mode: displayText.label })} {...uiLocation('composer.approval-mode', triggerBtnRef)} {...guideTrustRoot}>
          <span className={`shrink-0 ${display.color}`}>{display.icon}</span>
          {!compact && displayText.label}
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent
        side="top"
        align="start"
        collisionPadding={8}
        className="w-[280px]"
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
        {APPROVAL_SEGMENTS.filter(s => isModeVisible(s.key)).map(s => {
          const blocked = isModeBlocked(s.key)
          return (
          <ModeRow
            key={s.key}
            segment={s}
            selected={s.key === mode}
            blocked={blocked}
            onSelect={e => {
              // Belt-and-braces with `disabled`: a denied mode must never reach
              // `pick()`, whose PUT the gateway answers with 403.
              if (blocked) { e.preventDefault(); return }
              if (s.key === 'yolo') {
                if (mode === 'yolo') { e.preventDefault(); return }
                if (yoloAcknowledged()) { pick('yolo'); return }
                e.preventDefault()
                setYoloConfirm(c => c + 1)
                return
              }
              pick(s.key)
            }}
          />
          )
        })}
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
        {approveForMeFailed && (
          <>
            <ErrorNotice
              id={approveForMeFailedId}
              variant="inline"
              className="px-2 py-1.5"
              message={approveForMeFailed}
            />
            <ErrorNoticeMenuItem
              Item={DropdownMenuItem}
              message={approveForMeFailed}
              describedBy={approveForMeFailedId}
            />
          </>
        )}
        {yoloAckFailure && (
          <>
            <ErrorNotice
              id={yoloAckFailureId}
              variant="inline"
              impact="partial"
              className="px-2 py-1.5"
              message={yoloAckFailure}
            />
            <ErrorNoticeMenuItem
              Item={DropdownMenuItem}
              message={yoloAckFailure}
              describedBy={yoloAckFailureId}
            />
          </>
        )}
        {yoloConfirm > 0 && (
          <>
            <DropdownMenuSeparator />
            <motion.div
              key={yoloConfirm}
              animate={{ x: [0, -3, 3, -2, 2, 0] }}
              transition={{ duration: 0.3 }}
              className="px-3 py-2 text-[12px]"
              onClick={e => e.stopPropagation()}
              onKeyDown={e => e.stopPropagation()}
            >
              <p className="font-medium text-text">{i18nT('components.approvalModePicker.yolo_mode_is_an_app_wide_setting')}</p>
              <p className="text-muted mt-0.5">{i18nT('components.approvalModePicker.all_tools_will_get_auto_approved_across_all_sess')}</p>
              <p className="text-muted mt-1 flex items-center gap-1">
                <Clock size={11} className="shrink-0" />
                {yoloDuration === 'until_shutdown'
                  ? i18nT('components.approvalModePicker.yolo_expiration_until_shutdown')
                  : i18nT('components.approvalModePicker.yolo_expiration_timed', {
                      duration: durationLabel(yoloDuration),
                    })}
              </p>
              <div className="flex items-center gap-2 mt-1.5">
                <button
                  autoFocus
                  className="px-2.5 py-1 rounded-md bg-card border border-border text-danger font-medium hover:bg-bg-hover cursor-pointer"
                  onClick={() => { if (yoloDontAsk) rememberYoloAck(); pick('yolo') }}
                >
                  {i18nT('components.approvalModePicker.enable')}
                </button>
                <button className="px-2.5 py-1 rounded-md text-muted hover:text-text hover:bg-bg-hover cursor-pointer bg-transparent border-none" onClick={() => setYoloConfirm(0)}>
                  {i18nT('components.approvalModePicker.cancel')}
                </button>
                <label className="flex items-center gap-1 text-[11px] text-muted cursor-pointer ml-auto">
                  {/* Named from the SAME key as the visible text beside it, the
                      way the JobForm checkboxes are: the wrapping label already
                      makes the text a click target, this names the control. */}
                  <input type="checkbox" className="rounded" aria-label={i18nT('components.approvalModePicker.don_t_show_again')} checked={yoloDontAsk} onChange={e => setYoloDontAsk(e.target.checked)} />
                  {i18nT('components.approvalModePicker.don_t_show_again')}
                </label>
              </div>
              <button
                className="mt-1.5 text-[11px] text-muted hover:text-text underline bg-transparent border-none cursor-pointer p-0"
                onClick={() => { onOpenChange(false); navigate(settingsPath({ tab: 'security', sub: 'approval' })) }}
              >
                {i18nT('components.approvalModePicker.configure_duration')}
              </button>
            </motion.div>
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
        // its own focus (openRef: state would be stale in Radix's callback).
        onCloseAutoFocus={e => {
          e.preventDefault()
          if (!openRef.current) triggerBtnRef.current?.focus()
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
  )
}
