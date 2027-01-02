/**
 * Data hooks for KAS-native workflows: the engine probe that gates every KAS
 * surface, the router's live state, a project's recipes and run history, and
 * the run/approval mutations.
 *
 * The live state (`KAS_STATE_KEY`) and each step's transcript are re-read when
 * the gateway says they moved: the socket's `kas_workflow_revision` and
 * `kas_step_transcript_changed` frames and every socket open invalidate them
 * (`hooks/websocket/kasWorkflows.ts`), and so does every mutation here. No hook
 * re-reads either on a timer.
 */
import { useSyncExternalStore } from 'react'
import { CancelledError, useMutation, useQueries, useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query'

import { ApiError, apiErrorCode } from '../../../api/apiError'
import { api, type KasApproval, type KasQuestionAnswers, type KasRunAction, type KasRunRow, type KasRunsSnapshot, type WorkflowEngineInfo } from '../../../api/client'
import { queryClient } from '../../../api/queryClient'
import { safeGetItem } from '../../../utils/safeStorage'
import { savePrefExplicitly } from '../../../lib/uiPrefs'
import { approvalAsker, dockRuns, isTerminalRun, liveStatusLine, needsAttention, runTitle, stepStatusIn, twinMarks } from './kasModel'

/**
 * The prefix of every Kiro Workflows query but the engine probe. No app owns
 * it: a host query under a builtin app's prefix (`['workflows', ...]`) would
 * take that app's cache retention whenever the app's page renders
 * (`test/appPrefixOwnership.test.ts`). Invalidating it re-reads every KAS read.
 */
export const KAS_QUERY_PREFIX = ['kas-workflows'] as const
/** `GET /api/workflows/engine`: which engine owns workflows on this gateway. */
export const KAS_ENGINE_KEY = ['workflow-engine'] as const
export const KAS_STATE_KEY = [...KAS_QUERY_PREFIX, 'state'] as const
/** The prefix of every project's recipe list and the recipe steps kept under it;
 *  invalidating it re-reads them all. */
export const KAS_RECIPES_PREFIX = [...KAS_QUERY_PREFIX, 'recipes'] as const
export const kasRecipesKey = (cwd: string) => [...KAS_RECIPES_PREFIX, cwd] as const
export const kasRunsKey = (cwd: string) => [...KAS_QUERY_PREFIX, 'runs', cwd] as const

/**
 * True when the KAS surfaces should render: the gateway says KAS owns workflows.
 *
 * One gateway-wide opt-in now (`agent.kas_workflows`), folded into the engine
 * answer server-side, so `engine === 'kas'` already means "the backend is Kiro
 * Agent AND the operator opted in". There is no per-device preview flag to read
 * and no localStorage: every tab reads the same gateway answer (one cached
 * request, `staleTime` 60s). A failed probe reads as "not KAS": the Crew
 * surfaces stay exactly as they are.
 */
export function useKasWorkflowsEnabled(): { enabled: boolean; loading: boolean } {
  const engine = useKasEngine()
  return {
    enabled: engine.data?.engine === 'kas',
    loading: engine.isLoading,
  }
}

/** The engine probe, one cached request for every reader of it. */
function useKasEngine() {
  return useQuery({
    queryKey: KAS_ENGINE_KEY,
    queryFn: () => api.workflowEngine(),
    staleTime: 60_000,
    retry: false,
  })
}

/**
 * Whether a chat's live runs are shown and guarded, and how much of a run the
 * gateway still serves. `shown` holds with Kiro Workflows on, and also with the
 * switch off while the gateway holds a run that has not ended (the probe's
 * `kas_held_runs`): that run keeps going, so its chat keeps showing it, with
 * Stop, until it ends. `stopOnly` is that second case, where the gateway
 * serves the state read and Stop and refuses everything else. False on a
 * gateway that holds no such run, so a person who never ran a workflow sends no
 * request beyond the probe.
 */
export function useKasLiveRuns(): { shown: boolean; stopOnly: boolean } {
  const engine = useKasEngine()
  const on = engine.data?.engine === 'kas'
  const stopOnly = !on && engine.data?.kas_held_runs === true
  return { shown: on || stopOnly, stopOnly }
}

/**
 * The switch as the engine probe of {@link useKasWorkflowsEnabled} last
 * answered it, for code that runs outside a component (the composer's
 * `/workflow-*` intercept). Off until a probe has answered, so a command typed
 * before then reaches the model, as it does with the switch off; the chat's
 * transcript runs the probe, so it has answered by the time a chat takes input.
 */
export function kasWorkflowsOnNow(client: QueryClient = queryClient): boolean {
  return client.getQueryData<WorkflowEngineInfo>(KAS_ENGINE_KEY)?.engine === 'kas'
}

/**
 * The live state as every reader of `KAS_STATE_KEY` asks for it. A gateway that
 * refuses it with `engine_not_kas` serves no run (Kiro Workflows went off and it
 * holds none, as after a restart), so that is an answer with no runs, not a
 * failed read that would leave the last runs on screen.
 */
async function readKasState(): Promise<KasRunsSnapshot> {
  try {
    return await api.kasState()
  } catch (error) {
    if (apiErrorCode(error) === 'engine_not_kas') return { runs: [], approvals: [], revision: 0 }
    throw error
  }
}

/**
 * The router's live runs and approvals, re-read on each revision frame.
 *
 * Every read of `KAS_STATE_KEY` keeps React Query's default structural
 * sharing, which hands back the previous objects when a re-read brings equal
 * data, so a socket reconnect that changed nothing re-renders nothing. The
 * revision is never compared: each gateway process starts it at 0, so after a
 * restart an equal number can carry other runs and approvals.
 */
export function useKasState(enabled: boolean) {
  return useQuery({
    queryKey: KAS_STATE_KEY,
    queryFn: readKasState,
    enabled,
  })
}

/** The recipes KAS can launch in `cwd`. */
export function useKasRecipes(cwd: string, enabled: boolean) {
  return useQuery({
    queryKey: kasRecipesKey(cwd),
    queryFn: () => api.kasRecipes(cwd),
    enabled: enabled && !!cwd,
    staleTime: 30_000,
  })
}

/**
 * The project's run history from disk. Re-read whenever the live state learns
 * of a run it did not know (`knownIds` changes), so a run launched from here
 * joins the project list without a disk scan on every state read. The rows stay
 * up for that re-read of the same project only: another project's rows would
 * offer controls that act on that project's runs.
 */
export function useKasProjectRuns(cwd: string, enabled: boolean, knownIds: string) {
  return useQuery({
    queryKey: [...kasRunsKey(cwd), knownIds],
    queryFn: () => api.kasRuns(cwd),
    enabled: enabled && !!cwd,
    placeholderData: (rows, read) => (read?.queryKey[2] === cwd ? rows : undefined),
  })
}

/** Run controls, approval answers and reconnect, each re-reading the live state. */
export function useKasRunActions() {
  const queryClient = useQueryClient()
  const refresh = () => queryClient.invalidateQueries({ queryKey: KAS_QUERY_PREFIX })
  const control = useMutation({
    mutationFn: ({ workflowId, action }: { workflowId: string; action: KasRunAction }) =>
      api.kasRunControl(workflowId, action),
    onSettled: refresh,
  })
  const answer = useMutation({
    mutationFn: ({ key, optionId }: { key: string; optionId: string }) => api.kasAnswerApproval(key, optionId),
    onSettled: refresh,
  })
  const reconnect = useMutation({
    mutationFn: (slot: string) => api.kasReconnectSlot(slot),
    onSettled: refresh,
  })
  return { control, answer, reconnect }
}

/**
 * Retry / Run again, the per-step writes (grant a loop more passes, mark a step
 * done or failed) and a step question's answer. The step route also takes
 * `cancel`, which no view sends: a run has one Stop, through `useKasRunActions`.
 */
export function useKasParityActions() {
  const queryClient = useQueryClient()
  const refresh = () => queryClient.invalidateQueries({ queryKey: KAS_QUERY_PREFIX })
  const retry = useMutation({
    mutationFn: ({ workflowId, nodeId, path }: { workflowId: string; nodeId?: string; path?: string | null }) =>
      api.kasRetryRun(workflowId, nodeId ? { nodeId, path } : undefined),
    onSettled: refresh,
  })
  const restart = useMutation({
    mutationFn: ({ workflowId }: { workflowId: string }) => api.kasRestartRun(workflowId),
    onSettled: refresh,
  })
  const step = useMutation({
    mutationFn: ({
      workflowId,
      nodeId,
      verb,
      path,
      iterations,
      status,
      reason,
    }: {
      workflowId: string
      nodeId: string
      verb: 'grant' | 'complete' | 'cancel'
      path?: string | null
      iterations?: number
      status?: 'completed' | 'failed'
      reason?: string
    }) =>
      api.kasStepAction(workflowId, nodeId, verb, {
        path,
        ...(iterations != null ? { iterations } : {}),
        ...(status ? { status } : {}),
        ...(reason ? { reason } : {}),
      }),
    onSettled: refresh,
  })
  const question = useMutation({
    mutationFn: ({ key, answers, dismiss }: { key: string; answers?: KasQuestionAnswers; dismiss?: boolean }) =>
      api.kasAnswerQuestion(key, dismiss ? { dismiss: true } : { answers: answers ?? {} }),
    onSettled: refresh,
  })
  return { retry, restart, step, question }
}

// ── Workflow dock layout: a display preference the settings backup carries ──

/** How several live workflows in one chat collapse: stacked cards, or one combined card. */
export type KasDockMode = 'stack' | 'combined'
export const KAS_DOCK_MODE_KEY = 'mc-kas-workflow-dock'
const KAS_DOCK_MODE_EVENT = 'mc-kas-workflow-dock-changed'

export function readKasDockMode(): KasDockMode {
  return safeGetItem(KAS_DOCK_MODE_KEY) === 'combined' ? 'combined' : 'stack'
}

export function writeKasDockMode(mode: KasDockMode): void {
  // The settings backup carries this key (DURABLE_PREF_KEYS); the explicit
  // seam marks the choice so a failed restore does not put an older one over it.
  savePrefExplicitly(KAS_DOCK_MODE_KEY, mode)
  window.dispatchEvent(new Event(KAS_DOCK_MODE_EVENT))
}

const subscribeDockMode = (cb: () => void) => {
  const onStorage = (e: StorageEvent) => {
    if (e.key === KAS_DOCK_MODE_KEY) cb()
  }
  window.addEventListener(KAS_DOCK_MODE_EVENT, cb)
  window.addEventListener('storage', onStorage)
  return () => {
    window.removeEventListener(KAS_DOCK_MODE_EVENT, cb)
    window.removeEventListener('storage', onStorage)
  }
}

/** The dock layout, live across the Settings switch and other tabs. */
export function useKasDockMode(): [KasDockMode, (mode: KasDockMode) => void] {
  const mode = useSyncExternalStore(subscribeDockMode, readKasDockMode, () => 'stack' as KasDockMode)
  return [mode, writeKasDockMode]
}

/** The one gateway setting that opts into Kiro Agent's native workflows. */
export const KAS_WORKFLOWS_CONFIG_KEY = 'agent.kas_workflows'

/**
 * The single opt-in's state and a setter, read from the engine probe.
 *
 * `on` is the stored `agent.kas_workflows` value (reflected even off a Kiro
 * Agent backend, so the toggle shows what is saved); `kasBackend` is whether the
 * backend could serve KAS workflows at all, so the UI can say the switch has no
 * effect until the backend is Kiro Agent; `known` is whether the saved value has
 * been read at all; `readError` is why the last probe failed, or null. Written through the ordinary config PATCH, which re-reads the probe
 * after.
 */
export function useKasWorkflowsSetting() {
  const queryClient = useQueryClient()
  const engine = useKasEngine()
  const save = useMutation({
    mutationFn: (on: boolean) => api.patchConfig(KAS_WORKFLOWS_CONFIG_KEY, on),
    onSettled: () => queryClient.invalidateQueries({ queryKey: KAS_ENGINE_KEY }),
  })
  return {
    on: save.isPending ? !!save.variables : !!engine.data?.kas_workflows,
    kasBackend: !!engine.data?.kas_backend,
    known: engine.data !== undefined,
    readError: engine.error ? (engine.error instanceof Error ? engine.error.message : String(engine.error)) : null,
    save,
  }
}

export const kasStepTranscriptKey = (workflowId: string, nodeId: string, path?: string | null) =>
  [...KAS_QUERY_PREFIX, 'transcript', workflowId, nodeId, path ?? ''] as const

/**
 * The key prefix of step transcripts: every step's with no argument, one run's
 * with `workflowId`, every loop iteration of one step with both.
 */
export function kasStepTranscriptPrefix(workflowId?: string, nodeId?: string): readonly string[] {
  const prefix: string[] = [...KAS_QUERY_PREFIX, 'transcript']
  if (workflowId === undefined) return prefix
  prefix.push(workflowId)
  if (nodeId !== undefined) prefix.push(nodeId)
  return prefix
}

/**
 * One step's own chat, re-read each time the gateway reports the step's
 * transcript changed (`kas_step_transcript_changed`) and never on a timer. A
 * 404 (`step_unknown`) is an answer, not a failure, so it is not retried.
 * `path` names one loop iteration when the step is inside one; different
 * iterations are cached (and fetched) apart.
 */
export function useKasStepTranscript(workflowId: string, nodeId: string | null, path?: string | null) {
  return useQuery({
    queryKey: kasStepTranscriptKey(workflowId, nodeId ?? '', path),
    queryFn: () => api.kasStepTranscript(workflowId, nodeId as string, path),
    enabled: !!nodeId,
    retry: false,
  })
}

/**
 * Send the person's reply to a step parked for their next message. On success
 * the step's transcript is refetched, so the reply shows before the step's
 * first frame arrives.
 */
export function useKasReplyToStep(workflowId: string, nodeId: string | null, path?: string | null) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (text: string) => api.kasReplyToStep(workflowId, nodeId as string, text, path),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: kasStepTranscriptKey(workflowId, nodeId ?? '', path) }),
  })
}

