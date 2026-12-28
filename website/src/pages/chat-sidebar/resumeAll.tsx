/** Resume every interrupted idle session at once: the count the row shows, the
 *  one write (`useResumeAll`), and the shelf row that drives it
 *  (`renderResumeAllRow`).
 *
 *  A gateway restart or a run of backend errors leaves many sessions with a turn
 *  that ended without a reply -- the state behind the composer's Resume button
 *  and the sidebar row's "interrupted" cue. Pressing Resume in each tab is the
 *  chore this row removes: one press calls `POST /api/chat/slots/resume-all`,
 *  which answers at once with the run's id and runs the Continue path on every
 *  such session in the background, a few at a time: the next session starts as
 *  an earlier one's turn ends. Above `RESUME_ALL_CONFIRM_ABOVE` sessions the
 *  press asks first, since every one of them starts a turn. The row stays
 *  pending until the run's outcome arrives as a `resume_all_done` frame (the
 *  rows themselves move with the ordinary slots push meanwhile, and a session
 *  the run has not reached yet says it is waiting, `resumeAllWaiting`). The frame can
 *  arrive before the 202 has been read -- a short run finishes in milliseconds
 *  -- so the hook keeps each outcome it hears while its request is open, by run
 *  id, and settles from the one the 202 names. A press while a run is in
 *  flight -- another tab's -- gets 409 `resume_all_running` with that run's id
 *  and total; the row then follows that run and says it is already going.
 *
 *  It is a row in the search dock's SHELF, not a third control in the search
 *  row's trailing cluster: AUTOSDE max-two-buttons-per-row grandfathers that
 *  cluster but forbids growing it (the "Pause all filters" row went into the
 *  menu for the same reason). The shelf already carries the list-level notices
 *  in the same `role="status"` grammar (`folderReorderHint`), so the row reads
 *  as one of them: a sentence with the count, and the one action beside it.
 *
 *  Each session the row names has its own Resume beside its name, for someone
 *  who wants some of them back and not the rest. It is the composer's Resume
 *  for that one session (`POST /api/chat/slots/{slot}/continue`, the same
 *  `continue_slot_turn` the run calls), so it needs no run and no
 *  confirmation. Any refusal of it, a code a run calls benign included, is a
 *  line in the problems notice, because the press failed. While such a press
 *  waits for its turn to start, the bulk Resume waits too, so the two never
 *  race for one session. The presses are not `useContinuePress`, which holds
 *  one slot per hook: the row must know at once whether any of its sessions
 *  waits, and per-line hooks would keep a second copy of that set here. It
 *  takes the hook's backstop (`RESUME_ONE_BACKSTOP_MS`) instead.
 *
 *  The row has a close button for someone who does not want to resume what it
 *  lists. It hides the row for those sessions (`lib/resumeAllDismissed`, kept in
 *  the browser); a session that becomes interrupted afterwards brings it back
 *  with that session alone. The sessions stay interrupted and keep their own
 *  Resume.
 *
 *  Every session the outcome line counts as not resumed is named once. The
 *  ones the owner must act on are named in the problems notice below the row.
 *  The rest, the benign skips, are named under the outcome line with the reason
 *  the run left each alone. A skipped session that is still interrupted after
 *  the line clears keeps a reason that still holds under its name in the list
 *  of sessions a press would resume. */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useMutation } from '@tanstack/react-query'
import { RotateCcw, X } from 'lucide-react'
import { api } from '../../api/client'
import ErrorNotice from '../../components/ErrorNotice'
import { useConfirm } from '../../components/ConfirmDialog'
import { MORE_BELOW_MASK } from '../../components/ModelEffortDropdown'
import { Btn } from '../../components/ui'
import { SPINNER_BACKSTOP_MS } from '../../hooks/useContinuePress'
import { useScrollEdgesY } from '../../hooks/useScrollEdges'
import { crewModeEnabled } from '../../lib/crewMode'
import { readResumeAllDismissed, writeResumeAllDismissed } from '../../lib/resumeAllDismissed'
import { RESUME_ALL_DONE_EVENT } from '../../lib/resumeAllEvent'
import { setResumeAllWaiting } from '../../lib/resumeAllWaiting'
import { i18nT } from '../../i18n/t'
import { slotIsRemoteBound } from '../../store/slotIdentity'
import { offlineProps } from '../../utils/offline'
import type { Slot } from './types'
import type { SidebarScope } from './scope'

/** How long the outcome line stays after a run before the row returns to
 *  its count (or disappears, once the slots push has cleared the badge). */
export const RESUME_ALL_RESULT_MS = 6000

/** Above this many sessions a press asks for confirmation first: each one
 *  starts an agent turn and spends credits, and a few is what a restart
 *  usually leaves. */
export const RESUME_ALL_CONFIRM_ABOVE = 5

