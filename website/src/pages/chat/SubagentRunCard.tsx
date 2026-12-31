/**
 * SubagentRunCard — a persistent, clickable inline card rendered in the chat
 * message flow for a `spawn_run` tool call. Mirrors WorkflowRunCard: the
 * transient SubagentProgressBar above the composer drops as soon as a wave
 * ends (and only ever covers the slot you are viewing), so nothing in
 * scrollback records that a wave was launched. This card stays anchored to the
 * invocation that launched it.
 *
 * It subscribes to the same Redux slice the chip uses (`chat.subagents` /
 * `chat.subagentQueued`, folded from `subagent_spawn`/`tool`/`done`/`queued` WS
 * frames) for live per-agent status, and counts QUEUED agents explicitly — a
 * wave sitting behind the concurrency cap has no per-agent entry yet, which is
 * exactly the window in which the UI would otherwise look empty. Clicking opens
 * the Subagents side panel.
 */
import { memo } from 'react'
import { shallowEqual } from 'react-redux'
import { Bot, Loader2, CheckCircle2, AlertCircle, Ban, CircleStop, Clock, Hand } from 'lucide-react'
import { SidePanelGlyph } from '../../components/SidePanelGlyph'
import { useAppSelector, useAppDispatch, type RootState } from '../../store'
import { openActivityToTab, selectSubagent, switchSlot, isActiveSubagent, isAwaitingSpawnApproval, isSpawnApprovalGone, isSpawnApprovalRetired } from '../../store/chatSlice'
import { sanitizeLlmOutput } from '../../utils/sanitize'
import type { ChatMessage, SubagentActivity } from '../../types'
import { SPAWN_LAUNCH_MARKER } from './types'
import { neverStartedKind, queuedWaitText } from './subagentQueuedReason'

import { i18nT } from '../../i18n/t'
import { useLanguageGeneration } from '../../i18n/useLanguageGeneration'
import ErrorNotice from '../../components/ErrorNotice'
/** The `spawn_run` tool result opens with "Spawned N subagent(s)." followed by
 *  one indented "  <id> (<agent>): <task>" line per accepted agent (see the
 *  spawn_run handler in mcp_core.py). Matching the header identifies the call
 *  as a launch; the per-agent lines carry the ids. Both live in the persisted
 *  `meta.output`, so historical messages render the card too. */
/** `spawn_run` prints one header per group: `Spawned N subagent(s).` for the
 *  members that started and `Queued N subagent(s).` for the members the gate
 *  deferred (memory floor, critical posture, paused cap). Both end in the same
 *  `subagent(s).` marker and both are followed by `  <id> (<agent>): <task>`
 *  lines, so a queued-only wave is a launch too — without this it rendered no
 *  card at all, which is the wave whose waiting the card exists to show. */
const SPAWN_HEADER_RE = /^(?:Spawned|Queued) (\d+) subagent\(s\)\./gm
/** Agent ids are hex digests from SubagentManager; the agent name is optional
 *  (spawn_run omits the parenthetical when no agent was pinned). Non-hex ids are
 *  skipped, which is what excludes the `q<n>` queue sentinels in scrollback
 *  persisted before SubagentManager pre-assigned queued members their real id. */
const SPAWN_AGENT_LINE_RE = /^ {2}([0-9a-f]{4,32})(?: \(([^)]*)\))?: /gm

export interface SpawnRunLaunch {
  /** Agent ids the gateway accepted. May be shorter than `announced` when some
   *  tasks failed to start. */
  ids: string[]
  /** Count from the "Spawned N subagent(s)." header. */
  announced: number
}

/**
 * Reduce a persisted `meta.output` to the plain text the launch markers live in.
 *
 * Tool output arrives in two shapes. Native/ACP tools persist bare text. Tools
 * served over MCP — `spawn_run` among them — persist the MCP result envelope,
 * `{"content":[{"type":"text","text":"…"}]}`, where the launch header sits
 * mid-line after the JSON preamble and the per-agent lines are escaped `\n`
 * rather than real newlines. Both anchored patterns below therefore fail
 * against the envelope. Concatenating the envelope's text parts restores the
 * shape the patterns were written for.
 */