/**
 * Change the model or the effort level of a running or parked step's next turn.
 * Settled either way, the step's transcript is read again, so the composer's
 * chip names what the step runs on now.
 */
export function useKasSetStepModel(workflowId: string, nodeId: string | null, path?: string | null) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (change: { model?: string; effort?: string }) =>
      api.kasSetStepModel(workflowId, nodeId as string, { ...change, path }),
    onSettled: () => queryClient.invalidateQueries({ queryKey: kasStepTranscriptKey(workflowId, nodeId ?? '', path) }),
  })
}

/** One chat's run listing, which {@link useKasChatRuns} and
 *  {@link useKasChatRunTrees} share, so a chat is read once for both.
 *
 *  The tree reads keep the 60 s `staleTime` and the query client's refetch on
 *  window focus: a chat whose read brought no tree (an older run of a busy
 *  chat, a chat Kiro Agent cannot list, a read that failed) is read again on a
 *  focus a minute or more after its last read, while a surface that reads the
 *  trees is open. That refetch is the only retry such a read gets
 *  (`retry: false`), and it costs at most one chat read a minute for each chat
 *  the caller names, a set the caller bounds and that drops a chat once its
 *  runs have their trees. */
function chatRunsQuery(slotKey: string, enabled: boolean) {
  return {
    queryKey: [...KAS_QUERY_PREFIX, 'chat', slotKey] as const,
    queryFn: () => api.kasChatRuns(slotKey),
    enabled: enabled && !!slotKey,
    staleTime: 60_000,
    retry: false,
  }
}

