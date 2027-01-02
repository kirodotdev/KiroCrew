/** The chat state's shape: `ChatState`, the entity types it is built from, the
 *  initial value, and the one persisted key family it seeds from
 *  (`mc-activity-open:<slot>`). */
import type { DraftAnswers } from '../../utils/questionAnswers'
import { safeGetItem, safeSetItem } from '../../utils/safeStorage'
import type { PhaseDetail, ToolPhaseDetail } from '../../utils/toolStatusLabel'
import type { ChatMessage, SessionInfo, SubagentActivity, ToolActivity } from '../../types'
import type { SubagentQueuedReason } from '../../pages/chat/subagentQueuedReason'
import type { McpAppRenderPayload } from '../../lib/mcpAppSrcdoc'
import type { AutomationRecord } from '../../monitoring/automation'
import type { ErrorReport } from '../../utils/errorReport'
import type { AgentSwitchNotice } from '../../utils/agentSwitchFeedback'
import type { HistoryDeleteRefusal } from '../../utils/historyDeleteRefusal'
import type { ParkedThinking } from './thinking'
import type { PasteBlock } from '../../utils/pasteTokens'
import type { QuestionCardBrief, QuestionOptionBrief, QuestionRecommendation } from '../../types/questionBrief'

/** What the transcript's card of a run that drove a window needs once the run has left the
 *  sub-agents list (`drivenRuns`). */
type DrivenRun = Pick<SubagentActivity, 'id' | 'label' | 'task' | 'agent' | 'childSession'> & Required<Pick<SubagentActivity, 'computerUse'>>

/** Per-slot activity-panel open/closed state, persisted to localStorage so the
 *  panel's open/closed choice survives a full page reload — keeping it
 *  consistent with the tab strip, which already persists per-slot
 *  (mc-panel-tabs:<slot>).
 *  Mirrors the dashboardSlice pattern: seed initialState.slotActivity from this
 *  map, write on every activityOpen change. */
const ACTIVITY_OPEN_PREFIX = 'mc-activity-open:'          // one key per slot
/** Read every persisted per-slot activityOpen flag (mc-activity-open:<slot>). */
const loadActivityOpenMap = (): Record<string, boolean> => {
  const out: Record<string, boolean> = {}
  try {
    if (typeof localStorage === 'undefined') return out
    for (let i = 0; i < localStorage.length; i++) {
      const k = localStorage.key(i)
      if (!k || !k.startsWith(ACTIVITY_OPEN_PREFIX)) continue
      const slot = k.slice(ACTIVITY_OPEN_PREFIX.length)
      if (slot) out[slot] = localStorage.getItem(k) === 'true'
    }
  } catch { /* enumerating storage can throw in locked-down envs */ }
  return out
}
export const persistActivityOpen = (slot: string | null, open: boolean): void => {
  if (!slot) return
  safeSetItem(ACTIVITY_OPEN_PREFIX + slot, String(open))
}
/** Whether `slot` has a saved panel open/closed choice: the panel was opened or
 *  closed in that chat at least once. */
export const hasSavedActivityOpen = (slot: string): boolean => safeGetItem(ACTIVITY_OPEN_PREFIX + slot) !== null
/** The page draws its phone form: `data-layout-form`, which `useIsMobile` keeps
 *  on <html>. An embed frame is never in it. */
const phoneForm = (): boolean => typeof document !== 'undefined' && document.documentElement.dataset.layoutForm === 'phone'
/** The panel state a chat is entered with: its own saved choice (closed when it
 *  has none), or open while Keep side panel open is on and the entry CHANGES the
 *  chat. Re-entering the chat already shown (a return to the chat page, a switch
 *  that fell back to it) keeps that state, so a panel the user closed stays
 *  closed until a chat switch. On a phone an entry that changes the chat lands
 *  on the chat: the panel is a sheet over it there, so an open sheet is a
 *  per-visit choice (as the Members page keeps its phone overlay), and a chat
 *  left with its sheet up does not come back covered. A press that opens the
 *  panel after the switch still opens it. */
export const entryActivityOpen = (state: ChatState, changesChat: boolean, cached: { activityOpen?: boolean } | undefined): boolean =>
  (state.sidePanelAlwaysOpen && changesChat) || (!(changesChat && phoneForm()) && (cached?.activityOpen ?? false))
/** Put every chat's panel back on its own saved choice. Keep side panel open
 *  saves no choice, but a chat entered while it was on holds `true` in its
 *  in-memory bucket, and would reopen with it until the next reload. */
export function restoreSavedActivityOpen(state: ChatState): void {
  const saved = loadActivityOpenMap()
  for (const [slot, bucket] of Object.entries(state.slotActivity)) bucket.activityOpen = saved[slot] ?? false
  if (state.activeSlot) state.activityOpen = saved[state.activeSlot] ?? false
}
/** Seed the per-slot activity buckets from the persisted open map so the first
 *  switchSlot on cold load restores each chat's panel open/closed state (the
 *  bucket's toolLog/subagents are runtime-only and start empty). */
const seedSlotActivity = (): ChatState['slotActivity'] =>
  Object.fromEntries(
    Object.entries(loadActivityOpenMap()).map(([k, open]) => [k, { toolLog: [], subagents: {}, activityOpen: open }]),
  )

export type SlotState = 'idle' | 'streaming' | 'tool_running' | 'stopping' | 'compacting'
export type EndedTurn = { gen: string; turn: number }
/** One prompt this tab submitted: the bubble text, the send's own id and the
 *  paste blocks its tokens name. */
export type SendAttempt = { text: string; sendId: string; pastes?: PasteBlock[] }
/** Retention bound for `ChatState.sendAttempts`, per slot. */
export const SEND_ATTEMPTS_PER_SLOT_MAX = 50

/** Live progress entry for a dynamic-workflow run. Folded from workflow_run_event
 *  WS messages so the chat can show status while a run executes. */
export interface WorkflowRunProgress {
  run_id: string
  name: string
  phase: string
  lastLog: string
  status: 'running' | 'finished' | 'failed' | 'cancelled'
  error?: string
  sessionKey?: string
}

export interface SideMessage {
  role: 'user' | 'assistant'
  content: string
  ts: string
  run_id?: string
  /** The gateway's id for the stored row, from the frame's `message_id` or the
   *  restore read. A streaming answer has none until its final frame lands. */
  id?: string
  is_error?: boolean
  /** Injected into a turn that was already running, not asked from idle. */
  steer?: boolean
  /** A finished answer's blocked-link records, raw from its final frame or the
   *  restore read (`link_blocks`): the links its bubble draws as a Blocked link
   *  card. Validated where they are drawn. */
  link_blocks?: unknown
  /** A stored answer's credential records, raw from its final frame or the read
   *  (`redactions`): what its lock tags draw from. Validated where they are drawn. */
  redactions?: unknown
  /** Shown before the server confirmed it, so it can be found again by identity.
   *  Position is not usable: an in-flight turn's frames interleave, and both the
   *  reconcile and the rollback used to guess this row was simply the last one. */
  optimistic?: boolean
  /** The run the gateway started for this optimistic question, from its send
   *  receipt. The row stays optimistic until its user frame or a read settles it. */
  acceptedRunId?: string
}