/** How many resumed turns the server runs at once, the number the
 *  confirmation names. The server's `RESUME_ALL_MAX_RUNNING`
 *  (`dashboard/chat_resume_all.py`); `test_chat_resume_all.py` holds the two
 *  equal. */
export const RESUME_ALL_MAX_RUNNING = 4

/** The backstop on a run's wait, per session. The run starts a few sessions at
 *  a time and the next one only as an earlier turn ends, so a long run is
 *  normal; a lost frame is not, because frames only go missing while the
 *  socket is down, and the row stops waiting the moment it goes down. */
export const RESUME_ALL_PENDING_PER_SESSION_MS = 5 * 60_000

/** How long the row waits for a run's outcome frame before giving the button
 *  back, whatever else happens. A press after that, with the run still going,
 *  gets the 409 and follows the run again. */
export function resumeAllPendingCeilingMs(total: number): number {
  return 60_000 + Math.max(0, total) * RESUME_ALL_PENDING_PER_SESSION_MS
}

/** How long one session's own Resume says it is resuming when its press
 *  neither starts the turn nor is refused: the composer's Resume backstop
 *  (`useContinuePress`). A slots push showing the turn running ends it first. */
export const RESUME_ONE_BACKSTOP_MS = SPINNER_BACKSTOP_MS

/** The 409 a press gets while another press's run is still going. */
export const RESUME_ALL_RUNNING_CODE = 'resume_all_running'

/** The sessions the server will act on, read from the same slots payload the
 *  rows render: idle AND flagged interrupted by the transcript scan, unless the
 *  interruption is older than the server's bulk-Resume window
 *  (`interrupted_stale`): such a session keeps its row cue and its own Resume
 *  button but is not offered here. Peer rows
 *  (`peer_id`) belong to another gateway and never count -- the request goes to
 *  this one, and a read-only row (`slotIsRemoteBound`) never runs. A row
 *  still reporting live sub-agents is left out here and by the server's
 *  candidate set alike, so the count on the button is the `total` the server
 *  answers. */
export function interruptedIdleSlots(slots: Slot[]): Slot[] {
  return slots.filter(s => !!s.interrupted && !s.interrupted_stale && !s.running && !s.subagents_running && !s.peer_id && !slotIsRemoteBound(s))
}

export type ResumeAllResult = {
  ok: boolean
  total: number
  run_id?: string
  resumed: string[]
  skipped: { slot: string; code: string }[]
  failed: { slot: string; error: string }[]
  cancelled?: boolean
}

/** Skip codes that need nothing from anyone: the session moved on between the
 *  count and its dispatch (it finished, started, queued a message this process
 *  will drain on its own, began stopping, closed, or started sub-agents). A queue
 *  a restart restored from disk is no skip: the run resumes that session. Every other skip, and every failure, is one
 *  the owner must act on, so the row reports it through `ErrorNotice`. */
const BENIGN_SKIP_CODES = [
  'turn_not_failed', 'slot_running', 'slot_queue_pending', 'slot_stopping',
  'slot_not_found', 'slot_subagents_running',
] as const
export type ResumeAllBenignSkipCode = typeof BENIGN_SKIP_CODES[number]
export const RESUME_ALL_BENIGN_SKIPS: ReadonlySet<string> = new Set(BENIGN_SKIP_CODES)

/** One session a run left alone for a benign reason, by its skip code. */
export type ResumeAllSkip = { slot: string; code: ResumeAllBenignSkipCode }

/** The benign skips in *res*, in the order the server listed them. They need
 *  nothing from the owner, so they stay out of the problems notice, but the
 *  outcome line counts them as not resumed and the row names them under it. */
export function resumeAllSkips(res: ResumeAllResult): ResumeAllSkip[] {
  return res.skipped.filter((s): s is ResumeAllSkip => RESUME_ALL_BENIGN_SKIPS.has(s.code))
}

/** Why a run left a session alone, written under the session's name. It says
 *  only that cause, never what a later press will do with the session. */
export function resumeAllSkipText(code: ResumeAllBenignSkipCode): string {
  switch (code) {
    case 'turn_not_failed': return i18nT('pages.chatSidebar.resume_all_skip_finished')
    case 'slot_running': return i18nT('pages.chatSidebar.resume_all_skip_running')
    case 'slot_queue_pending': return i18nT('pages.chatSidebar.resume_all_skip_queued')
    case 'slot_stopping': return i18nT('pages.chatSidebar.resume_all_skip_stopping')
    case 'slot_not_found': return i18nT('pages.chatSidebar.resume_all_skip_closed')
    case 'slot_subagents_running': return i18nT('pages.chatSidebar.resume_all_skip_subagents')
  }
}

/** What stopped a session that the owner must act on. */
export type ResumeAllProblemReason = 'start_repeat' | 'approval' | 'empty' | 'error' | 'other'

/** One session the problems notice names: a run's failure or a run's skip the
 *  owner must act on, or any refusal of that session's own Resume. A refused
 *  press with a benign code keeps the code, so its line gives the same reason
 *  a run gives under the session's name. */