/**
 * One chat's runs as Kiro Agent lists them for the chat's sessions, earlier
 * ones included: the live state holds only the runs this gateway has seen since
 * it started, so a chat reads its own once (read-only on the server) and merges
 * them under the live rows.
 */
export function useKasChatRuns(slotKey: string | null | undefined, enabled: boolean) {
  return useQuery(chatRunsQuery(slotKey ?? '', enabled))
}

/** Whether `error` is the gateway's own answer to the read, not a lost or failed request. */
function isRefusal(error: unknown): boolean {
  return error instanceof ApiError && error.status >= 400 && error.status < 500
}

/** The reads whose one follow-up already waits for them (`readKasAgain`). */
const followedReads = new WeakSet<Promise<unknown>>()

/**
 * Re-read the queries under `queryKey` so each answers from after now. Every
 * re-read that must see a change calls it (the socket's frames and opens in
 * `hooks/websocket/kasWorkflows.ts`, and a recipe list's `recipesRevision` in
 * `useKasRecipes.ts`); a query no view reads is only marked stale.
 *
 * A read that is already out goes on (`cancelRefetch: false`), and its answer
 * shows: a running step can send a frame each second, so replacing the read on
 * each one would show nothing of a slower read until the step stops. That
 * answer may be from before the change, and it clears the mark. So the read
 * gets one follow-up, however many changes arrive during it: once it answers or
 * fails, the query is marked again, and read again if a view reads it. A change
 * during the follow-up gets it a follow-up of its own, so the last answer is
 * from after the last change. A read that a newer one replaced (a Refresh, a
 * control), or whose query left the cache, gets none.
 *
 * A follow-up that fails leaves an answer that was shown without an error as
 * it was, still marked stale, so the next change or the next view reads again.
 * Only a refusal the gateway spelled out (a 4xx, such as 404 `step_unknown`)
 * shows its error beside that answer: reading again would get it again.
 */