/** One side question held behind an in-flight side turn. */
export interface SideQueueEntry {
  id: string
  content: string
  ts: string
  /** Set when this card is a steer the backend could not confirm and requeued.
   *  The card's id is brand new, so this is the only handle the submitting client
   *  has to recognise its own question — the broadcast content is redacted. */
  steerId?: string
  /** This client typed the content, so it is unredacted. A scrubbed broadcast edit cannot
   *  overwrite it — see the edit branch of `sseSideQueue`. */
  raw?: boolean
  /** Pushed to the head of the queue (a `front` frame). A restore keeps such an entry
   *  ahead of the read's older entries, because the gateway runs it first. */
  front?: boolean
}

/** A notice that describes a STANDING state; `restoredDraft` marks the variant
 *  that says "your text is back in the composer" -- only that one is retired
 *  when the draft is emptied. */
export interface SideStandingNotice { text: string; restoredDraft: boolean }
export interface SideSendStatus { error?: string; notice?: SideStandingNotice }

export interface SideState {
  messages: SideMessage[]
  lastRunId?: string
  pending?: boolean
  streaming?: boolean
  /** Questions queued behind the running turn, oldest first. */
  queue?: SideQueueEntry[]
  /** Text a cancel released, waiting for the panel to put it in the composer.
   *  Set by whichever convergence path lands first; cleared once consumed, so a
   *  lost HTTP response cannot mean lost text and neither path double-applies. */
  releasedText?: string
  /** The last send's outcome that the panel must still show for this slot: a
   *  framed failure line and/or a standing "delivery unconfirmed" notice. Kept
   *  in the store beside `releasedText` rather than in the panel, so it lives
   *  and dies with the text it explains -- a hand-back that survives a slot
   *  switch or an unmount reappears WITH its "check the transcript before
   *  resending" warning, and slot A's status never shows while slot B is
   *  displayed. Cleared by the next submit to this slot. */
  sendStatus?: SideSendStatus
  /** Queue ids that have reached a TERMINAL state (drained or cancelled).
   *  A submit's HTTP callback can run after the frame that removed its entry,
   *  and re-pushing then shows a card the server no longer has — one that 404s
   *  on cancel. The server cannot rule this out for us: its `still_queued`
   *  answer is already stale by the time the callback runs. Bounded, because
   *  only the recent past can still be raced. */
  removedQueueIds?: string[]
  /** The latest text of queued entries another tab edited while this tab's restore
   *  read was in flight, for entries this tab had no card for. The read can have
   *  been answered before the edit, so its copy of the entry is the old text; the
   *  restore puts this text on it instead, unless the read's copy carries a
   *  `rev` at least as new as the one the edit's frame carried. Bounded like
   *  `removedQueueIds`. */
  editedBeforeRestore?: { id: string; content: string; rev?: number }[]
  openedAtTurnCount: number
  createdAt: string
  /** The banner counts the parent turns newer than `createdAt` instead of
   *  comparing with `openedAtTurnCount`, because the count this tab held when the
   *  conversation began is no baseline: the conversation was restored, its
   *  first row landed in an empty state made earlier, or it began while this tab
   *  was showing another slot or still loading this one. Counted at render: the
   *  parent transcript can load later. */
  countsTurnsSinceCreated?: boolean
  /** The answer of this run streamed before this tab joined it, so its deltas
   *  begin part-way through. They are held back until the run's final frame,
   *  which carries the whole text. Set by `sideRestore`. */
  awaitingFinalRunId?: string
}

/**
 * One agent-authored follow-up suggestion.
 *
 * `prompt` is the expanded, self-contained handoff instruction — it is what
 * gets pre-filled into a composer; `title`/`description` are display only.
 * `branch` is an optional git branch name for the worktree route; when absent
 * the card derives one from the title. Server-side, every string here has
 * already been length-capped, sanitized, and credential/URL-redacted
 * (`SUGGEST_FOLLOWUP_SCHEMA` + `_redact_followup_item`), and `branch` is
 * regex-gated — but it is still LLM-authored text, so render it as text and
 * never as markup.
 */
export interface FollowupItem {
  title: string
  description: string
  prompt: string
  branch?: string
}

/** A slot's live status line, keyed by `kind`: a `tool` phase carries the
 *  agent-written `purpose` (plus the `toolCallId` it describes, so a refinement
 *  of the SAME call merges into it); a fixed phase carries no copy, and a
 *  server-supplied status carries its `label`. Purpose and label are separate
 *  fields so a reader cannot paint one for the other; `toolStatusLabel`
 *  resolves any of them into the string a row shows. */
export type SlotStatusDetail = (ToolPhaseDetail & { toolCallId?: string }) | PhaseDetail

export interface QuestionNotice {
  message: string
  kind: 'restored' | 'release_failed'
}