export type ResumeAllProblem =
  | { slot: string; reason: ResumeAllProblemReason }
  | { slot: string; reason: 'skipped'; code: ResumeAllBenignSkipCode }

/** What stopped a session, from the refusal code `continue_slot_turn` gave
 *  it: a run's skip or one session's own press alike. No code means the
 *  request itself failed. */
export function resumeAllProblemReason(code: string): ResumeAllProblemReason {
  if (!code) return 'error'
  if (code === 'session_start_repeat') return 'start_repeat'
  if (code === 'slot_approval_pending') return 'approval'
  if (code === 'slot_empty') return 'empty'
  return 'other'
}

/** The sessions in *res* that need the owner: every failure, and every skip
 *  outside `RESUME_ALL_BENIGN_SKIPS`, in the order the server listed them. */
export function resumeAllProblems(res: ResumeAllResult): ResumeAllProblem[] {
  const out: ResumeAllProblem[] = []
  for (const { slot, code } of res.skipped) {
    if (RESUME_ALL_BENIGN_SKIPS.has(code)) continue
    out.push({ slot, reason: code ? resumeAllProblemReason(code) : 'other' })
  }
  for (const { slot } of res.failed) out.push({ slot, reason: 'error' })
  return out
}

/** The problem one session's own Resume reports when the gateway refuses the
 *  press. Every refusal is a failed request, so every one is a problem, a
 *  benign code included: it keeps the code for the skip reason. */
export function resumeOneProblem(slot: string, code: string): ResumeAllProblem {
  return RESUME_ALL_BENIGN_SKIPS.has(code)
    ? { slot, reason: 'skipped', code: code as ResumeAllBenignSkipCode }
    : { slot, reason: resumeAllProblemReason(code) }
}

/** The problems list's own box: exactly six lines (`leading-4` sets 16px lines,
 *  `max-h-24` is 96px), scrolling past that, so a long list never pushes the
 *  notice's controls off the panel and the box's edge falls between two lines,
 *  never through one. */
export const RESUME_ALL_PROBLEMS_MESSAGE_CLASS = 'block whitespace-pre-line leading-4 max-h-24 overflow-y-auto'

/** One line per problem: the session's title, then what stopped it. */
export function resumeAllProblemText(problems: ResumeAllProblem[], titleOf: (key: string) => string): string {
  const reasonText = (p: ResumeAllProblem): string => {
    switch (p.reason) {
      case 'skipped': return resumeAllSkipText(p.code)
      case 'start_repeat': return i18nT('pages.chatSidebar.resume_all_reason_start_repeat')
      case 'approval': return i18nT('pages.chatSidebar.resume_all_reason_approval')
      case 'empty': return i18nT('pages.chatSidebar.resume_all_reason_slot_empty')
      case 'error': return i18nT('pages.chatSidebar.resume_all_reason_error')
      default: return i18nT('pages.chatSidebar.resume_all_reason_other')
    }
  }
  return problems.map(p => `${titleOf(p.slot)}: ${reasonText(p)}`).join('\n')
}

type Refusal = { status: number; code: string; runId: string; total: number }

/** Status, JSON `code`, `run_id` and `total` of a failed request, each empty
 *  (or 0) when absent. */
function refusalOf(e: unknown): Refusal {
  const r = e as { status?: unknown; body?: unknown }
  const status = typeof r?.status === 'number' ? r.status : 0
  const none: Refusal = { status, code: '', runId: '', total: 0 }
  if (typeof r?.body !== 'string') return none
  try {
    const b = JSON.parse(r.body) as { code?: unknown; run_id?: unknown; total?: unknown }
    return {
      status,
      code: typeof b.code === 'string' ? b.code : '',
      runId: typeof b.run_id === 'string' ? b.run_id : '',
      total: typeof b.total === 'number' && b.total > 0 ? b.total : 0,
    }
  } catch { return none }
}

/** The owner gate refusing the viewer: this row's route is owner-only, and a
 *  non-owner dashboard session cannot fix that by retrying, so its notice
 *  names the owner gate instead of the raw refusal. */
export function isOwnerOnlyRefusal(e: unknown): boolean {
  const { status, code } = refusalOf(e)
  return status === 403 && code === 'owner_only'
}

/** What the failure notice says under its title. Never the server's own text
 *  ("Internal Server Error" tells the owner nothing): the owner gate gets its
 *  own sentence, and every other failure says nothing was resumed and what to
 *  do next. */
export function resumeAllErrorText(e: unknown): string {
  return isOwnerOnlyRefusal(e)
    ? i18nT('pages.chatSidebar.resume_all_owner_only')
    : i18nT('pages.chatSidebar.resume_all_failed_next')
}

type WaitedRun = { id: string; total: number; adopted: boolean }