function toolOutputText(output: string): string {
  const trimmed = output.trimStart()
  if (!trimmed.startsWith('{') && !trimmed.startsWith('[')) return output
  try {
    const parsed: unknown = JSON.parse(trimmed)
    const content = (parsed as { content?: unknown } | null)?.content
    if (!Array.isArray(content)) return output
    const parts: string[] = []
    for (const part of content) {
      const text = (part as { text?: unknown } | null)?.text
      if (typeof text === 'string') parts.push(text)
    }
    return parts.length ? parts.join('\n') : output
  } catch {
    // Not JSON after all (or truncated by the server's size cap) — fall back to
    // scanning the raw string rather than dropping the launch record.
    return output
  }
}

/** Per-message parse cache. `extractSpawnRunLaunch` is called from the render
 *  dispatch AND from TurnBlock's grouping logic, so it re-runs on every chunk
 *  of a streaming turn; `meta.output` can reach the server's 1 MB cap, and
 *  JSON.parse of that on each frame is real jank. Keyed by the message object
 *  and invalidated by output identity, so the growing-output case still
 *  re-parses exactly once per new value. */
const launchCache = new WeakMap<ChatMessage, { output: string; launch: SpawnRunLaunch | null }>()

/**
 * Extract the accepted subagent ids from a tool message's persisted output, or
 * null when the message is not a `spawn_run` launch. Pure — no hooks — so it is
 * safe to call from the render dispatch and from TurnBlock's grouping logic.
 */
export function extractSpawnRunLaunch(message: ChatMessage): SpawnRunLaunch | null {
  const output = (message.meta?.output as string | undefined) || ''
  if (!output) return null
  // Cheap reject first: skips the JSON work for every ordinary tool message.
  if (!output.includes(SPAWN_LAUNCH_MARKER)) return null
  const cached = launchCache.get(message)
  if (cached && cached.output === output) return cached.launch
  const text = toolOutputText(output)
  const launch = parseSpawnRunLaunch(text)
  // The cached object is handed to every consumer (ChatPage's render dispatch,
  // TurnBlock's grouping). All of them only read, but an in-place `sort`/`push`
  // added later would poison every subsequent render from this cache entry.
  if (launch) Object.freeze(launch.ids)
  launchCache.set(message, { output, launch })
  return launch
}

/** Pure parse of the already-unwrapped launch text. */
function parseSpawnRunLaunch(text: string): SpawnRunLaunch | null {
  // Fresh lastIndex per call: both /g regexes are module-scoped and stateful.
  SPAWN_HEADER_RE.lastIndex = 0
  let announced = 0
  let sawHeader = false
  let h: RegExpExecArray | null
  while ((h = SPAWN_HEADER_RE.exec(text)) !== null) {
    sawHeader = true
    announced += Number(h[1]) || 0
  }
  if (!sawHeader) return null
  const ids: string[] = []
  SPAWN_AGENT_LINE_RE.lastIndex = 0
  let m: RegExpExecArray | null
  while ((m = SPAWN_AGENT_LINE_RE.exec(text)) !== null) ids.push(m[1])
  // A header with no parseable agent lines still means a launch happened —
  // render the card in its neutral state rather than dropping the record.
  return { ids, announced }
}

/** True when a chat message is a `spawn_run` launch that should render as the
 *  inline card (and therefore must NOT be folded into TurnBlock's collapsible
 *  tool-call group). */
export function isSpawnRunTool(message: ChatMessage): boolean {
  return message.role === 'tool' && extractSpawnRunLaunch(message) !== null
}

const EMPTY_SUBAGENTS: Record<string, SubagentActivity> = {}

// Not `selectSlotSubagents`, which reads an empty slot as the active chat; the card
// reads the active chat's map only when `slot === activeSlot`.
function slotSubagents(s: RootState, slot: string): Record<string, SubagentActivity> {
  return slot === s.chat.activeSlot ? s.chat.subagents : s.chat.slotActivity[slot]?.subagents ?? EMPTY_SUBAGENTS
}

