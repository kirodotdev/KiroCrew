/**
 * A crewmate's Sessions tab: the sessions it dispatched, at any depth, in the Crew
 * panel's groups (approval, working, waiting on the mate, turn interrupted, waiting,
 * done).
 *
 * The rows come from the same two sources the Crew tab reads (`CrewWorkerList`):
 * the open slots the store carries (`liveMateWorkers`) and the mate's
 * `GET .../crew-workers` answer, which adds closed sessions, the ledger line and
 * the server's own group. A 404 from an older gateway is no data, not a failure.
 *
 * One list, two hosts: the Profile card's Sessions tab and the Bot page side
 * panel's Sessions tab. A row click is the host's `onOpen`; both hosts open the
 * session in the side panel's Sessions tab, where the recap is one toggle away.
 * A host that passes `onWatch` gets a Live button on each row whose session is
 * browsing now (the side panel's tab passes it).
 *
 * From `CREW_WORKER_SEARCH_MIN` rows up a search box sits at the top: it filters
 * the loaded rows by title and summary line, as the Crew panel's Workers search
 * does, with Done unfolded while a query is on, and under the rows the gateway's
 * search of the Bot's sessions by title and messages (`MateSessionsTranscriptHits`),
 * closed ones past the list's page included, each opened by key (`onOpenKey`).
 * The recap is read from records only, with no model call
 * (`GET .../crew-workers/{worker}/recap`).
 */