/** The row's state: the candidate count, the write, and the run it waits on. While the
 *  gateway is still restoring sessions (*restoring*) there is no count: it would change
 *  with every chat that comes back, and a press would leave the later ones out. */
export function useResumeAll({ localSlots, connected, restoring = false }: { localSlots: Slot[]; connected: boolean; restoring?: boolean }) {
  // The sessions whose banner the user closed. They stay interrupted on the
  // server and keep their own Resume; they only drop out of this row's count.
  const [dismissed, setDismissed] = useState<ReadonlySet<string>>(() => readResumeAllDismissed())
  const candidates = useMemo(
    () => (restoring ? [] : interruptedIdleSlots(localSlots).filter(s => !dismissed.has(s.key))),
    [localSlots, dismissed, restoring],
  )
  const count = candidates.length
  // A closed session that is no longer interrupted (resumed, or its turn
  // answered) leaves the set, so interrupting it again announces it again.
  useEffect(() => {
    const settled = localSlots.filter(s => dismissed.has(s.key) && !s.interrupted)
    if (settled.length === 0) return
    const next = new Set(dismissed)
    for (const s of settled) next.delete(s.key)
    setDismissed(next)
    writeResumeAllDismissed(next)
  }, [localSlots, dismissed])
  const { confirm, confirmDialog } = useConfirm()
  // The sessions counted at the press that the run has not reached yet: the
  // rows that say they are waiting while the run is pending. A session leaves
  // the list for good once a slots push shows it running or no longer
  // interrupted, so one whose resumed turn failed again reads Resume again.
  const pressedKeysRef = useRef<string[]>([])
  // The connection after the confirmation, which can stay open across a
  // dropped socket.
  const connectedRef = useRef(connected)
  connectedRef.current = connected
  // The outcome of the LAST run, shown for a few seconds in place of the
  // count. Kept as data, not prose, so the row renders it in the active
  // language even if the language switches while it is up.
  const [result, setResult] = useState<ResumeAllResult | null>(null)
  const [error, setError] = useState('')
  const [dismissError, setDismissError] = useState(false)
  // The sessions the last run left for the owner to act on. Kept until
  // dismissed or the next press, not for the outcome line's six seconds.
  const [problems, setProblems] = useState<ResumeAllProblem[]>([])
  // Why the last run left each session alone, for the benign skips. Kept past
  // the outcome line, so a session still interrupted after the run says why
  // under its name. A session leaves the map once a slots push shows it
  // running, no longer interrupted or gone (a queued skip also once its queue
  // is empty), so a later interruption starts clean.
  // A `slot_not_found` is not kept: a row still listed under that key is a
  // same-name replacement, which the next press tries, not a closed session.
  // Nor is a `turn_not_failed`: a row still interrupted after it is one the
  // next press tries, by the same transcript scan.
  const [skipCodes, setSkipCodes] = useState<ReadonlyMap<string, ResumeAllBenignSkipCode>>(() => new Map())
  const settle = (res: ResumeAllResult) => {
    setResult(res)
    setProblems(resumeAllProblems(res))
    setSkipCodes(new Map(resumeAllSkips(res).filter(s => s.code !== 'slot_not_found' && s.code !== 'turn_not_failed').map(s => [s.slot, s.code])))
  }
  useEffect(() => {
    if (skipCodes.size === 0) return
    const byKey = new Map(localSlots.map(s => [s.key, s]))
    const kept = [...skipCodes].filter(([key, code]) => {
      const row = byKey.get(key)
      return !!row && !row.running && !!row.interrupted && !(code === 'slot_queue_pending' && row.queue_depth === 0)
    })
    if (kept.length !== skipCodes.size) setSkipCodes(new Map(kept))
  }, [localSlots, skipCodes])
  // The run this row waits on: its id, its candidate count, and whether it is
  // another press's run that this press found already going (the 409).
  // The ref is written where the 202/409 body is read, not from render: the
  // outcome frame is a separate macrotask and must see the id at once.
  const [waited, setWaited] = useState<WaitedRun | null>(null)
  const waitedRef = useRef<WaitedRun | null>(null)
  // The outcome frames heard while this row's request is open, by run id. The
  // 202 or 409 names its run, and that run can finish before the answer is
  // read. More than one run can: the server's one-run guard ends when a run's
  // dispatch is done, not when its 202 reaches this tab, so another tab's run
  // can start and finish in between. Emptied when the answer is read, so no
  // frame carries over to a later press.
  const earlyRef = useRef<Map<string, ResumeAllResult>>(new Map())
  const requestOpenRef = useRef(false)
  const setWait = (next: WaitedRun | null) => {
    waitedRef.current = next
    setWaited(next)
  }
  // Wait on *run*, or settle at once if its outcome frame already arrived.
  const follow = (run: WaitedRun) => {
    const early = run.id ? earlyRef.current.get(run.id) : undefined
    earlyRef.current.clear()
    if (early) {
      setWait(null)
      settle(early)
      return
    }
    setWait(run)
  }
  const mutation = useMutation({
    // The count came through `crewModeView`, which reads whether this build offers
    // conductor mode; the press says it so the server counts the same rows.
    // It names the sessions it counted, so the run never reaches a session that
    // became interrupted after the press (or while its confirmation was open).
    mutationFn: (keys: string[]) => api.chatSlotsResumeAll(crewModeEnabled(), keys),
    onSuccess: (res) => {
      requestOpenRef.current = false
      setError('')
      if (!res.run_id || res.total === 0) {
        earlyRef.current.clear()
        setResult({ ok: true, total: 0, resumed: [], skipped: [], failed: [] })
        return
      }
      follow({ id: res.run_id, total: res.total, adopted: false })
    },
    onError: (e) => {
      requestOpenRef.current = false
      setResult(null)
      const { status, code, runId, total } = refusalOf(e)
      if (status === 409 && code === RESUME_ALL_RUNNING_CODE) {
        // Another press's run: its candidates are not the ones this tab counted.
        pressedKeysRef.current = []
        setResumeAllWaiting([])
        follow({ id: runId, total, adopted: true })
        return
      }
      earlyRef.current.clear()
      setError(resumeAllErrorText(e))
    },
  })
  // Always listening, not only while a run is awaited. The frame of the run
  // this row waits on (matched by id; a 409 with no id to match takes any
  // outcome) settles it. Any other frame with an id is kept by its run id
  // while the request is open, for the 202 or 409 that will name it.
  useEffect(() => {
    const onDone = (ev: Event) => {
      const detail = (ev as CustomEvent<ResumeAllResult>).detail
      if (!detail || typeof detail !== 'object') return
      const current = waitedRef.current
      if (current && (!current.id || detail.run_id === current.id)) {
        waitedRef.current = null
        setWaited(null)
        settle(detail)
        return
      }
      if (!requestOpenRef.current || typeof detail.run_id !== 'string' || !detail.run_id) return
      earlyRef.current.set(detail.run_id, detail)
    }
    window.addEventListener(RESUME_ALL_DONE_EVENT, onDone)
    return () => window.removeEventListener(RESUME_ALL_DONE_EVENT, onDone)
  }, [])
  // Frames are one-shot, and one sent while the socket is down never arrives:
  // never wait while it is down, whether it went down during the wait or before
  // the 202 installed it. A press once it is back gets the 409 while the run is
  // still going, and follows it again.
  useEffect(() => {
    if (connected || !waited) return
    waitedRef.current = null
    setWaited(null)
  }, [connected, waited])
  useEffect(() => {
    if (!waited) return
    const t = setTimeout(() => {
      waitedRef.current = null
      setWaited(null)
    }, resumeAllPendingCeilingMs(waited.total))
    return () => clearTimeout(t)
  }, [waited])
  useEffect(() => {
    if (!result) return
    const t = setTimeout(() => setResult(null), RESUME_ALL_RESULT_MS)
    return () => clearTimeout(t)
  }, [result])
  const pending = mutation.isPending || waited !== null
  useEffect(() => {
    if (pending) {
      const byKey = new Map(localSlots.map(s => [s.key, s]))
      pressedKeysRef.current = pressedKeysRef.current.filter(key => {
        const row = byKey.get(key)
        return !!row && !row.running && !!row.interrupted
      })
    }
    setResumeAllWaiting(pending ? pressedKeysRef.current : [])
  }, [pending, localSlots])
  useEffect(() => () => setResumeAllWaiting([]), [])
  // The sessions whose own Resume was pressed and whose turn has not started
  // yet. The ref answers a second click before the state has rendered.
  const [resuming, setResuming] = useState<ReadonlySet<string>>(() => new Set())
  const resumingRef = useRef<Set<string>>(new Set())
  const resumingTimersRef = useRef<Map<string, ReturnType<typeof setTimeout>>>(new Map())
  const stopResuming = useCallback((key: string) => {
    const timer = resumingTimersRef.current.get(key)
    if (timer !== undefined) clearTimeout(timer)
    resumingTimersRef.current.delete(key)
    if (!resumingRef.current.delete(key)) return
    setResuming(new Set(resumingRef.current))
  }, [])
  useEffect(() => () => {
    for (const timer of resumingTimersRef.current.values()) clearTimeout(timer)
    resumingTimersRef.current.clear()
  }, [])
  // The turn running is the success signal, as for the composer's Resume. A
  // row that is gone or no longer interrupted has nothing left to wait for.
  useEffect(() => {
    if (resuming.size === 0) return
    const byKey = new Map(localSlots.map(s => [s.key, s]))
    for (const key of resuming) {
      const row = byKey.get(key)
      if (!row || row.running || !row.interrupted) stopResuming(key)
    }
  }, [localSlots, resuming, stopResuming])
  const one = useMutation({
    mutationFn: (key: string) => api.continueSlot(key),
    // Every refusal goes to the problems notice, which renders through
    // `ErrorNotice`: the press asked for a turn and the gateway refused it,
    // so it failed, even for a code that a run calls a benign skip. The
    // reasons under the session names stay for a run's skips, which describe
    // a run that succeeded.
    onError: (e: unknown, key: string) => {
      stopResuming(key)
      const { code } = refusalOf(e)
      setProblems(prev => [...prev.filter(p => p.slot !== key), resumeOneProblem(key, code)])
    },
  })
  const resumeOne = (key: string) => {
    if (pending || !connectedRef.current || resumingRef.current.has(key)) return
    // A fresh press: what an earlier one said about this session no longer holds.
    setSkipCodes(prev => {
      if (!prev.has(key)) return prev
      const next = new Map(prev)
      next.delete(key)
      return next
    })
    setProblems(prev => prev.filter(p => p.slot !== key))
    resumingRef.current.add(key)
    setResuming(new Set(resumingRef.current))
    resumingTimersRef.current.set(key, setTimeout(() => stopResuming(key), RESUME_ONE_BACKSTOP_MS))
    one.mutate(key)
  }
  const press = async () => {
    // A session's own Resume still waiting on its turn: the run would find it
    // between its press and its start.
    if (resumingRef.current.size > 0) return
    // The sessions this press is about: the ones the button counted, which the
    // confirmation names too. A slots push while it is open changes neither.
    const keys = candidates.map(s => s.key)
    if (keys.length > RESUME_ALL_CONFIRM_ABOVE) {
      const label = i18nT('pages.chatSidebar.resume_all_sessions', { count: keys.length })
      const ok = await confirm({
        title: i18nT('pages.chatSidebar.resume_all_confirm_title'),
        body: i18nT('pages.chatSidebar.resume_all_confirm_body', { limit: RESUME_ALL_MAX_RUNNING }),
        confirmLabel: label,
        danger: false,
        primary: true,
      })
      if (!ok || !connectedRef.current) return
    }
    setError(''); setResult(null); setProblems([]); setSkipCodes(new Map())
    pressedKeysRef.current = keys
    requestOpenRef.current = true
    mutation.mutate(keys)
  }
  const dismiss = () => {
    const next = new Set(dismissed)
    for (const s of candidates) next.add(s.key)
    setDismissed(next)
    setDismissError(!writeResumeAllDismissed(next))
  }
  const titles = useMemo(() => new Map(localSlots.map(s => [s.key, s.title || s.key])), [localSlots])
  const titleOf = (key: string) => titles.get(key) ?? key
  // The sessions a press would resume, by name, in the order the count counts
  // them, so the row says which ones before a click restarts any of them. A
  // session the last run left alone carries that skip's code.
  const candidateTitles = useMemo(
    () => candidates.map(s => ({ key: s.key, title: s.title || s.key, code: skipCodes.get(s.key) })),
    [candidates, skipCodes],
  )
  // The sessions the last run left alone for a benign reason, named under its
  // outcome line while it shows. Read from the outcome itself, not from
  // `skipCodes`: the line reports the run, including the sessions that have
  // moved on since.
  const skippedTitles = useMemo(
    () => (result ? resumeAllSkips(result).map(s => ({ key: s.slot, title: titles.get(s.slot) ?? s.slot, code: s.code })) : []),
    [result, titles],
  )
  return {
    count,
    candidateTitles,
    skippedTitles,
    result,
    error,
    setError,
    dismissError,
    dismissDismissError: () => setDismissError(false),
    problems,
    dismissProblems: () => setProblems([]),
    titleOf,
    pending,
    alreadyRunning: !!waited?.adopted,
    run: () => { void press() },
    resuming,
    resumeOne,
    dismiss,
    connected,
    confirmDialog,
  }
}

