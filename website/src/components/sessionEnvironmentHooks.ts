import { useQuery, type QueryClient } from '@tanstack/react-query'
import { useEffect, useMemo, useRef } from 'react'
import { useTranslation } from 'react-i18next'
import { api, type RunnerAvailability, type SessionEnvironmentStartStage, type SlotEnvironment } from '../api/client'
import { ApiError, apiErrorCode } from '../api/apiError'
import { fmtElapsed, fmtNumber } from '../i18n/format'

/* The slot-environment query and the hooks other surfaces read it through.
 * Kept apart from SessionEnvironmentChip so the chat bundle can import these
 * without pulling the chip (and its popover/health card) in eagerly: the
 * chip itself is lazy-loaded at its render site. */

/** Start-stage poll cadence; also what ticks the elapsed time on the chip. */
export const START_POLL_MS = 1000

/** Static keys (no template literal) so the i18n gates can see every one. */
function stageText(t: (key: string) => string, stage: SessionEnvironmentStartStage): string {
  switch (stage) {
    case 'checking': return t('sessionEnvironments.picker.stage.checking')
    case 'waiting_for_runner': return t('sessionEnvironments.picker.stage.waiting_for_runner')
    case 'provisioning': return t('sessionEnvironments.picker.stage.provisioning')
    case 'connecting': return t('sessionEnvironments.picker.stage.connecting')
    case 'starting_agent': return t('sessionEnvironments.picker.stage.starting_agent')
    default: return t('sessionEnvironments.picker.stage.checking')
  }
}

/** What a start waiting for a server runner waits on, as one line, or ''. An
 *  empty pool says so at once, with the way out; a busy one gives the place in
 *  line and, once the pool has one, its typical wait. */
export function runnerAvailabilityNote(
  t: (key: string, values?: Record<string, string>) => string,
  a: RunnerAvailability | undefined,
): { text: string; empty: boolean } | null {
  if (!a) return null
  const pool = a.pool
  const position = fmtNumber(a.position)
  let text: string
  let empty = false
  if (a.runners_online === 0 && !a.autoscales) {
    text = t('sessionEnvironments.picker.availability.none', { pool })
    empty = true
  } else if (a.runners_online === 0) {
    text = t('sessionEnvironments.picker.availability.scaling', { pool })
  } else if (a.free === 0) {
    text = t('sessionEnvironments.picker.availability.busy', {
      pool, used: fmtNumber(a.in_use), capacity: fmtNumber(a.capacity), position,
    })
  } else {
    text = t('sessionEnvironments.picker.availability.waiting', { pool, position })
  }
  if (!empty && a.typical_wait_seconds) {
    text += ' ' + t('sessionEnvironments.picker.availability.typicalWait', {
      wait: fmtElapsed(a.typical_wait_seconds * 1000, { wholeSeconds: true }),
    })
  }
  return { text, empty }
}

export const slotEnvironmentQueryKey = (slot: string) => ['slot-environment', slot] as const

/** Name the place a chat is about to be bound to, while `api.setChatSlotEnvironment`
 *  is out, so the chat never reads as this machine meanwhile. Follow it with
 *  `publishSlotEnvironment`, or with a reset of the query when the save fails. */
export async function expectSlotEnvironment(
  queryClient: QueryClient, slot: string, expected: Pick<SlotEnvironment, 'provider' | 'profile' | 'runs_on'>,
): Promise<void> {
  const queryKey = slotEnvironmentQueryKey(slot)
  await queryClient.cancelQueries({ queryKey })
  queryClient.setQueryData<SlotEnvironment>(queryKey, (old) => ({ ...old, profiles: old?.profiles ?? [], ...expected }))
}

/** Land a saved environment choice in every reader of `slot`'s query. Whoever
 *  calls `api.setChatSlotEnvironment` calls this with its answer: the record a
 *  mounted chat already read names the old place, and nothing else re-reads it. */
export async function publishSlotEnvironment(
  queryClient: QueryClient, slot: string, result: { profile: string | null; applies: string },
): Promise<void> {
  const queryKey = slotEnvironmentQueryKey(slot)
  // A read started before the switch would land the old choice over this one.
  await queryClient.cancelQueries({ queryKey })
  const old = queryClient.getQueryData<SlotEnvironment>(queryKey)
  const row = old?.profiles?.find((p) => p.id === result.profile)
  if (old?.profile === result.profile && result.applies !== 'next_message') {
    // Already named (`expectSlotEnvironment`): only the read is owed.
    void queryClient.invalidateQueries({ queryKey })
    return
  }
  if (old && result.applies !== 'next_message' && result.profile !== null && !row) {
    // A choice the record does not list (a shared session) has no name here yet:
    // drop the record, so the chat shows no place until the read names it.
    void queryClient.resetQueries({ queryKey })
    return
  }
  if (old) {
    queryClient.setQueryData<SlotEnvironment>(queryKey, result.applies === 'next_message'
      ? { ...old, next: result.profile === old.profile ? null : { profile: result.profile } }
      // The name and runner on record belong to the previous choice.
      : { ...old, profile: result.profile, provider: row?.provider ?? null, profile_name: null, runs_on: null })
  }
  void queryClient.invalidateQueries({ queryKey })
}