/** Terminal statuses, tallied across the launch's own ids only. */
function tally(agents: (SubagentActivity | undefined)[]) {
  let running = 0, awaiting = 0, done = 0, failed = 0, stopped = 0, startRejected = 0, unknown = 0
  let neverStarted = 0, neverStartedPressure = 0, neverStartedLaneShare = 0
  for (const a of agents) {
    if (!a) { unknown++; continue }
    if (isSpawnApprovalRetired(a)) { unknown++; continue }
    // A run parked on an unanswered spawn approval launched no process, so it
    // is not running — it used to be counted here, which is what made this card
    // claim "1 agent running" for a wave that was in fact blocked on the user
    // (#7318). A `'pending'` entry with no approval_id keeps the old treatment:
    // it is active but not attributable to an approval.
    if (isAwaitingSpawnApproval(a)) awaiting++
    // Its approval proved gone: decided or expired unseen, so it is not owed to
    // the user and liveness is not yet known. Outcome unknown, like a dropped id.
    else if (isSpawnApprovalGone(a)) unknown++
    else if (isActiveSubagent(a)) running++
    else if (a.status === 'done') done++
    else if (a.status === 'error') {
      failed++
      // A run the gate ended before it launched anything: the header must not
      // call it "finished", which the blind reader read as success.
      const kind = neverStartedKind(a.error)
      if (kind) neverStarted++
      if (kind === 'memory_pressure') neverStartedPressure++
      if (kind === 'lane_share') neverStartedLaneShare++
    }
    else if (a.status === 'stopped') {
      stopped++
      // The person said no to its start card, so it never ran.
      if (a.startRejected) startRejected++
    }
    else unknown++
  }
  return { running, awaiting, done, failed, stopped, startRejected, unknown, neverStarted, neverStartedPressure, neverStartedLaneShare }
}