export function readKasAgain(client: QueryClient, queryKey: readonly unknown[]): void {
  for (const query of client.getQueryCache().findAll({ queryKey })) {
    const read = query.promise
    if (!read || query.state.fetchStatus !== 'fetching' || followedReads.has(read)) continue
    followedReads.add(read)
    const followUp = () => {
      const answered = query.state.status === 'success'
      void client.invalidateQueries({ queryKey: query.queryKey, exact: true })
      if (!answered) return
      // The promise is now the follow-up's own; one that a newer read replaced rejects with no error in the state.
      void query.promise?.catch((error: unknown) => {
        if (query.state.status === 'error' && !isRefusal(error)) query.setState({ status: 'success', error: null })
      })
    }
    void read.then(followUp, (error: unknown) => {
      if (!(error instanceof CancelledError)) followUp()
    })
  }
  void client.invalidateQueries({ queryKey }, { cancelRefetch: false })
}

/**
 * Read the run listing of each chat in `slotKeys`, as {@link useKasChatRuns}
 * reads one chat's and from the same cache, for a surface that draws the step
 * trees of runs it lists by project. A project's run list reads no tree, so a
 * run the gateway has not watched since it started has none there; the chat
 * read has the gateway read the tree of each of the chat's newest runs it does
 * not hold (`chat_runs`), and the revision frame that follows brings the trees
 * into the shared live state.
 */