/** The read's plain non-owner refusal (a Shared Crew guest): the same answer on
 *  every attempt, and read as "this chat runs here". */
export function isOwnerOnlyRefusal(error: unknown): boolean {
  return error instanceof ApiError && error.status === 403 && apiErrorCode(error) === 'owner_only'
}

const SLOT_ENVIRONMENT_RETRIES = 2

/** Every reader of the shared query retries alike: whichever mounts first sets
 *  the fetch's options, and one failed read must not replace a local chat's Files.
 *  The `owner_only` refusal is final, so it is never retried. */
export const SLOT_ENVIRONMENT_RETRY = {
  retry: (failureCount: number, error: Error) => failureCount < SLOT_ENVIRONMENT_RETRIES && !isOwnerOnlyRefusal(error),
  retryDelay: 250,
} as const

type RemoteEnvironment = { profile: string; name: string; workdir: string; provider?: string }

/** Only an explicit successful local placement (or the read's `owner_only`
 *  refusal: a caller that cannot bind chats) permits gateway file/shell access.
 *  Undefined means unread, loading or failed, including a failed refresh of a
 *  cached local record. Shares the chip's query. */
export function useSlotEnvironmentPlacement(slot: string | null | undefined) {
  const { data, isSuccess, error } = useQuery({
    queryKey: slotEnvironmentQueryKey(slot ?? ''),
    queryFn: () => api.chatSlotEnvironment(slot ?? ''),
    enabled: !!slot,
    staleTime: 30_000,
    // A chat bound from another tab must not keep reading as local here.
    refetchOnWindowFocus: 'always',
    ...SLOT_ENVIRONMENT_RETRY,
  })
  const id = data?.profile
  const match = id ? data?.profiles?.find((p) => p.id === id) : undefined
  // A caller the read refuses as not the owner cannot bind chats, so for it every
  // chat runs here, as on main; a retry would meet the same refusal.
  const ownerOnly = isOwnerOnlyRefusal(error)
  const remote = useMemo<RemoteEnvironment | null | undefined>(() => {
    // No chat (the active one was just closed): nothing can be remote.
    if (!slot) return null
    if (ownerOnly) return null
    if (!isSuccess) return undefined
    if (id === null) return null
    if (typeof id !== 'string' || !id) return undefined
    return { profile: id, name: match?.name ?? id, workdir: match?.workdir ?? '', provider: data?.provider ?? match?.provider }
  }, [slot, ownerOnly, isSuccess, id, match?.name, match?.workdir, data?.provider, match?.provider])
  return { remote, error: ownerOnly ? null : error }
}

/** For a hand-off that runs a command on this machine for ``slot``'s chat (a
 *  `!` command, Run in terminal): true only once the chat is confirmed to run
 *  here, false when it runs on a profile, undefined while unread or failed. A
 *  caller the read refuses as not the owner cannot bind chats, so for it every
 *  chat runs here, as on main. */
export function useSlotRunsHere(slot: string | null | undefined): boolean | undefined {
  const { remote } = useSlotEnvironmentPlacement(slot)
  if (remote === null) return true
  if (remote) return false
  return undefined
}

/** Whether ``slot``'s chat is confirmed to run on this machine: a chat bound to a
 *  remote executor never does, and an unread placement is not yet known to be
 *  local. For a menu row that opens a path in a local program, which would open
 *  another copy of a file the chat worked on elsewhere. Whether the transcript is
 *  writable plays no part. */
export function useChatRunsHere(slot: { key: string; executor?: string } | null | undefined): boolean {
  const local = !!slot && slot.executor !== 'remote'
  const runsHere = useSlotRunsHere(local ? slot.key : null)
  return local && runsHere === true
}

/** The project folder relative paths in ``slot``'s transcript are joined to, or
 *  null. Only for a chat confirmed to run on this machine: a remote chat's
 *  project names a folder on another machine, and an unread placement is not
 *  yet known to be local. Null keeps the backend's own resolution. */
export function useChatProjectDir(
  slot: { key: string; project?: string; executor?: string } | null | undefined,
): string | null {
  const local = !!slot && slot.executor !== 'remote'
  const runsHere = useSlotRunsHere(local ? slot.key : null)
  return local && runsHere === true && slot.project ? slot.project : null
}

/** Display-only remote label. Actions must use the placement hook to distinguish
 *  confirmed local from unknown. */