/** One line for the outcome: what resumed, and what did not and why not. */
export function resumeAllResultText(res: ResumeAllResult): string {
  const left = res.skipped.length + res.failed.length
  if (res.total === 0) return i18nT('pages.chatSidebar.resume_all_nothing')
  if (left === 0) return i18nT('pages.chatSidebar.resume_all_done', { count: res.resumed.length })
  return i18nT('pages.chatSidebar.resume_all_partial', { count: res.resumed.length, left })
}

/** The notice naming the sessions a run left for the owner, an alert of its
 *  own. One line per session, so thirty of them would push the shelf past the
 *  panel: the list scrolls in its own box, and the hand-off and Dismiss stay
 *  outside it, always in view. While lines sit below the box's edge, the edge
 *  fades (`MORE_BELOW_MASK`, the model list's cue): a box that ends on a whole
 *  line otherwise reads as the end of the list. askAgent: those sessions stay
 *  interrupted on the server for the agent to look at. */
function ResumeAllProblemsNotice({ text, onDismiss }: { text: string; onDismiss: () => void }) {
  const [attachList, listEdges, remeasureList] = useScrollEdgesY<HTMLSpanElement>()
  // A renamed session or a language switch changes the lines while the box
  // keeps its height, which the hook's observer does not report.
  useEffect(() => { remeasureList() }, [text, remeasureList])
  return (
    <div className="mx-2 mt-2 shrink-0">
      <ErrorNotice
        variant="inline"
        className="flex-wrap w-full"
        title={i18nT('pages.chatSidebar.resume_all_not_resumed')}
        message={text}
        messagePlacement="below"
        messageClassName={listEdges.bottom ? `${RESUME_ALL_PROBLEMS_MESSAGE_CLASS} ${MORE_BELOW_MASK}` : RESUME_ALL_PROBLEMS_MESSAGE_CLASS}
        messageRef={attachList}
        askAgent
        onDismiss={onDismiss}
        testId="resume-all-problems"
      />
    </div>
  )
}

