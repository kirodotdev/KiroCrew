import { Fragment, useCallback, useContext, useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { animate, motion, PresenceContext, usePresence } from 'framer-motion'
import { useReducedMotion } from '../../hooks/useReducedMotion'
import { useScrollEdgesY } from '../../hooks/useScrollEdges'
import { COMMAND_WRAP, CommandText, CuedScrollBox, edgeAttrs, edgeMask } from './CuedScrollBox'
import { useRequestRegionCap } from './requestRegionCap'
import { Plug, Terminal } from 'lucide-react'
import DenyOverrideDropdown, { DenyOverrideWarning } from '../DenyOverrideDropdown'
import ModeSetAsideNote from '../ModeSetAsideNote'
import RejectDropdown from '../RejectDropdown'
import { SafetyFlagLine, SafetyFlagReason } from '../SafetyFlagLine'
import TrustDropdown, { TrustUnavailable } from '../TrustDropdown'
import { APPROVAL_MODE_ADJUSTED_LS_KEY } from '../ApprovalModePicker'
import { FormattedPayloadCard } from '../../pages/chat/ToolDetails'
import { fmtDateFields, fmtNumber } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { safeSetItem } from '../../utils/safeStorage'
import { showInvisible } from '../../utils/invisibleText'
import { approvalBtnClass, approvalPrimaryBtnClass, callPayload, type useToolApproval } from './approval'
import { RaisedBy } from './TypingLockBanner'
import { Glass } from '../Glass'
import { Btn } from '../ui'
import { AskedBySubagent, ApprovalSpawnReason, ApprovalSubagentTask } from './ApprovalSubagent'
import { SoftConfirmActions, SoftConfirmWarning } from './SoftConfirmCard'
import { allowLabel, sessionAllowLabel } from './sessionAllow'
import { DOCK_CARD_ATTR, DOCK_CARD_MAX_H } from '../../pages/chat/composerDockMetrics'
import { CONFIRM_DANGER_CLASS, ConfirmLabel } from '../approval-reading/ConfirmLabel'
import { ReadingView } from '../approval-reading/ReadingView'
import { useReading } from '../approval-reading/useReading'
import { PreviewHostCtx, type PreviewHost } from '../approval-reading/preview'
import { whyText } from '../approval-reading/words'
import { useAppSelector } from '../../store'
import { slotRowByKey } from '../../store/slotIndex'
import { isRelayedPane } from '../../lib/basePath'

/* The pending tool approval as a card above the composer, and the one-line
   receipt that replaces it once a decision made here lands. `useToolApproval`
   (./approval) owns the state and the decision; this file only draws it. */

type ApprovalState = 'waiting' | 'approved' | 'rejected'

const STATUS_LABEL_KEY: Record<ApprovalState, string> = {
  // The same words, for the same state, as the transcript's own tool row.
  waiting: 'pages.chat.toolDetails.waiting_for_approval',
  approved: 'components.chatInput.approval_status_approved',
  rejected: 'components.chatInput.approval_status_rejected',
}

const STATUS_CLASS: Record<ApprovalState, string> = {
  waiting: 'bg-[color-mix(in_srgb,var(--warn)_22%,transparent)] text-warn-text',
  approved: 'bg-ok-subtle text-ok-text',
  rejected: 'bg-[color-mix(in_srgb,var(--text)_10%,transparent)] text-muted',
}

/** The shared-layout id one request's waiting pill and its receipt's pill use,
 *  so the pill the user just read moves into the receipt and turns into its
 *  verdict instead of vanishing with the card. Per slot and per request: the
 *  next card's pill never shares a layout stack with the last one's receipt,
 *  which Framer Motion would otherwise animate out of it. */
export const approvalPillLayoutId = (slot: string | null, request: string) => `approval-status-pill:${slot ?? ''}:${request}`

/** One calm timing for the card leaving, the pill moving and the receipt
 *  arriving: slow enough to follow, eased at both ends, never a spring that
 *  overshoots. Under reduced motion none of it runs: the card and the receipt
 *  swap at once (`settleMotion`). */
export const APPROVAL_SETTLE = { duration: 0.45, ease: [0.4, 0, 0.2, 1] } as const

/** Fade props for the receipt, or none when the reader asked for less motion.
 *  `data-motion` names which, so the reduced path is checkable. */
export function settleMotion(reduced: boolean) {
  return reduced
    ? { initial: false as const, animate: { opacity: 1 }, exit: { opacity: 0, transition: { duration: 0 } }, transition: { duration: 0 }, 'data-motion': 'instant' }
    : { initial: { opacity: 0 }, animate: { opacity: 1 }, exit: { opacity: 0 }, transition: APPROVAL_SETTLE, 'data-motion': 'settle' }
}

/** The longest a fade may take. A page too busy or too hidden to run frames
 *  must not hold a waiting request back, nor an answered one in place. */
export const APPROVAL_FADE_LIMIT_MS = 1500

/** The card's fade. Its controls take no input until the fade-in ends: a button
 *  at near-zero opacity is one a person can hit, or reach by keyboard, before
 *  they can read what it allows. `inert` holds both, and is set before the first
 *  paint. Under reduced motion there is no fade, so nothing waits. A card
 *  fading out takes no input either, and one that comes back before its fade-out
 *  ends (the next request lands within it) fades in again and waits again.
 *  So does a queued request that takes the card in place when the one on it is
 *  answered (`requestKey` changes while the card stays mounted): the second
 *  click of a double click must not approve a request nobody has read yet.
 *
 *  One number says how visible the card is, and `show` writes the opacity and
 *  `inert` from it together, so a card that cannot be seen never takes a click.
 *  A script drives the number, not a `motion` element: the browser reports the
 *  end of such an element's fade in a later event, and one that arrives after
 *  the next fade has begun leaves the new request on an invisible card.
 *
 *  The presence removes the card once everything that joined it has left. Only
 *  this component joins: an element inside it that a next request replaces would
 *  be waited for for ever, and the card would stay as an empty box. So the
 *  content reads the presence without joining it. */
export function ApprovalCardMotion({ reduced, requestKey, children }: { reduced: boolean; requestKey: string; children: ReactNode }) {
  const [isPresent, leave] = usePresence()
  const presence = useContext(PresenceContext)
  const readOnlyPresence = useMemo(() => presence && { ...presence, register: () => () => {}, onExitComplete: () => {} }, [presence])
  const card = useRef<HTMLDivElement>(null)
  const visible = useRef(0)
  const shownKey = useRef(requestKey)
  const leaveRef = useRef(leave)
  useLayoutEffect(() => { leaveRef.current = leave }, [leave])
  useLayoutEffect(() => {
    const el = card.current
    if (!el) return
    const show = (v: number) => {
      const live = isPresent && v === 1
      visible.current = v
      el.style.opacity = String(v)
      el.inert = !live
      el.toggleAttribute('data-settling', !live)
    }
    const target = isPresent ? 1 : 0
    if (shownKey.current !== requestKey) visible.current = 0
    shownKey.current = requestKey
    if (reduced || visible.current === target) {
      show(target)
      return
    }
    show(visible.current)
    let fade: ReturnType<typeof animate> | undefined
    // A fade that is due reports its end after the next request took the card too.
    let over = false
    const stop = () => {
      over = true
      cancelAnimationFrame(start)
      clearTimeout(limit)
      fade?.stop()
    }
    const end = () => {
      if (over) return
      stop()
      show(target)
      if (!isPresent) leaveRef.current?.()
    }
    // From the next frame, so the time this render takes is no part of the fade.
    const start = requestAnimationFrame(() => {
      fade = animate(visible.current, target, { ...APPROVAL_SETTLE, onUpdate: show, onComplete: end })
    })
    const limit = setTimeout(end, APPROVAL_FADE_LIMIT_MS)
    return stop
  }, [isPresent, requestKey, reduced])
  // Nothing to fade out: it leaves at once, but after the presence's own layout
  // effect, which runs after this component's and is what starts to listen.
  useEffect(() => {
    if (!isPresent && visible.current === 0) leaveRef.current?.()
  }, [isPresent, requestKey, reduced])
  return (
    <div ref={card} data-testid="approval-card-motion" data-motion={reduced ? 'instant' : 'settle'}>
      <PresenceContext.Provider value={readOnlyPresence}>
        <Fragment key={requestKey}>{children}</Fragment>
      </PresenceContext.Provider>
    </div>
  )
}

/** Where the request stands, in words. The dot never moves, also while a decision
 *  is owed: a card can wait for hours. A reader who asked for less motion gets no
 *  shared-layout move. */
export function ApprovalStatusPill({ state, layoutId }: { state: ApprovalState; layoutId?: string }) {
  const reduced = useReducedMotion()
  return (
    // Keyed on the id it holds: Framer Motion reads `layoutId` only at mount, so
    // a pill whose request changes under the same card remounts to take its id.
    <motion.span key={reduced ? 'still' : layoutId} layoutId={reduced ? undefined : layoutId} data-layout-id={reduced ? undefined : layoutId} transition={{ layout: APPROVAL_SETTLE }} className={`inline-flex shrink-0 max-w-full items-center gap-1.5 rounded-full px-2.5 py-0.5 text-[12px] leading-4 font-body font-medium ${STATUS_CLASS[state]}`}>
      <span aria-hidden className="size-1.5 rounded-full bg-current" />
      {i18nT(STATUS_LABEL_KEY[state])}
    </motion.span>
  )
}

/** What a decision made in this tab did: the verdict as the card's own pill,
 *  then one line on what was granted and when it ends. */
/** `request`: the answered request's key, so the receipt's pill shares a
 *  layout id with that request's card pill and no other. */
export function ApprovalReceipt({ kind, slot, request, children }: { kind: 'granted' | 'rejected'; slot: string | null; request: string; children: ReactNode }) {
  const reduced = useReducedMotion()
  return (
    // On a thick pane of its own, as every notice row above the composer is:
    // the composer's pane it sits in is the thin step, so a bare row lets the
    // transcript show through.
    <motion.div {...settleMotion(reduced)} role="status" data-testid="approval-receipt" className="m-1.5">
      <Glass variant="chip" thickness="thick" radius={8} className="flex items-center gap-2 flex-wrap px-4 py-2">
        <ApprovalStatusPill state={kind === 'granted' ? 'approved' : 'rejected'} layoutId={approvalPillLayoutId(slot, request)} />
        <span className={`min-w-0 text-muted text-[13px] ${COMMAND_WRAP}`}>{children}</span>
      </Glass>
    </motion.div>
  )
}

const CHIP_CLASS = 'inline-flex items-center gap-1 px-2 py-0.5 rounded-md border border-border bg-bg-elevated text-[11px] leading-4'

/** The card's heading: the title and, with simplified names off, the agent's
 *  description under it, each clamped to two lines. When either is cut, a
 *  "Show more" button (a real button, so Tab and Enter reach it) opens both
 *  whole: the title may be the only place the tool's name shows. Clamping is
 *  measured on every resize, so the button appears only when text is hidden. */
function ApprovalHeading({ title, purpose }: { title: string; purpose: string }) {
  const [expanded, setExpanded] = useState(false)
  const [clamped, setClamped] = useState(false)
  const [box, setBox] = useState<HTMLSpanElement | null>(null)
  const id = useId()
  useLayoutEffect(() => {
    if (!box || expanded) return
    const measure = () => setClamped([...box.querySelectorAll<HTMLElement>('[data-clamp]')].some(el => el.scrollHeight > el.clientHeight + 1))
    measure()
    if (typeof ResizeObserver === 'undefined') return
    const ro = new ResizeObserver(measure)
    ro.observe(box)
    return () => ro.disconnect()
  }, [box, expanded, title, purpose])
  // Three lines on a phone, where the heading is narrow, and two from `sm` up.
  const clamp = expanded ? '' : 'line-clamp-3 sm:line-clamp-2'
  return (
    // Its own width first, so a heading that does not fit on one line beside the
    // status pill takes the full line under it.
    <span ref={setBox} id={id} className="grow basis-auto min-w-0 pt-px flex flex-col items-start">
      <span data-testid="approval-title" data-clamp="" className={`self-stretch text-[15px] leading-5 font-body font-semibold text-text break-words ${clamp}`}>{showInvisible(title)}</span>
      {/* Simplified names off: the agent's description of the call, under the label. */}
      {purpose && <span data-testid="approval-purpose" data-clamp="" className={`self-stretch text-[12px] leading-5 font-body text-muted break-words ${clamp}`}>{showInvisible(purpose)}</span>}
      {(clamped || expanded) && (
        <Btn
          type="button"
          data-testid="approval-title-toggle"
          // Local disclosure of loaded text: the offline guard lets it through.
          data-offline-local=""
          aria-expanded={expanded}
          aria-controls={id}
          onClick={() => setExpanded(v => !v)}
          className="mt-0.5 p-0 bg-transparent border-0 text-[12px] leading-4 font-body text-accent cursor-pointer hover:underline"
        >
          {i18nT(expanded ? 'components.chatInput.approval_title_less' : 'components.chatInput.approval_title_more')}
        </Btn>
      )}
    </span>
  )
}

/** The exact command Allow once runs, read in its own bounded box that fades at
 *  the edge that hides text (a clean cut at a newline never reads as the end of
 *  the command). `open` lifts the box's height cap; `onCut` reports, once, that
 *  the box has cut the command, so the card can offer to open it. */
function ApprovalCommand({ command, label, id, open, onCut, rowRef }: { command: string; label: string; id: string; open: boolean; onCut: () => void; rowRef: (el: HTMLDivElement | null) => void }) {
  const [attachEdges, edges] = useScrollEdgesY<HTMLPreElement>()
  const cut = edges.top || edges.bottom
  useEffect(() => { if (cut) onCut() }, [cut, onCut])
  return (
    <div ref={rowRef} className="flex gap-3 rounded-md border border-border bg-bg-elevated px-2.5 py-2 text-[12px] leading-5 font-mono">
      <span className={`shrink-0 max-w-[40%] select-none ${COMMAND_WRAP}`} style={{ color: 'var(--json-key)' }}>{label}</span>
      {/* THE WHOLE COMMAND, AS SENT: this is where the string Allow once
          runs is read (the Trust menu's exact-command row prints it
          too). Hence
          no shortening and no highlighter between the string and the
          reader; `whitespace-pre-wrap` because collapsing a run of
          spaces shows a different command than the one granted (a
          space at a soft wrap hangs past the line's end rather than
          starting the next line indented), and `COMMAND_WRAP` with
          `CommandText` so it wraps at spaces and splits only a token
          too long for the line (a sha, a base64 argument) rather than
          widening the card. Bounded and scrollable,
          as the override card's command is: a pathological command must
          not push the buttons out of the pane. */}
      {/* eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- keyboard users scroll the exact command. */}
      <pre id={id} ref={attachEdges} tabIndex={0} role="region" aria-label={label} data-testid="approval-command" {...edgeAttrs(edges)} className={`m-0 flex-1 min-w-0 ${open ? '' : 'max-h-[30vh]'} overflow-y-auto whitespace-pre-wrap ${COMMAND_WRAP} font-mono text-text ${edgeMask(edges)}`}><CommandText text={command} /></pre>
    </div>
  )
}

/** The site-grant row's label, per class (#39990). A site grant lasts this session only. */
const BROWSER_SITE_KEYS = {
  read: 'components.trustDropdown.trust_site_read_session',
  act: 'components.trustDropdown.trust_site_act_session',
} as const

export function ToolApprovalCard({ approval, activeSlot, approvalMode, memoryWritable = true, safetyFlag = false, onFileOpen, onFolderOpen }: {
  /** How this chat opens a file or folder; with none, a path is plain text. */
  onFileOpen?: (path: string) => void
  onFolderOpen?: (path: string) => void
  approval: ReturnType<typeof useToolApproval>
  activeSlot: string | null
  approvalMode?: string
  /** False for a chat that keeps no memory (incognito, temporary): its card
   *  offers no Remember this, since the lessons route refuses that chat. */
  memoryWritable?: boolean
  /** Whether the card says why the safety check flagged the call, or only that it did
   *  (`safetyReasonAbove`). */
  safetyFlag?: boolean
}) {
  const {
    approvalKey, approvalSubmitting, setApprovalPickerSignal, approvalModeAdjusted, approvalNudgeActive,
    approvalToolInput, approvalIsReadOnly, approvalFullCommand, approvalBaseCommand, approvalIsShell, approvalTakesReason,
    approvalTrustCommandGrantable, approvalTrustBaseGrantable, approvalTrustAllGrantable, approvalIsUnattended, approvalTrustGrantable,
    approvalAlwaysAllowRef, approvalAlwaysAllowRefusal, approvalBrowserTrustClass,
    approvalDenyRule, approvalDenyDetail, approvalDenyFamily, approvalDenyCommand, approvalDenyIrreversible, approvalDenyOnly, approvalDenySession, approvalSessionAllow,
    approvalSoftConfirm, approvalSoftConfirmWhy, approvalSoftConfirmAlways, approvalSoftConfirmExact, approvalSoftConfirmRoot, approvalSoftConfirmRule, showApprovalError,
    approvalTs, approvalTitle, approvalPurposeLine, approvalMcpServer, approvalToolName, approvalRaisedBy, approvalSubagentTask, approvalAskedBySubagent, approvalDescription, handleApprovalAction, approvalActionsRef, approvalSpawnReason, approvalReadingId, approvalModeSetAside, openApprovalCount,
  } = approval
  const slotMemoryMode = useAppSelector(s => slotRowByKey(s.dashboard.slots, activeSlot)?.memory_mode)
  const canKeepLesson = memoryWritable && slotMemoryMode !== 'incognito' && slotMemoryMode !== 'temporary' && !isRelayedPane()
  // The `@server/tool` form Always allow names a tool by (`toolGrantRef`), written here
  // so the card does not load the MCP page's module. A browser site grant's
  // `full_command` is its host, the grant's scope, so that lesson names the tool with
  // the host in parentheses: no English word inside a lesson saved in another language.
  const toolRef = approvalMcpServer ? `@${approvalMcpServer}/${approvalToolName}` : approvalToolName
  const lessonCall = approvalBrowserTrustClass && approvalFullCommand ? `${toolRef} (${approvalFullCommand})` : approvalFullCommand || toolRef
  // A cloud command that cannot be undone (`security.soft_confirm`): Allow once,
  // Always allow and Reject, and no Trust. A deny-rule override keeps its own.
  const softConfirm = !!approvalSoftConfirm && !approvalDenyRule
  const siteKey = approvalBrowserTrustClass ? BROWSER_SITE_KEYS[approvalBrowserTrustClass] : undefined
  // The request region (kind chips, command, arguments) is one scroller capped
  // so the card never rises past the pane's top or under the title overlay
  // (requestRegionCap.ts); it cues whatever the cap hides.
  const [cardEl, setCardEl] = useState<HTMLDivElement | null>(null)
  const [regionEl, setRegionEl] = useState<HTMLDivElement | null>(null)
  const [attachRegionEdges, regionEdges, , attachRegionContent] = useScrollEdgesY<HTMLDivElement>()
  const setRegion = useCallback((node: HTMLDivElement | null) => { setRegionEl(node); attachRegionEdges(node) }, [attachRegionEdges])
  // The command box's "Show full command": offered once the box has cut the
  // command, or the request region's cap hides any of the box (a title overlay
  // or pinned prompt leaves the region less room than the request), and
  // outside the scrolling region, under it, so the way to read the rest is on
  // screen even while the region itself is capped. Per request: the
  // next one opens closed. Once offered it stays for that request, so it never
  // comes and goes with the box's own cut (its line would change the region's
  // height, and so the box's width, and so the cut).
  const commandBoxId = useId()
  const [commandView, setCommandView] = useState({ key: approvalKey, open: false, cut: false })
  const commandOpen = commandView.key === approvalKey && commandView.open
  const commandCut = commandView.key === approvalKey && commandView.cut
  const markCommandCut = useCallback(() => setCommandView(v => (v.key === approvalKey && v.cut ? v : { key: approvalKey, open: v.key === approvalKey && v.open, cut: true })), [approvalKey])
  const [commandRowEl, setCommandRowEl] = useState<HTMLDivElement | null>(null)
  const regionCap = useRequestRegionCap(cardEl, regionEl)
  // Too little room even for the region's floor: part of the request is past
  // the pane's top or under the title overlay, where no edge cue reaches. The
  // controls that approve hold until the room returns, and say why; Reject,
  // which runs nothing, stays.
  const cramped = regionCap?.cramped ?? false
  const crampedId = useId()
  useLayoutEffect(() => {
    if (!regionEl || !commandRowEl) return
    const check = () => {
      const r = regionEl.getBoundingClientRect()
      const b = commandRowEl.getBoundingClientRect()
      if (b.height > 0 && (b.top < r.top - 1 || b.bottom > r.bottom + 1)) markCommandCut()
    }
    check()
    const ro = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(check)
    ro?.observe(regionEl)
    ro?.observe(commandRowEl)
    regionEl.addEventListener('scroll', check, { passive: true })
    return () => { ro?.disconnect(); regionEl.removeEventListener('scroll', check) }
  }, [regionEl, commandRowEl, markCommandCut, regionCap?.cap])
  // Opened, the region scrolls the box's top to its own, so the lifted cap
  // shows the box from its first line.
  useLayoutEffect(() => {
    if (!commandOpen || !regionEl || !commandRowEl) return
    regionEl.scrollTop += commandRowEl.getBoundingClientRect().top - regionEl.getBoundingClientRect().top
  }, [commandOpen, regionEl, commandRowEl, regionCap?.cap])

  // A card with a reading is headed by the agent's purpose and drawn by the
  // reading; one without keeps the command box and the arguments.
  const reading = useReading(approvalReadingId)
  const previewHost = useMemo<PreviewHost | null>(
    () => (activeSlot && onFileOpen ? { slot: activeSlot, onFileOpen, onFolderOpen } : null),
    [activeSlot, onFileOpen, onFolderOpen],
  )
  const readable = reading?.ok ? reading : null
  const title = (readable && approvalDescription.trim()) || approvalTitle
  const kindLabel = approvalIsShell
    ? i18nT('components.chatInput.approval_kind_shell')
    : approvalMcpServer ? i18nT('components.chatInput.approval_kind_mcp', { server: showInvisible(approvalMcpServer) }) : ''
  const KindIcon = approvalIsShell ? Terminal : Plug
  // A shell call is named by its command box; any other tool by its own name,
  // since the heading above may be the agent's description of the call. Not
  // repeated when the heading already is that name.
  const toolName = approvalIsShell || approvalToolName === title ? '' : approvalToolName
  // An override card states the refused command in its own warning below.
  // A browser site grant's `full_command` is the site's host, the grant's
  // scope, not what Allow once runs: the call itself is its input, below, and
  // the Trust row names the host.
  const command = approvalDenyRule || siteKey ? '' : approvalFullCommand
  // The string the card already shows whole, in the command box or the
  // override warning, and so leaves out of the payload.
  const shownCommand = approvalDenyRule ? approvalDenyCommand : command
  // A readable card is taller than a command box; it still never passes the cap.
  // The readable card and the composer together stay near 60% of the window on
  // desktop, so the person's message stays in view above them.
  const regionMax = readable ? 'var(--approval-region-max)' : '40svh'
  const commandKey = i18nT(approvalIsShell ? 'components.chatInput.approval_command_key' : 'components.chatInput.approval_call_key')
  const payload = useMemo(() => callPayload(approvalIsShell, shownCommand, approvalToolInput), [approvalIsShell, shownCommand, approvalToolInput])
  // The call every Trust row and override row also approves, as shown above:
  // the menus that open over this region print it themselves.
  // A call with no command is named by its kind and tool chips, also under the menu.
  const pendingCall = { command: shownCommand ?? '', input: payload, tool: { kind: kindLabel, name: approvalToolName } }
  const inputBox = payload && !readable ? (
    <CuedScrollBox key={approvalKey} className="max-h-[160px] [&>div]:my-0" testId="approval-input" label={i18nT('components.chatInput.approval_input_label')}>
      <FormattedPayloadCard text={payload}>
        <pre className={`m-0 px-2 py-2 rounded-md border border-border bg-bg-elevated text-[12px] leading-5 font-mono whitespace-pre-wrap ${COMMAND_WRAP}`}><CommandText text={payload} /></pre>
      </FormattedPayloadCard>
    </CuedScrollBox>
  ) : null
  // Keyed per card row, as Trust and Reject are: a menu left open never acts for the next request.
  const denyAllow = <DenyOverrideDropdown key={`override:${activeSlot}:${approvalKey}`} modal disabled={approvalSubmitting || cramped} className={approvalBtnClass} family={approvalDenyFamily} only={approvalDenyOnly} covers={approvalDenySession} pendingCall={pendingCall} onAction={(action) => { handleApprovalAction(action) }} />

  return (
    // `DOCK_CARD_ATTR`: the dock's measurement subtracts the card from the rest
    // of the dock. An override card is capped to its pane (`DOCK_CARD_MAX_H`):
    // its header and buttons keep their height, the request region gives way
    // first and the warning under the buttons scrolls.
    // shortcut: a sub-agent's task line gives way with them and is cut, not
    // scrolled; make it scroll if a cut line is ever reported.
    <div ref={setCardEl} data-testid="approval-card" {...{ [DOCK_CARD_ATTR]: '' }} className={`bg-card rounded-t-2xl border-b border-[color:var(--glass-edge)] ${approvalDenyRule ? `flex flex-col ${DOCK_CARD_MAX_H}` : ''} transition-[border-radius,border-color,border-width] duration-300 ease-[cubic-bezier(0.4,0,0.2,1)]`}>
      {/* Pill, heading and (on a Shared Crew) who raised it, on one row where
          they fit. On a narrow pane the heading drops under the pill rather
          than shrinking to nothing, and the attribution takes its own line. */}
      <div data-testid="approval-header" className="flex flex-wrap items-start gap-x-2 gap-y-1 px-3.5 pt-2.5 shrink-0">
        <ApprovalStatusPill state="waiting" layoutId={approvalPillLayoutId(activeSlot, approvalKey)} />
        {/* The cards after this one, which each show once this one is answered. */}
        {openApprovalCount > 1 && <span data-testid="approval-position" className="shrink-0 text-[12px] leading-5 text-muted select-none">{i18nT('components.chatInput.approval_position', { current: fmtNumber(1), total: fmtNumber(openApprovalCount) })}</span>}
        {/* Prose, so the body face: the command itself is below, in the one
            place it is set in mono. */}
        {/* Keyed per request, so the next one opens clamped again. */}
        <ApprovalHeading key={approvalKey} title={title} purpose={readable ? '' : approvalPurposeLine} />
        <RaisedBy name={approvalRaisedBy} />
        <AskedBySubagent name={approvalAskedBySubagent} />
      </div>
      <ApprovalSubagentTask task={approvalSubagentTask} />
      {safetyFlag
        ? <SafetyFlagReason reason={approval.pendingApproval?.meta?.safety_flag_reason} className="px-3.5 pt-1.5 shrink-0" />
        : <SafetyFlagLine flagged={approval.pendingApproval?.meta?.safety_flagged} className="px-3.5 pt-1.5 shrink-0" />}
      <div
        // Per request, so the next one opens at its top with its edges measured afresh.
        key={approvalKey}
        ref={setRegion}
        data-testid="approval-request-region"
        {...edgeAttrs(regionEdges)}
        // 40svh, or less where the pane is shorter: see requestRegionCap.ts.
        // With the command opened, all the room up to the overlay's line, even
        // past 40svh, and never past that line: a region lifted under a fixed
        // overlay would hide lines no scroll reaches.
        // The reading pins its own cue to the bottom edge, where the region's fade
        // would wash out the second line of a loss it names. The top fade stays.
        style={{ maxHeight: regionCap === null ? regionMax : commandOpen ? `${regionCap.cap}px` : `min(${regionMax}, ${regionCap.cap}px)` }}
        className={`[--approval-region-max:55svh] sm:[--approval-region-max:max(10rem,calc(60svh_-_12.5rem))] px-3.5 overflow-y-auto ${approvalDenyRule ? 'min-h-0 shrink-[999]' : ''} ${edgeMask(regionEdges)} ${regionEdges.top ? 'has-[[data-testid=approval-more-below]]:[mask-image:linear-gradient(to_bottom,color-mix(in_srgb,black_35%,transparent),black_20px)] has-[[data-testid=approval-more-below]]:[-webkit-mask-image:linear-gradient(to_bottom,color-mix(in_srgb,black_35%,transparent),black_20px)]' : 'has-[[data-testid=approval-more-below]]:[mask-image:none] has-[[data-testid=approval-more-below]]:[-webkit-mask-image:none]'}`}
      >
        <div ref={attachRegionContent} className="mt-2 mb-2.5 flex flex-col gap-2">
          {!readable && (kindLabel || toolName || approvalIsReadOnly || approvalTs > 0) && (
            <div className="flex items-center gap-2 flex-wrap select-none">
              {kindLabel && (
                // The server name is the gateway's, whole: a long one wraps
                // inside the chip instead of running past the card.
                <span data-testid="approval-kind" className={`${CHIP_CLASS} min-w-0 max-w-full font-body font-medium text-text`}>
                  <KindIcon size={11} className="shrink-0 text-muted" /><span className={`min-w-0 ${COMMAND_WRAP}`}>{kindLabel}</span>
                </span>
              )}
              {toolName && <span data-testid="approval-tool" className={`${CHIP_CLASS} min-w-0 max-w-full font-mono text-text ${COMMAND_WRAP}`}>{showInvisible(toolName)}</span>}
              {approvalIsReadOnly && (
                <span data-testid="approval-read-only" className="inline-flex items-center px-2 py-0.5 rounded-md border border-[color-mix(in_srgb,var(--ok)_30%,transparent)] bg-ok-subtle text-ok-text text-[11px] leading-4 font-body font-medium">
                  {i18nT('components.chatInput.approval_read_only')}
                </span>
              )}
              {approvalTs > 0 && <span className={`${CHIP_CLASS} font-mono text-muted`}>{fmtDateFields(approvalTs, { hour: '2-digit', minute: '2-digit' })}</span>}
            </div>
          )}
          {/* Keyed per request, so the next one opens at its own first line,
              closed, with its edges measured afresh. */}
          {/* A background request carries its command only as input: the reading
              stands in its place, and the input shows while there is none. */}
          {command || approvalReadingId ? (
            <PreviewHostCtx.Provider value={previewHost}>
            <ReadingView
              // Its own key: the arguments box beside it is keyed by the request.
              key={`reading:${approvalKey}`}
              id={approvalReadingId}
              args={payload}
              title={title}
              // The steps end under a whole step, in the room this region has.
              capSteps
              // Kind, time, and why the card appeared when a rule made it.
              meta={readable ? [kindLabel || showInvisible(toolName), approvalTs > 0 ? fmtDateFields(approvalTs, { hour: '2-digit', minute: '2-digit' }) : '', whyText(readable.why)].filter(Boolean).join(' · ') : undefined}
              fallback={command ? <ApprovalCommand command={command} label={commandKey} id={commandBoxId} open={commandOpen} onCut={markCommandCut} rowRef={setCommandRowEl} /> : payload.startsWith('{') ? null : inputBox}
            />
            </PreviewHostCtx.Provider>
          ) : null}
          {(command || !approvalReadingId || payload.startsWith('{')) && inputBox}
        </div>
      </div>
      {command && !readable && (commandCut || commandOpen) && (
        <Btn
          type="button"
          data-testid="approval-command-toggle"
          aria-expanded={commandOpen}
          aria-controls={commandBoxId}
          onClick={() => setCommandView({ key: approvalKey, cut: true, open: !commandOpen })}
          className="mx-3.5 mb-1.5 self-start shrink-0 p-0 border-0 bg-transparent text-[12px] leading-4 font-body text-accent hover:underline hover:bg-transparent"
        >
          {i18nT(commandOpen ? 'components.chatInput.approval_title_less' : 'components.chatInput.approval_command_more')}
        </Btn>
      )}
      {cramped && <p id={crampedId} role="status" data-testid="approval-cramped" className="m-0 px-3.5 pb-1.5 text-[12px] text-warn-text select-none shrink-0">{i18nT('components.chatInput.approval_cramped')}</p>}
      {/* `data-approval-actions` is the probe `queryPendingApprovalAction`
          resolves, and the reject chord's event arrives on the row. A `data-`
          hook rather than button text because every catalog translates the labels.
          Each menu here is `modal`: it opens over the request, so on touch an
          outside tap only closes it and never also lands on Allow once. */}
      {/* Reversed, so the mode link sits left of the buttons and, where the row
          is too narrow, under them, flush left. */}
      <div ref={approvalActionsRef} data-approval-actions data-testid="approval-actions-row" className="flex flex-row-reverse flex-wrap items-center gap-x-3 gap-y-1.5 px-3.5 pb-2.5 select-none shrink-0">
      <div className="flex gap-1.5 flex-wrap items-center justify-end">
        {approvalDenyRule && !approvalDenyOnly && denyAllow}
        {/* Keyed per card row: a typed reason never reaches another card. */}
        <RejectDropdown
          key={`${activeSlot}:${approvalKey}`}
          modal disabled={approvalSubmitting} takesReason={approvalTakesReason}
          // The lesson names the call by its trusted identity: the exact command
          // when present, otherwise the MCP grant ref or standalone tool name.
          lessonCall={canKeepLesson && activeSlot ? lessonCall : undefined}
          className={`${approvalBtnClass} hover:!text-danger hover:!bg-[color-mix(in_srgb,var(--danger)_10%,transparent)]`}
          onAction={(action, reason, lesson) => { handleApprovalAction(action, undefined, undefined, reason, true, lesson) }}
        />
        {/* A card with one allow keeps the other cards' order: Reject, then the allow. */}
        {approvalDenyRule && approvalDenyOnly && denyAllow}
        {/* A soft-confirm card's Allow once is outlined, not the filled
            primary, and so not where the focus-approval chord lands: a command
            that cannot be undone is never one keystroke from running. */}
        {softConfirm && (
          <SoftConfirmActions modal rule={approvalSoftConfirm} always={approvalSoftConfirmAlways} exact={approvalSoftConfirmExact} root={approvalSoftConfirmRoot} ruleLabel={approvalSoftConfirmRule} readingId={approvalReadingId} sessionAllow={approvalSessionAllow} disabled={approvalSubmitting || cramped} className={approvalBtnClass} onAllowOnce={() => handleApprovalAction('approved')} onAlwaysSaved={() => handleApprovalAction('approved', undefined, undefined, undefined, false)} onError={showApprovalError} />
        )}
        {!approvalDenyRule && !softConfirm && <>
          {/* One dropdown carries every standing grant (trust-reads is a tier in it), and a card with none
              keeps its place disabled: `max-two-buttons-per-row` grandfathers Reject + Trust + Allow once; no fourth. */}
          {approvalTrustGrantable && (approvalTrustCommandGrantable || approvalTrustAllGrantable || approvalIsReadOnly || !!approvalAlwaysAllowRef || !!approvalAlwaysAllowRefusal) ? (
            <TrustDropdown
              // Keyed per card row, as Reject is: an armed confirmation or a
              // chosen lifetime belongs to this request and never reaches another.
              key={`${activeSlot}:${approvalKey}`}
              fullCommand={approvalFullCommand}
              baseCommand={approvalBaseCommand}
              isShell={approvalIsShell && approvalTrustBaseGrantable}
              hasCommand={approvalTrustCommandGrantable}
              hasBase={approvalTrustBaseGrantable}
              // A browser site grant: the command row names the site and what is
              // trusted on it, and has one lifetime, so it keeps the plain menu.
              trustCommandLabelKey={siteKey}
              // The plain menu's all-tools row, in this card's one scope word.
              trustAllLabelKey={siteKey ? 'components.trustDropdown.trust_all_tools_chat' : undefined}
              confirmTrustAll
              trustReadsLabelKey={approvalIsReadOnly ? 'components.chatInput.trust_reads' : undefined}
              showTrustAll={approvalTrustAllGrantable || approvalTrustCommandGrantable}
              disabled={approvalSubmitting || cramped}
              className={approvalBtnClass}
              timedGrants={!siteKey}
              naturalLoneTrustAll
              modal
              pendingCall={pendingCall}
              alwaysAllowTool={approvalAlwaysAllowRef}
              alwaysAllowRefusal={approvalAlwaysAllowRefusal}
              commandNoun={approvalIsShell ? 'command' : 'call'}
              onAction={(action, pattern, ttlSeconds) => { handleApprovalAction(action, pattern, ttlSeconds) }}
            />
          ) : <TrustUnavailable className={approvalBtnClass} coversSession={!!approvalSessionAllow} />}
          {/* The one filled control, last in the row and so nearest the
              composer. `data-approval-primary` is where the focus-approval
              chord lands; a trust grant is never one keystroke from it. */}
          <Btn data-approval-primary disabled={approvalSubmitting || cramped} aria-describedby={cramped ? crampedId : undefined} className={`${approvalPrimaryBtnClass} ${CONFIRM_DANGER_CLASS}`} onClick={() => handleApprovalAction('approved')}><ConfirmLabel clip id={approvalReadingId} scoped={!!sessionAllowLabel(approvalSessionAllow)}>{allowLabel(approvalSessionAllow)}</ConfirmLabel></Btn>
        </>}
      </div>
      {/* A1 hint: points at the footer mode picker. Withheld for unattended
          sources (the picker governs THIS slot), the ghost state (picker
          unmounted), an override or soft-confirm card, the B2 nudge, a spawn
          held with a reason (no mode answers it), and once the user has found
          the picker (this link or a mode change). A short window (phone
          keyboard open) gives its height to the code. */}
      {!approvalIsUnattended && !approvalDenyRule && !softConfirm && !approvalModeAdjusted && !approvalNudgeActive && !approvalSpawnReason && approvalMode && (
        <Btn
          type="button"
          data-testid="approval-mode-hint"
          className="mr-auto p-0 bg-transparent border-none text-accent text-[12px] cursor-pointer hover:bg-transparent hover:underline [@media(max-height:500px)]:hidden"
          onClick={() => {
            // Discovery achieved: the picker is about to open under a
            // spotlight, so the hint has done its job for good.
            safeSetItem(APPROVAL_MODE_ADJUSTED_LS_KEY, '1')
            setApprovalPickerSignal(n => n + 1)
          }}
        >
          {i18nT('components.chatInput.approval_hint_adjust')}
        </Btn>
      )}
      </div>
      {/* A held sub-agent start's reason (which guard does not run there), whole, under the controls (#53238). */}
      <ApprovalSpawnReason reason={approvalSpawnReason} />
      {/* Why the chat's Trust or YOLO did not answer this call: a job wake's hold (#57182). */}
      <ModeSetAsideNote reason={approvalModeSetAside} className="px-3.5 pb-2 -mt-1" />
      {approvalDenyRule && <DenyOverrideWarning rule={approvalDenyRule} family={approvalDenyFamily} detail={approvalDenyDetail} command={approvalDenyCommand} irreversible={approvalDenyIrreversible} />}
      {softConfirm && <SoftConfirmWarning why={approvalSoftConfirmWhy} sessionAllow={approvalSessionAllow} />}
    </div>
  )
}
