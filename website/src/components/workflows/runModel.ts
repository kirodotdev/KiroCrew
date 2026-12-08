/**
 * Pure event-stream → view-model helpers shared by the Workflows page, the
 * chat WorkflowProgressBar (expanded tree), and the ActivityViewer Workflows
 * sidebar. Extracted from WorkflowsPage so all three surfaces fold the same
 * `workflow_run_event` stream into the same phase tree + budget snapshot.
 *
 * Pure / non-mutating. Unit-tested in src/test/WorkflowsPage.test.ts via the
 * re-exports in WorkflowsPage.tsx.
 */

export interface WfEvent {
  run_id: string
  seq: number
  ts: string
  type: string
  /** Unvalidated wire payload: the backend sends a different set of fields per
   *  `type`, and nothing here parses it, so every read is asserted at the point
   *  the `type` check has already picked the shape. */
  data: Record<string, unknown>
}

export interface AgentRow {
  agent_id: string
  label?: string
  last_tool?: string
  ok?: boolean
  /**
   * Wall-clock span between this agent's `agent_started` and `agent_finished`
   * events, in ms. Derived from the `ts` both events already carry, so no
   * backend change feeds it.
   *
   * Undefined for three distinct cases, all of which must render as "no time"
   * rather than a zero: the agent is still running, its stream was truncated so
   * one of the two events is missing, or either `ts` does not parse. A negative
   * span is also dropped — the wire carries whatever clock the producer had, and
   * a backwards duration is worse than none.
   */
  elapsed_ms?: number
  /**
   * The same agent id started again while this row had no `agent_finished`: a
   * pause or a gateway restart cut this attempt, and a host run's resume runs the
   * step again under the same id. The row reads stopped, and phase verdicts skip
   * it so the retry decides them.
   */
  stopped?: boolean
}

export interface PhaseGroup {
  title: string
  agents: AgentRow[]
}

/**
 * Whether a run is over. `running` and `paused` are the two active states; any
 * other status is terminal, and a terminal run has no agent still working in it.
 */
export function isTerminalRunStatus(status: string | null | undefined): boolean {
  return !!status && status !== 'running' && status !== 'paused'
}

/** How one agent row reads, given the status of the run it belongs to. */
export type AgentState = 'running' | 'stopped' | 'ok' | 'failed'

/**
 * Derive an agent's state from its row AND the run status.
 *
 * An `ok` of undefined means the stream carries no `agent_finished` for the
 * agent. While the run is active that is an agent still at work. Once the run
 * is terminal it cannot be: the runner records no `agent_finished` for work a
 * cancel or a ceiling cuts off, so the run's status is the only fact the view
 * has about that agent, and it says the agent was stopped. The same reading
 * covers a stream truncated before the agent's finish; a stopped mark says
 * less than a spinner would claim. A row whose attempt a later start of the same
 * agent id cut (`stopped`) reads stopped whatever the run status.
 */
export function agentState(
  row: Pick<AgentRow, 'ok' | 'stopped'>,
  runStatus: string | null | undefined,
): AgentState {
  if (row.stopped) return 'stopped'
  if (row.ok === undefined) return isTerminalRunStatus(runStatus) ? 'stopped' : 'running'
  return row.ok ? 'ok' : 'failed'
}

/** Fold a run event stream into ordered phases each holding their agent rows. */
export function groupByPhase(events: WfEvent[]): PhaseGroup[] {
  const phases: PhaseGroup[] = []
  const byId = new Map<string, AgentRow>()
  // Start instants live here rather than on AgentRow: a consumer needs the span,
  // not the bookkeeping, and keeping it local means a truncated stream cannot
  // surface a half-measured row.
  const startedAt = new Map<string, number>()
  let current = ''
  const ensure = (title: string): PhaseGroup => {
    let p = phases.find(x => x.title === title)
    if (!p) { p = { title, agents: [] }; phases.push(p) }
    return p
  }
  for (const e of events) {
    if (e.type === 'phase_started') {
      current = (e.data.title as string | undefined) || ''
      ensure(current)
    } else if (e.type === 'agent_started') {
      // Asserted, not coerced: the backend sends a different field set per `type`
      // and nothing here validates it, so these reads carry exactly the trust the
      // `any` did. Narrowing at runtime would change what a malformed event
      // renders, which a lint pass has no business deciding.
      const row: AgentRow = { agent_id: e.data.agent_id as string, label: e.data.label as string | undefined }
      const cut = byId.get(row.agent_id)
      if (cut && cut.ok === undefined) cut.stopped = true
      byId.set(e.data.agent_id as string, row)
      const started = Date.parse(e.ts)
      if (Number.isFinite(started)) startedAt.set(e.data.agent_id as string, started)
      ensure((e.data.phase as string | undefined) ?? current).agents.push(row)
    } else if (e.type === 'agent_progress') {
      const row = byId.get(e.data.agent_id as string)
      if (row) row.last_tool = e.data.last_tool as string | undefined
    } else if (e.type === 'agent_finished') {
      const row = byId.get(e.data.agent_id as string)
      if (row) row.ok = !!e.data.ok
      const started = startedAt.get(e.data.agent_id as string)
      const finished = Date.parse(e.ts)
      if (row && started !== undefined && Number.isFinite(finished) && finished >= started) {
        row.elapsed_ms = finished - started
      }
    }
  }
  return phases
}

