import { useCallback, useEffect, useId, useMemo, useRef, useState, type HTMLAttributes, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { AnimatePresence, motion, useIsPresent, useReducedMotion, type TargetAndTransition } from 'framer-motion'
import { ArrowLeft, ArrowUpRight, Check, ChevronDown, Inbox, MessageCircleQuestion, MessageSquare, Reply, ShieldCheck, X, Server } from 'lucide-react'
import { shallowEqual } from 'react-redux'
import { useQueryClient } from '@tanstack/react-query'
import { useAppDispatch, useAppSelector } from '../../store'
import { approvalMarks, decideApprovalRow, dismissLocalApprovalRow, isJobResult, isLocalApprovalRow, isOneShotNote, rowPhase } from '../../store/notificationsSlice'
import type { ChatSlot, Notification } from '../../types'
import { Badge, Btn, EmptyState } from '../ui'
import Clickable from '../Clickable'
import Glass from '../Glass'
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from '../ui/dropdown-menu'
import ErrorNotice from '../ErrorNotice'
import MoveUndoBar from '../MoveUndoBar'
import { MoreBelowCue } from '../MoreBelowCue'
import StatusNotice from '../StatusNotice'
import AttentionCard, { RestoredQuestionNotice } from '../../pages/chat/command-center/AttentionCard'
import { approvalTitle, decidedInItsChat, questionText, type AttentionItem } from '../../pages/chat/command-center/model'
import { stripMarkersForDisplay } from '../../app-sdk/protocol/optionMarker'
import { sessionDisplayTitle } from '../../utils/sessionDisplayTitle'
import { safeHttpUrl } from '../../lib/safeUrl'
import { memberThreadTitle } from '../../lib/memberThreadTitle'
import { CrewmateNoteFace, CrewmateNoteLabel } from './CrewmateNoteFace'
import { fmtList, fmtNumber, fmtRelative } from '../../i18n/format'
import { uiLocation } from '../../uiLocations/uiLocation'
import MarkdownRenderer from '../MarkdownRenderer'
import MessageErrorBoundary from '../MessageErrorBoundary'
import { i18nT } from '../../i18n/t'
import { useScrollEdgesY } from '../../hooks/useScrollEdges'
import { CARD_RADIUS } from './NotificationCard'
import { crewApiAppOf } from './crewApiNote'
import NotificationClearButton from './NotificationClearButton'
import { LEAVE_BTN_CLASS } from './leaveButton'
import { inboxRow, inboxRowToggle } from './inboxRow'
import { MutedToggle } from './MutedToggle'
import { KindMutedNotice, MuteKindButton } from './MuteKindButton'
import { repeatText } from './noteRepeat'
import { DEFAULT_META, KIND_META, decisionFailedCopy, noteActionLabel, noteLinkLabel, noteText, safeInternalUrl, stripMd } from './notifMeta'
import { inboxItemForNote, isMutedItem, waitingItemCount, type InboxItem } from './notificationInboxModel'
import { inboxBriefParts, offeringText, type InboxItemExtra } from './inboxBriefModel'
import { ApprovalConsequences, InboxBrief } from './InboxBrief'
import RemoteInboxAnswer from './RemoteInboxAnswer'
import { remoteRemovable } from './remoteInboxModel'
import type { RemoteInboxGap } from './useRemoteInbox'
import { useGuardedLeave } from '../NavigationLeaveGuard'
import { reportForError } from '../../utils/errorReport'
import { PeerContentCtx } from '../markdown/contexts'
import { coversIrreversible, sessionAllowLabel } from '../chat-input/sessionAllow'
import { SessionRiskLine } from '../HighRiskLine'
import type { NotificationInboxData } from './useNotificationInbox'

export interface NotificationInboxProps {
  inbox: NotificationInboxData
  /** A note the banner or the approval toast opened the sheet on: its card opens and its row scrolls into view. */
  revealTs?: string | null
  /** The item whose card is open, by id (`aria-current` on its row). */
  openId?: string | null
  /** Open an item's card, or close it with null. */
  onOpen?: (id: string | null) => void
  /** A wide sheet: the first row's card opens when the list first has a row. */
  autoOpen?: boolean
  /** Leave for a chat through the host's guarded exit. */
  onOpenChat: (slot: string, note?: Notification) => void
  /** Open another crew's chat in that crew's window. */
  onOpenCrewChat?: (crewId: string, slot: string) => void
  /** Leave for an in-app page a note links to, through the same exit. */
  onOpenUrl: (url: string) => void
  /** An error handed to the agent opens its chat: the host closes its sheet. */
  onHandoff?: () => void
  /** The host's own way on, drawn in the list's header: the bell's link to the
   *  Notifications page, the page's way to the notes already read. */
  openInbox?: ReactNode
}

const CREW_GAP_KEY = {
  off: 'components.notifications.notificationInbox.crew_off',
  old: 'components.notifications.notificationInbox.crew_old',
  failed: 'components.notifications.notificationInbox.crew_failed',
} as const

type Tint = { icon: JSX.Element; tint: string }
const APPROVAL_TINT: Tint = { icon: <ShieldCheck size={14} />, tint: 'bg-warn/15 text-warn-text' }
const QUESTION_TINT: Tint = { icon: <MessageCircleQuestion size={14} />, tint: 'bg-accent/15 text-accent' }
const REPLY_TINT: Tint = { icon: <Reply size={14} />, tint: 'bg-info/15 text-info-text' }
const SESSION_TINT: Tint = { icon: <MessageSquare size={14} />, tint: 'bg-bg-hover text-muted' }

function attentionTint(a: AttentionItem): Tint {
  if (a.kind === 'approval') return APPROVAL_TINT
  if (a.kind === 'question') return a.question?.followUp ? REPLY_TINT : QUESTION_TINT
  return SESSION_TINT
}

/** What a row says about itself: icon, one-line title, the collapsed summary.
 *  The summary is the brief's "why you" line when there is one. */
function describe(item: InboxItem, t: (key: string, opts?: Record<string, unknown>) => string, slotByKey: ReadonlyMap<string, ChatSlot>, whyYou?: string): { tint: Tint; title: string; summary: string } {
  const base = describeBase(item, t, slotByKey)
  return whyYou ? { ...base, summary: whyYou } : base
}

function describeBase(item: InboxItem, t: (key: string, opts?: Record<string, unknown>) => string, slotByKey: ReadonlyMap<string, ChatSlot>): { tint: Tint; title: string; summary: string } {
  if (item.kind === 'remote') {
    const { what, title, summary, approval, questions, crewCount } = item.remote
    const waiting = t('components.notifications.notificationInbox.waiting_title')
    if (crewCount !== undefined) return { tint: APPROVAL_TINT, title: t('commandCenter.crew_approval_waiting', { count: crewCount }), summary: '' }
    if (what === 'approval') return { tint: APPROVAL_TINT, title: (approval && approvalTitle({ id: item.remote.id, ...approval })) || title || t('commandCenter.approval_needed'), summary: approval?.tool_purpose.trim() || summary }
    // As this gateway's own rows: a choice is titled with its reply, and says what to pick from.
    if (what === 'choice') return { tint: REPLY_TINT, title: summary || title || waiting, summary: questions[0]?.options.length ? fmtList(questions[0].options.map(o => o.label), { type: 'disjunction' }) : '' }
    if (what === 'question') return { tint: QUESTION_TINT, title: questions[0]?.question || title || waiting, summary }
    const meta = KIND_META[item.remote.note?.kind ?? ''] || DEFAULT_META
    return { tint: { icon: <>{meta.icon}</>, tint: meta.color }, title: title || waiting, summary: stripMd(summary) }
  }
  if (item.kind !== 'attention') {
    const { title, body } = noteText(item.note)
    const meta = KIND_META[item.note.kind] || DEFAULT_META
    return { tint: item.kind === 'approval_row' ? APPROVAL_TINT : { icon: <>{meta.icon}</>, tint: meta.color }, title, summary: stripMd(body || '') }
  }
  const a = item.attention
  const tint = attentionTint(a)
  if (a.kind === 'approval') {
    const title = a.crewCount !== undefined ? t('commandCenter.crew_approval_waiting', { count: a.crewCount })
      : (a.approval && approvalTitle(a.approval)) || t('commandCenter.approval_needed')
    return { tint, title, summary: a.approval?.tool_purpose?.trim() || '' }
  }
  if (a.kind === 'question' && a.question) {
    const q = a.question
    const labels = (q.questions[0]?.options || []).map(o => o.label).filter(Boolean)
    // A follow-up's card already says the session waits for a choice, so its
    // row is titled with the reply that offered the choices.
    const reply = q.followUp ? stripMarkersForDisplay(offeringText(slotByKey.get(a.slot))).trim() : ''
    const title = q.followUp ? reply || t('components.notifications.notificationInbox.waiting_title') : questionText(q) || t('components.notifications.notificationInbox.waiting_title')
    // Collapsed, a follow-up row's title is its reply: the summary says what to pick from.
    // A card's title is already its question, so its summary is the choices too.
    return { tint, title, summary: labels.length ? fmtList(labels, { type: 'disjunction' }) : '' }
  }
  return { tint, title: t('components.notifications.notificationInbox.waiting_title'), summary: '' }
}

function chatName(slot: string | undefined, slotByKey: ReadonlyMap<string, ChatSlot>, note?: Notification): string {
  const row = slot ? slotByKey.get(slot) : undefined
  if (row) return memberThreadTitle(row, []) ?? sessionDisplayTitle(row)
  return note ? (KIND_META[note.kind] || DEFAULT_META).label : ''
}

function ago(at: number | null, now: number): string {
  if (at === null) return ''
  return fmtRelative(now - at < 60_000 ? now : at, { now })
}

/** A local approval row's answer: the request it shows, and Approve or Reject
 *  through `decideApprovalRow`, the feed's one decide path. A row that is decided
 *  only in its chat (a deny-rule override, a Crew Mode worker's request) says so. */
function ApprovalRowAnswer({ n, onAnswer, onAnswerFailed, onOpenChat, onHandoff }: { n: Notification; onAnswer: () => void; onAnswerFailed: () => void } & Pick<NotificationInboxProps, 'onOpenChat' | 'onHandoff'>) {
  const { t } = useTranslation()
  const dispatch = useAppDispatch()
  const marks = useAppSelector(s => approvalMarks(s.notifications), shallowEqual)
  const [failed, setFailed] = useState<string | null>(null)
  const [pending, setPending] = useState(false)
  const [attachBody, edges, , attachText] = useScrollEdgesY<HTMLDivElement>()
  const bodyRef = useRef<HTMLDivElement | null>(null)
  const bindBody = useCallback((node: HTMLDivElement | null) => { bodyRef.current = node; attachBody(node) }, [attachBody])
  const decidable = !inItsChat(n) && rowPhase(marks, n.ts).phase === 'live'
  const decide = (action: 'approve' | 'reject') => {
    setFailed(null)
    setPending(true)
    onAnswer()
    void dispatch(decideApprovalRow({ n, action })).then(result => {
      setPending(false)
      if (!decideApprovalRow.fulfilled.match(result) || result.payload.kind !== 'failed') return
      onAnswerFailed()
      setFailed(decisionFailedCopy(result.payload.reason))
    })
  }
  return <div className="space-y-2">
    {/* The body is the feed's markdown (the source in bold, the request in its own
        code block), drawn as the feed and the detail panel draw it. The buttons sit
        below its scroll box, so a longer request says there is more to read. */}
    {/* eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- keyboard users must be able to scroll the whole request. */}
    <div ref={bindBody} tabIndex={0} className="max-w-full max-h-[40vh] overflow-auto break-words text-[12.5px] text-text" data-testid="notification-inbox-approval-body"><div ref={attachText}><MarkdownRenderer content={n.body || ''} readOnlyCode /></div></div>
    {(edges.top || edges.bottom) && <MoreBelowCue visible={edges.bottom} testId="notification-inbox-approval-more" scrollerRef={bodyRef} />}
    {n.approval_reason && <p className="text-[12px] text-warn break-words">{n.approval_reason}</p>}
    <ErrorNotice variant="inline" message={failed} askAgent onHandoff={onHandoff} />
    {/* What each button leads to, read before the footer that makes the choice. */}
    {decidable && <SessionRiskLine sessionAllow={n.session_allow} />}
    {decidable && <ApprovalConsequences kind="request" sessionLabel={sessionAllowLabel(n.session_allow)} />}
    {decidable
      // Not `data-answer-actions`: an approval's buttons stay below the request
      // they decide, never in view while it is scrolled out of sight.
      ? <div className="flex gap-2">
        {/* The button names what its yes covers (`decideApprovalRow` sends that scope), as the feed's does. */}
        <Btn primary={!coversIrreversible(n.session_allow)} className="min-h-9" busy={pending} onClick={() => decide('approve')}>{sessionAllowLabel(n.session_allow) || t('components.notifications.notificationFeed.approve')}</Btn>
        <Btn className="min-h-9" busy={pending} onClick={() => decide('reject')}>{t('components.notifications.notificationFeed.reject')}</Btn>
      </div>
      : <>
        <p className="text-[12.5px] text-muted">{t('components.notifications.notificationInbox.chat_only')}</p>
        {n.slot && <Btn className={LEAVE_BTN_CLASS} onClick={() => onOpenChat(n.slot!, n)}>{t('components.notifications.notificationInbox.open_chat')}<ArrowUpRight size={14} aria-hidden="true" /></Btn>}
      </>}
  </div>
}

/** A local approval row its chat alone decides: a deny-rule override, a Crew Mode worker's request. */
const inItsChat = (n: Notification): boolean => !!n.crew_member || decidedInItsChat(n, n.slot)

type NoteLink = { label: string; url: string }

/** Where a note's own buttons lead: each of its in-app actions, then its own link when no
 *  action leads there. A persisted row is untrusted, so only well-formed actions with an
 *  in-app url are kept. */
export function noteLinks(n: Notification): NoteLink[] {
  const actions = (Array.isArray(n.actions) ? n.actions : []).flatMap(a => {
    const url = typeof a?.id === 'string' && typeof a?.label === 'string' && typeof a?.url === 'string' ? safeInternalUrl(a.url) : null
    return url ? [{ label: noteActionLabel(n, a), url }] : []
  })
  const url = safeInternalUrl(n.url)
  return url && !actions.some(a => a.url === url) ? [...actions, { label: noteLinkLabel(n), url }] : actions
}

/** The page of what a note is about, for one that names no link and no chat. A Task Runner
 *  note opens its run: one paused until the person acts at the editor of the step it is
 *  paused on, and its button says it continues there. */
export function notePageLink(n: Notification): NoteLink | null {
  if (n.kind === 'taskrunner' && n.task_id) {
    const step = Number.isInteger(n.task_index) ? `&step=${n.task_index}` : ''
    return { label: i18nT(n.run_paused === true ? 'components.notifications.notificationInbox.continue_in_task_runner' : 'components.notifications.notificationDetailPanel.open'), url: `/projects?applied=${encodeURIComponent(n.task_id)}${step}` }
  }
  if (n.kind === 'cron') return { label: i18nT('components.notifications.notificationDetailPanel.view_cron_jobs'), url: '/schedule' }
  return null
}

/** Whether *item*'s card answers with Open chat, so its header draws no second one. */
function answersWithOpenChat(item: InboxItem): boolean {
  // Its own answer draws the way to its crew; its header, one beside an answer given here.
  if (item.kind === 'remote') return item.remote.what === 'note' || !item.remote.answer
  if (item.kind === 'note') return !isOneShotNote(item.note) && !noteLinks(item.note).length
  if (item.kind === 'approval_row') return inItsChat(item.note)
  return !item.attention.approval && !item.attention.question
}

/** A stored note's whole body, as the detail panel draws it. */
function NoteBody({ n }: { n: Notification }) {
  const { body } = noteText(n)
  const text = typeof body === 'string' ? body : ''
  return text ? <div className="msg-content break-words text-[13px] text-text" data-testid="notification-inbox-note-body">
    <MessageErrorBoundary rawContent={text}><MarkdownRenderer content={text} readOnlyCode /></MessageErrorBoundary>
  </div> : null
}

/** What a stored note that waits is answered with. First is the thing to do: a one-time
 *  job's Done (it is not run again, so Done removes the note, as in `CronAckBar`), else
 *  the way to what waits: the note's own link, its chat, or the page of what it is about.
 *  Only a button that acts here is filled. One that leaves the bell is outlined and has
 *  the arrow, so it never reads as doing the thing itself. Mark read only takes the note
 *  off the list, and a line in the same foot says the work still waits, if any does. Past two, the
 *  rest are in one menu. */
function NoteAnswer({ n, chatSlot, ackable, onSettle, mute, onOpenChat, onOpenUrl }: {
  n: Notification; chatSlot: string | null; ackable: boolean; onSettle: (n: Notification) => void
  /** Stops reminders of this note's kind; absent for a viewer who may not. */
  mute: ReactNode
} & Pick<NotificationInboxProps, 'onOpenChat' | 'onOpenUrl'>) {
  const { t } = useTranslation()
  const reminder = isOneShotNote(n)
  const go = (link: NoteLink) => ({ label: link.label, run: () => onOpenUrl(link.url), settles: false, leaves: true })
  const own = noteLinks(n).map(go)
  const page = notePageLink(n)
  const slack = safeHttpUrl(n.slack_link ?? '')
  const thread = slack ? [{ label: t('components.notifications.notificationDetailPanel.open_in_slack'), run: () => { window.open(slack, '_blank', 'noopener,noreferrer') }, settles: false, leaves: true }] : []
  const settle = ackable ? [{ label: t(reminder ? 'components.notifications.notificationInbox.done' : isJobResult(n) ? 'pages.chat.cronAckBar.acknowledge' : 'components.notifications.notificationDetailPanel.mark_read'), run: () => onSettle(n), settles: !reminder, leaves: false }] : []
  const way = own.length ? own
    : chatSlot ? [{ label: t('components.notifications.notificationInbox.open_chat'), run: () => onOpenChat(chatSlot, n), settles: false, leaves: true }]
    : thread.length ? thread
    : page ? [go(page)] : []
  const [first, ...rest] = reminder ? [...settle, ...own] : [...way, ...settle]
  if (!first) return null
  const face = (action: typeof first) => <>{action.label}{action.leaves && <ArrowUpRight size={14} aria-hidden="true" />}</>
  return <>
    {mute}
    <div data-answer-actions>
    {/* Read before the buttons, where an open menu does not cover it. Not for a notice this tab made. Nor for a job's result or a run that is not paused: that work is over. */}
    {ackable && !reminder && !n._local && !n.result_ts && (n.kind !== 'taskrunner' || n.run_paused === true) && <p className="mb-2 text-[12px] text-muted">{t('components.notifications.notificationInbox.mark_read_leads_to')}</p>}
    <div className="flex gap-2">
      <Btn primary={!first.leaves && !first.settles} className={first.leaves ? LEAVE_BTN_CLASS : 'min-h-9'} onClick={first.run}>{face(first)}</Btn>
      {rest.length === 1 && <Btn className="min-h-9" onClick={rest[0].run}>{face(rest[0])}</Btn>}
      {rest.length > 1 && <DropdownMenu modal={false}>
        <DropdownMenuTrigger asChild>
          <Btn className="min-h-9">{t('components.linkOpen.more_actions')}<ChevronDown size={14} aria-hidden="true" /></Btn>
        </DropdownMenuTrigger>
        {/* The menu is drawn outside the sheet: its material keeps a press on it from
            closing the sheet, and Escape closes the menu alone. */}
        <DropdownMenuContent align="start" data-nc-material data-escape-owner>
          {rest.map((action, i) => <DropdownMenuItem key={`${i}:${action.label}`} onSelect={action.run}>{face(action)}</DropdownMenuItem>)}
        </DropdownMenuContent>
      </DropdownMenu>}
    </div>
    </div>
  </>
}

/** What a row and its card say about an item: its icon, title, the chat and time,
 *  the one line that says why the person is needed, and the way to its chat. */
function useItemFace(item: InboxItem, extra: InboxItemExtra | undefined, slotByKey: ReadonlyMap<string, ChatSlot>, now: number) {
  const { t } = useTranslation()
  const parts = inboxBriefParts(item, extra)
  const { tint, title, summary } = describe(item, t, slotByKey, parts.whyYou)
  const note = item.kind === 'attention' || item.kind === 'remote' ? undefined : item.note
  const chat = item.kind === 'remote' ? item.remote.chatTitle : chatName(item.slot, slotByKey, note)
  // One said again shows how often and when last: its own time is when it was first heard.
  const repeated = repeatText(item.kind === 'remote' ? item.remote.note : note, now)
  const time = repeated || ago(item.at, now)
  const meta = chat && time ? t('components.notifications.notificationInbox.row_meta', { chat, time }) : chat || time
  // A Crew Mode or Bot notice carries its own link, to the card that decides it.
  const ownLink = item.kind === 'attention' && (item.attention.crewCard || item.attention.mateChat)
  const chatSlot = !ownLink && item.slot ? item.slot : null
  const kindIcon = <span className={`w-[26px] h-[26px] rounded-[8px] flex items-center justify-center shrink-0 ${tint.tint}`} aria-hidden="true">{tint.icon}</span>
  const face = item.bot ? <CrewmateNoteFace member={item.bot} size={26} fallback={kindIcon} /> : kindIcon
  // The app a Crew API note came from, so the app cannot pose as Kiro Crew or another app.
  const fromApp = item.kind === 'remote' ? (item.remote.note ? crewApiAppOf(item.remote.note) : '') : !item.bot && note ? crewApiAppOf(note) : ''
  // A Bot's session names its Bot above the title; the Bot's own thread is already named by its chat.
  const senderLine = item.kind === 'remote'
    // Which computer it is on, before anything that computer wrote.
    ? <span className="flex items-center gap-1 text-[11px] text-muted leading-tight mb-0.5 min-w-0" data-testid="notification-inbox-crew">
      <Server size={11} className="shrink-0" aria-hidden="true" />
      <span className="truncate">{item.remote.botName ? t('components.notifications.notificationInbox.crew_and_bot', { crew: item.crew.name, bot: item.remote.botName }) : item.crew.name}</span>
      {fromApp && <span className="truncate" title={fromApp}>{t('components.notifications.notificationCard.from_app', { name: fromApp })}</span>}
    </span>
    : item.bot && slotByKey.get(item.slot ?? '')?.mode !== 'member'
    ? <CrewmateNoteLabel member={item.bot} fallback={memberThreadTitle({ mode: 'member', agent: item.bot.name }, []) ?? item.bot.name}>
      {label => <span className="text-[11px] text-muted truncate leading-tight mb-0.5" data-testid="notification-inbox-bot">{label}</span>}
    </CrewmateNoteLabel>
    : fromApp && <span className="text-[11px] text-muted truncate leading-tight mb-0.5" title={fromApp}>{t('components.notifications.notificationCard.from_app', { name: fromApp })}</span>
  return { parts, title, summary, meta, chat, chatSlot, note, face, senderLine }
}

/** A stored note, here or on another crew: no chat waits behind it. */
const isNoteItem = (item: InboxItem): boolean => item.kind === 'note' || (item.kind === 'remote' && item.remote.what === 'note')

/** One compact row of the list: icon or Bot face, title, chat and time, and why
 *  the person is needed. It answers nothing itself: pressing it opens its card. */
function InboxRow({ item, extra, open, onOpen, onDismiss, slotByKey, now }: {
  item: InboxItem
  extra?: InboxItemExtra
  open: boolean
  onOpen: () => void
  /** Takes the item off the list; it answers nothing. Absent for one an older crew
   *  gives no way to take off. */
  onDismiss?: () => void
  slotByKey: ReadonlyMap<string, ChatSlot>
  now: number
}) {
  const { t } = useTranslation()
  // Removing a wait answers nothing, as the line above the list says; a note is deleted.
  const removeLabel = t(isNoteItem(item)
    ? 'components.notifications.notificationFeed.dismiss_notification'
    : 'components.notifications.notificationInbox.remove_item')
  // A row that is leaving takes no input and no focus while it collapses.
  const present = useIsPresent()
  const { title, summary, meta, face, senderLine } = useItemFace(item, extra, slotByKey, now)
  return <Glass
    variant="panel"
    radius={CARD_RADIUS}
    data-notif-row
    data-inbox-item={item.id}
    {...((present ? {} : { inert: '', 'data-inbox-leaving': '' }) as HTMLAttributes<HTMLDivElement>)}
    className={`notif-material glass-shadow relative ${open ? '' : 'glass-hover'}`}
  >
    <Clickable
      onClick={onOpen}
      aria-current={open ? 'true' : undefined}
      data-inbox-toggle
      // The open mark is drawn here, not on the glass: a solid pane (reduced transparency,
      // no backdrop blur) owns its outline with `!important` and would hide the mark.
      className={`flex items-start gap-2.5 w-full pl-3 pr-11 py-2.5 text-left cursor-pointer rounded-[inherit] focus-ring ${open ? 'outline outline-2 -outline-offset-2 outline-accent' : ''}`}
    >
      {face}
      <span className="flex-1 min-w-0 flex flex-col">
        {senderLine}
        <span className="text-[13px] font-semibold text-text-strong leading-tight truncate">{title}</span>
        {meta && <span className="text-[11px] text-muted truncate mt-0.5">{meta}</span>}
        {summary && <span className="text-[12px] text-muted truncate mt-1">{summary}</span>}
      </span>
    </Clickable>
    {/* Beside the opener, never in it: a button holds no button. */}
    {onDismiss && <Btn
      className="absolute top-1 right-1 w-9 h-9 p-0 justify-center border-none bg-transparent text-muted hover:text-text"
      aria-label={removeLabel}
      title={removeLabel}
      data-testid="notification-inbox-dismiss"
      onClick={onDismiss}
    ><X size={15} aria-hidden="true" /></Btn>}
  </Glass>
}

/**
 * What the person did here that did not take effect, each said once where they are
 * looking: above the list, and above the card where the card covers the list (narrow).
 * No hand-off: the open card can hold an unsent answer draft.
 *
 * A refused Done or Mark read brings its note back after the card has left with
 * it, so the notice names the note: the card open by then is another item's. An approval
 * this tab decided that did not take effect has left the list with its card, and its
 * notice has a close X that dismisses the row. Decided elsewhere first is status, as in
 * the feed: nothing the person did failed. A decision that failed while its request
 * ended is an error, quoting the reason.
 */
function InboxFailures({ inbox }: { inbox: NotificationInboxData }) {
  const { t } = useTranslation()
  // This tab's approval rows whose decision was refused or ended first: retired, and
  // so no longer listed (`rowPhase`).
  const marks = useAppSelector(st => approvalMarks(st.notifications), shallowEqual)
  const allRows = useAppSelector(st => st.notifications.items)
  const dispatch = useAppDispatch()
  const notDecided = useMemo(
    () => allRows.filter(n => isLocalApprovalRow(n) && rowPhase(marks, n.ts).phase === 'retired'),
    [allRows, marks],
  )
  return <>
    {inbox.items.map(i => i.kind === 'note' && inbox.settleFailed[i.note.ts]
      ? <ErrorNotice key={i.id} className="mb-2" message={t('components.notifications.notificationInbox.done_failed', { title: noteText(i.note).title })} />
      : null)}
    {notDecided.map(n => {
      const failure = rowPhase(marks, n.ts).endedFailure
      const dismiss = () => { void dispatch(dismissLocalApprovalRow(n.ts)) }
      return failure === null
        ? <StatusNotice key={`not-decided:${n.ts}`} tone="info" className="mb-2" testId="notification-inbox-not-decided" onDismiss={dismiss}
            message={t('components.notifications.notificationInbox.decision_not_taken', { title: n.title })} />
        : <ErrorNotice key={`not-decided:${n.ts}`} className="mb-2" onDismiss={dismiss}
            message={decisionFailedCopy(failure, { ended: true }) ?? t('components.notifications.notificationInbox.decision_not_taken', { title: n.title })} />
    })}
  </>
}

/** One connected crew whose waits are not listed, and why. A read that failed is an error
 *  to hand on; a switch that is off or an old build is a fact about that crew. */
function CrewGap({ gap: { crew, why, error }, onHandoff }: { gap: RemoteInboxGap } & Pick<NotificationInboxProps, 'onHandoff'>) {
  const { t } = useTranslation()
  const leave = useGuardedLeave()
  const message = t(CREW_GAP_KEY[why], { crew: crew.name })
  // An unsent answer draft outlives the hand-off: the bell and `RemoteInboxAnswer` both keep theirs.
  if (why === 'failed') return <ErrorNotice className="mb-2" impact="partial" testId="notification-inbox-crew-gap" message={message} report={reportForError(error)} askAgent gate={leave} onHandoff={onHandoff} />
  return <p className="m-0 px-1 pb-1.5 text-[11px] text-muted" data-testid="notification-inbox-crew-gap">{message}</p>
}

export interface NotificationInboxCardProps extends Pick<NotificationInboxProps, 'inbox' | 'onOpenChat' | 'onOpenUrl' | 'onOpenCrewChat' | 'onHandoff'> {
  item: InboxItem
  /** Narrow: the card takes the whole sheet and offers a way back to the list. */
  onBack?: () => void
  /** Wide: the card is beside the list, and its Close puts it away. */
  onClose?: () => void
}

/**
 * The detail card of one inbox item, in the sheet's detail-panel slot: a header
 * (icon or Bot, title, chat, time, Open chat), then a note's own text, Background,
 * Why you (an approval's Reason given), the whole command of an approval, the options with their consequences, and the
 * answer controls. A note's buttons stay in view at the foot of the body while it
 * scrolls (`data-answer-actions`); an approval's stay below the request they
 * decide, and a question's where its own card puts them. The answer paths are the row's own: `AttentionCard`,
 * `decideApprovalRow`, and `NoteAnswer`. A half-typed answer lives in the inbox hook, so
 * it survives the card closing.
 */
export function NotificationInboxCard({ item, inbox, onOpenChat, onOpenUrl, onOpenCrewChat, onHandoff, onBack, onClose }: NotificationInboxCardProps) {
  const { t } = useTranslation()
  const slots = useAppSelector(s => s.dashboard.slots)
  const slotByKey = new Map(slots.map(s => [s.key, s]))
  const headingId = useId()
  const headingRef = useRef<HTMLHeadingElement | null>(null)
  const question = item.kind === 'attention' ? item.attention.question : undefined
  const { parts, title, meta, chat, chatSlot, note, face, senderLine } = useItemFace(item, inbox.extras.get(item.id), slotByKey, Date.now())
  // A card that replaced the one just answered takes the focus its controls held.
  // Laid over the list (it has Back), the card always takes focus: the row that
  // opened it is hidden under it and leaves the tab order.
  useEffect(() => {
    const active = document.activeElement
    if (onBack || !active || active === document.body || !active.isConnected) headingRef.current?.focus({ preventScroll: true })
  }, [item.id]) // eslint-disable-line react-hooks/exhaustive-deps
  const sessionLabel = item.kind === 'attention' ? sessionAllowLabel(item.attention.approval?.session_allow) : null
  // A note's Done or Mark read waits for the read that says this caller may use it: unknown is not yes.
  const storedNote = item.kind === 'note' && !item.note._local ? item.note : null
  const readFailed = !inbox.extrasFailed || item.kind === 'remote' || (item.kind === 'note' && !storedNote) ? null
    : t(item.kind === 'note' ? 'components.notifications.notificationInbox.done_unknown' : 'components.notifications.notificationInbox.brief_load_failed')
  // A note with nowhere to go has no other button, so without that read nothing here works.
  const noButton = !!storedNote && !noteLinks(storedNote).length && (isOneShotNote(storedNote) || (!chatSlot && !notePageLink(storedNote) && !safeHttpUrl(storedNote.slack_link ?? '')))
  const consequences = parts.approvalConsequences ? <ApprovalConsequences sessionLabel={sessionLabel} /> : null
  const leaveForCrew = item.kind === 'remote' ? () => onOpenCrewChat?.(item.crew.id, item.remote.open) : undefined
  const openChat = (chatSlot || (item.kind === 'remote' && item.remote.open)) && !answersWithOpenChat(item)
    ? <Btn className="shrink-0 whitespace-nowrap border-none bg-transparent px-1 py-0.5 text-[12px] text-muted hover:text-accent hover:bg-transparent" onClick={leaveForCrew ?? (() => onOpenChat(chatSlot!, note))}>
      {item.kind === 'remote' && item.crew.relay ? t('pages.membersPage.other_crews_open', { crew: item.crew.name }) : t('components.notifications.notificationInbox.open_chat')}<ArrowUpRight size={12} aria-hidden="true" />
    </Btn>
    : null
  return <section
    aria-labelledby={headingId}
    data-testid="notification-inbox-card"
    data-inbox-card={item.id}
    className="flex flex-col h-full min-h-0"
  >
    {/* The title was left a column a few words wide beside the ways out. Over the list they
        have a row of their own; beside it they take one, above the title (a reversed wrap
        puts its second line on top, and its end is the top edge), once the title has less
        than 18rem. */}
    <header className={`flex gap-3 px-5 pt-4 pb-3 border-b border-border shrink-0 ${onBack ? 'flex-wrap items-start' : 'flex-wrap-reverse items-end'}`}>
      {onBack && <Btn className="shrink-0 border-none bg-transparent px-1 py-0.5 text-[12.5px] text-muted hover:text-accent hover:bg-transparent" onClick={onBack} data-testid="notification-inbox-card-back">
        <ArrowLeft size={14} aria-hidden="true" />{t('app.nav_back')}
      </Btn>}
      {onBack && openChat && <div className="ml-auto shrink-0">{openChat}</div>}
      {onBack && <div className="basis-full h-0 -mt-3" aria-hidden="true" />}
      <div className={`flex-1 flex items-start gap-3 ${onBack ? 'min-w-0' : 'min-w-[min(100%,18rem)]'}`}>
      {face}
      <div className="flex-1 min-w-0 flex flex-col">
        {senderLine}
        {/* A long title scrolls in place: the answer controls below it stay on a phone's screen.
            A step's call is whole in its own box below, so here its start is enough. */}
        <h3 id={headingId} ref={headingRef} tabIndex={-1} className={`m-0 ${question?.questions.some(q => q.choicesOnly) ? 'line-clamp-2' : 'max-h-[30vh] overflow-y-auto'} text-[15px] font-semibold text-text-strong leading-snug break-words focus:outline-none`}>{title}</h3>
        {meta && <span className="text-[12px] text-muted mt-0.5">{meta}</span>}
      </div>
      </div>
      {!onBack && <div className="ml-auto shrink-0 flex items-start gap-3">
      {openChat}
      {onClose && <Btn className="shrink-0 whitespace-nowrap border-none bg-transparent px-1 py-0.5 text-[12px] text-muted hover:text-text hover:bg-transparent" onClick={onClose} data-testid="notification-inbox-card-close">
        <X size={13} aria-hidden="true" />{t('components.notifications.notificationDetailPanel.close')}
      </Btn>}
      </div>}
    </header>
    {onBack && <div className="px-5 pt-3 max-h-[30vh] overflow-y-auto shrink-0 empty:hidden" data-testid="notification-inbox-card-failures"><InboxFailures inbox={inbox} /><KindMutedNotice muted={inbox.kindMuted} onDismiss={() => inbox.setKindMuted(null)} /></div>}
    <div
      data-inbox-card-body
      // The card has room, so an approval's command wraps whole instead of scrolling sideways.
      // The request's own code block names no language a person knows (`approval-command`), so
      // its header row is not drawn: with the label gone it is a blank band above the command.
      className="[&_.code-block>div:has([data-code-lang=approval-command])]:hidden flex-1 min-h-0 overflow-y-auto px-5 pt-4 space-y-4 text-[13px] [&_pre[role=region]]:whitespace-pre-wrap [&_pre[role=region]]:[overflow-wrap:anywhere] [&_[data-answer-actions]]:sticky [&_[data-answer-actions]]:bottom-0 [&_[data-answer-actions]]:z-10 [&_[data-answer-actions]]:bg-card [&_[data-answer-actions]]:py-3 [&_[data-answer-actions]]:-mx-5 [&_[data-answer-actions]]:px-5 [&_[data-answer-actions]]:border-t [&_[data-answer-actions]]:border-border"
    >
      {/* The note says what happened, so it leads; under the chat's last reply it would read as part of it. */}
      {item.kind === 'note' && <NoteBody key={item.id} n={item.note} />}
      {/* Another machine's words: no image, link or file of theirs is live here. */}
      {item.kind === 'remote'
        ? <PeerContentCtx.Provider value={true}>
          {item.remote.note && <NoteBody key={item.id} n={item.remote.note} />}
          <InboxBrief parts={parts} />
        </PeerContentCtx.Provider>
        : <InboxBrief parts={parts} />}
      {/* No hand-off: this card can hold an unsent answer draft. */}
      <ErrorNotice variant="inline" impact={noButton ? 'blocking' : 'partial'} message={readFailed} />
      {/* Keyed on the item, so the next item never inherits this one's answered state or choices. */}
      {item.kind === 'remote'
        ? <RemoteInboxAnswer key={item.id} item={item} onAnswer={() => inbox.markAnswered(item.id)} onAnswerFailed={() => inbox.answerFailed(item.id)} onOpenCrew={leaveForCrew!} onKindMuted={inbox.setKindMuted} />
        : item.kind === 'attention'
        ? <AttentionCard
          key={item.id}
          bare
          item={item.attention}
          title={chat}
          onOpenSession={slot => onOpenChat(slot)}
          onAnswer={() => { inbox.markAnswered(item.id); if (question) inbox.onQuestionSend(question, 'sending') }}
          onAnswerFailed={() => { inbox.answerFailed(item.id); if (question) inbox.onQuestionSend(question, 'failed') }}
          onDraftChange={question && (answers => inbox.onQuestionDraftChange(question, answers))}
          draftAnswers={question && inbox.questionDraft(question)}
          sending={!!question && inbox.questionSending(question)}
          beforeActions={consequences}
        />
        : item.kind === 'approval_row' ? <ApprovalRowAnswer key={item.id} n={item.note} onAnswer={() => inbox.markAnswered(item.id)} onAnswerFailed={() => inbox.answerFailed(item.id)} onOpenChat={onOpenChat} onHandoff={onHandoff} />
        : <NoteAnswer key={item.id} n={item.note} chatSlot={chatSlot} ackable={item.note._local === true || inbox.extras.get(item.id)?.ackable === true} onSettle={n => { inbox.markAnswered(item.id); inbox.settleNote(n, item.id) }}
          mute={inbox.extras.get(item.id)?.ackable === true && <MuteKindButton n={item.note} onPress={() => inbox.markAnswered(item.id)} onFailed={() => inbox.answerFailed(item.id)} onMuted={inbox.setKindMuted} />}
          onOpenChat={onOpenChat} onOpenUrl={onOpenUrl} />}
      {item.kind !== 'attention' && consequences}
      <div className="h-1" aria-hidden="true" />
    </div>
  </section>
}

/** The last removal, and its way back. It names where what it took off still is. */
function RemovedBar({ inbox, onUndo }: { inbox: NotificationInboxData; onUndo: () => void }) {
  const { t } = useTranslation()
  const { onUndoHold } = inbox
  // Gone with the sheet while the pointer is on it, it reports no leave of its own.
  useEffect(() => () => onUndoHold(false), [onUndoHold])
  // Remove all shortens the header, so the bar can appear right under a finger or a resting
  // pointer. That is no hand on the offer: only a move over it, or the focus, stops the clock.
  const over = useRef(false)
  const reached = useRef(false)
  const reach = () => { reached.current = true; if (over.current) onUndoHold(true) }
  return <div role="presentation" className="shrink-0 mb-2 overflow-hidden rounded-lg" onMouseMove={reach} onFocusCapture={reach}><MoveUndoBar
    message={t(inbox.undoable?.chats === false ? 'components.notifications.notificationInbox.removed' : 'components.notifications.notificationInbox.removed_waits')}
    icon={<Check size={12} className="shrink-0 text-accent" aria-hidden="true" />}
    testId="notification-inbox-undo"
    onUndo={onUndo}
    onHoldChange={held => { over.current = held; onUndoHold(held && reached.current) }}
    {...inbox.undoWindow}
  /></div>
}

/** One list entry, entering and leaving as itself. It clips its row only while
 *  its height moves; at rest the row's shadow falls outside it. */
function InboxListItem({ leave, reduceMotion, children }: { leave: TargetAndTransition; reduceMotion: boolean; children: ReactNode }) {
  const present = useIsPresent()
  const [moving, setMoving] = useState(false)
  return <motion.div
    role="listitem"
    className={`pb-2 ${moving || !present ? 'overflow-hidden' : ''}`}
    initial={reduceMotion ? false : { opacity: 0, height: 0 }}
    animate={{ opacity: 1, height: 'auto' }}
    exit={leave}
    onAnimationStart={() => setMoving(true)}
    onAnimationComplete={() => setMoving(false)}
  >{children}</motion.div>
}

/** What takes the open item's place when it leaves the list: `row` is the item now
 *  there, else the one above; `open` is whose card opens. Answered here, that is the
 *  same item, so the person works down the list. Settled anywhere else, no card opens:
 *  they did not ask to move on. Pure, so the rule is tested alone. */
export function nextOpenAfterLeave(previous: readonly string[], live: readonly string[], openId: string | null, answeredHere: boolean): { row: string | undefined; open: string | null } | undefined {
  if (!openId || live.includes(openId)) return undefined
  const at = previous.indexOf(openId)
  if (at < 0) return undefined
  const row = live[Math.min(at, live.length - 1)]
  return { row, open: (answeredHere && row) || null }
}

/** The item that says more of the wait the open one stood for: a chat is listed as
 *  waiting before its question or approval is read, and a note before its chat's live
 *  item is. A new note is another wait, never more of this one. Only an open item that
 *  asked for no answer itself is followed, so a press meant for one request never meets
 *  another. */
export function fullerItem(previous: readonly InboxItem[], items: readonly InboxItem[], openId: string | null): string | undefined {
  const gone = previous.find(item => item.id === openId)
  if (!gone?.slot || gone.kind === 'approval_row' || (gone.kind === 'attention' && (gone.attention.approval || gone.attention.question))) return undefined
  return items.find(item => item.kind !== 'note' && item.slot === gone.slot && !previous.some(was => was.id === item.id))?.id
}

/** The row Up or Down moves to from *index*, kept inside the list. */
export function rowStep(index: number, count: number, key: string): number | null {
  if (key === 'ArrowDown') return Math.min(index + 1, count - 1)
  if (key === 'ArrowUp') return Math.max(index - 1, 0)
  if (key === 'Home') return 0
  if (key === 'End') return count - 1
  return null
}

/**
 * The bell's inbox while Smart notification is on: only what waits on the
 * person, oldest first, as a list of compact rows. A row answers nothing: it
 * opens that item's card (`NotificationInboxCard`, drawn by the sheet in the
 * detail panel's slot) and is marked `aria-current` while its card is open.
 * Up and Down move between rows; Enter or Space opens one. With `autoOpen` (a
 * wide sheet) the first row's card opens when the list first has a row. When
 * the open item leaves because it was answered here, the item now at its place
 * opens, else the one above; settled anywhere else, its card closes, unless the
 * list now says more of that same wait (`fullerItem`). An answered row leaves as
 * itself, collapsing in place, and focus is never left on <body>.
 *
 * Height and opacity only, never `layout`: the sheet is moved by a compositor
 * animation (`registerDrawerTargets`), under which a layout-projection node
 * would misattribute the sheet's travel to its rows.
 */
export default function NotificationInbox({ inbox, revealTs = null, openId = null, onOpen = () => {}, autoOpen = false, onOpenChat, onHandoff, openInbox }: NotificationInboxProps) {
  const { t } = useTranslation()
  const reduceMotion = useReducedMotion()
  const slots = useAppSelector(s => s.dashboard.slots)
  const slotByKey = new Map(slots.map(s => [s.key, s]))
  // The briefs are read again each time the list opens: what changed one (another tab, the
  // config file) may have sent this tab no event. The last read stays up meanwhile.
  const queryClient = useQueryClient()
  useEffect(() => {
    void queryClient.invalidateQueries({ queryKey: ['notifications', 'inbox'] }, { cancelRefetch: false })
  }, [queryClient])
  // A note Do Not Disturb or a mute silenced waits under Show muted, as in the full list.
  const [showMuted, setShowMuted] = useState(false)
  const mutedCount = inbox.items.filter(isMutedItem).length
  const items = showMuted ? inbox.items : inbox.items.filter(item => !isMutedItem(item))
  const listRef = useRef<HTMLDivElement | null>(null)
  const ids = items.map(item => item.id)
  const idsKey = ids.join('\n')
  const onOpenRef = useRef(onOpen)
  onOpenRef.current = onOpen

  const focusRow = useCallback((id: string | undefined) => {
    const el = id ? inboxRowToggle(listRef.current, id) : null
    // Scrolled by this list alone: the browser's own scroll into view would also move the
    // sheet, which a compositor animation is placing.
    ;(el ?? listRef.current)?.focus({ preventScroll: true })
    el?.scrollIntoView?.({ block: 'nearest' })
  }, [])

  // A wide sheet lands on something to read: the first row's card, once.
  const autoOpened = useRef(false)
  useEffect(() => {
    if (!autoOpen || autoOpened.current || openId || !ids.length) return
    autoOpened.current = true
    onOpenRef.current(ids[0])
  }, [autoOpen, idsKey, openId]) // eslint-disable-line react-hooks/exhaustive-deps

  // A note the banner or the approval toast opened the sheet on: its card opens.
  const revealedItem = revealTs ? inboxItemForNote(inbox.items, revealTs) : undefined
  const revealed = revealedItem?.id
  const revealsMuted = !!revealedItem && isMutedItem(revealedItem)
  useEffect(() => { if (revealsMuted) setShowMuted(true) }, [revealsMuted])
  useEffect(() => {
    if (!revealed) return
    autoOpened.current = true
    onOpenRef.current(revealed)
    inboxRow(listRef.current, revealed)?.scrollIntoView?.({ block: 'nearest' })
  }, [revealed])

  // The open item left: its card moves on to the next waiting item when it was answered
  // here, and closes when it was settled anywhere else.
  const previousItems = useRef(items)
  useEffect(() => {
    const previous = previousItems.current
    previousItems.current = items
    const next = nextOpenAfterLeave(previous.map(item => item.id), ids, openId, !!openId && !ids.includes(openId) && inbox.wasAnswered(openId))
    if (!next) return
    const open = next.open ?? fullerItem(previous, items, openId) ?? null
    onOpenRef.current(open)
    if (open === null) requestAnimationFrame(() => {
      const active = document.activeElement
      if (!active || active === document.body || !active.isConnected) focusRow(next.row)
    })
  }, [idsKey]) // eslint-disable-line react-hooks/exhaustive-deps

  // A row the list held focus on that leaves while focus is in it (or fell to
  // <body>) hands focus to the row now at its place, else the list.
  const focused = useRef<{ id: string; index: number } | null>(null)
  const idsRef = useRef(ids)
  idsRef.current = ids
  const rescueFocus = useCallback(() => {
    const was = focused.current
    if (!was || idsRef.current.includes(was.id)) return
    const active = document.activeElement
    const lost = !active || active === document.body || !active.isConnected || !!active.closest('[data-inbox-leaving]')
    focused.current = null
    if (!lost) return
    const live = idsRef.current
    focusRow(live[Math.min(was.index, live.length - 1)])
  }, [focusRow])
  useEffect(() => { rescueFocus() }, [idsKey, rescueFocus])
  const onFocusCapture = (e: React.FocusEvent) => {
    const row = (e.target as Element).closest<HTMLElement>('[data-inbox-item]')
    const id = row?.dataset.inboxItem
    if (id && !row.hasAttribute('data-inbox-leaving')) focused.current = { id, index: Math.max(0, ids.indexOf(id)) }
  }
  const onKeyDown = (e: React.KeyboardEvent) => {
    const row = (e.target as Element).closest<HTMLElement>('[data-inbox-item]')
    if (!row || !(e.target as Element).hasAttribute('data-inbox-toggle')) return
    const to = rowStep(ids.indexOf(row.dataset.inboxItem ?? ''), ids.length, e.key)
    if (to === null || to < 0) return
    e.preventDefault()
    focusRow(ids[to])
  }

  const now = Date.now()
  const leave: TargetAndTransition = reduceMotion
    ? { opacity: 0, transition: { duration: 0 } }
    : { opacity: 0, height: 0, paddingBottom: 0, transition: { duration: 0.22, ease: [0.4, 0, 0.2, 1] } }
  // The bell's own count: a note a mute silenced is counted nowhere.
  const waiting = waitingItemCount(items)
  const removable = items.filter(item => item.kind !== 'remote' || remoteRemovable(item))
  return <div className="flex flex-col flex-1 min-h-0" data-testid="notification-inbox">
    <div className="flex flex-wrap items-center gap-2 px-1 pb-1.5">
      <h2 className="m-0 text-[14px] font-bold text-text-strong">{t('components.notifications.notificationInbox.title')}</h2>
      {waiting > 0 && <Badge variant="warn" className="text-[11px] px-1.5 py-0" data-testid="notification-inbox-count">{fmtNumber(waiting)}</Badge>}
      <div className="ml-auto min-w-0 flex flex-wrap items-center justify-end gap-2">
        {removable.length > 0 && <NotificationClearButton
          {...uiLocation('notifications.inbox.clear-all')}
          icon="none"
          harmless
          confirmText={t('components.notifications.notificationInbox.clear_items', { count: removable.length })}
          onClick={() => inbox.dismiss(removable)}
        >{t('components.notifications.notificationInbox.clear_list')}</NotificationClearButton>}
        {openInbox}
      </div>
    </div>
    {items.some(item => !isNoteItem(item)) && <p className="m-0 px-1 pb-2 text-[12px] leading-snug text-muted">{t('components.notifications.notificationInbox.clear_list_note')}</p>}
    <AnimatePresence initial={false}>
      {inbox.undoable && <RemovedBar key={inbox.undoable.id} inbox={inbox} onUndo={() => { inbox.undoDismiss(); listRef.current?.focus({ preventScroll: true }) }} />}
    </AnimatePresence>
    {/* No hand-off: the open card can hold an unsent answer draft. */}
    <ErrorNotice className="mb-2" message={!inbox.dismissFailed ? null : inbox.dismissFailed === 'full' ? t('components.notifications.notificationInbox.clear_full') : t('components.notifications.notificationFeed.clear_failed')} />
    {/* No hand-off: the open card can hold an unsent answer draft. */}
    {inbox.stale && <ErrorNotice className="mb-2" message={t('commandCenter.stale')} />}
    <InboxFailures inbox={inbox} />
    <KindMutedNotice muted={inbox.kindMuted} onDismiss={() => inbox.setKindMuted(null)} />
    {/* Notices are not items, so they sit above the list, not in it. Open
        session leaves through the bell's guarded exit and closes the sheet. */}
    {inbox.restoredQuestionNotices.map(notice => (
      <div key={notice.id} className="pb-2 notif-material" data-nc-material>
        <RestoredQuestionNotice
          slot={notice.slot}
          question={notice.question}
          title={chatName(notice.slot, slotByKey)}
          onDismiss={() => inbox.dismissRestoredQuestionNotice(notice.id)}
          onOpenSession={slot => onOpenChat(slot)}
        />
      </div>
    ))}
    {mutedCount > 0 && <div className="flex pb-1.5 px-1">
      <MutedToggle count={mutedCount} shown={showMuted} onToggle={() => setShowMuted(v => !v)} />
    </div>}
    {/* A connected crew whose waits are not above says so: silence would read as nothing waiting there. */}
    {inbox.crewGaps.map(gap => <CrewGap key={gap.crew.id} gap={gap} onHandoff={onHandoff} />)}
    {/* Up and Down are handled once here for every row's opener (each row is a
        button), so the list owns the roving step between them. */}
    {/* eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions */}
    <div
      {...uiLocation('notifications.inbox.list', listRef)}
      role="list"
      aria-label={t('components.notifications.notificationInbox.title')}
      tabIndex={-1}
      onFocusCapture={onFocusCapture}
      onKeyDown={onKeyDown}
      data-testid="notification-inbox-list"
      className="flex-1 min-h-0 overflow-y-auto px-4 -mx-4 pt-0.5 pb-2 focus:outline-none"
    >
      <AnimatePresence initial={false} onExitComplete={rescueFocus}>
        {items.map(item => (
          <InboxListItem key={item.id} leave={leave} reduceMotion={!!reduceMotion}>
            <InboxRow
              item={item}
              extra={inbox.extras.get(item.id)}
              open={item.id === openId}
              onOpen={() => onOpen(item.id)}
              onDismiss={removable.includes(item) ? () => inbox.dismiss([item]) : undefined}
              slotByKey={slotByKey}
              now={now}
            />
          </InboxListItem>
        ))}
      </AnimatePresence>
      {!items.length && !inbox.loading && <EmptyState testId="notification-inbox-empty" icon={<Inbox className="lucide-inline" />} title={t('components.notifications.notificationInbox.empty')} />}
    </div>
  </div>
}