export interface ChatState {
  recoveryRevision?: number
  lastRecoveryRequestId?: string
  activeSlot: string | null
  /** Count of moves of `activeSlot` to a different session, bumped by
   *  `enterActiveSlot`. A request that may take the view when it settles
   *  (a fork) compares it with the count at its start: equal `activeSlot`
   *  alone cannot tell "never moved" from "moved away and came back". */
  activeSlotMoves?: number
  /** Moves the chat page made on its own (`dropActiveSlot` and its
   *  `automatic` auto-select). Kept apart from `activeSlotMoves`, which then
   *  counts only moves the user asked for. */
  activeSlotAutoMoves?: number
  /** Moves made by a create, fork or resume opening its session when it
   *  answered. Also kept apart from `activeSlotMoves`: such a move is a
   *  request the user made earlier, so it does not undo a later click. */
  activeSlotRequestMoves?: number
  /** Counts the opens the person asked for that no move count records when
   *  they start: a switch marked `pick` (see `SwitchSlotArg`), a session asked
   *  for by a link or from another window, the active one included; and a
   *  foreground create they started, whatever it settles to. The chat page's
   *  own create (`automatic`) does not count. `noLaterPick` reads it. */
  pickedOpens?: number
  /** Counts the creates, forks and resumes started in this window, so each
   *  request's origin (`captureForkOrigin`) records how many started before
   *  it. */
  requestSeq?: number
  /** Bumped when a resume or fork starts. Creates started with the same
   *  value are one burst of New clicks with no other request between them,
   *  and the first of them to open keeps the view. */
  requestBurst?: number
  /** The `requestSeq` origin of the newest request that has opened its
   *  session. A request whose origin is older does not take the view back
   *  from it (`forkMayOpen`): the click made later wins. */
  activatedRequestSeq?: number
  /** The resume that opened its session last, and the session that was
   *  active when it did, so a caller can tell whether its own resume took
   *  the view. `leaveSplit` marks a resume whose caller
   *  asked the chat page to leave Split View once it takes the view. */
  lastResumeActivation?: { requestId: string; replaced: string | null; leaveSplit?: boolean } | null
  /** The last session the user OPENED by a gesture, set when that open starts
   *  (`switchSlot.pending` for a switch marked `gesture`, which only
   *  user-initiated opens set; see `SwitchSlotArg`). `landed` turns true when
   *  its transcript load lands (`switchSlot.fulfilled`); a failed or
   *  superseded load never sets it. `seq` counts the opens, so opening the
   *  same session again is a new value. A restore or an automatic move never
   *  sets it. Read by `useAckCronNotesInView`: opening a cron run's chat is
   *  what marks its bell note read (#23564). */
  userOpen?: { key: string; seq: number; landed: boolean }
  /** The last open that asked for its own session tab (`opensTab` on a switch
   *  or a resume) and that request's id, set when the open takes the view. The
   *  chat page honours it only while "Open Sessions in Their Own Tab" is on
   *  (`useSessionTabs`). */
  lastOwnTabOpen?: { slot: string; requestId: string } | null
  /** Bumped when a slot switch asks the chat page to leave Split View. */
  leaveSplitSeq?: number
  /** Forks started in this window that will open their child when they
   *  succeed and `forkMayOpen` allows it. Creates are tracked by
   *  `foregroundCreateId`. While either is pending, the chat page does not
   *  auto-open another session after it lost its own. */
  pendingForkOpens?: number
  /** Sessions whose Fork chat request is in flight, so the sidebar row of each
   *  shows the fork as running until the request settles. */
  forkingSources?: string[]
  messages: ChatMessage[]
  /** Replacements for the current pane only. Slot caches keep the original rows. */
  crewItemsOverlay?: import('./crewApiItems').CrewItemsOverlay
  slotRunning: boolean
  slotStopping: boolean
  slotState: SlotState
  slotStatusDetail: Record<string, SlotStatusDetail>
  slotHasMore: boolean
  slotOldestIndex: number
  /** Slot the cursor above describes. A switch moves activeSlot first, so
   *  without this the cursor silently reads as the new chat's. */
  slotCursorKey: string | null
  /** requestId of the switchSlot fetch in flight, else null. While set, that
   *  switch owns the cursor: a background settle must not re-key it, and
   *  clearing the transcript must not install a cursor over it. */
  slotSwitchRequestId: string | null
  /** Slot the in-flight switch targets; it only installs a cursor for that one. */
  slotSwitchTarget: string | null
  /** requestId of the newest switchSlot request, written by every `pending`
   *  and, unlike `slotSwitchRequestId`, not cleared when that request
   *  settles. A settlement carrying a different requestId was superseded by a
   *  later switch, which owns the pane, so it applies nothing. Null after a
   *  hand-rolled `pending` that carries no requestId. */
  slotSwitchLatestRequestId: string | null
  /** Pre-switch selection, recorded by `switchSlot.pending` so `rejected` can
   *  restore it when the target turns out to be GONE (404). `pending` mutates
   *  four things atomically -- `activeSlot`, the outgoing slot's activity, its
   *  message page, and the MRU -- and the large majority of dispatch sites
   *  never `.unwrap()`, so the unwind must live here, where the pre-switch
   *  state is still in hand (#6309; caller-side compensation re-derived three
   *  distinct bugs on #6260). When the outgoing view is itself PROVISIONAL
   *  (its own switch never settled), `pending` keeps the previous settled
   *  origin instead of recording the half-loaded key, so a rapid A→B→C chain
   *  whose C fails falls back to A, not to a B that never finished loading.
   *  `cursor` is the outgoing slot's paging cursor when it described that slot
   *  at capture time, else null (no valid cursor existed, so a restore
   *  honestly leaves paging un-keyed rather than guessing); `olderError` rides
   *  along so the origin's top-of-transcript retry bar survives the round trip.
   *  MAINTENANCE: this snapshot is a manual enumeration of the live-pane
   *  fields. A new per-pane field must join BOTH halves of the pair -- capture
   *  here (or seed its per-slot map, as `slotRun` does) in `pending`, restore
   *  in `rejected` -- or it silently leaks across a failed switch. */
  slotSwitchOrigin: {
    key: string
    cursor: { hasMore: boolean; nextBefore: number; olderError: boolean } | null
    /** The active run mirror at capture time, restored verbatim. Kept CURRENT
     *  by the non-active run writers themselves (`syncOriginRun` at every
     *  `slotRun` state write), so a transition mid-flight lands in the
     *  snapshot as an event rather than being inferred afterwards -- inference
     *  by comparing `slotRun` cannot distinguish a same-value round trip (a
     *  queued turn completing writes idle over idle) from "never moved", and
     *  restoring the stale snapshot on that path resurrects a finished turn's
     *  busy composer. `running` is carried separately from `state`: a
     *  running-but-not-yet-streaming turn legitimately reads state 'idle'
     *  while running is true, so deriving one from the other drops it. */
    run: { state: SlotState; running: boolean; stopping: boolean }
    /** `sidePanelReopenSlot` before `enterActiveSlot` moved it to the target.
     *  The restore puts it back while the field still names the gone target.
     *  If the hold lifted during the read, a saved value naming the origin
     *  opens the origin's panel instead. A toggle or the setting turning off
     *  during the read clears it (see `toggleActivity` and
     *  `setSidePanelAlwaysOpen`). A hold that starts, or lifts and comes back,
     *  during the read is not covered (see `switchSlot.rejected`). */
    sidePanelReopenSlot: string | null
  } | null
  /** A user-facing switch gesture hit a session the server no longer has
   *  (#6372). ChatPage renders it through the pane-level ErrorNotice — the
   *  `errors-use-error-notice` surface — above the composer. Carries the
   *  NAME, not the sentence, so the copy re-resolves on locale switch; ''
   *  when the slot list no longer knew the title. The optional report keeps
   *  the API endpoint, status, and backend code available to Ask the agent
   *  while the displayed sentence stays localized. `closed` is a Back/Forward
   *  onto a session this tab saw closed (#14762). Cleared by the next
   *  announced (user-gesture) `switchSlot.pending` or the notice's dismiss;
   *  a programmatic switch leaves it. A `failed` record carries the `key` it
   *  is about: the pane shows it, with a Retry, only while that chat is the
   *  active one, and a load of that chat (`switchSlot` or `refreshSlot`)
   *  clears it. Its `reason` is the failure's own message (the host's `error`
   *  text, or the client's status line), shown under the sentence. */
  switchSlotGone: { name: string; kind: 'gone' | 'failed' | 'closed'; key?: string; reason?: string; report?: ErrorReport } | null
  /** The key whose last open failed transiently and stayed selected with an
   *  empty pane (`switchSlot.rejected`), until a load of it lands. Unlike
   *  `switchSlotGone` a notice dismiss does not clear it: the sidebar row reads
   *  it so a click on that open chat retries instead of toggling the panel. */
  slotOpenFailed: string | null
  loadingOlder: boolean
  /** Last older-history fetch was rejected; surfaced on the top-of-transcript bar. */
  slotOlderError: boolean
  lastChunkSeq: number | undefined
  /** The gateway process generation `lastChunkSeq` was numbered by (see
   *  chunk_generation server-side); a chunk or snapshot from a different
   *  generation replaces the floor instead of being ordered against it. */
  lastChunkGen: string | undefined
  _wsChunkedDuringFetch: boolean
  /** How many rows `messages` held when the active slot's switch fetch was
   *  dispatched (the cache `switchSlot.pending` restored, or none). Rows past
   *  it were appended LIVE while that fetch was in flight -- a send into the
   *  slot being opened -- and `switchSlot.fulfilled` keeps the user's own
   *  bubbles among them when the page it replaces the view with predates them.
   *  Transient like `_wsChunkedDuringFetch`; optional so a preloaded test state
   *  need not spell it. */
  _switchLiveFrom?: number
  /** Count of live frames reduced into the ACTIVE view (`applyActiveFrame`),
   *  for the life of this tab. A thunk that awaits across several requests
   *  samples it before and after, and declines to replace `messages` when it
   *  moved: that is the one exact test for "a live chunk or row landed while I
   *  was away", where any structural comparison of the array either misses an
   *  in-place chunk on a non-tail row or trips on an unrelated nested write. */
  liveFrameSeq: number
  /** Per slot, the dispatch order (`refreshSeq`) of the newest `refreshSlot`
   *  whose payload was applied. A refresh's payload describes the transcript as
   *  of its own reads, and a walking one reads for several round trips, so two
   *  overlapping refreshes can settle newest-first; the older one must then be
   *  dropped rather than restore what the newer one already replaced (a variant
   *  switch, a reconcile). Same rule `warmSlotCache` orders by with `warmSeq`. */
  refreshAppliedSeq: Record<string, number>
  /** How many `chat_message` frames were dropped as redeliveries (see
   *  `isRedeliveredMessage`), across every slot, for the life of this tab.
   *
   *  Diagnostic, not product state: nothing renders it. It exists because the
   *  dedup makes at-least-once delivery INVISIBLE — the duplicate bubbles were
   *  the only user-facing signal that something upstream re-emits frames after a
   *  restart, and that source is still unidentified. A non-zero count here is
   *  that signal, and it survives in a Redux state dump rather than in console
   *  scrollback. Steady state on a healthy gateway is 0. */
  _redeliveredFramesDropped: number
  history: SessionInfo[]
  historyHasMore: boolean
  historyOffset: number
  /** The last resume that did not land the user in a session they can use, or
   *  null. This is the ONE post-resolve check for every resume entry point
   *  (#5925): the predicates live in `resumeFromHistory`'s own cases, so a
   *  caller does not have to re-derive "did this resume actually work" to give
   *  feedback -- and the two command-palette providers, which are plain modules
   *  with no component of their own, get feedback they could not render
   *  themselves.
   *
   *  `reason` separates the two ways a resume disappoints, because they need
   *  different sentences: `surface` means it succeeded but landed on a surface
   *  the chat page cannot display, `failed` means it did not succeed at all
   *  (a rejected request, or a fulfilled payload that says `ok: false`). Before
   *  the `failed` half existed, the rarer path was the very dead click this
   *  field was added to kill.
   *
   *  Raw facts, not a sentence: the render site localizes the surface label
   *  from `key`, which only it knows how to read. Lifecycle matches the
   *  per-component notice #3640 shipped -- cleared on dismiss or on the next
   *  resume attempt. */
  unresumableResume: { key: string; title: string; surface: string; reason: 'surface' | 'failed' } | null
  /** requestId of the most recent `resumeFromHistory.pending`. Latest-click-
   *  wins for the notice above: rapid clicks each start a resume, and an
   *  EARLIER one resolving after a LATER one must not narrate a row the user
   *  has already moved past. Supersedes the sidebar's component-local
   *  sequence ref, which could only order ITS OWN clicks -- a palette resume
   *  racing a sidebar resume was unordered before. */
  lastResumeRequestId: string | null
  /** Every resume still on its way, by requestId: the history key it asked
   *  for and when it started. A second resume of a key with an entry younger
   *  than PENDING_OPEN_LEASE_MS is dropped (a double click on a slow resume),
   *  whichever resumes ran in between; an older entry is treated as hung and
   *  no longer blocks the row. The chat page counts a non-empty map like a
   *  pending create or fork. Ordering stays with `lastResumeRequestId`.
   *  `origin` is where the user stood at the last click that asked for this
   *  resume, re-taken when a repeat is dropped; the fulfilled reducer asks
   *  `forkMayOpen` against it. `opensTab` is that same click's tab ask, read
   *  by the fulfilled reducer in place of the first request's arg. `title` is
   *  what the clicked row called the chat: the pane is headed with it while the
   *  answer is out (`selectOpeningSession`). */
  pendingResumes?: Record<string, { key: string; title: string; startedAt: number; opensTab?: boolean; origin: { activeSlot: string | null; moves: number; autoMoves: number; requestMoves: number; seq: number; burst: number } }>
  /** A history delete the gateway REFUSED (409 with a `code`), sibling of
   *  `unresumableResume` above and rendered at the same site. The row is still
   *  in `history` -- nothing was deleted -- so without this the click looked
   *  dead: `api.deleteSession` throws on any non-2xx and nothing narrated it.
   *  Raw facts, not a sentence: the render site localizes from `code` (see
   *  utils/historyDeleteRefusal) while `report` keeps the API journal context
   *  for ErrorNotice's agent hand-off. Cleared on dismiss or on the next attempt. */
  undeletableHistory: HistoryDeleteRefusal | null
  pendingInput: string | null
  /** True when `pendingInput` was staged to be SENT (`stagePendingSend`), not
   *  just seeded. An in-window caller stages the text and then navigates to
   *  `/chat?autoSend=1`, but the router commits that navigation in a transition,
   *  so a mounted ChatPage sees the text a render before the query and would
   *  seed it instead. The flag carries the send with the text. Only app code can
   *  set it, so a URL alone still only seeds. */
  pendingInputSend: boolean
  /** Text staged from the Side Chat into the main composer, keyed by the slot
   *  it belongs to. Kept apart from `pendingInput` because it APPENDS to the
   *  live composer rather than replacing it, and keyed by `slot` because a Side
   *  Chat exists on more than one host (the dashboard ChatPage AND a Crew
   *  Member's ChatPane): each host consumes the hand-off ONLY when the staged
   *  slot matches the slot it is showing, so a member's hand-off can never land
   *  in the dashboard composer of another session. The consumer merges it
   *  against the live draft before seeding, so a hand-off never clobbers what
   *  the user is typing. */
  mainComposerAppend: { slot: string; text: string } | null
  /** Transient feedback for agent-rebind failures shared by the picker and
   *  global cycle shortcuts, and for a new chat that could not get its own
   *  session folder. The App shell owns rendering and expiry. */
  agentSwitchNotice: AgentSwitchNotice | null
  // True while a createSlot POST is in flight. Lets every New Chat entry
  // point show a pending state so the UI never looks dead on click.
  creatingSlot: boolean
  /** requestId of the most recent FOREGROUND create (one that will take focus)
   *  still in flight; null once it resolves. ChatPage snapshots the composer
   *  each time this changes, so a snapshot always belongs to one create. A
   *  background create never sets it. */
  foregroundCreateId: string | null
  /** When that create started, and where the user stood then (a resume's `origin`). */
  foregroundCreateOrigin?: NonNullable<ChatState['pendingResumes']>[string]['origin'] & { startedAt: number }
  /** The slot a foreground create ACTIVATED and that create's requestId,
   *  cleared when the next foreground create starts. ChatPage carries text
   *  typed during a create only on this activation, and only when the
   *  requestId matches its snapshot (see ChatPage's create-carry note). */
  lastCreatedActivation: {
    slot: string; requestId: string; seq?: number; burst?: number
    /** The session active when this create opened over it, or null. The
     *  session tab strip places the new session from this one, including
     *  after a new chat from another page, where no chat page saw the switch. */
    fromSlot?: string | null
  } | null
  slotContextPct: Record<string, number>
  // Real token counts behind the context ring (from the adapter usage_update),
  // keyed by slot. Used for the ring tooltip so "44%" shows its absolute
  // "used / window" tokens and can't be misread (e.g. 44% of 200k, not 1M).
  /** Per-slot absolute context token counts from the adapter's usage_update, so
   *  the ring tooltip can show "used / window" rather than a bare percentage.
   *  `used` is OPTIONAL: a reading seeded from a cold session's stored snapshot
   *  knows the window but not a measured used-count, and both consumers render
   *  an absent `used` as an approximation (a `~` prefix, derived from pct)
   *  rather than asserting a precise figure. */
  slotContextTokens: Record<string, { used?: number; window?: number }>
  voicePlaying: boolean
  /** A speech request for the active slot is waiting for its first audio. */
  voicePreparing: boolean
  /** The listener paused the reading; the position is held until they resume or stop. */
  voicePaused: boolean
  voiceAudio: string | null  // base64 stitched MP3 for replay
  subagents: Record<string, SubagentActivity>
  /** Aggregate "waiting to start" count per slot — agents accepted but queued
   *  behind the concurrency cap / stagger gate (no individual card yet). Keyed
   *  by slot name so it survives active-slot switches without the subagents
   *  map's active/non-active split. Populated by `subagent_queued` WS events. */
  subagentQueued: Record<string, number>
  /** Why the slot's queued agents wait, from the same `subagent_queued` event:
   *  the gate's `reason` kind plus the memory figures for the memory kinds.
   *  Absent for a slot exactly when the gateway sent a bare count (an older
   *  gateway, or nothing labelled), and the chips then keep their default
   *  "queued behind the concurrency limit" text. Cleared with the count. */
  subagentQueuedReason: Record<string, SubagentQueuedReason>
  /** What the gateway's durable replay left out of a slot's finished runs, from
   *  `subagent_replay_truncated`: `n` runs past its row cap, and `atLeast` when
   *  the log's own retain limit makes `n` a floor. Absent when nothing was cut.
   *  Cleared on a new subscription and by "Dismiss done". */
  subagentReplayCut?: Record<string, { n: number; atLeast: boolean }>
  /** Per slot, the runs that drove a window and have left `subagents` ("Dismiss done",
   *  or a replay that no longer names them): what the transcript's ended card of each
   *  still says. No list of sub-agents reads it. Absent until the first one. */
  drivenRuns?: Record<string, Record<string, DrivenRun>>
  /** Ids of the cards held when a subagent replay began that the replay has
   *  not named yet. `subagentReplayDone` drops what is left. Null outside a
   *  replay. No surface reads it. */
  subagentReplayUnconfirmed?: Record<string, true> | null
  /** The authoritative automation record for each bare slot key.
   *
   * Structured monitors remain here after reaching a terminal outcome so the
   * dashboard can explain the stop and offer the explicit restart route.
   * Legacy goal loops keep their historical presence-means-active behavior.
   * Both REST snapshots and WS frames pass through the same pure normalizer
   * before reaching this collection, so the sidebar and detail surface cannot
   * disagree about transport fields or status. */
  automations: Record<string, AutomationRecord>
  /** Agent id the user picked from the chip — the Activity Subagents tab
   *  scrolls to, expands, and auto-loads this card (1-click transcript). */
  selectedSubagentId: string | null
  toolLog: ToolActivity[]
  /** Live dynamic-workflow runs keyed by run_id. Populated from
   *  `workflow_run_event` WS broadcasts; consumed by WorkflowProgressBar. */
  workflowRuns: Record<string, WorkflowRunProgress>
  activityOpen: boolean
  /** Keep side panel open (`dashboard.side_panel_always_open`), as the chat page
   *  dispatches it: off on a phone, where the panel covers the chat. While true,
   *  entering a chat opens its panel without saving that as the chat's choice
   *  (`mc-activity-open:<slot>`), so turning it off brings each choice back. */
  sidePanelAlwaysOpen: boolean
  /** The user's Keep side panel open setting as the full chat page last
   *  reported it, or null before its first report: the page reports it only
   *  once the dashboard config read has returned data, so a failed read
   *  reports nothing, like a pending one. It lives in the store, which
   *  outlives the chat page, because the setting turns on in Settings: a
   *  sibling route that unmounts the page. A page that mounts again reads the
   *  turn-on from this. A toggle of the panel before the first report sets it
   *  to true, so that report opens nothing: the user chose before the setting
   *  was known. */
  sidePanelAlwaysOpenSetting: boolean | null
  /** The chat whose panel opens when a phone or embed hold lifts
   *  (`sidePanelAlwaysOpen` off while the setting stays on), or null. The hold
   *  sets it to the chat whose open panel it closed. A chat change during the
   *  hold sets it to the chat entered, which the setting would have opened. A
   *  switch that falls back because the chat it entered is gone gives the
   *  origin its reopen back (see `slotSwitchOrigin` for the case it misses). So a trip through
   *  the hold does not close a panel the setting opened. A toggle of the panel
   *  and the setting itself turning off cancel the reopen, also the one a
   *  switch in flight saved to give back. */
  sidePanelReopenSlot: string | null
  activityTab: 'changes' | 'issues' | 'subagents' | 'workflows' | 'logs' | 'links' | 'side' | 'artifacts'
  /** Monotonic counter bumped ONLY by `openActivityToTab` — i.e. only when
   *  something deliberately asks for a view (a slash command, a sub-agent /
   *  workflow card, a keyboard shortcut). The side panel's tab strip owns which
   *  tab is focused and persists that per chat, so a consumer must distinguish a
   *  genuine request from `activityTab` merely taking a new VALUE: switching
   *  chats restores the incoming chat's cached tab (defaulting to Files), and
   *  treating that as a request would force-focus Files or the last requested
   *  view over the tab the user actually left the chat on. */
  activityTabRequest: number
  /** Pending "reveal in sidebar" request, or null. State, not a window event, on
   *  purpose: the sidebar is unmounted while the drawer is collapsed (and under
   *  preview expand mode / on mobile), and a one-shot CustomEvent dispatched before
   *  the listener mounts is silently dropped — there is no replay. Held here, the
   *  request survives until the sidebar consumes and clears it in an effect that
   *  also runs on mount (issue #912).
   *
   *  ONE field carrying its `kind`, not one field per kind. The two targets are
   *  addressed by different identities (a slot key vs a folder id), which argued for
   *  two fields — but both identities are a single string, so `target` needs no
   *  narrowing at its one read site, and the pair had a cost the single field does
   *  not: two pending requests could exist at once, and since the sidebar's two
   *  effects run in declaration order, an older request could execute last and
   *  cancel a newer one's retry loop. With one field there is only ever one pending
   *  reveal, so the ordering is a property of the state rather than something a
   *  cross-field nonce comparison has to restore.
   *
   *  `openFoldersOnly` marks a request the user did not ask for: the one a
   *  default-folder create or an opened fork raises so its new row is not left
   *  inside a collapsed folder. It opens the row's folder path, the same
   *  visibility a folder "+" create gives, and nothing else: no filter, search
   *  or hide is cleared, and there is no scroll or flash.
   *
   *  `folderId` is the folder the server filed the new row in, read from its
   *  create or fork response. The folder-path open uses it instead of the
   *  sidebar's row, because the row can be missing or stale when the request
   *  runs: a slots frame can predate the new key or still carry an older copy
   *  of the row. The sidebar keeps the request pending until the folder query
   *  lists that folder, and drops it once the query settles without it. */
  revealRequest: { kind: 'session' | 'folder'; target: string; nonce: number; openFoldersOnly?: boolean; folderId?: string } | null
  /** Never-reset counter feeding `revealRequest.nonce`, so revealing the same
   *  session (or folder) twice produces two distinct requests (a key-only request
   *  would make the second reveal indistinguishable from the first). Monotonic
   *  across clears. */
  revealNonce: number
  /** Tool call to highlight & auto-expand inline. Set by openActivityToTool;
   *  consumed (cleared) once the matching ToolCallLine has expanded itself. */
  focusToolCallId: string | null
  /** MCP Apps (SEP-1865) render payloads keyed by tool_call_id. Populated from
   *  `mcp_app_render` WS broadcasts; consumed by ToolCallLine → McpAppFrame.
   *  tool_call_ids are globally unique (ACP-issued), so a flat map is safe
   *  across slots. */
  mcpApps: Record<string, McpAppRenderPayload>
  slotActivity: Record<string, { toolLog: ToolActivity[]; subagents: Record<string, SubagentActivity>; activityTab?: 'changes' | 'issues' | 'subagents' | 'workflows' | 'logs' | 'links' | 'side' | 'artifacts'; activityOpen?: boolean }>
  slotSide: Record<string, SideState>
  slotSideClosed: Record<string, boolean>
  /** Slots whose side conversation this page has already settled against the
   *  gateway: restored from `GET .../side`, or closed here. Outlives `sideClose`
   *  on purpose, so a read still in flight when the user closed the panel cannot
   *  bring the closed conversation back. */
  slotSideRestored: Record<string, boolean>
  /** Slots whose restore read (`GET .../side`) is in flight. Only then does a
   *  queue edit for an entry this tab has no card for get kept
   *  (`SideState.editedBeforeRestore`). */
  slotSideReading?: Record<string, boolean>
  /** Slots whose side conversation another tab closed (`chat.side_closed` naming
   *  another tab) while this tab showed it or held one of its questions, so the
   *  panel says why it emptied. `sideClose` and a new conversation clear it, so
   *  this tab's own Refresh context shows nothing new. */
  slotSideClosedElsewhere?: Record<string, boolean>
  slotMessages: Record<string, ChatMessage[]>
  /** Fresh `has_more` for a BACKGROUND pane, written by every bounded warm.
   *  The pane's own query is staleTime:Infinity, so its has_more freezes at
   *  mount while a later warm can truncate the cache past the bound. */
  slotPaneHasMore: Record<string, boolean>
  /** Row count of a bounded pane hydrate, so the unbounded refetch a starting
   *  turn issues can supersede it and still keep the rows it never fetched.
   *  Absent once superseded, so the upgrade happens at most once per slot. */
  slotPaneBounded: Record<string, number>
  /** A BACKGROUND pane's own paging cursor: the `next_before` offset that
   *  addresses the rows just older than `slotMessages[slot][0]`. Present only
   *  while the pane's marker says more history exists and the writer knew the
   *  offset; `writeSlotPage` keeps it beside the array it describes. The active
   *  slot pages with `slotOldestIndex` instead. */
  slotPaneNextBefore?: Record<string, number>
  /** A background pane's older-page fetch in flight, and whether its last one
   *  failed. Per slot, so one pane's walk never blocks or reddens another's. */
  slotPaneLoadingOlder?: Record<string, boolean>
  slotPaneOlderError?: Record<string, boolean>
  /** The server's own message count for a slot, as of the last slot-detail fetch.
   *
   *  This exists to tell two indistinguishable populations apart at the warm
   *  merge. Both are rows this pane holds after the anchor that the fetched page
   *  omits, and neither position, `meta.mid`, `ts` nor the optimistic flag
   *  separates them:
   *
   *    - a row that arrived by live stream after the page was built -- the server
   *      HAS it, so its count did not fall, and the row must be kept;
   *    - a row another client rewound or regenerated away -- the server no longer
   *      has it, so its count FELL, and the row must not be put back on screen.
   *
   *  A fall in this count is therefore the truncation signal. It is retained per
   *  slot because a single response cannot show a delta, and it is written by
   *  every slot-detail reducer so the value a warm compares against is the last
   *  one actually observed rather than a stale figure from an earlier pane.
   *
   *  Residual, stated rather than implied: a rewind followed by enough new turns
   *  to restore the count before this pane is warmed again reads as unchanged, so
   *  that interleaving is not covered. Absent a retained count there is nothing
   *  to compare and the merge declines to discriminate, keeping the rescue. */
  slotServerTotal: Record<string, number>
  /** Dispatch order of the warm whose response set `slotServerTotal`. Present
   *  only when that count came from a warm carrying one, so an absent entry
   *  means the ordering is unknown and the merge must not act on it. */
  slotServerTotalSeq: Record<string, number>
  /** Reasoning blocks whose anchoring row is above the loaded window, per slot.
   *  Client-only, so this is their only copy until the anchor pages back in. */
  thinkingOrphans: Record<string, Array<ParkedThinking<ChatMessage>>>
  /** Prompts whose optimistic bubble this tab minted, per slot, oldest first
   *  (capped at `SEND_ATTEMPTS_PER_SLOT_MAX`). Client-only. ↑/↓ recall reads
   *  it so a prompt whose row later vanished from the transcript (a refresh
   *  that dropped the optimistic row, a send that never landed) can still be
   *  recalled; an attempt whose `sendId` is on a row is skipped there. */
  sendAttempts?: Record<string, SendAttempt[]>
  /** Path B: per-slot live stream state so a non-active pane shows its own
   *  streaming/tool/idle indicator (mirrors slotActivity for tool events).
   *  `tick` is the entry's receipt order: `state` is written only through
   *  `setRunState`, which bumps it, so a point-in-time snapshot that captured
   *  the tick at dispatch can tell, at fulfillment, whether an ordered writer ran
   *  in between -- the ordering token a plain `state` cannot carry, because an
   *  idle written by a `_done` frame is indistinguishable from an idle left by
   *  an earlier turn. Read by `warmSlotCache` (captured at dispatch) and its
   *  `fulfilled` reducer (compared before writing). Absent reads as 0. The
   *  tick counts OBSERVED transitions only -- live frames, settlements, and
   *  the hand-back of an active mirror that moved -- never a warm's own
   *  write: two warms for one slot resolve in any order, so a warm that
   *  consumed the tick would make a NEWER snapshot read as stale. Warm
   *  against warm is ordered by `runWarmSeq`, the `warmSeq` of the newest
   *  warm whose run-state verdict was applied; an older warm landing after
   *  it declines. `pendingTurn` is `pendingTurnSlot` for a slot that is not
   *  on screen: a local send still awaiting server confirmation. */
  slotRun: Record<string, { state: SlotState; lastChunkSeq?: number; lastChunkGen?: string; tick?: number; runWarmSeq?: number; pendingTurn?: true }>
  /** Path B: per-slot one-time hydration guard so the server history is
   *  prepended exactly once even if a WS frame seeds slotMessages first. */
  slotHydrated: Record<string, boolean>
  /** Terminal queue ids seen before a pane's first hydrate. Discarded when
   *  that hydrate consumes them; later history upgrades keep the live queue. */
  slotPaneRemovedQueueIds?: Record<string, string[]>
  slotLoading: boolean
  slotHistory: string[]
  /** Whether a non-empty slots frame has arrived. Distinguishes a reconnect's
   *  empty frame, which must not tear anything down, from a genuinely empty
   *  list, which must. */
  slotsSnapshotSeen: boolean
  /** Whether the current gateway slot list is explicitly partial. */
  slotListPartial: boolean
  /** Known omitted keys protected after the global partial hold clears. */
  slotListHeldKeys: string[]
  /** Hold every channel-origin key when channel session discovery is unavailable. */
  slotListHoldChannels: boolean
  stopPressedAt: Record<string, number | null>
  /** Per-slot count of turn STARTS this tab has seen: a non-steer user frame,
   *  an inject row (cron / continue / auto-nudge), a local send, the active
   *  slot's server snapshot flipping to running, and the FIRST busy frame
   *  (chunk / tool / compacting) after idle. That last one matters: a user
   *  row typed in another dashboard tab is not broadcast (state.py skips
   *  `role == "user"` unless a channel replays it), so a background pane can
   *  see a new turn only as its chunks — without counting them, a settlement
   *  about the previous turn would idle the new one unchallenged. A frame of
   *  a turn already counted does not bump (the slot is no longer idle).
   *  Captured before a `/stop` request and, by `ChatPane`, on every render in
   *  which the snapshot reports running, then checked by
   *  `settleStopNotRunning` and the background branch of
   *  `syncSlotRunningFromServer`, so an answer or snapshot that was true for
   *  THAT turn cannot idle a NEWER one (#9547, GPT rounds 2 and 7). */
  runEpoch: Record<string, number>
  /** `runEpoch` of the active slot at the moment it became active. Read by
   *  `enterActiveSlot` when the slot is left: a mirror whose state equals the
   *  keyed entry's AND whose epoch is unchanged observed nothing while active
   *  (a provisional switch in and out), so the hand-back must not consume the
   *  entry's receipt tick -- a warm dispatched before the switch is still the
   *  newest view. A same-value round trip (idle -> a turn ran -> idle) always
   *  counts a turn start, so the epoch tells it apart from "never moved". */
  activeRunEpochAtEntry: number
  /** Newest server turn this tab knows ended, per slot. The gateway generation
   *  makes the monotonic turn counter comparable across frames and history. */
  endedTurn: Record<string, EndedTurn>
  /** Pending ask_question cards keyed by slot. Keyed (rather than a single
   *  card) so concurrent ask_question calls from two slots cannot evict each
   *  other — the losing agent would block until its timeout. */
  pendingQuestions: Record<string, { slot: string; ask_id?: string; questions: Array<{ question: string; header?: string; options: Array<{ label: string; description?: string } & QuestionOptionBrief>; multiSelect?: boolean; choicesOnly?: boolean } & QuestionRecommendation>; brief?: QuestionCardBrief; serverCardId?: string; native?: boolean; draftActive?: boolean; draftAnswers?: DraftAnswers }>
  /** Per slot, by identity, the cards a newer card keeps off screen, with each one's
   *  draft (written by `setQuestionCard` and `noteDisplacedQuestion`). */
  displacedQuestions?: Record<string, Record<string, { draftAnswers?: DraftAnswers; ask?: true }>>
  questionRequestsInFlight: Record<string, true | 'composer' | 'queued'>
  /** Ask ids whose successful settlement must suppress draft recovery on every surface. */
  questionsSettled: Record<string, true>
  /** Restored-answer statuses and card-release failures kept outside transcript hydration. */
  restoredQuestionNotices: Record<string, QuestionNotice>
  // Agent-authored follow-up suggestions (suggest_followup MCP tool), rendered
  // as a card above the composer. Keyed BY SLOT: a single global card let a
  // suggestion arriving in session B silently evict session A's unacted-on card,
  // contradicting the documented per-session behaviour.
  //
  // `ts` is the broadcast timestamp, used to avoid clearing a card that arrived
  // while a slower action (worktree create) was still in flight.
  //
  // Ephemeral: this lives only in frontend state, so a full page reload drops it.
  // Deliberately NOT cleared by clearSlotState — a suggestion is not tied to an
  // in-flight turn, so tabbing away and back should still show it. Rendering is
  // gated on the active slot's own key, so a retained card can never surface
  // under the wrong session.
  followups: Record<string, { items: FollowupItem[]; ts: number }>
  // Post-titling "file this in <folder>?" offer, keyed by slot for the same
  // reason `followups` is: a card must never be evicted by, or surface under,
  // another session.
  //
  // Every string here is the user's own stored folder data — the backend model
  // call returns an INDEX into a folder list, never text — so nothing rendered
  // from this is model-generated (see chat_folder_suggest.py).
  //
  // Ephemeral like `followups`: frontend-only, dropped by a reload. The backend
  // offers at most one card per slot for the lifetime of that slot, so a
  // dismissed or lost card is never re-offered.
  //
  // `turns` counts the user sends that have happened since the card arrived, so
  // an unanswered card ages out instead of sitting above the composer for the
  // rest of the session (see FOLDER_SUGGESTION_MAX_TURNS). Ignoring a suggestion
  // IS an answer — the user who keeps typing has declined by conduct — and the
  // backend needs no telling because it never re-offers this slot anyway.
  // `applied`: the backend already filed the session (auto-apply), so the card
  // reports the move and offers an undo instead of asking.
  folderSuggestions: Record<string, { folderId: string; folderName: string; breadcrumb: string; ts: number; turns: number; applied?: boolean }>
  // The project-suggestion card per slot (`slot_project_suggestion`): the git
  // repository a new chat's first message named. Same lifecycle as
  // `folderSuggestions`: ephemeral, one per slot, aged by the user's sends.
  // `previous` is the birth project an applied card's Undo posts back.
  projectSuggestions: Record<string, { path: string; previous: string; ts: number; turns: number; applied?: boolean }>
  // The active slot, while it has a locally-started turn awaiting server
  // confirmation. While set, the slots-sync ignores a server running=false for
  // it (the snapshot may predate the send). Cleared on server confirmation or
  // turn end. Leaving the slot parks the mark on its `slotRun` entry
  // (`pendingTurn`) and entering it brings the mark back (`enterActiveSlot`),
  // so each slot keeps its own; `selectPendingTurn` reads either place.
  pendingTurnSlot: string | null
  // The last close the server refused, so the row that came back is explained.
  // Set by `deleteSlot` itself, so every close path (sidebar X, any session
  // menu, Cmd+W) reports it; the sidebar renders it. `historyWrite` is the
  // server's "still saving" refusal; anything else is a plain failed close.
  /** `title` is null for a found, untitled session; the notice localizes it at render. */
  closeRefused: { key: string; title: string | null; reason: 'historyWrite' | 'failed' } | null
}

