import { useContext, useEffect, useId, useRef, useState, type FocusEvent, type SyntheticEvent } from 'react'
import { useNavigate } from 'react-router-dom'
import { QueryClientContext, useQuery } from '@tanstack/react-query'
import { ShieldCheck, BookOpen, Handshake, Rocket, Check, BadgeCheck, Info } from 'lucide-react'
import { DropdownMenu, DropdownMenuTrigger, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator } from './ui/dropdown-menu'
import { Popover, PopoverAnchor, PopoverContent } from './ui/popover'
import { useAppDispatch, useAppSelector } from '../store'
import { changeApprovalMode } from '../store/dashboardSlice'
import { api } from '../api/client'
import { ApiError } from '../api/apiError'
import { fetchDashboardConfig } from '../api/dashboardConfigQuery'
import { queryClient as dashboardQueryClient } from '../api/queryClient'
import { useViewerClearsOwnerGate, useViewerIsNotOwner } from '../hooks/sharedCrew/useSharedCrew'
import { safeSetItem } from '../utils/safeStorage'
import { settingsPath } from './settingsPath'
import ErrorNotice, { ErrorNoticeMenuItem } from './ErrorNotice'
import { InstantTip, useInstantTip } from './InstantTip'
import { lastInputIsPointer } from '../lib/quietFocusReturn'

import { i18nT } from '../i18n/t'
import { uiLocation } from '../uiLocations/uiLocation'
import { activeElementIsEditable } from '../utils/editableTarget'
import { pickRefusalNotice, slotTrustIsScoped } from '../utils/slotApprovalMode'
import { guideTrustRoot, GuideTrustRootProvider } from '../guide/trustRoot'
import { YoloUnlockedDenyRulesNote } from './yoloConfirmation'
import TrustDefaultTip from './TrustDefaultTip'
import { recordManualTrustPick } from './trustDefaultTipRecord'
import { ALL_CHATS_READ_KEY, claimAllChatsPress, releaseAllChatsPress, setAllChatsNotSaved, useAllChatsNotSaved, useAllChatsPressInFlight, useAllChatsReadFollowsSlots } from './allChatsPress'