import { useEffect, useId, useMemo, useRef, useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { useAppSelector } from '../../store'
import { selectSlotListRestoring } from '../../store/dashboardSlice'
import { useQuery } from '@tanstack/react-query'
import { ChevronRight } from 'lucide-react'
import { api } from '../../api/client'
import { apiErrorCode, isNotFoundError } from '../../api/apiError'
import ErrorNotice from '../../components/ErrorNotice'
import type { ChatSlot, CrewWorker, CrewWorkerRecap } from '../../types'
import {
  CREW_FINISHED_GROUP,
  CREW_GROUP_LABEL_KEY,
  CREW_GROUP_ORDER,
  CREW_GROUP_TONE,
  crewRouteNotServed,
  groupCrewWorkers,
  foldForSearch,
  searchCrewWorkers,
  liveMateWorkers,
  liveWakeWorkers,
  mergeCrewWorkers,
  type CrewWorkerGroup,
} from '../../lib/crewWorkers'
import { CREW_WORKER_SEARCH_MIN, CrewShowOlder, CrewWorkerSearch, crewWorkersPollMs, crewWorkersQueryKey, useCrewWorkerQuery, useCrewWorkersPush } from '../chat/command-center/CrewWorkerList'
import MateSessionsTranscriptHits, { type MateSessionOpenHint } from './MateSessionsTranscriptHits'
import { readCrewWorkers } from '../../lib/crewWorkersPoll'
import { isBrowsingNow, useBrowserLiveCurrent } from '../../hooks/useBrowserLive'
import { timeAgo } from '../../utils/timeAgo'
import { Btn } from '../../components/ui'
import { useBackgroundTasksRead } from '../chat/backgroundTasks/backgroundTasksData'
import { smallBtn, taskLabel, useStopTask, useTaskCommands, useTick } from '../chat/backgroundTasks/BackgroundTaskParts'
import BotTaskRow, { useRunningBotTasks } from './BotTaskRows'
import { sessionDisplayTitle } from '../../utils/sessionDisplayTitle'
import { parseSourceLinkUrl } from '../../utils/pullRequestLinks'

/** How often an open recap is re-read. */
export const MATE_SESSIONS_POLL_MS = 10_000

/** The route is not served (an older gateway): stop asking. A 404 that names the
 *  mate as no root yet (its thread still restoring after a restart) keeps polling. */
function listNotServed(error: unknown): boolean {
  return crewRouteNotServed(error) && apiErrorCode(error) !== 'not_crew_mode_root'
}

/** The recap's session left this mate's tree (a 404 that is not the mate's own
 *  thread still restoring): stop asking. */
export function recapGone(error: unknown): boolean {
  return isNotFoundError(error) && apiErrorCode(error) !== 'not_crew_mode_root'
}

/** `#N` for a GitHub pull-request link, so a label never names another PR. Parsed
 *  by the shared source-link parser (`parseSourceLinkUrl`, the one the sidebar
 *  chips use), and only when its canonical url IS the link, the shape the gateway
 *  sends; anything else is shown as the link itself. */
function prLabel(url: string): string {
  const link = parseSourceLinkUrl(url)
  return link && link.provider === 'github' && link.kind === 'change' && link.url === url ? `#${link.number}` : url
}

export const mateRecapQueryKey = (root: string, worker: string) => ['crew-worker-recap', root, worker] as const

/** Where a Bot's Sessions search is kept for this tab: opening a session unmounts
 *  the list, and Back finds the search as it was left. */
export const mateSessionsQueryKey = (root: string) => `mc-bot-sessions-search:${root}`

const STATUS_KEY: Record<string, string> = {
  progress: 'pages.membersPage.recap_status_progress',
  done: 'pages.membersPage.recap_status_done',
  blocked: 'pages.membersPage.recap_status_blocked',
  question: 'pages.membersPage.recap_status_question',
}
const REASON_KEY: Record<string, string> = {
  approval: 'pages.membersPage.recap_reason_approval',
  needs_human: 'pages.membersPage.recap_reason_needs_human',
}
const STATE_KEY: Record<string, string> = {
  accepted: 'pages.membersPage.recap_state_accepted',
  rejected: 'pages.membersPage.recap_state_rejected',
  abandoned: 'pages.membersPage.recap_state_abandoned',
}

export interface MateSessionsListProps {
  /** The mate thread's slot key: the root its sessions are stamped with. */
  root: string
  /** The Bot's own chat, whose running background tasks join Working. Only once the
   *  gateway confirmed it: Stop acts on this key. */
  taskSlot?: string
  /** The list is mounted but not on screen (a hidden side panel). */
  hidden?: boolean
  /** A Stop that failed once this list is closed or hidden: the page says it. */
  onStopFailed?: (message: string, slot: string) => void
  /** The mate's display name, for "With <name>". */
  mateName: string
  /** The mate's open sessions from the store. */
  liveSlots: readonly ChatSlot[]
  slotsLoaded: boolean
  /** What the tab shows when the mate has no session at all. */
  empty: ReactNode
  /** A row click: the host opens that session. */
  onOpen: (worker: CrewWorker) => void
  /** Opens a session by key: a search hit may name a session the list did not load. */
  onOpenKey: (key: string, hint?: MateSessionOpenHint) => void
  /** Offered on a row whose session is browsing now: the host shows that live view. */
  onWatch?: (worker: CrewWorker) => void
  /** Shown above the groups (a failed reopen, say). */
  notice?: ReactNode
  /** Shown first in every state, loading and empty included (the list's switches). */
  header?: ReactNode
}

/** The mate's sessions: its `GET .../crew-workers` answer merged with the open
 *  slots the store carries. One query key, so every reader shares one poll. The
 *  list is re-read when the store says the mate's sessions moved, and on the Crew
 *  panel's slow fallback timer, as the chat page's panel reads it. */
export function useMateSessionWorkers(root: string, liveSlots: readonly ChatSlot[]) {
  useCrewWorkersPush(root, true)
  const listed = useQuery({
    queryKey: crewWorkersQueryKey(root),
    queryFn: ({ signal }) => readCrewWorkers(root, signal),
    enabled: !!root,
    refetchInterval: q => (listNotServed(q.state.error) ? false : crewWorkersPollMs(root, q.state)),
  })
  const live = useMemo(() => [...liveMateWorkers(liveSlots, root), ...liveWakeWorkers(liveSlots, root)], [liveSlots, root])
  const workers = useMemo(() => mergeCrewWorkers(listed.data?.workers, live), [listed.data?.workers, live])
  return { listed, workers }
}

export default function MateSessionsList({ root, taskSlot = '', hidden = false, onStopFailed, mateName, liveSlots, slotsLoaded, empty, onOpen, onOpenKey, onWatch, notice, header }: MateSessionsListProps) {
  const { t } = useTranslation()
  const { listed, workers } = useMateSessionWorkers(root, liveSlots)
  const listRestoring = useAppSelector(selectSlotListRestoring)
  const [query, setQuery] = useCrewWorkerQuery(root, mateSessionsQueryKey)
  const searching = query.trim() !== ''
  const shown = useMemo(() => (searching ? searchCrewWorkers(workers, query) : workers), [searching, workers, query])
  const titles = useMemo(() => new Map(workers.map(w => [w.key, w.title])), [workers])
  const tasks = useRunningBotTasks(taskSlot)
  // A running task is filtered by the name its row shows, as a session is by its title.
  const shownTasks = useMemo(() => {
    const q = foldForSearch(query.trim())
    return q ? tasks.filter(task => foldForSearch(taskLabel(task)).includes(q)) : tasks
  }, [tasks, query])
  const taskRead = useBackgroundTasksRead(taskSlot)
  const commands = useTaskCommands(taskSlot, tasks)
  const now = useTick(tasks.length > 0)
  const [stopFailed, setStopFailed] = useState<Record<string, string>>({})
  // Read when the answer comes: the person may have closed the list by then.
  const away = useRef(hidden)
  useEffect(() => { away.current = hidden; return () => { away.current = true } }, [hidden])
  const { stop, pendingIds } = useStopTask(taskSlot)
  const clearStopFailed = (id: string) => setStopFailed(prev => {
    const next = { ...prev }
    delete next[id]
    return next
  })
  const stopTask = (id: string) => {
    if (pendingIds.has(id)) return
    clearStopFailed(id)
    const task = tasks.find(x => x.id === id)
    const message = t('pages.membersPage.sessions_task_stop_failed', { name: task ? taskLabel(task) : id })
    stop(id, () => {
      if (away.current) onStopFailed?.(message, taskSlot)
      else setStopFailed(prev => ({ ...prev, [id]: message }))
    })
  }
  // Running tasks sit in Working, after the sessions, also when no session works.
  const groups = useMemo(() => {
    const out = groupCrewWorkers(shown)
    if (shownTasks.length > 0 && !out.some(g => g.group === 'working')) out.push({ group: 'working', workers: [] })
    return out.sort((a, b) => CREW_GROUP_ORDER.indexOf(a.group) - CREW_GROUP_ORDER.indexOf(b.group))
  }, [shown, shownTasks.length])
  // No hand-off: the Members page holds unsaved drafts (see below).
  const taskNotices = (
    <>
      {taskRead.failed && <ErrorNotice message={t('pages.chat.backgroundTasks.list_failed')} read impact={taskRead.list ? 'partial' : undefined}
        actions={<Btn className={smallBtn} onClick={taskRead.refetch}>{t('pages.chat.backgroundTasks.retry')}</Btn>} testId="bot-task-list-error" />}
      {Object.entries(stopFailed).map(([id, message]) => <ErrorNotice key={id} variant="inline" message={message} onDismiss={() => clearStopFailed(id)} testId="bot-task-stop-error" />)}
    </>
  )
  const [finishedOpen, setFinishedOpen] = useState(false)
  const failed = listed.isError && !crewRouteNotServed(listed.error)
  // Closed sessions the answer left out: all done, so the Done count includes them.
  const closedOmitted = listed.data?.closed_omitted ?? 0
  // Ended app wakes past the ones the server keeps: said under Done, never loadable.
  const wakesOmitted = listed.data?.wakes_omitted ?? 0

  // No root (the thread slot is still resolving) reads nothing, so it is never pending.
  if (root && workers.length === 0 && tasks.length === 0 && (!slotsLoaded || listRestoring || listed.isPending) && !failed && !crewRouteNotServed(listed.error)) {
    return (
      <>
        {header}
        <div className="space-y-2" aria-hidden data-testid="mate-sessions-loading">
          <div className="h-12 rounded-2xl bg-bg-hover animate-pulse" />
          <div className="h-12 rounded-2xl bg-bg-hover animate-pulse" />
        </div>
      </>
    )
  }
  if (workers.length === 0 && tasks.length === 0) {
    return (
      <>
        {header}
        {taskNotices}
        {/* No hand-off: the Members page holds unsaved Profile, schedule and
            crew-editor drafts, and Ask the agent navigates away from them. */}
        {failed && <ErrorNotice variant="inline" message={t('pages.membersPage.sessions_read_failed')} />}
        {empty}
      </>
    )
  }
  const label = (group: CrewWorkerGroup) =>
    group === 'with_conductor' ? t('pages.membersPage.sessions_group_waiting_on_mate', { name: mateName }) : t(CREW_GROUP_LABEL_KEY[group])
  return (
    <div className="flex flex-col gap-3" data-testid="mate-sessions">
      {header}
      {/* No hand-off: the Members page holds unsaved Profile, schedule and
          crew-editor drafts, and Ask the agent navigates away from them. */}
      {failed && <ErrorNotice variant="inline" message={t('pages.membersPage.sessions_read_failed')} />}
      {notice}
      {taskNotices}
      {(searching || workers.length + tasks.length >= CREW_WORKER_SEARCH_MIN) && (
        <CrewWorkerSearch query={query} onChange={setQuery} className=""
          placeholder={t('pages.membersPage.sessions_search_placeholder')}
          label={t('pages.membersPage.sessions_search_label', { name: mateName })}
          testId="mate-sessions-search" />
      )}
      {groups.map(({ group, workers: rows }) => {
        const finished = group === CREW_FINISHED_GROUP
        const list = (
          <ul className="list-none m-0 p-0 rounded-2xl border border-border bg-bg overflow-hidden">
            {rows.map(w => (
              <MateSessionRow key={w.key} worker={w} onOpen={() => onOpen(w)} onWatch={onWatch && !w.woken_by ? () => onWatch(w) : undefined} />
            ))}
            {group === 'working' && shownTasks.map(task => (
              <BotTaskRow key={task.id} task={task} command={commands.get(task.id) ?? null} now={now} stopping={pendingIds.has(task.id)} onStop={stopTask} />
            ))}
          </ul>
        )
        if (finished) {
          return (
            // A search shows its finished matches unfolded; the person's own choice comes back after.
            <details key={group} className="group" open={searching || finishedOpen} data-testid="mate-sessions-done"
              onToggle={e => { if (!searching) setFinishedOpen((e.currentTarget as HTMLDetailsElement).open) }}>
              <summary className="flex items-center gap-1 cursor-pointer list-none text-[12px] text-muted hover:text-text py-1">
                <ChevronRight size={14} className="transition-transform group-open:rotate-90" aria-hidden="true" />
                {/* The closed sessions the answer left out are done, but the filter never read them. */}
                {`${label(group)} · ${rows.length + (searching ? 0 : closedOmitted)}`}
              </summary>
              <div className="mt-1">{list}</div>
              <CrewShowOlder root={root} omitted={closedOmitted} />
              {wakesOmitted > 0 && <p className="m-0 mt-1 text-[11.5px] text-muted" data-testid="mate-sessions-wakes-omitted">{t('pages.membersPage.sessions_wakes_omitted', { count: wakesOmitted })}</p>}
            </details>
          )
        }
        return (
          <section key={group} data-testid={`mate-sessions-group-${group}`} aria-label={label(group)}>
            <h3 className="m-0 mb-1.5 flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-[1px] text-muted">
              <span className={`inline-block h-1.5 w-1.5 rounded-full bg-current ${CREW_GROUP_TONE[group]}`} aria-hidden="true" />
              {`${label(group)} · ${rows.length + (group === 'working' ? shownTasks.length : 0)}`}
            </h3>
            {list}
          </section>
        )
      })}
      {searching && <MateSessionsTranscriptHits root={root} query={query} listMatches={shown.length + shownTasks.length} titles={titles} onOpen={onOpenKey} />}
    </div>
  )
}

function MateSessionRow({ worker, onOpen, onWatch }: { worker: CrewWorker; onOpen: () => void; onWatch?: () => void }) {
  const { t } = useTranslation()
  const titleId = useId()
  const liveId = useId()
  const title = sessionDisplayTitle({ key: worker.key, title: worker.title })
  const ts = worker.last_activity ? Date.parse(worker.last_activity) : 0
  // Read only where the host offers Live; the Profile card's list does not.
  const browsing = isBrowsingNow(useBrowserLiveCurrent(onWatch ? worker.key : null))
  return (
    <li className="flex items-center border-t border-border first:border-t-0" data-testid="mate-session-row" data-group={worker.group}>
      <button type="button" onClick={onOpen}
        className="flex-1 min-w-0 flex items-center gap-3 px-3.5 py-3 text-left hover:bg-bg-hover transition-colors cursor-pointer"
        data-testid="mate-session-open">
        <span className="flex-1 min-w-0 leading-tight">
          <span id={titleId} className="block text-[13px] font-semibold truncate">{title}</span>
          {(worker.summary || ts > 0) && (
            <span className="block text-[11.5px] text-muted truncate">
              {[worker.summary, ts > 0 ? timeAgo(ts) : ''].filter(Boolean).join(' · ')}
            </span>
          )}
        </span>
        <ChevronRight size={15} className="shrink-0 text-muted" aria-hidden="true" />
      </button>
      {/* Named "Live" and then the row's title, so the visible word comes first
          and several Live buttons read apart. */}
      {browsing && onWatch && (
        <button type="button" onClick={onWatch}
          title={t('pages.chat.browserLiveCard.expand')}
          aria-labelledby={`${liveId} ${titleId}`}
          className="shrink-0 mr-2.5 inline-flex items-center gap-1.5 rounded-full border border-border px-2.5 py-1 text-[12px] font-semibold text-ok hover:bg-bg-hover transition-colors cursor-pointer"
          data-testid="mate-session-watch">
          <span aria-hidden="true" className="inline-block size-2 rounded-full bg-ok motion-safe:animate-pulse" />
          <span id={liveId}>{t('pages.chat.browserLiveCard.live')}</span>
        </button>
      )}
    </li>
  )
}

export function MateSessionRecap({ root, worker, rowTitle }: { root: string; worker: string; rowTitle: string }) {
  const { t } = useTranslation()
  const recap = useQuery({
    queryKey: mateRecapQueryKey(root, worker),
    queryFn: ({ signal }) => api.crewWorkerRecap(root, worker, signal),
    // A 404 is final (the session left this mate's tree): stop asking. A 404 that
    // names the mate as no root yet (its thread still restoring) keeps polling.
    refetchInterval: q => (recapGone(q.state.error) ? false : MATE_SESSIONS_POLL_MS),
  })
  if (recap.isPending) return <p className="m-0 text-[12px] text-muted" data-testid="mate-recap-loading">{t('pages.membersPage.recap_loading')}</p>
  // No hand-off: the Members page holds unsaved Profile, schedule and
  // crew-editor drafts, and Ask the agent navigates away from them.
  const notice = <ErrorNotice variant="inline" message={t('pages.membersPage.recap_failed')} />
  if (!recap.data) return notice
  // A failed refetch keeps the recap already read on screen, under the notice.
  return <>{recap.isError && notice}<RecapBody recap={recap.data} rowTitle={rowTitle} /></>
}

/** The recap's lines: title, status, last report (else the task the Bot last gave),
 *  PR link, conductor's decision, last update, open approvals and questions. */
export function RecapBody({ recap, rowTitle }: { recap: CrewWorkerRecap; rowTitle: string }) {
  const { t } = useTranslation()
  const status = [
    STATUS_KEY[recap.status] ? t(STATUS_KEY[recap.status]) : '',
    REASON_KEY[recap.reason] ? t(REASON_KEY[recap.reason]) : '',
    STATE_KEY[recap.state] ? t(STATE_KEY[recap.state]) : '',
  ].filter(Boolean).join(' · ')
  const updated = recap.last_update ? Date.parse(recap.last_update) : 0
  const hasReport = !!(recap.summary || recap.status)
  const taskAt = recap.task_at ? Date.parse(recap.task_at) : 0
  const lines: [string, ReactNode][] = []
  if (status) lines.push([t('pages.membersPage.recap_status'), status])
  if (recap.summary) lines.push([t('pages.membersPage.recap_last_report'), recap.summary])
  if (!hasReport && recap.task) {
    lines.push([t('pages.membersPage.recap_last_task'), recap.task])
    if (taskAt > 0) lines.push([t('pages.membersPage.recap_task_sent'), timeAgo(taskAt)])
  }
  if (recap.pr_url || recap.pr) {
    const label = recap.pr_url ? prLabel(recap.pr_url) : `#${recap.pr}`
    lines.push([t('pages.membersPage.recap_pr'), recap.pr_url
      ? <a href={recap.pr_url} target="_blank" rel="noopener noreferrer" className="text-accent hover:underline">{label}</a>
      : label])
  }
  if (recap.decision) lines.push([t('pages.membersPage.recap_decision'), recap.decision])
  if (updated > 0) lines.push([t('pages.membersPage.recap_last_update'), timeAgo(updated)])
  const where = t('pages.membersPage.recap_answer_where')
  if (recap.open_approvals > 0) lines.push([t('pages.membersPage.recap_open_approvals'), `${recap.open_approvals} · ${where}`])
  if (recap.open_questions > 0) lines.push([t('pages.membersPage.recap_open_questions'), `${recap.open_questions} · ${where}`])
  // Plain text behind a thin left rule, no fill or box: the toggle just above takes
  // --bg-hover on hover, and a filled box under it read as one shape with it,
  // while the rule still marks the text as this opened row's recap.
  return (
    <div className="border-l-2 border-border pl-3 text-[12.5px] leading-relaxed" data-testid="mate-recap">
      {recap.title && recap.title !== rowTitle && <p className="m-0 mb-1 font-semibold" data-testid="mate-recap-title">{recap.title}</p>}
      {!hasReport && !recap.task && <p className="m-0 text-muted" data-testid="mate-recap-empty">{t('pages.membersPage.recap_no_report')}</p>}
      {lines.length > 0 && (
        <dl className="m-0 grid grid-cols-[auto_1fr] gap-x-3 gap-y-1">
          {lines.map(([k, v]) => (
            <div key={k} className="contents">
              <dt className="text-muted">{k}</dt>
              <dd className="m-0 min-w-0 break-words whitespace-pre-wrap">{v}</dd>
            </div>
          ))}
        </dl>
      )}
    </div>
  )
}