/**
 * Whether a run's originating `session_key` belongs to a given chat slot.
 *
 * A chat-launched run is tagged with the session_key the gateway resolves for the
 * slot, which is the slot's history key: ``dashboard:<slotKey>`` (see
 * ``_history_key_for`` on the backend). So a run belongs to slot ``chat-1-123``
 * when its session_key is ``dashboard:chat-1-123`` (or, defensively, ends with the
 * slot key). A run with NO session_key (UI-launched, no chat link) belongs to no
 * chat slot and is shown only in the standalone Workflows tab — never pinned to a
 * chat. This is what keeps an active run in ITS chat, not every open chat.
 *
 * A slot whose turns run on a linked session (a cron tab `cron-<id>` on
 * `cron:<id>`, a channel-born tab on `slack:<ts>`) tags its runs with that key,
 * so pass the slot row's `linked_session_key` to match it too.
 */
export function runBelongsToSlot(
  sessionKey: string | undefined | null,
  slotKey: string | undefined | null,
  linkedSessionKey?: string | null,
): boolean {
  if (!sessionKey || !slotKey) return false
  if (linkedSessionKey && normalizeRunSessionKey(sessionKey) === normalizeRunSessionKey(linkedSessionKey)) return true
  if (sessionKey === slotKey) return true
  if (sessionKey === `dashboard:${slotKey}`) return true
  // Tolerate a leading "dashboard:" / "dashboard_" prefix on either side.
  return normalizeRunSessionKey(sessionKey) === normalizeRunSessionKey(slotKey)
}

/** Canonical form of a run's `session_key` — and of a slot key — for
 *  cross-referencing the two without pairwise `runBelongsToSlot` scans: a map
 *  of runs keyed by `normalizeRunSessionKey(session_key)` is looked up with
 *  `normalizeRunSessionKey(slotKey)` and matches exactly the pairs
 *  `runBelongsToSlot` accepts. Strips one leading "dashboard:" (the history
 *  key the gateway tags chat-launched runs with) or "dashboard_" (persisted
 *  key form) prefix. */
export function normalizeRunSessionKey(s: string): string {
  return s.replace(/^dashboard[:_]/, '')
}

/** The normalized keys a slot's runs are filed under in a map built with
 *  `normalizeRunSessionKey`: the slot's own key and, for a tab whose turns run
 *  on a linked session, that key too. Matches the pairs `runBelongsToSlot`
 *  accepts when given the same `linkedSessionKey`. */
export function slotRunKeys(slotKey: string, linkedSessionKey?: string | null): string[] {
  const own = normalizeRunSessionKey(slotKey)
  const linked = linkedSessionKey ? normalizeRunSessionKey(linkedSessionKey) : ''
  return linked && linked !== own ? [own, linked] : [own]
}

/** Latest budget snapshot from the stream, if any. */
export function latestBudget(events: WfEvent[]): { spent: number; total: number | null } | null {
  let out: { spent: number; total: number | null } | null = null
  for (const e of events) {
    if (e.type === 'run_started') out = { spent: 0, total: (e.data.budget_total as number | null | undefined) ?? null }
    else if (e.type === 'budget_update') {
      const prevTotal: number | null = out ? out.total : null
      out = { spent: e.data.spent as number, total: prevTotal }
    }
  }
  return out
}