export function useSlotRemoteEnvironment(slot: string | null | undefined): RemoteEnvironment | null {
  return useSlotEnvironmentPlacement(slot).remote ?? null
}

/** "Starting session environment · 22 s" while ``slot``'s remote environment is starting
 *  during a running turn, else null. Shares the chip's query, so the turn
 *  indicator and the chip read one poll. */
export function useEnvironmentStartLabel(
  slot: string | null | undefined,
  running: boolean,
  /** The session has replied before, so its environment connected at least once. */
  connectedBefore = false,
): EnvironmentStart | null {
  const { t } = useTranslation()
  const { data, dataUpdatedAt, refetch } = useQuery({
    queryKey: slotEnvironmentQueryKey(slot ?? ''),
    queryFn: () => api.chatSlotEnvironment(slot ?? ''),
    enabled: !!slot && running,
    staleTime: 30_000,
    ...SLOT_ENVIRONMENT_RETRY,
    refetchInterval: (query) => (running && query.state.data?.profile ? START_POLL_MS : false),
  })
  // The cached record predates the turn: read at once when a turn starts. A read
  // already in flight answers it (enabling this query starts one for a stale
  // record), so join that read: cancelling it would send the same request again.
  const wasRunning = useRef(false)
  useEffect(() => {
    if (running && !wasRunning.current && slot) void refetch({ cancelRefetch: false })
    wasRunning.current = running
  }, [running, slot, refetch])
  // When this turn began, for the gap before the first reported stage.
  const turnStarted = useRef(0)
  if (running && !turnStarted.current) turnStarted.current = Date.now()
  if (!running) turnStarted.current = 0
  const remote = running && !!data?.profile
  // A reconnect (a prior reply, or the gateway's flag for the chip, which has
  // no transcript) shows as a normal turn unless it has to provision compute.
  const reconnecting = (connectedBefore || !!data?.starting?.reconnect)
    && data?.starting?.stage !== 'provisioning'
    && !(data?.starting?.entered ?? []).includes('provisioning')
  const reported = remote && !reconnecting ? data?.starting ?? null : null
  // Not attached and nothing reported yet: show the first stage.
  const pendingSetup = remote && !reconnecting && !reported && data?.attached === false
  const stageKey: SessionEnvironmentStartStage | null = reported?.stage ?? (pendingSetup ? 'checking' : null)
  const entered = reported?.entered
  const availability = stageKey === 'waiting_for_runner' ? reported?.availability : undefined
  const sincePoll = Math.max(0, Date.now() - dataUpdatedAt)
  // The ONE timer: how long the current step has run (shown on that step).
  const stageMs = reported
    ? reported.stage_elapsed_s * 1000 + sincePoll
    : pendingSetup ? Date.now() - turnStarted.current : 0
  const elapsed = stageKey ? fmtElapsed(stageMs) : ''
  const stage = stageKey ? stageText(t, stageKey) : ''
  const profileName = data?.profile_name || (data?.profiles?.find((p) => p.id === data?.profile)?.name ?? data?.profile ?? '')
  const label = stageKey ? t('sessionEnvironments.picker.startingHeader', { name: profileName }) : ''
  // Stable identity between polls for the memoized footer.
  const note = runnerAvailabilityNote(t, availability)
  const noteText = note?.text ?? ''
  const noteEmpty = !!note?.empty
  return useMemo(() => {
    if (!stageKey || !label) return null
    // Waiting for a free runner is shown only to a start that waited.
    const order = START_STAGE_ORDER.filter(key => key !== 'waiting_for_runner'
      || stageKey === key || (entered ?? []).includes(key))
    const current = order.indexOf(stageKey)
    // Every earlier stage is done, entered or not: a skipped one still has its
    // outcome (a running workspace is started).
    const steps = order.map((key, i): EnvironmentStartStep => ({
      key,
      label: stageText(t, key),
      state: i === current ? 'current' : i > current ? 'pending' : 'done',
    }))
    return { label, stage, elapsed, steps, note: noteText, noteEmpty }
  }, [label, stage, elapsed, stageKey, entered, t, noteText, noteEmpty])
}

const START_STAGE_ORDER: SessionEnvironmentStartStage[] = ['checking', 'waiting_for_runner', 'provisioning', 'connecting', 'starting_agent']

export interface EnvironmentStartStep {
  key: SessionEnvironmentStartStage
  label: string
  state: 'done' | 'skipped' | 'current' | 'pending'
}

export interface EnvironmentStart {
  /** "Setting up Coder MicroVM (dev)": the heading, with no timer of its own. */
  label: string
  /** The current stage alone, for live regions (the label ticks every second). */
  stage: string
  elapsed: string
  steps: EnvironmentStartStep[]
  /** While waiting for a server runner: what the wait is on, or ''. */
  note?: string
  /** The note says the pool has no runner online: another pool is the way out. */
  noteEmpty?: boolean
}