export const initialState: ChatState = {
  activeSlot: null,
  activeSlotMoves: 0,
  activeSlotAutoMoves: 0,
  activeSlotRequestMoves: 0,
  pickedOpens: 0,
  requestSeq: 0,
  requestBurst: 0,
  activatedRequestSeq: 0,
  lastResumeActivation: null,
  messages: [],
  slotRunning: false,
  slotStopping: false,
  slotState: 'idle',
  slotStatusDetail: {},
  slotHasMore: false,
  slotOldestIndex: 0,
  slotCursorKey: null,
  slotSwitchRequestId: null,
  slotSwitchTarget: null,
  slotSwitchLatestRequestId: null,
  slotSwitchOrigin: null,
  switchSlotGone: null,
  slotOpenFailed: null,
  loadingOlder: false,
  slotOlderError: false,
  lastChunkSeq: undefined,
  lastChunkGen: undefined,
  _wsChunkedDuringFetch: false,
  liveFrameSeq: 0,
  refreshAppliedSeq: {},
  _redeliveredFramesDropped: 0,
  history: [],
  historyHasMore: false,
  historyOffset: 0,
  unresumableResume: null,
  lastResumeRequestId: null,
  pendingResumes: {},
  undeletableHistory: null,
  pendingInput: null,
  pendingInputSend: false,
  mainComposerAppend: null,
  agentSwitchNotice: null,
  creatingSlot: false,
  foregroundCreateId: null,
  pendingForkOpens: 0,
  forkingSources: [],
  lastCreatedActivation: null,
  slotContextPct: {},
  slotContextTokens: {},
  voicePlaying: false,
  voicePreparing: false,
  voicePaused: false,
  voiceAudio: null,
  subagents: {},
  subagentQueued: {},
  subagentQueuedReason: {},
  subagentReplayCut: {},
  subagentReplayUnconfirmed: null,
  automations: {},
  selectedSubagentId: null,
  toolLog: [],
  workflowRuns: {},
  activityOpen: false,
  sidePanelAlwaysOpen: false,
  sidePanelAlwaysOpenSetting: null,
  sidePanelReopenSlot: null,
  activityTab: 'changes' as const,
  activityTabRequest: 0,
  revealRequest: null,
  revealNonce: 0,
  focusToolCallId: null,
  mcpApps: {},
  slotActivity: seedSlotActivity(),
  slotMessages: {},
  slotPaneHasMore: {},
  slotPaneBounded: {},
  slotServerTotal: {},
  slotServerTotalSeq: {},
  thinkingOrphans: {},
  slotRun: {},
  slotHydrated: {},
  slotLoading: false,
  slotSide: {},
  slotSideClosed: {},
  slotSideRestored: {},
  slotHistory: [],
  slotsSnapshotSeen: false,
  slotListPartial: false,
  slotListHeldKeys: [],
  slotListHoldChannels: false,
  pendingQuestions: {},
  questionRequestsInFlight: {},
  questionsSettled: {},
  restoredQuestionNotices: {},
  followups: {},
  folderSuggestions: {},
  projectSuggestions: {},
  stopPressedAt: {},
  runEpoch: {},
  activeRunEpochAtEntry: 0,
  endedTurn: {},
  pendingTurnSlot: null,
  closeRefused: null,
}