export function useKasChatRunTrees(slotKeys: readonly string[], enabled: boolean): void {
  useQueries({ queries: slotKeys.map(slotKey => chatRunsQuery(slotKey, enabled)) })
}

/** The live state's rows, plus any listed rows it does not hold (the live row wins). */
export function mergeRuns(live: readonly KasRunRow[], listed: readonly KasRunRow[] | undefined): KasRunRow[] {
  if (!listed || listed.length === 0) return [...live]
  const known = new Set(live.map(r => r.workflowId))
  return [...live, ...listed.filter(r => !known.has(r.workflowId))]
}

/** What a session-sidebar row shows for its chat's live KAS runs. */
export interface KasSidebarActivity {
  /** How many of the chat's runs are live. */
  count: number
  name: string
  phase: string
  attention: boolean
  /** How many of those live runs need the person; the row's "needs you" line names it. */
  attentionCount: number
}

/** The chat's unfinished runs, summarized for one sidebar row; undefined when none. */
export function summarizeSidebarActivity(runs: readonly KasRunRow[], slotKey: string): KasSidebarActivity | undefined {
  const live = runs.filter(r => r.slotKey === slotKey && !isTerminalRun(r))
  if (live.length === 0) return undefined
  const first = live.find(needsAttention) ?? live[0]
  const line = liveStatusLine(first)
  const attentionCount = live.filter(needsAttention).length
  return {
    count: live.length,
    name: runTitle(first),
    phase: line?.text ?? '',
    attention: attentionCount > 0,
    attentionCount,
  }
}

/**
 * One session row's KAS run activity, from the shared live state. `select`
 * narrows the snapshot to this row's primitives, so a re-read that changes some
 * other chat's run re-renders no row but that chat's (the sidebar's per-row
 * render budget). Inert, with no request, until the preview is on and the
 * gateway answers `kas`.
 */
export function useKasSidebarActivity(slotKey: string): KasSidebarActivity | undefined {
  const { enabled } = useKasWorkflowsEnabled()
  const { data } = useQuery({
    queryKey: KAS_STATE_KEY,
    queryFn: readKasState,
    enabled: enabled && !!slotKey,
    select: (snap: KasRunsSnapshot) => summarizeSidebarActivity(snap.runs ?? [], slotKey),
  })
  return enabled ? data : undefined
}