/** The names list's own box: ten 16px lines in 160px, scrolling past that, so
 *  a run that left many sessions alone never pushes the action off the panel.
 *  Taller than the problems list's six lines because a name with a reason
 *  under it takes two or three lines, and five candidates is a common list. */
export const RESUME_ALL_NAMES_CLASS = 'leading-4 max-h-40 overflow-y-auto'

type NamedSession = { key: string; title: string; code?: ResumeAllBenignSkipCode }

/** Each listed session's own Resume: the sessions waiting on theirs, the
 *  press, the connection the press needs, and whether that connection is
 *  still being made (the bulk button's `gatewayConnecting`). */
type ResumeOneAction = { resuming: ReadonlySet<string>; onResume: (key: string) => void; connected: boolean; connecting: boolean }

/** The sessions the row names under its sentence, one title per line, and
 *  under a title, muted, why the last run left that session alone when it did.
 *  With `action`, each line ends in that session's own Resume. The bottom edge
 *  fades while lines sit below it, as the problems list's does. */
function ResumeAllNames({ items, testId, action }: { items: NamedSession[]; testId: string; action?: ResumeOneAction }) {
  const [attachList, listEdges, remeasureList] = useScrollEdgesY<HTMLUListElement>()
  // A rename, a language switch or a new skip changes the lines while the box
  // keeps its height, which the hook's observer does not report.
  useEffect(() => { remeasureList() }, [items, remeasureList])
  return (
    <ul
      ref={attachList}
      className={`mt-1 ml-[22px] min-w-0 text-text ${RESUME_ALL_NAMES_CLASS}${listEdges.bottom ? ` ${MORE_BELOW_MASK}` : ''}`}
      data-testid={testId}
    >
      {items.map(({ key, title, code }) => {
        const busy = !!action?.resuming.has(key)
        const label = i18nT('pages.chatSidebar.resume_all_resume_one_label', { title })
        return (
          <li key={key} className="flex min-w-0 items-start gap-2">
            <span className="min-w-0 flex-1" title={title} data-resume-all-name>
              <span className="block truncate">{title}</span>
              {code && <span className="block text-muted">{resumeAllSkipText(code)}</span>}
            </span>
            {/* The bulk button's link grammar, one per line. Its name says
                which session, since every line's visible word is the same. */}
            {action && (
              <Btn
                className={`shrink-0 p-0 border-none bg-transparent rounded-none hover:bg-transparent text-[12px] font-medium active:scale-100 ${
                  busy ? 'text-muted disabled:opacity-100' : 'text-accent hover:underline'
                }`}
                data-testid="resume-one-button"
                disabled={busy || !action.connected}
                aria-busy={busy || undefined}
                aria-label={label}
                title={label}
                {...(action.connected ? {} : offlineProps(action.connected, i18nT('utils.offline.resume_sessions'), label, action.connecting))}
                onClick={() => action.onResume(key)}
              >
                {busy ? i18nT('pages.chatSidebar.resume_all_resuming') : i18nT('pages.chatSidebar.resume_all_resume_one')}
              </Btn>
            )}
          </li>
        )
      })}
    </ul>
  )
}