type AllChatsSent = 'off' | 'normal' | 'trust_reads' | 'approve_for_me' | 'trust'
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
function ModeRow({ segment, selected, blocked, locked = false, onSelect }: {
  segment: (typeof APPROVAL_SEGMENTS)[number]
  selected: boolean
  blocked: boolean
  /** Whole-gateway YOLO holds every chat: the row is shown, not picked. */
  locked?: boolean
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
      {segment.key === 'yolo' && <>{' '}<YoloUnlockedDenyRulesNote className="mt-1" /></>}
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
        disabled={blocked || locked}
        onSelect={onSelect}
        // flex-1: the row shares its line with the All chats pill.
        className="flex-1 min-w-0"
        aria-describedby={blocked || locked ? undefined : descId}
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
        <span className={segment.key === 'approve_for_me' || segment.key === 'yolo' ? `shrink-0 ${segment.color}` : 'shrink-0'}>{segment.icon}</span>
        <span className="flex flex-col min-w-0 flex-1">
          <span className={`font-medium ${segment.key === 'yolo' ? 'text-danger' : selected ? 'text-accent' : ''}`}>{t.label}</span>
          {blocked && (
            <span className="text-[11px] font-normal text-muted leading-snug">
              {i18nT('components.approvalModePicker.mode_disabled_by_policy')}
            </span>
          )}
        </span>
        {selected && <Check size={12} className={`shrink-0 ${segment.key === 'yolo' ? 'text-danger' : 'text-accent'}`} />}
        {!blocked && !locked && (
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
      {!blocked && !locked && (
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

/** Approval-mode picker (Normal / Reads / Approve for me / Trust) for the chat footer.
 *
 *  Self-contained Radix DropdownMenu using the standard shadcn panel and item
 *  styling: renders its own trigger pill and dispatches changeApprovalMode
 *  itself. Radix supplies positioning, outside-click + Escape dismiss,
 *  arrow-key roving and focus return.
 *
 *  A row sets this chat's mode. The row's All chats pill (the owner's, local
 *  chats only) sets the mode for every open chat the owner drives, a mode
 *  picked in a chat included, and for new chats (`dashboard.default_approval_mode`);
 *  the pill of that mode is filled. Pressing the filled pill turns All chats
 *  off (`"off"`): new chats open on Normal, open chats keep their mode, and no
 *  pill is filled.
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
  // The owner's controls: the All chats pills and the per-chat YOLO row, shown
  // once the gateway confirms the owner, or a teammate outside a Bot's chat.
  // Anyone else's press would be refused.
  const { owner } = useViewerIsNotOwner(dashboardQueryClient)
  const gateCheck = useViewerClearsOwnerGate(dashboardQueryClient)
  const clearsOwnerGate = gateCheck.clears
  // The server's own answer, per chat: a session, not a Bot's or a bound chat.
  const teammateSession = useAppSelector(s => s.dashboard.slots?.find(r => r.key === slotKey)?.teammate_session === true)
  const ownerControls = !remote && (owner || (clearsOwnerGate && teammateSession))
  // The All chats mode: the new-chat default, the one store the pill writes.
  const allChatsQuery = useQuery<{ default_approval_mode?: string }>({
    queryKey: ALL_CHATS_READ_KEY, queryFn: fetchDashboardConfig, staleTime: 30_000, enabled: ownerControls,
  }, dashboardQueryClient)
  useAllChatsReadFollowsSlots(ownerControls)
  const allChatsMode = allChatsQuery.data?.default_approval_mode
  // Until a read lands a press cannot tell the lit pill (Off) from the others, so
  // the pills take none, a failed read included (it says so below).
  const allChatsReading = ownerControls && allChatsMode === undefined
  // A failed read is said in the menu: the pills would otherwise all read as unpicked.
  // A teammate's access check that failed hides the controls; it is said the same
  // way, and the next open reads it again (``onOpenChange``).
  const gateCheckFailed = !remote && !owner && teammateSession && gateCheck.failed
  const allChatsLoadFailed = (ownerControls && allChatsQuery.isError) || gateCheckFailed
  const allChatsLoadFailedId = useId()
  // Whole-gateway YOLO holds every chat until Settings turns it off.
  const gatewayLocked = !remote && yoloScope === 'gateway'
  const chatYoloOffered = ownerControls && yoloScope === 'chat' && !isModeBlocked('yolo')
  // Absent outside a QueryClientProvider (a bare picker in a test): nothing to refresh.
  const queryClient = useContext(QueryClientContext)
  // Set when the gateway refuses a pick with 403 `mode_disabled_by_policy`.
  // Reachable in the load race before the first status frame arrives, when
  // `disabled_approval_modes` is still undefined and every mode renders: without
  // this the click does nothing at all, silently.
  const [policyRefused, setPolicyRefused] = useState('')
  // Why a pick failed (Approve for me on a running turn, the All chats pill, this
  // chat's YOLO, the network): shown in the menu, which re-opens, so the click
  // never does nothing.
  const [pickFailed, setPickFailed] = useState('')
  // An All chats press in flight in any picker: no second press until it answers,
  // since the toggle reads the All chats mode its answer sets.
  const allChatsPending = useAllChatsPressInFlight() || allChatsReading
  // The mode an All chats press sent when the answer said the disk did not keep
  // it: the retry sends that same mode again, from whichever picker is mounted.
  const allChatsNotSaved = useAllChatsNotSaved() as AllChatsSent | ''
  const allChatsNotSavedId = useId()
  // A newer choice read since (another window's press) supersedes the retry.
  useEffect(() => {
    if (allChatsNotSaved && allChatsMode !== undefined && allChatsMode !== allChatsNotSaved) setAllChatsNotSaved('')
  }, [allChatsNotSaved, allChatsMode])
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

  const onOpenChange = (o: boolean) => {
    setOpen(o)
    if (o && gateCheckFailed) void gateCheck.retry()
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

  // The All chats pill: this mode for every open chat and for new chats. The
  // filled pill turns All chats off instead.
  const pressAllChats = (m: 'normal' | 'trust_reads' | 'approve_for_me' | 'trust') => {
    if (allChatsReading) return
    sendAllChats(m === allChatsMode ? 'off' : m)
  }

  // Sends `sent` as the All chats mode, with `shown` the mode the press expects to
  // be current. The not-saved retry of an Off sends Off as both, so a newer choice
  // made since refuses it instead of being overwritten.
  const sendAllChats = (sent: AllChatsSent, shown: string | undefined = allChatsMode) => {
    if (!claimAllChatsPress()) return
    setPolicyRefused('')
    setPickFailed('')
    setAllChatsNotSaved('')
    // If another window changed All chats since, the gateway applies nothing and
    // the picker reads it again.
    api.chatAllChatsMode(sent, slotKey, shown).then(reply => {
      // The answer is the All chats mode now: the next press reads it, not a stale read.
      if (typeof reply?.mode === 'string') {
        dashboardQueryClient.setQueryData<{ default_approval_mode?: string }>(ALL_CHATS_READ_KEY, old => ({ ...(old ?? {}), default_approval_mode: reply.mode }))
      }
      void dashboardQueryClient.invalidateQueries({ queryKey: ALL_CHATS_READ_KEY })
      if (approveForMe !== undefined) void queryClient?.invalidateQueries({ queryKey: ['slot-selection-capabilities', slotKey] })
      if (reply?.saved === false) {
        // Only Off gets a retry: it grants nothing, while a mode retried later
        // would reach chats the owner may have set by hand since.
        if (sent === 'off') setAllChatsNotSaved(sent)
        else setPickFailed(i18nT('components.approvalModePicker.all_chats_mode_not_saved'))
        onOpenChange(true)
      }
    }, (e: unknown) => {
      const code = failureCode(e)
      if (code === 'mode_disabled_by_policy') setPolicyRefused(sent)
      else if (code === 'all_chats_overlay_owned') setPickFailed(i18nT('components.approvalModePicker.all_chats_overlay_owned'))
      else if (code === 'all_chats_changed') {
        void dashboardQueryClient.invalidateQueries({ queryKey: ALL_CHATS_READ_KEY })
        setPickFailed(i18nT('components.approvalModePicker.all_chats_changed'))
      }
      else setPickFailed(i18nT('components.approvalModePicker.all_chats_failed'))
      onOpenChange(true)
    }).finally(releaseAllChatsPress)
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
    <TrustDefaultTip anchorRef={triggerBtnRef} slotKey={slotKey} remote={!!remote} busy={open || !!nudge} onOpen={() => setOpen(true)} />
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
          {!compact && <span className={display.key === 'yolo' ? 'text-danger' : ''}>{displayText.label}</span>}
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent
        side="top"
        align="start"
        collisionPadding={8}
        className="w-[320px] max-w-[calc(100vw-1rem)]"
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
          const allChats = s.key === allChatsMode
          const label = segmentText(s.key).label
          return (
          <div key={s.key} className="flex items-center gap-1">
            <ModeRow
              segment={s}
              selected={s.key === mode}
              blocked={blocked}
              locked={gatewayLocked}
              onSelect={e => {
                // Belt-and-braces with `disabled`: a denied mode must never reach
                // `pick()`, whose PUT the gateway answers with 403.
                if (blocked || gatewayLocked) { e.preventDefault(); return }
                pick(s.key)
              }}
            />
            {ownerControls && !blocked && !gatewayLocked && s.key !== 'yolo' && (
              <DropdownMenuItem
                data-testid={`approval-mode-all-chats-${s.key}`}
                aria-label={allChats
                  ? i18nT('components.approvalModePicker.all_chats_pill_current_aria', { mode: label })
                  : i18nT('components.approvalModePicker.all_chats_pill_aria', { mode: label })}
                title={allChats ? i18nT('components.approvalModePicker.all_chats_pill_turn_off') : undefined}
                className="shrink-0"
                disabled={allChatsPending}
                onSelect={() => pressAllChats(s.key as 'normal' | 'trust_reads' | 'approve_for_me' | 'trust')}
              >
                <span className={`inline-flex items-center gap-1 whitespace-nowrap rounded-full border px-2 py-0.5 text-[11px] ${allChats ? 'border-accent bg-accent-subtle text-accent font-medium' : 'border-border text-muted'}`}>
                  {allChats
                    ? i18nT('components.approvalModePicker.all_chats_pill_on')
                    : i18nT('components.approvalModePicker.all_chats_pill')}
                </span>
              </DropdownMenuItem>
            )}
          </div>
          )
        })}
        {/* All chats is on Approve for me, which this chat cannot hold. */}
        {ownerControls && allChatsMode === 'approve_for_me' && approveForMe === undefined && (
          <div className="px-2 py-1.5 text-[11px] text-muted" data-testid="approval-mode-afm-unavailable">
            {i18nT('components.approvalModePicker.all_chats_afm_unavailable')}
          </div>
        )}
        {/* The All chats mode has no row here, or policy blocks its row, so no lit pill:
            All chats still turns off. */}
        {ownerControls && !gatewayLocked && allChatsMode !== undefined && allChatsMode !== 'off'
          && APPROVAL_SEGMENTS.some(s => s.key === allChatsMode)
          && (!isModeVisible(allChatsMode) || isModeBlocked(allChatsMode)) && (
          <DropdownMenuItem
            data-testid="approval-mode-all-chats-off"
            disabled={allChatsPending}
            onSelect={() => pressAllChats(allChatsMode as 'normal' | 'trust_reads' | 'approve_for_me' | 'trust')}
          >
            <span className="text-[12px] text-accent">{i18nT('components.approvalModePicker.all_chats_turn_off')}</span>
          </DropdownMenuItem>
        )}
        {/* What a pill reaches, in view for every way the menu is opened, not only on hover. */}
        {ownerControls && !gatewayLocked && (
          <div className="px-2 pt-1 pb-1.5 text-[11px] text-muted" data-testid="approval-mode-all-chats-note">
            {i18nT('components.approvalModePicker.all_chats_reach_note')}
          </div>
        )}
        {chatYoloOffered && (
          <>
            <DropdownMenuSeparator />
            <ModeRow
              segment={APPROVAL_SEGMENTS[APPROVAL_SEGMENTS.length - 1]}
              selected={mode === 'yolo'}
              blocked={false}
              onSelect={e => {
                if (mode === 'yolo') { e.preventDefault(); return }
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
        {allChatsLoadFailed && (
          <>
            <ErrorNotice
              id={allChatsLoadFailedId}
              variant="inline"
              className="px-2 py-1.5"
              message={i18nT('components.approvalModePicker.all_chats_load_failed')}
            />
            <ErrorNoticeMenuItem
              Item={DropdownMenuItem}
              message={i18nT('components.approvalModePicker.all_chats_load_failed')}
              describedBy={allChatsLoadFailedId}
            />
          </>
        )}
        {ownerControls && allChatsNotSaved && (
          <>
            <ErrorNotice
              id={allChatsNotSavedId}
              variant="inline"
              className="px-2 py-1.5"
              message={i18nT('components.approvalModePicker.all_chats_not_saved')}
            />
            <ErrorNoticeMenuItem
              Item={DropdownMenuItem}
              message={i18nT('components.approvalModePicker.all_chats_not_saved')}
              describedBy={allChatsNotSavedId}
            />
            <DropdownMenuItem
              data-testid="approval-mode-all-chats-retry"
              aria-describedby={allChatsNotSavedId}
              disabled={allChatsPending}
              onSelect={() => sendAllChats(allChatsNotSaved, allChatsNotSaved)}
            >
              <span className="text-[12px] text-accent">{i18nT('components.approvalModePicker.all_chats_retry')}</span>
            </DropdownMenuItem>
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
    </>
  )
}