/**
 * Whether chat *slotKey* has a Kiro Workflows run, finished ones included: in
 * the shared live state, or in the chat's own run listing (`useKasChatRuns`,
 * read once), which also holds the runs of earlier gateway lives. The side
 * panel puts its Workflows tab on the strip on it. False, with no request,
 * until the preview is on and the gateway answers `kas`.
 */
export function useKasChatHasRuns(slotKey: string): boolean {
  const { enabled } = useKasWorkflowsEnabled()
  const { data } = useQuery({
    queryKey: KAS_STATE_KEY,
    queryFn: readKasState,
    enabled: enabled && !!slotKey,
    select: (snap: KasRunsSnapshot) => (snap.runs ?? []).some(r => r.slotKey === slotKey),
  })
  const listed = useKasChatRuns(slotKey, enabled)
  return enabled && (data === true || (listed.data?.runs ?? []).length > 0)
}

/**
 * The held approvals (step tool approvals and plan approvals) of the runs that
 * report into ONE chat slot. An approval is tied to its run by `workflowId`;
 * the snapshot's runs carry the `slotKey`, so this joins the two. Pure, so the
 * `select` below and the composer card are both tested without a client.
 */
export function approvalsForSlot(snap: KasRunsSnapshot, slotKey: string): KasApproval[] {
  const ids = new Set((snap.runs ?? []).filter(r => r.slotKey === slotKey).map(r => r.workflowId))
  return (snap.approvals ?? []).filter(a => ids.has(a.workflowId))
}

/** An approval above the composer, with the run and step that ask: a chat can have several of both. */
export type KasComposerApproval = KasApproval & { asker: string | null }

/** `approvalsForSlot`, each with its asker, whose run is named as its dock row names it. */
export function composerApprovals(snap: KasRunsSnapshot, slotKey: string): KasComposerApproval[] {
  const runs = (snap.runs ?? []).filter(r => r.slotKey === slotKey)
  const marks = twinMarks(dockRuns(runs))
  return approvalsForSlot(snap, slotKey).map(approval => ({
    ...approval,
    asker: approvalAsker(approval, runs.find(r => r.workflowId === approval.workflowId), { mark: marks.get(approval.workflowId) }),
  }))
}

/**
 * Gap 9: this chat's held KAS approvals, for a nested card ABOVE the composer,
 * so a step waiting on a person can be answered without hunting for the run
 * card (which scrolls away). Uses the ONE shared live state (react-query dedupes
 * on `KAS_STATE_KEY`), narrowed to this slot's runs. Inert — no request, no
 * approvals — unless the KAS preview is on and this chat has a slot key.
 */
export function useKasComposerApprovals(slotKey: string | null | undefined): KasComposerApproval[] {
  const { enabled } = useKasWorkflowsEnabled()
  const { data } = useQuery({
    queryKey: KAS_STATE_KEY,
    queryFn: readKasState,
    enabled: enabled && !!slotKey,
    select: (snap: KasRunsSnapshot) => composerApprovals(snap, slotKey as string),
  })
  return enabled ? (data ?? []) : []
}

/**
 * The status of one step of one of a chat's runs, for that step's note rows in
 * the chat: from the shared live state while it holds the run, else from the
 * chat's own run listing (`useKasChatRuns`, read once), so a finished run's
 * notes still show how the step ended. `select` narrows the state to this one
 * string, so a re-read that leaves the step as it was re-renders no row. Null,
 * with no request, until the gateway answers `kas`, and when neither read lists
 * the step.
 */
export function useKasStepStatus(
  slotKey: string | null | undefined,
  workflowId: string | null | undefined,
  nodeId: string | null | undefined,
): string | null {
  const { enabled } = useKasWorkflowsEnabled()
  const on = enabled && !!workflowId && !!nodeId
  const { data: live } = useQuery({
    queryKey: KAS_STATE_KEY,
    queryFn: readKasState,
    enabled: on,
    select: (snap: KasRunsSnapshot) => stepStatusIn(snap.runs ?? [], workflowId as string, nodeId as string),
  })
  const listed = useKasChatRuns(slotKey, on)
  if (!on) return null
  return live ?? stepStatusIn(listed.data?.runs ?? [], workflowId as string, nodeId as string)
}