/** The shelf row. Rendered only while there is something to resume, a run in
 *  flight, a result to show, or an error to report -- an idle install carries
 *  no row. A failed request renders through `ErrorNotice` BELOW the status row,
 *  not inside it: the notice is its own alert, and nesting it in the polite
 *  status region would announce it twice. */
export function renderResumeAllRow(shell: SidebarScope): React.ReactNode {
  const {
    count, candidateTitles, skippedTitles, result, error, setError, dismissError, dismissDismissError, problems, dismissProblems, titleOf, pending, alreadyRunning, run, resuming, resumeOne, dismiss, connected, confirmDialog,
  } = shell.resumeAll
  const { gatewayConnecting } = shell
  if (count === 0 && !result && !error && !dismissError && !pending && problems.length === 0) return confirmDialog
  const label = i18nT('pages.chatSidebar.resume_all_sessions', { count })
  const dismissLabel = i18nT('pages.chatSidebar.resume_all_dismiss')
  return (
    <>
      {(count > 0 || result || pending) && (
        <div
          role="status"
          aria-live="polite"
          className="mx-2 mt-2 shrink-0 rounded-lg border border-border bg-bg-elevated px-3 py-2 text-[12px] text-muted"
          data-testid="resume-all-row"
          data-resume-all-count={count}
        >
          <div className="flex items-center gap-2">
            <RotateCcw size={14} className="shrink-0" aria-hidden="true" />
            <span className="min-w-0 flex-1" data-testid="resume-all-text">
              {result
                ? resumeAllResultText(result)
                : alreadyRunning
                  ? i18nT('pages.chatSidebar.resume_all_already_running')
                  : i18nT('pages.chatSidebar.resume_all_interrupted', { count })}
            </span>
            {/* Only while the row offers the press: a run in flight or its
                outcome line is not something to hide. */}
            {count > 0 && !result && !pending && (
              <Btn
                className="shrink-0 p-0 border-none bg-transparent rounded-none hover:bg-transparent text-muted hover:text-text active:scale-100"
                data-testid="resume-all-dismiss"
                aria-label={dismissLabel}
                title={dismissLabel}
                onClick={dismiss}
              >
                <X size={14} aria-hidden="true" />
              </Btn>
            )}
          </div>
          {/* The sessions the run counts as not resumed for a benign reason,
              named under its outcome line with that reason. The rest are
              named in the problems notice below, so each session the line
              counts is named once. */}
          {result && skippedTitles.length > 0 && (
            <ResumeAllNames items={skippedTitles} testId="resume-all-skipped" />
          )}
          {/* Which sessions a press restarts, named before it does, at any
              count: each line carries that session's own Resume, the way to
              take back some and not the rest. A single session's line has
              none, since the button under it already says Resume 1 session,
              unless its own press is still waiting: then the line keeps saying
              Resuming… after the other sessions have started. */}
          {!result && !alreadyRunning && !pending && count > 0 && (
            <ResumeAllNames
              items={candidateTitles}
              testId="resume-all-names"
              action={count > 1 || candidateTitles.some(({ key }) => resuming.has(key))
                ? { resuming, onResume: resumeOne, connected, connecting: gatewayConnecting }
                : undefined}
            />
          )}
          {/* On its own line, aligned with the sentence, like the folder-reorder
              hint beside it: beside the text the two fight for the sidebar's width.
              Withheld offline: the press is a request, and a disabled button says
              so where a failing one would only report it afterwards. Disabled
              while a run is in flight, so the row says "Resuming…" rather than
              inviting a second press the server would refuse. That label is a
              state, not a dimmed action: it keeps full opacity in the muted ink,
              which holds its contrast on the shelf in every theme. */}
          {(count > 0 || pending) && (
            <Btn
              className={`mt-1 ml-[22px] p-0 border-none bg-transparent rounded-none hover:bg-transparent text-[12px] font-medium active:scale-100 ${
                pending ? 'text-muted disabled:opacity-100' : 'text-accent hover:underline'
              }`}
              data-testid="resume-all-button"
              disabled={pending || !connected || resuming.size > 0}
              aria-busy={pending || undefined}
              title={label}
              {...(connected ? {} : offlineProps(connected, i18nT('utils.offline.resume_sessions'), label, gatewayConnecting))}
              onClick={run}
            >
              {pending ? i18nT('pages.chatSidebar.resume_all_resuming') : label}
            </Btn>
          )}
        </div>
      )}
      {/* askAgent: the press writes nothing the sidebar holds locally, so the
          hand-off cannot destroy a draft, and the sessions stay interrupted on
          the server for the agent to look at. That holds for the owner gate
          too: the agent still runs for a non-owner and can say who the owner
          is. */}
      {error && (
        <div className="mx-2 mt-2 shrink-0">
          <ErrorNotice
            variant="inline"
            className="flex-wrap w-full"
            title={i18nT('pages.chatSidebar.resume_all_failed')}
            message={error}
            askAgent
            onDismiss={() => setError('')}
            testId="resume-all-error"
          />
        </div>
      )}
      {/* askAgent: closing the banner leaves the interrupted sessions and
          their drafts unchanged, so the hand-off cannot lose anything. */}
      {dismissError && (
        <div className="mx-2 mt-2 shrink-0">
          <ErrorNotice
            variant="inline"
            className="flex-wrap w-full"
            title={i18nT('pages.chatSidebar.resume_all_dismiss_failed_title')}
            message={i18nT('pages.chatSidebar.resume_all_dismiss_failed_message')}
            askAgent
            onDismiss={dismissDismissError}
            testId="resume-all-dismiss-error"
          />
        </div>
      )}
      {problems.length > 0 && (
        <ResumeAllProblemsNotice text={resumeAllProblemText(problems, titleOf)} onDismiss={dismissProblems} />
      )}
      {confirmDialog}
    </>
  )
}