const SubagentRunCard = memo(function SubagentRunCard({
  launch,
  slot,
}: {
  launch: SpawnRunLaunch
  slot: string
}) {
  useLanguageGeneration() // memo() bails out of the provider-level repaint; subscribe directly
  const dispatch = useAppDispatch()
  const activeSlot = useAppSelector(s => s.chat.activeSlot)
  // The card draws its wave's counts and states, never an agent's streamed text,
  // and every streamed sub-agent chunk replaces the slot's map. Counting inside
  // the selector keeps the card still while only that text moves.
  const counts = useAppSelector(s => {
    const subagents = slotSubagents(s, slot)
    return tally(launch.ids.map(id => subagents[id]))
  }, shallowEqual)
  const firstPresent = useAppSelector(s => {
    const subagents = slotSubagents(s, slot)
    return launch.ids.find(id => subagents[id])
  })
  // Agents accepted but not yet started (behind the concurrency cap / stagger
  // gate) have no per-agent entry — without this the card reads as idle during
  // the exact window the user is most likely to be looking at it.
  const queued = useAppSelector(s => s.chat.subagentQueued?.[slot] ?? 0)
  // Why they wait, when the gateway said; undefined keeps the concurrency text.
  const queuedReason = useAppSelector(s => s.chat.subagentQueuedReason?.[slot])
  // null for the ordinary capacity wait and for a count with no reason.
  const waitText = queuedWaitText(queuedReason)

  // `unknown` = ids the live slice no longer holds (history reload, or dismissed
  // from the panel). Treat them as neither running nor terminal.
  //
  // The header count is authoritative for the wave size, not `ids.length`:
  // spawn_run lists one line per accepted agent, and in LEGACY scrollback the
  // members that were queued behind the concurrency cap / spawn stagger are
  // listed under a sentinel id (`q1`, `q2`) that the hex-id pattern does not
  // match. Taking the total from `ids` would make a 2-agent wave read "1 agent".
  // Tasks that failed to start are reported in a separate section and never
  // reach the header, so this does not over-count them.
  const total = launch.announced || launch.ids.length
  const settled = counts.done + counts.failed + counts.stopped
  const didNotRun = counts.neverStarted + counts.startRejected
  // Stops are all that settled: no run succeeded, so nothing here "finished".
  const onlyStopped = counts.stopped > 0 && counts.done === 0
  // Stops the person did not make by rejecting the start card.
  const cutOff = counts.stopped - counts.startRejected
  // True only when every announced member is observable through `launch.ids`.
  // Waves launched by a current backend always are: SubagentManager pre-assigns
  // each queued member's real id at accept time and the drained spawn starts
  // under it, so every announced member appears in the launch text. Two cases
  // still fall short and must not be claimed on — messages persisted by an
  // older backend (queued members recorded as `q1`/`q2`, with the agent that
  // ran carrying an id found nowhere in the text), and ids the live slice has
  // since dropped (history reload, "Dismiss done").
  const fullyObservable = launch.ids.length >= total && counts.unknown === 0
  const waveSettled = settled >= total && fullyObservable
  // One word for a start the person rejected, here, on the completion card and in
  // the Subagents panel. "Stopped" is a run that was cut off after it began.
  const allRejected = waveSettled && counts.startRejected >= total

  const label = counts.running > 0
    ? i18nT('pages.chat.subagentRunCard.agent_running', { count: counts.running })
    // `chat.subagentQueued` is keyed by SLOT, not by launch, so the queued
    // branch must sit BELOW settled: otherwise a second wave queueing behind
    // the cap makes this (already finished) card report the other wave's queue.
    : settled > 0
      // Only claim the WAVE finished when the whole wave is observable.
      // Otherwise state the launch, which is a fact from the header, and let
      // the status chips report the members actually observed — a ratio like
      // "1 of 3 agents finished" would pin a permanently false statement in
      // scrollback, since the unobservable members can never be tallied.
      ? waveSettled
        ? allRejected
          ? i18nT('pages.chat.recoveryCard.approval_answered_no')
          : didNotRun >= total
          ? i18nT('pages.chat.subagentRunCard.agent_never_started', { count: total })
          // A mixed wave says how many actually ran: "3 agents finished" over
          // one that never started read as if all three had. Only a finished run is
          // known to have run: a failed or stopped one may have ended before its
          // start, so with one of those the heading is the plain count.
          : didNotRun > 0
            ? counts.done + didNotRun >= total
              ? i18nT('pages.chat.subagentRunCard.agent_ran_of_total', { count: counts.done, total })
              : i18nT('pages.chat.subagentRunCard.agent', { count: total })
            : onlyStopped && counts.failed === 0
              ? i18nT('pages.chat.subagentRunCard.chip_stopped', { count: total })
              : i18nT('pages.chat.subagentRunCard.agent_finished', { count: total })
        : i18nT('pages.chat.subagentRunCard.agent_launched', { count: total })
      : queued > 0
        // Whole wave still behind the cap: "0 agents running" is technically
        // true and useless — name what is actually happening.
        ? i18nT('pages.chat.subagentRunCard.agent_queued', { count: queued })
        : i18nT('pages.chat.subagentRunCard.agent', { count: total })

  const open = () => {
    // The Subagents panel is mounted for `activeSlot`, and split view
    // deliberately never moves `activeSlot` with pane focus. Opening from a
    // background pane therefore has to make THIS card's session active first,
    // or the panel that opens belongs to a different session and typically
    // reads "No subagents running" — the card's own label promising otherwise.
    // Safe inside split view: the auto-enter effect is gated on splitMode being
    // off, so switching does not reseed or leave the grid.
    if (slot && slot !== activeSlot) dispatch(switchSlot({ key: slot, announceOnMissing: true, gesture: true }))
    // Deep-link to the first agent of THIS wave so the panel lands on the
    // transcript the card refers to, not whatever was last selected.
    if (firstPresent) dispatch(selectSubagent(firstPresent))
    dispatch(openActivityToTab('subagents'))
  }

  const idPreview = sanitizeLlmOutput(launch.ids.slice(0, 4).join(' · '))

  // Row geometry -- the px-4 gutter and the --mc-content-width clamp -- belongs to
  // the HOST row wrapper, never to this card. ChatTranscriptView wraps every renderMessage
  // result, and the shared registries wrap this card through ctx.row. Re-applying
  // it here nested one clamp inside another and inset the card by a second full
  // gutter, so it sat 20px right of every sibling row and 40px narrower.
  // A member a memory wait ended is a failure the card states in full, whether
  // or not the rest of its wave ran: a mixed wave's header still says
  // "finished", and without this the one member that never started would read
  // as success. Each note names the reason those members actually ended with:
  // the macOS pressure hold, the per-lane memory share, or the low-memory wait
  // running past its bound. It renders through the shared error surface, as a
  // sibling AFTER the card's button, never inside it.
  const neverStartedLowMemory = counts.neverStarted - counts.neverStartedPressure - counts.neverStartedLaneShare
  const neverStartedNotes = [
    counts.neverStartedPressure > 0
      ? i18nT('pages.chat.subagentRunCard.never_started_memory_pressure', { count: counts.neverStartedPressure })
      : null,
    counts.neverStartedLaneShare > 0
      ? i18nT('pages.chat.subagentRunCard.never_started_lane_share', { count: counts.neverStartedLaneShare })
      : null,
    neverStartedLowMemory > 0
      ? i18nT('pages.chat.subagentRunCard.never_started_low_memory', { count: neverStartedLowMemory })
      : null,
  ].filter((note): note is string => note !== null)

  // The state glyph and the chip icons are aria-hidden (lucide's default), so a
  // screen reader would hear only bare numbers. Each one carries sr-only words,
  // ranked exactly like the glyph below. The idle Bot glyph states nothing.
  // "Finished" needs the same proof as the headline: a wave not fully observable
  // gets no state words, and its chips report the members actually seen.
  const stateLabel = counts.running > 0
    ? i18nT('pages.chat.subagentRunCard.state_running')
    : counts.awaiting > 0
      ? i18nT('pages.chat.subagentRunCard.state_awaiting')
      : counts.failed > 0
        ? i18nT('pages.chat.subagentRunCard.state_failed')
        : settled > 0
          ? waveSettled
            ? onlyStopped
              ? i18nT(cutOff > 0 ? 'pages.chat.subagentCompletionCard.stopped' : 'pages.chat.recoveryCard.approval_answered_no')
              : i18nT('pages.chat.subagentRunCard.state_finished')
            : null
          : queued > 0
            ? i18nT('pages.chat.subagentRunCard.state_queued')
            : null

  const card = (
    <button
      type="button"
      onClick={open}
      title={i18nT('pages.chat.subagentRunCard.open_in_the_subagents_panel')}
      data-testid="subagent-run-card"
      className="pi-morph group w-full text-left rounded-md bg-accent/10 ring-1 ring-inset forced-colors:border ring-accent/20 hover:bg-accent/15 hover:ring-accent/40 transition px-3 py-2 flex items-start gap-2"
    >
      <span className="shrink-0 mt-0.5">
        {counts.running > 0
          ? <Loader2 size={15} className="text-accent animate-spin" />
          // Nothing is executing but something is blocked on the user. Ranked
          // above `failed` deliberately: a failure is history, an unanswered
          // approval is the one state on this card the user can still act on.
          : counts.awaiting > 0
            ? <Hand size={15} className="text-warn" />
            : counts.failed > 0
              ? <AlertCircle size={15} className="text-danger" />
              : settled > 0
                ? onlyStopped
                  // A member still queued has no row yet, so the wave is not over.
                  ? waveSettled
                    ? cutOff > 0
                      ? <CircleStop size={15} className="text-muted" data-testid="subagent-card-glyph-stopped" />
                      : <Ban size={15} className="text-muted" data-testid="subagent-card-glyph-rejected" />
                    : <Bot size={15} className="text-accent/70" data-testid="subagent-card-glyph-idle" />
                  : <CheckCircle2 size={15} className="text-ok" />
                : queued > 0
                  ? <Clock size={15} className="text-muted" />
                  : <Bot size={15} className="text-accent/70" />}
        {stateLabel && <span className="sr-only" data-testid="subagent-card-state">{stateLabel}</span>}
      </span>
      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-2 flex-wrap">
          <Bot size={12} className="text-accent/70 shrink-0" aria-hidden />
          <span className="truncate text-[13px] leading-5 font-medium text-text-strong">{label}</span>
          {queued > 0 && settled === 0 && (
            <span
              className="shrink-0 inline-flex items-center gap-1 text-[10px] leading-4 px-1.5 py-0.5 rounded bg-bg-hover border border-border text-muted"
              data-testid="subagent-card-queued"
              title={waitText ?? i18nT('pages.chat.subagentRunCard.waiting_to_start_queued_behind_the_concurrency_l')}
            >
              <Clock size={10} aria-hidden /> {queued} {i18nT('pages.chat.subagentRunCard.waiting')}
            </span>
          )}
          {counts.awaiting > 0 && (
            <span
              className="shrink-0 inline-flex items-center gap-1 text-[10px] leading-4 px-1.5 py-0.5 rounded bg-warn-subtle border border-warn/20 text-warn-text"
              data-testid="subagent-card-awaiting"
              title={i18nT('pages.chat.subagentRunCard.waiting_for_your_approval_to_start')}
            >
              <Hand size={10} aria-hidden /> <span aria-hidden="true">{counts.awaiting}</span>
              <span className="sr-only">{i18nT('pages.chat.subagentRunCard.chip_awaiting', { count: counts.awaiting })}</span>
            </span>
          )}
          {counts.done > 0 && (
            <span className="shrink-0 inline-flex items-center gap-1 text-[10px] leading-4 px-1.5 py-0.5 rounded bg-ok-subtle border border-ok/20 text-ok-text" data-testid="subagent-card-done">
              <CheckCircle2 size={10} aria-hidden /> <span aria-hidden="true">{counts.done}</span>
              <span className="sr-only">{i18nT('pages.chat.subagentRunCard.chip_done', { count: counts.done })}</span>
            </span>
          )}
          {counts.failed > 0 && (
            <span className="shrink-0 inline-flex items-center gap-1 text-[10px] leading-4 px-1.5 py-0.5 rounded bg-danger-subtle border border-danger/20 text-danger-text" data-testid="subagent-card-failed">
              <AlertCircle size={10} aria-hidden /> <span aria-hidden="true">{counts.failed}</span>
              <span className="sr-only">{i18nT('pages.chat.subagentRunCard.chip_failed', { count: counts.failed })}</span>
            </span>
          )}
          {/* The heading already says it for a lone start. */}
          {counts.startRejected > 0 && !(allRejected && total === 1) && (
            <span className="shrink-0 inline-flex items-center gap-1 text-[10px] leading-4 px-1.5 py-0.5 rounded bg-bg-hover border border-border text-muted" data-testid="subagent-card-rejected">
              <Ban size={10} aria-hidden /> {counts.startRejected} {i18nT('pages.chat.recoveryCard.approval_answered_no')}
            </span>
          )}
          {cutOff > 0 && (
            <span className="shrink-0 inline-flex items-center gap-1 text-[10px] leading-4 px-1.5 py-0.5 rounded bg-bg-hover border border-border text-muted" data-testid="subagent-card-stopped">
              <CircleStop size={10} aria-hidden /> <span aria-hidden="true">{cutOff}</span>
              <span className="sr-only">{i18nT('pages.chat.subagentRunCard.chip_stopped', { count: cutOff })}</span>
            </span>
          )}
        </div>
        {queued > 0 && settled < total && waitText && (
          // A deferral can hold for hours; the tooltip above is invisible on
          // touch and to a keyboard user, so the same sentence is also rendered,
          // for as long as this card's wave still has members that have not
          // finished (a finished wave must not wear a later wave's queue: the
          // count is keyed by slot, not by launch). Absent for the ordinary
          // capacity wait, which keeps the card as it was.
          <div className="text-[11px] leading-4 text-warn mt-1" data-testid="subagent-card-wait-reason" role="status">
            {waitText}
          </div>
        )}
        <div className="text-[10px] leading-4 text-muted font-mono truncate mt-1">
          {idPreview ? `${idPreview}${launch.ids.length > 4 ? ` +${launch.ids.length - 4}` : ''} · ` : ''}
          {i18nT('pages.chat.subagentRunCard.open_subagents_panel')}
        </div>
      </div>
      <SidePanelGlyph
        size={14}
        className="text-muted shrink-0 mt-0.5 opacity-60 group-hover:opacity-100 transition-opacity"
      />
    </button>
  )

  if (neverStartedNotes.length === 0) return card
  return (
    <div className="w-full">
      {card}
      {/* No hand-off: the chat composer beside this card may hold an unsent
          draft, which the hand-off's navigation to a new chat would discard;
          the Subagents panel's own error rows carry the hand-off. */}
      {neverStartedNotes.map(note => (
        <ErrorNotice
          key={note}
          variant="inline"
          className="mt-1 px-3"
          testId="subagent-card-never-started-reason"
          message={note}
        />
      ))}
    </div>
  )
})

export default SubagentRunCard
