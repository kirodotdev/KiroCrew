/**
 * The Bot page side panel's Sessions tab: the Bot's sessions as a list, and one
 * session opened inside the tab to read and type to.
 *
 * The list is the Profile card's (`MateSessionsList`); a row click opens that
 * session here. The open session is a `ChatPane` bound to the worker's own slot,
 * the way split view hosts a second session: it reads that slot's history and
 * sends to it without making it the chat page's active session, so the Bot's
 * thread on the left stays where it is. Back or Escape returns to the list.
 *
 * Which session is open is the host's state (`openKey`), kept per Bot, so it
 * survives a switch to the Dashboard tab and back, and the Profile card or a
 * session link (`?session=`) can open a session here. The Dashboard tab never
 * learns about it.
 */
import { useEffect, useRef, useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { CheckCircle, ChevronDown, ChevronLeft, ExternalLink } from 'lucide-react'
import ChatPane from '../../components/ChatPane'
import type { CapabilityFix } from '../chat/ErrorCard'
import ErrorNotice from '../../components/ErrorNotice'
import StatusNotice from '../../components/StatusNotice'
import { apiErrorCode, isTerminalApprovalRefusal } from '../../api/apiError'
import { RunInTerminalScope } from '../../components/runInTerminalScope'
import { useSlotRunsHere } from '../../components/sessionEnvironmentHooks'
import { useRunInTerminalBridge, useRunInTerminalRefs } from '../../hooks/useRunInTerminalBridge'
import { anotherEscapeOwnerIsOpen } from '../../components/chat-input/escapeOwners'
import { ESCAPE_PRIORITY } from '../../hooks/useEscapeLayer'
import { useEscapeLayerAfterHandlers } from '../../hooks/useEscapeLayerAfterHandlers'
import { escapeStoppedSpeech } from '../../utils/speechStopKey'
import { api } from '../../api/client'
import { useAppDispatch, useAppSelector } from '../../store'
import { addSlotOptimistic, selectSlotListRestoring, updateSlot } from '../../store/dashboardSlice'
import { slotRowByKey } from '../../store/slotIndex'
import { CREW_GROUP_LABEL_KEY, CREW_GROUP_TONE, WAKE_APP_UNKNOWN, WAKE_RESULT_KEY, crewRouteNotServed, crewWorkerGroupOfRow, isWakeKey, wakeResultTone } from '../../lib/crewWorkers'
import { sessionDisplayTitle } from '../../utils/sessionDisplayTitle'
import type { ChatSlot, PendingApproval } from '../../types'
import { coordinatorTarget, nativeTarget } from '../../types/approvalTarget'
import { ApprovalInputText } from '../../components/ApprovalInputText'
import { COMMAND_WRAP, CuedScrollBox } from '../../components/chat-input/CuedScrollBox'
import { SoftConfirmWarning } from '../../components/chat-input/SoftConfirmCard'
import { SafetyFlagLine } from '../../components/SafetyFlagLine'
import { allowLabel, asNamed } from '../../components/chat-input/sessionAllow'
import { Btn } from '../../components/ui'
import MateSessionsList, { MATE_SESSIONS_POLL_MS, MateSessionRecap, mateRecapQueryKey, recapGone, useMateSessionWorkers } from './MateSessionsList'
import type { MateSessionOpenHint } from './MateSessionsTranscriptHits'
import { useSlotActivity } from './useSlotActivity'

export interface BotSessionsPanelTabProps {
  /** The Bot thread's slot key: the root its sessions are stamped with. */
  root: string
  mateName: string
  /** The Bot's open sessions from the store. */
  liveSlots: readonly ChatSlot[]
  slotsLoaded: boolean
  /** The session open in the tab, or null for the list. */
  openKey: string | null
  /** Search metadata for an open session outside the loaded list. */
  openHint?: MateSessionOpenHint
  onOpenKey: (key: string | null, hint?: MateSessionOpenHint) => void
  /** Leave for the chat page on that session. */
  onOpenInChat: (key: string) => void
  /** See `MateSessionsListProps.taskSlot`. */
  taskSlot?: string
  /** See `MateSessionsListProps.onStopFailed`. */
  onStopFailed?: (message: string, slot: string) => void
  /** Whether the open session's pane holds focus, so the host can hand it the
   *  page's one dictation key and take it from the Bot thread. */
  onPaneFocusChange?: (focused: boolean) => void
  /** The side panel is mounted but hidden (`display:none`): a pane nobody can
   *  see gives the dictation key back. */
  panelHidden?: boolean
  /** Shown above the list (its switches). */
  header?: ReactNode
  /** A row whose session is browsing now offers Live, which opens that live
   *  view big in the panel's Preview tab. */
  onWatchBrowser?: (key: string) => void
  /** The session a link names (`?session=`): opened once the server says it is
   *  one of this Bot's sessions; the list says so when the server says it is not. */
  linkKey?: string | null
  /** The link is done with: answered, or a session the person opened came first. */
  onLinkSettled?: () => void
  /** An error card's fix that opens a bot's settings (`ChatPaneProps.onOpenCapabilities`). */
  onOpenCapabilities?: (member: string, fix: CapabilityFix) => void
}

export default function BotSessionsPanelTab({ root, taskSlot, onStopFailed, mateName, liveSlots, slotsLoaded, openKey, openHint, onOpenKey, onOpenInChat, onPaneFocusChange, panelHidden = false, header, onWatchBrowser, linkKey = null, onLinkSettled, onOpenCapabilities }: BotSessionsPanelTabProps) {
  const { t } = useTranslation()
  // Read only while a link waits; the list and the open session share this answer.
  const { listed, workers } = useMateSessionWorkers(linkKey ? root : '', liveSlots)
  const listRestoring = useAppSelector(selectSlotListRestoring)
  const listedLink = !!linkKey && workers.some(w => w.key === linkKey)
  // A key the list does not name is asked of its own recap route: the list leaves
  // out closed sessions past its page and its read can fail, while the recap
  // answers for the Bot's whole tree. Asked once a read in flight has answered,
  // since it may name a session closed since the cached one.
  const recap = useQuery({
    queryKey: mateRecapQueryKey(root, linkKey || ''),
    queryFn: ({ signal }) => api.crewWorkerRecap(root, linkKey || '', signal),
    enabled: !!linkKey && !listedLink && slotsLoaded && !listRestoring && !listed.isPending && !listed.isFetching,
    staleTime: 0,
    refetchInterval: q => (recapGone(q.state.error) ? false : MATE_SESSIONS_POLL_MS),
  })
  // Only a read this link made answers it: a cached recap may predate the session's deletion.
  const fresh = recap.isFetchedAfterMount
  const linked = listedLink || (!!linkKey && fresh && recap.isSuccess)
  // Only the server's own answer says the key is not this Bot's; any other
  // failure keeps the link waiting, with the list and a notice on screen.
  const notTheBots = !linked && !!linkKey && fresh && apiErrorCode(recap.error) === 'not_a_worker'
  const linkFailed = !linked && !!linkKey && fresh && recap.isError && !notTheBots
  const [linkMissed, setLinkMissed] = useState(false)
  // A new link retires the last one's notice; declared first, so an answer known in the same commit still shows.
  useEffect(() => { if (linkKey) setLinkMissed(false) }, [linkKey])
  useEffect(() => {
    if (!linkKey) return
    // A session the person opened while the link waited stands.
    if (openKey && openKey !== linkKey) { onLinkSettled?.(); return }
    if (!linked && !notTheBots) return
    if (linked) onOpenKey(linkKey)
    setLinkMissed(notTheBots)
    onLinkSettled?.()
  }, [linkKey, openKey, linked, notTheBots, onOpenKey, onLinkSettled])
  // The notice answers the link only until a session opens.
  useEffect(() => { if (openKey) setLinkMissed(false) }, [openKey])
  if (openKey) {
    return (
      <BotSessionView key={openKey} root={root} mateName={mateName} sessionKey={openKey} titleHint={openHint?.title} transcriptKey={openHint?.transcriptKey} liveSlots={liveSlots} slotsLoaded={slotsLoaded}
        onBack={() => onOpenKey(null)} onReopened={onOpenKey} onOpenInChat={onOpenInChat} onPaneFocusChange={onPaneFocusChange} panelHidden={panelHidden} onOpenCapabilities={onOpenCapabilities} />
    )
  }
  const linkNotice = (
    <>
      {/* No hand-off: the Members page holds unsaved Profile, schedule and crew-editor drafts. */}
      {linkMissed && <ErrorNotice variant="inline" testId="bot-sessions-link-missed" message={t('pages.membersPage.sessions_panel_link_missed', { name: mateName })} onDismiss={() => setLinkMissed(false)} />}
      {/* No hand-off: the Members page holds unsaved Profile, schedule and crew-editor drafts. */}
      {linkFailed && <ErrorNotice variant="inline" testId="bot-sessions-link-failed" message={t('pages.membersPage.sessions_panel_link_failed')} />}
    </>
  )
  return (
    <div className="h-full min-h-0 overflow-y-auto p-3" data-testid="bot-sessions-panel">
      <MateSessionsList root={root} taskSlot={taskSlot} hidden={panelHidden} onStopFailed={onStopFailed} mateName={mateName} liveSlots={liveSlots} slotsLoaded={slotsLoaded}
        onOpen={w => onOpenKey(w.key)} onOpenKey={onOpenKey} header={header}
        onWatch={onWatchBrowser ? w => onWatchBrowser(w.key) : undefined}
        notice={linkNotice}
        empty={<>{linkNotice}<p className="m-0 text-[13px] text-muted" data-testid="bot-sessions-panel-empty">{t('pages.membersPage.sessions_panel_empty')}</p></>} />
    </div>
  )
}

function BotSessionView({ root, mateName, sessionKey, titleHint, transcriptKey, liveSlots, slotsLoaded, onBack, onReopened, onOpenInChat, onPaneFocusChange, panelHidden, onOpenCapabilities }: {
  root: string
  mateName: string
  sessionKey: string
  titleHint?: string
  transcriptKey?: string
  liveSlots: readonly ChatSlot[]
  slotsLoaded: boolean
  onBack: () => void
  onReopened: (key: string) => void
  onOpenInChat: (key: string) => void
  onPaneFocusChange?: (focused: boolean) => void
  panelHidden: boolean
  onOpenCapabilities?: (member: string, fix: CapabilityFix) => void
}) {
  const { t } = useTranslation()
  const dispatch = useAppDispatch()
  const { listed, workers } = useMateSessionWorkers(root, liveSlots)
  const listFailed = listed.isError && !crewRouteNotServed(listed.error)
  const worker = workers.find(w => w.key === sessionKey)
  // Any open slot counts, not only the Bot's stamped ones: a session just
  // reopened is listed before the next slots frame carries its root stamp.
  const slot = useAppSelector(s => slotRowByKey(s.dashboard.slots, sessionKey))
  const [recapOpen, setRecapOpen] = useState(false)
  const [reopening, setReopening] = useState(false)
  const [reopenFailed, setReopenFailed] = useState(false)
  // A closed session past the list's page is named by the recap a link read:
  // watched, never fetched here, so the cache keeps it while the view is open.
  const linkRecap = useQuery({ queryKey: mateRecapQueryKey(root, sessionKey), queryFn: ({ signal }) => api.crewWorkerRecap(root, sessionKey, signal), enabled: false })
  const knownTitle = worker?.title || slot?.title || linkRecap.data?.title || titleHint || ''
  const title = sessionDisplayTitle({ key: sessionKey, title: knownTitle })
  const group = worker?.group ?? (slot ? crewWorkerGroupOfRow(slot) : undefined)
  const resultTone = wakeResultTone(worker?.wake_result)
  const remote = worker?.remote_crew
  // The view is keyed on the open session, so Back or opening another session
  // unmounts it: a reopen that answers after that changes nothing.
  const mounted = useRef(true)
  useEffect(() => { mounted.current = true; return () => { mounted.current = false } }, [])
  // The resume route, listed in the slot store the way the chat page's resume
  // lists it, but without `resumeFromHistory`: that thunk also makes the session
  // the chat page's active one, and nothing on this page may move that.
  const reopen = async () => {
    if (reopening) return
    setReopening(true)
    setReopenFailed(false)
    let opened = ''
    try {
      const d = transcriptKey
        ? await api.resumeChatSlot(transcriptKey, knownTitle, sessionKey)
        : await api.resumeChatSlot(`dashboard_${sessionKey}`, knownTitle)
      if (d.ok) {
        opened = d.key || sessionKey
        dispatch(addSlotOptimistic({ key: opened, title: knownTitle || opened, messages: 0, running: false, mode: d.mode, surface: d.surface ?? d.mode, memory_mode: d.memory_mode }))
        dispatch(updateSlot({ key: opened, mode: d.mode, surface: d.surface ?? d.mode }))
      }
    } catch { /* said below */ }
    if (!mounted.current) return
    setReopening(false)
    if (opened) onReopened(opened)
    else setReopenFailed(true)
  }
  // Escape inside the open session is Back, unless an owner inside took the
  // press first (the composer cancels an optimize or discards a dictation, a
  // picker closes). The view answers through the Escape stack (issue #25202),
  // so a menu, flyout or dialog layer above it closes first and a layer below
  // it (a docked panel) never sees a press aimed inside the session. Back acts
  // only after the key handlers on the press's way have run and none claimed
  // it (useEscapeLayerAfterHandlers), dictation's included. The layer sits
  // just below the composer's own layer, so the composer's optimize cancel is
  // always asked first, whichever layer registered last. A press outside the
  // view is not ours; one that cancels an IME composition, silences
  // read-back, or belongs to an open dialog is not Back.
  const viewRef = useRef<HTMLDivElement>(null)
  useEscapeLayerAfterHandlers(true, e => {
    if (!(e.target instanceof Node) || !viewRef.current?.contains(e.target)) return 'pass'
    if (e.isComposing || e.keyCode === 229 || escapeStoppedSpeech(e) || anotherEscapeOwnerIsOpen()) return 'yield'
    return 'act'
  }, () => onBack(), { priority: ESCAPE_PRIORITY.composer - 1 })
  // "Run in terminal" from this session's code blocks answers here, not on the
  // page's bridge: the shell starts in the worker's own project and is bound to
  // the worker's slot and placement, never the Bot thread's.
  const queryClient = useQueryClient()
  const [actionError, setActionError] = useState('')
  const terminalRefs = useRunInTerminalRefs()
  // Ready only on the record a slots frame delivered (it carries the Bot's
  // root stamp and the project): a just-reopened session is listed first as an
  // optimistic row with no project, and a shell opened then would start in the
  // wrong directory.
  const listRestoring = useAppSelector(selectSlotListRestoring)
  const framed = slotsLoaded ? liveSlots.find(s => s.key === sessionKey) : undefined
  const cwdRef = useRef<string | undefined>(framed?.project || undefined)
  cwdRef.current = framed?.project || undefined
  const readyRef = useRef(!!framed)
  readyRef.current = !!framed
  const runsHere = useSlotRunsHere(slot ? sessionKey : null)
  const runsHereRef = useRef(runsHere)
  runsHereRef.current = runsHere
  const slotRef = useRef<string | null>(sessionKey)
  slotRef.current = sessionKey
  const terminalScope = useRunInTerminalBridge({
    queryClient, showActionError: setActionError, cwdRef, readyRef, runsHereRef, slotRef, ...terminalRefs,
  })
  // This pane is the focused one while the person works in it, so a page-wide
  // composer lookup (a portalled Quote action, a shortcut, the dictation key)
  // lands in this session and not the Bot thread. Any press or focus outside the
  // view clears it, read in the capture phase so that the pane's own React
  // capture handler (which also sees its portalled pickers) can claim it back
  // for the same event.
  const [paneFocused, setPaneFocused] = useState(false)
  useEffect(() => {
    const release = (e: Event) => {
      if (!(e.target instanceof Node) || !viewRef.current?.contains(e.target)) setPaneFocused(false)
    }
    document.addEventListener('focusin', release, true)
    document.addEventListener('mousedown', release, true)
    return () => {
      document.removeEventListener('focusin', release, true)
      document.removeEventListener('mousedown', release, true)
    }
  }, [])
  const focusChangeRef = useRef(onPaneFocusChange)
  focusChangeRef.current = onPaneFocusChange
  // A hidden panel can keep focus inside it (the keyboard shortcut hides it
  // without moving focus), so the claim also drops while the panel is hidden.
  const claimsKeys = paneFocused && !panelHidden
  useEffect(() => { focusChangeRef.current?.(claimsKeys) }, [claimsKeys])
  useEffect(() => () => focusChangeRef.current?.(false), [])
  // A turn an app woke the Bot in: the session is the app's, read here only.
  // Kept once seen: between the live row leaving and the list's re-read naming
  // the ended turn, neither says it, and the view must not offer a reopen.
  const wokenSeen = useRef('')
  const wokenBy = worker?.woken_by || (isWakeKey(sessionKey) ? WAKE_APP_UNKNOWN : '') || wokenSeen.current
  wokenSeen.current = wokenBy
  let body: ReactNode
  if (wokenBy) {
    body = <BotWakeView sessionKey={sessionKey} app={wokenBy} bot={mateName} running={worker ? worker.status !== 'closed' : !!slot?.running} approval={slot?.pending_approval ? slot.pending_approval_info ?? null : null} reply={worker?.summary || ''} result={worker?.wake_result || ''} />
  } else if (remote) {
    body = <p className="m-0 p-4 text-[13px] text-muted" data-testid="bot-session-remote">{t('pages.membersPage.sessions_panel_remote', { crew: remote })}</p>
  } else if (slot) {
    body = (
      <RunInTerminalScope.Provider value={terminalScope}>
        <ChatPane slotKey={sessionKey} frameless focused={claimsKeys || undefined} pushToTalk={claimsKeys}
          historyKnown={slot.messages > 0}
          onOpenCapabilities={onOpenCapabilities}
          onFocus={() => setPaneFocused(true)} />
      </RunInTerminalScope.Provider>
    )
  } else if (!slotsLoaded || listRestoring) {
    body = <p className="m-0 p-4 text-[13px] text-muted">{t('pages.membersPage.recap_loading')}</p>
  } else {
    body = (
      <div className="p-4 flex flex-col items-start gap-2" data-testid="bot-session-closed">
        <p className="m-0 text-[13px] text-muted">{t('pages.membersPage.sessions_panel_closed')}</p>
        {/* aria-disabled, not disabled: focus stays on the button while it works. */}
        <button type="button" onClick={() => { void reopen() }} aria-disabled={reopening || undefined} aria-busy={reopening || undefined}
          data-testid="bot-session-reopen"
          className="min-h-9 inline-flex items-center rounded-lg border border-border bg-bg-elevated px-3 py-1.5 text-[12.5px] font-medium text-text hover:bg-bg-hover cursor-pointer aria-disabled:opacity-60 aria-disabled:cursor-default">
          {t('pages.membersPage.sessions_panel_reopen')}
        </button>
        {/* No hand-off: the Members page holds unsaved Profile, schedule and crew-editor drafts. */}
        {reopenFailed && <ErrorNotice variant="inline" message={t('commandCenter.worker_reopen_failed')} />}
      </div>
    )
  }
  return (
    <div ref={viewRef} role="group" aria-label={title} className="h-full min-h-0 flex flex-col" data-testid="bot-session-view">
      {/* Two rows, so a narrow panel or a long translation never squeezes the
          title out: the controls on top (they wrap when they must), the
          session's status and title under them. */}
      <div className="shrink-0 flex flex-col gap-1 px-3 py-2 border-b border-border">
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
          <button type="button" onClick={onBack} data-testid="bot-session-back"
            className="inline-flex items-center gap-0.5 rounded-md px-1.5 py-1 text-[12.5px] text-muted hover:text-text hover:bg-bg-hover cursor-pointer">
            <ChevronLeft size={14} aria-hidden="true" />
            {t('pages.membersPage.profile_sessions_tab')}
          </button>
          <span className="flex-1" aria-hidden="true" />
          {!wokenBy && <button type="button" onClick={() => setRecapOpen(o => !o)} aria-expanded={recapOpen} data-testid="bot-session-recap-toggle"
            className="inline-flex items-center gap-0.5 rounded-md px-1.5 py-1 text-[12px] text-muted hover:text-text hover:bg-bg-hover cursor-pointer">
            {t('pages.membersPage.sessions_panel_recap')}
            <ChevronDown size={13} className={`transition-transform ${recapOpen ? 'rotate-180' : ''}`} aria-hidden="true" />
          </button>}
          {/* A link, not a button: it leaves for the chat page, and the guarded
              handler asks about unsaved drafts first. */}
          {!remote && !wokenBy && (
            <a href={`/chat?sid=${encodeURIComponent(sessionKey)}`} data-testid="bot-session-open-in-chat"
              onClick={(e) => { if (e.metaKey || e.ctrlKey || e.shiftKey || e.button !== 0) return; e.preventDefault(); onOpenInChat(sessionKey) }}
              className="inline-flex items-center gap-1 px-1 py-1 text-[12px] text-muted hover:text-text hover:underline">
              {t('pages.membersPage.sessions_panel_open_in_chat')}
              <ExternalLink size={12} aria-hidden="true" />
            </a>
          )}
        </div>
        <div className="flex items-center gap-2 px-1.5 min-w-0">
          {group && <span className={`shrink-0 inline-block h-2 w-2 rounded-full bg-current ${resultTone || CREW_GROUP_TONE[group]}`} aria-hidden="true" />}
          <span className="flex-1 min-w-0 truncate text-[13px] font-semibold" data-testid="bot-session-title">{title}</span>
        </div>
      </div>
      {/* No hand-off: the Members page holds unsaved Profile, schedule and crew-editor drafts. */}
      {listFailed && <div className="shrink-0 px-3 pt-2"><ErrorNotice variant="inline" message={t('pages.membersPage.sessions_read_failed')} /></div>}
      {actionError && <div className="shrink-0 px-3 pt-2"><ErrorNotice variant="inline" message={actionError} onDismiss={() => setActionError('')} /></div>}
      {recapOpen && !wokenBy && (
        <div className="shrink-0 max-h-[40%] overflow-y-auto px-3.5 py-2.5 border-b border-border">
          <MateSessionRecap root={root} worker={sessionKey} rowTitle={title} />
        </div>
      )}
      <div className="flex-1 min-h-0 flex flex-col">{body}</div>
    </div>
  )
}

/** A turn an app woke the Bot in, read-only: the session belongs to the app, which
 *  reads its reply, so the owner gets no composer, reopen or chat page for it. While
 *  it runs the view says what it does; once it ends, the start of its reply. */
function BotWakeView({ sessionKey, app, bot, running, approval, reply, result }: {
  sessionKey: string
  app: string
  /** The Bot's display name. */
  bot: string
  running: boolean
  /** The tool call the turn waits on the owner for, or null. */
  approval: PendingApproval | null
  reply: string
  /** An ended turn's result (`wake_result`): anything but `completed` is said. */
  result: string
}) {
  const { t } = useTranslation()
  const activity = useSlotActivity(running ? sessionKey : '', { running })
  const now = activity.kind === 'tool' && activity.text ? activity.text : t('pages.membersPage.pill_app_turn', { app })
  return (
    <CuedScrollBox className="p-4 [&>div]:flex [&>div]:flex-col [&>div]:gap-3" testId="bot-session-wake" label={t('pages.membersPage.sessions_panel_wake_reply')}>
      {/* While an approval is open its card says what the owner can do. */}
      {!(running && approval) && <p className="m-0 text-[13px] text-muted" data-testid="bot-session-wake-note">{t('pages.membersPage.sessions_panel_wake_note', { app, name: bot })}</p>}
      {/* No hand-off: the Members page holds unsaved Profile, schedule and crew-editor drafts. */}
      {!running && (result === 'failed' || result === 'incomplete') && (
        <div data-testid="bot-session-wake-result"><ErrorNotice variant="inline" message={t(WAKE_RESULT_KEY[result])} /></div>
      )}
      {!running && result === 'cancelled' && (
        <p className="m-0 text-[13px] text-muted" data-testid="bot-session-wake-result">{t(WAKE_RESULT_KEY[result])}</p>
      )}
      {running && approval ? (
        <WakeApproval key={approval.request_id + (approval.request_mid || '')} sessionKey={sessionKey} app={app} approval={approval} />
      ) : running ? (
        <p className="m-0 text-[13px] text-text" data-testid="bot-session-wake-now">{now}</p>
      ) : reply ? (
        <div className="flex flex-col gap-1">
          <span className="text-[11px] font-semibold uppercase tracking-[1px] text-muted">{t('pages.membersPage.sessions_panel_wake_reply')}</span>
          <p className="m-0 text-[13px] text-text whitespace-pre-wrap break-words" data-testid="bot-session-wake-reply">{reply}</p>
        </div>
      ) : result !== 'completed' ? null : (
        <p className="m-0 text-[13px] text-muted" data-testid="bot-session-wake-no-reply">{t('pages.membersPage.sessions_panel_wake_no_reply')}</p>
      )}
    </CuedScrollBox>
  )
}

/** The tool call a wake turn waits on, with the owner's Approve and Reject: the
 *  same per-slot decision a chat's own approval card sends (`api.decideApproval`). */
function WakeApproval({ sessionKey, app, approval }: { sessionKey: string; app: string; approval: PendingApproval }) {
  const { t } = useTranslation()
  const [busy, setBusy] = useState(false)
  const [failed, setFailed] = useState(false)
  const [settled, setSettled] = useState(false)
  const target = approval.origin === 'coordinator'
    ? coordinatorTarget(approval.request_id, sessionKey, approval.request_instance)
    : nativeTarget(approval.request_id, sessionKey, approval.request_mid)
  // A deny-rule override takes decisions of its own, which only the chat's own
  // card sends, and an app's turn is not offered one: Reject alone, and why.
  const approvable = approval.deny_override !== '1'
  // An irreversible cloud command warns first and its approve reads Allow once.
  const softConfirm = !!approval.soft_confirm
  const decide = async (action: 'approve' | 'reject_once') => {
    if (busy || settled || !target) return
    setBusy(true)
    setFailed(false)
    try { await api.decideApproval(asNamed(target, approval.session_allow), action) } catch (err) {
      if (isTerminalApprovalRefusal(err)) setSettled(true)
      else setFailed(true)
    }
    setBusy(false)
  }
  return (
    <div className="flex flex-col gap-2 rounded-lg border border-warn p-3" data-testid="bot-session-wake-approval">
      <p className="m-0 text-[13px] font-semibold">{t(CREW_GROUP_LABEL_KEY.approval)}</p>
      <p className="m-0 text-[12px] break-words">
        <span className="font-semibold">{approval.tool}</span>
        {approval.tool_purpose ? <span className="text-muted"> · {approval.tool_purpose}</span> : null}
      </p>
      {approval.tool_input && (
        <CuedScrollBox className="max-h-[160px] [&>div]:my-0" testId="approval-input" label={t('components.crewMode.approval_input_label')}>
          <pre className={`m-0 px-2 py-2 rounded-md border border-border bg-bg-elevated text-[12px] leading-5 font-mono whitespace-pre-wrap ${COMMAND_WRAP}`}><ApprovalInputText text={approval.tool_input} /></pre>
        </CuedScrollBox>
      )}
      {softConfirm && <SoftConfirmWarning why={approval.soft_confirm_why} sessionAllow={approval.session_allow} />}
      <SafetyFlagLine flagged={approval.safety_flagged} />
      {!approvable && <p className="m-0 text-[12px] text-muted" data-testid="bot-session-wake-blocked">{t('pages.membersPage.sessions_panel_wake_blocked', { app })}</p>}
      {/* No hand-off: the Members page holds unsaved Profile, schedule and crew-editor drafts. */}
      <StatusNotice tone="info" message={settled ? t('components.approvalCard.approval_no_longer_pending') : null} />
      {failed && <ErrorNotice variant="inline" message={t('components.approvalCard.decision_failed')} />}
      {!settled && <div className="flex flex-wrap gap-2">
        {approvable && (
          <Btn primary={!softConfirm} className="min-h-11" disabled={busy || !target} onClick={() => { void decide('approve') }} data-testid="bot-session-wake-approve">
            {softConfirm && <CheckCircle size={12} className="shrink-0" />}
            {softConfirm || approval.session_allow ? allowLabel(approval.session_allow) : t('components.crewMode.approval_approve')}
          </Btn>
        )}
        {/* Reject answers this one call: a batch's rejection would refuse the calls
            after it unasked, which this card never showed. */}
        <Btn className="min-h-11" disabled={busy || !target} onClick={() => { void decide('reject_once') }} data-testid="bot-session-wake-reject">
          {t('components.crewMode.approval_reject')}
        </Btn>
      </div>}
    </div>
  )
}
