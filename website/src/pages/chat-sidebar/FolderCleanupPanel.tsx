import { useEffect, useMemo, useRef, useState } from 'react'
import { offlineProps } from '../../utils/offline'
import { usePaneOnline } from '../../lib/offlineReading'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { shallowEqual } from 'react-redux'
import { Clock, FolderX, XCircle } from 'lucide-react'
import { api } from '../../api/client'
import { cronJobsQuery } from '../../api/cronJobsQuery'
import { invalidateFoldersWhenIdle } from '../../api/chatFoldersWrite'
import ErrorNotice from '../../components/ErrorNotice'
import Modal from '../../components/Modal'
import { MORE_BELOW_MASK } from '../../components/ModelEffortDropdown'
import TruncatedText from '../../components/TruncatedText'
import { Btn } from '../../components/ui'
import { fmtList, joinSentences } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { useScrollEdgesY } from '../../hooks/useScrollEdges'
import { closeBusyReasons, openWorkerCount } from '../../lib/closeBusyGate'
import { closeWorkerCount, jobsLine, reasonLine, reportingJobNames, workersLine } from '../../lib/closeConfirmPrompt'
import { useAppDispatch, useAppSelector } from '../../store'
import { armInFlightCloseHold, confirmCloseHold, extendInFlightCloseHold, fetchSlots, releaseCloseHold } from '../../store/dashboardSlice'

/** How often a bulk close pushes out its holds' in-flight deadline (30 s),
 *  well inside it so a slow tick cannot let one lapse. */
const CLOSE_HOLD_KEEPALIVE_MS = 10_000
import { collectFolderSubtreeIds } from '../../utils/folderTree'
import type { ChatFolder } from '../../types'
import { thrownNotice } from '../../utils/thrownNotice'
import type { ErrorReport } from '../../utils/errorReport'
import { sessionDisplayTitle } from '../../utils/sessionDisplayTitle'

/** Why a previewed root stays, per the server's `root_kept`. */
const ROOT_KEPT_LINE = {
  cron: 'pages.chatSidebar.root_kept_cron',
  default: 'pages.chatSidebar.root_kept_default',
  channel: 'pages.chatSidebar.root_kept_channel',
  kept: 'pages.chatSidebar.root_kept_other',
} as const

/** A group heading in this dialog, in the type of a Settings group heading
 *  (`SettingsGroupHeader` size `sm`) with the group's count after it. That
 *  component is not used as is: it carries the Settings page's own inset and
 *  width, which do not fit a dialog body. */
function GroupHeading({ label, count }: { label: string; count: number }) {
  return (
    <h5 className="flex items-baseline gap-1.5 mb-1.5 text-sm font-semibold text-text-strong" data-testid="folder-cleanup-group-heading">
      {label}
      <span className="text-[12px] font-normal text-muted tabular-nums">{count}</span>
    </h5>
  )
}

/** "a / b / c" for a folder, walking its parent chain. Guarded against a cycle. */
export function folderPath(folders: ChatFolder[], id: string): string {
  const byId = new Map(folders.map(f => [f.id, f]))
  const names: string[] = []
  const seen = new Set<string>()
  let cur = byId.get(id)
  while (cur && !seen.has(cur.id)) {
    seen.add(cur.id)
    names.unshift(cur.name)
    cur = cur.parent_id ? byId.get(cur.parent_id) : undefined
  }
  return names.join(' / ')
}

/**
 * The header ⋮ → "Clean up empty folders" panel: a dry-run preview of every
 * folder with no live session and no settings, then one Delete for all of
 * them. Delete sends back the previewed ids and the server deletes only those
 * that are still empty, re-checked inside the folder-store lock: a session
 * filed after the preview keeps its folder, and a folder that emptied after
 * the preview (so was never shown) is not deleted.
 *
 * With `root` it is the folder ⋮ → "Close sessions and delete…" dialog for that
 * folder and every folder under it: the preview also lists every open session
 * filed there, a Bot's sessions the sidebar hides included, each with the live
 * work its row ✕ would ask about (a running turn, an armed loop, ...). Delete
 * sends those keys with the folder ids in ONE request: the server closes each
 * one as that ✕ does (archived, revivable), then deletes the folders, so the
 * sessions it closes and the ones it counts are the same. It keeps the folder
 * of a session that stayed open, and every folder above it.
 *
 * With `root` and `closeOnly` it is the folder ⋮ → "Close all sessions" dialog:
 * the same session list and server-side close, with no preview and no folder
 * delete, so every folder stays.
 */
export default function FolderCleanupPanel({ folders, root, closeOnly = false, onClose }: {
  folders: ChatFolder[]
  root?: ChatFolder
  /** With `root`: close the sessions under it and delete nothing (folder ⋮ → "Close all sessions"). */
  closeOnly?: boolean
  onClose: () => void
}) {
  const paneOnline = usePaneOnline()
  const queryClient = useQueryClient()
  const dispatch = useAppDispatch()
  const activeSlot = useAppSelector(s => s.chat.activeSlot)
  const [includeTopLevel, setIncludeTopLevel] = useState(false)
  const [error, setError] = useState('')
  const [errorReport, setErrorReport] = useState<ErrorReport | undefined>()
  const [notice, setNotice] = useState('')
  // Busy lines make rows tall, so the capped list can hide a session it will
  // close: fade its bottom edge while more rows sit below.
  const [attachSessions, sessionEdges, , attachSessionsContent] = useScrollEdgesY<HTMLDivElement>()
  const preview = useQuery({
    queryKey: ['folder-cleanup-preview', includeTopLevel, root?.id],
    queryFn: () => api.cleanupChatFolders({ dryRun: true, includeTopLevel, root: root?.id }),
    gcTime: 0,
    enabled: !closeOnly,
  })
  const archived = preview.data?.archived ?? {}
  // The server keeps this root (a cron job's, a channel's or the default
  // folder, ...): the panel then closes sessions and says why the folder stays.
  const rootKept = root ? preview.data?.root_kept : undefined
  const previewIds = preview.data?.ids
  const rows = useMemo(() => (previewIds ?? []).map(id => ({ id, path: folderPath(folders, id) })), [previewIds, folders])
  // Every open session in the tree, read from the whole slot list, not the
  // sidebar's view of it: the sidebar hides a Bot's sessions, and a session
  // this list leaves out would stay open and keep its folder.
  const tree = useMemo(() => (root ? collectFolderSubtreeIds(folders, root.id) : new Set<string>()), [root, folders])
  const toClose = useAppSelector(state => state.dashboard.slots.filter(s => s.folder_id && tree.has(s.folder_id)), shallowEqual)
  // A conductor's row names the open workers that close with it.
  const conductors = useAppSelector(state => toClose.filter(s => openWorkerCount(state, s.key) > 0).map(s => s.key), shallowEqual)
  // Keyed on the stamped sessions: a worker dispatched meanwhile re-reads the count.
  const stamped = useAppSelector(state => conductors.map(key => `${key}:${state.dashboard.slots
    .filter(s => s.key !== key && (s.crew_root === key || s.mate_root === key)).map(s => s.key).sort().join(',')}`), shallowEqual)
  const workerCounts = useQuery({
    queryKey: ['folder-cleanup-close-preview', ...stamped],
    queryFn: async () => Object.fromEntries(await Promise.all(conductors.map(async key => [key, await closeWorkerCount(key)] as const))),
    enabled: conductors.length > 0,
    gcTime: 0,
  })
  const countingWorkers = conductors.length > 0 && workerCounts.isFetching
  const mounted = useRef(true)
  // Set in setup too: StrictMode runs setup, cleanup, setup.
  useEffect(() => { mounted.current = true; return () => { mounted.current = false } }, [])
  // `closeWorkerCount` answers null for a failed read.
  const workerCountFailed = (key: string) =>
    !countingWorkers && !!workerCounts.data && key in workerCounts.data && workerCounts.data[key] === null
  // A handoff to a conductor moves no stamp, so the count can change without the
  // query key moving. Close reads it again first and, when it moved, shows the new
  // count and asks for a second press instead of closing on the old one.
  const closeAfterRecount = async () => {
    if (!paneOnline) return
    setError(''); setErrorReport(undefined); setNotice('')
    if (conductors.length > 0) {
      const shown = workerCounts.data
      const fresh = (await workerCounts.refetch()).data
      if (!mounted.current) return // dismissed during the read: close nothing
      if (!shown || !fresh || conductors.some(key => shown[key] !== fresh[key])) {
        // A failed read is explained on its row instead.
        if (!fresh || !conductors.some(key => fresh[key] === null)) setNotice(i18nT('pages.chatSidebar.worker_count_changed'))
        return
      }
    }
    cleanup.mutate()
  }
  const busy = useAppSelector(state => toClose.map(s => {
    const lines = closeBusyReasons(state, s.key).map(reasonLine)
    if (conductors.includes(s.key)) {
      // Until the count is read the row still says workers close with it.
      const workers = workerCounts.data && !countingWorkers ? (workerCounts.data[s.key] ?? null) : null
      if (workers === null || workers > 0) lines.push(workersLine(workers))
    }
    return joinSentences(lines)
  }), shallowEqual)
  // The cached job list, never fetched from here: a row names the scheduled
  // jobs that report to it.
  const { data: cronJobs } = useQuery({ ...cronJobsQuery, enabled: false })
  const notes = toClose.map((s, i) => joinSentences([busy[i], jobsLine(reportingJobNames(s.key, cronJobs), 'close')]))
  const cleanup = useMutation({
    mutationFn: async () => {
      if (!root) return { res: await api.cleanupChatFolders({ includeTopLevel, ids: previewIds ?? [] }), titles: new Map<string, string>() }
      // Titles as submitted: a close the server pushes meanwhile takes the row
      // out of the live list, and a stayed-open line must still name it.
      const titles = new Map(toClose.map(s => [s.key, sessionDisplayTitle(s)]))
      // The open chat closes last, so its close lands outside this tree
      // instead of opening a session the next close would take away.
      const close = [...toClose.filter(s => s.key !== activeSlot), ...toClose.filter(s => s.key === activeSlot)].map(s => s.key)
      // Mark each close as this window's own before the server removes the
      // rows, as the row ✕ does: a removal this window did not hold reads as
      // "closed outside this window" and the chat page stops instead of landing.
      // An in-flight hold, as the row ✕'s DELETE arms: it lasts while the server
      // works through the list, and is confirmed or released by its answer.
      const requestId = `folder-cleanup-${root.id}-${Date.now()}`
      for (const key of close) dispatch(armInFlightCloseHold({ key, requestId }))
      const release = (keys: string[]) => {
        for (const key of keys) dispatch(releaseCloseHold({ key, requestId }))
        if (keys.length) void dispatch(fetchSlots())
      }
      // Each session's incarnation as listed: the server closes only that one,
      // never a replacement that took the same key in the meantime.
      const incarnations = Object.fromEntries(toClose.filter(s => s.incarnation).map(s => [s.key, s.incarnation as string]))
      // A large tree can take longer than one in-flight deadline to close:
      // keep the holds this request owns alive until the server answers.
      const keepAlive = setInterval(() => {
        for (const key of close) dispatch(extendInFlightCloseHold({ key, requestId }))
      }, CLOSE_HOLD_KEEPALIVE_MS)
      let res: Awaited<ReturnType<typeof api.cleanupChatFolders>>
      try {
        res = closeOnly
          ? await api.cleanupChatFolders({ root: root.id, closeOnly: true, close, incarnations })
          : await api.cleanupChatFolders({ includeTopLevel, root: root.id, ids: previewIds ?? [], close, incarnations })
      } catch (err) {
        release(close)
        throw err
      } finally {
        clearInterval(keepAlive)
      }
      // A session the server left open (or skipped) gets its row back.
      const closed = new Set(res.closed ?? [])
      for (const key of close) if (closed.has(key)) dispatch(confirmCloseHold({ key, requestId }))
      release(close.filter(key => !closed.has(key)))
      return { res, titles }
    },
    onSuccess: ({ res, titles }) => {
      // Through the idle gate, not a direct invalidate: this refetch of the
      // folder tree would otherwise land inside a still-pending optimistic
      // folder write in the sidebar and snap it back (see CHAT_FOLDERS_WRITE_KEY).
      invalidateFoldersWhenIdle(queryClient)
      queryClient.invalidateQueries({ queryKey: ['folder-cleanup-preview'] })
      const stayedOpen = res.stayed_open ?? []
      if (stayedOpen.length > 0) {
        const names = stayedOpen.map(key => titles.get(key) ?? key)
        setError(i18nT(closeOnly ? 'pages.chatSidebar.some_sessions_stayed_open_close_all' : 'pages.chatSidebar.some_sessions_stayed_open', { names: fmtList(names) }))
        return
      }
      if (closeOnly) { onClose(); return }
      // The server keeps any previewed folder that gained a session or a new
      // subfolder after the preview. Closing then would look as if they went
      // too; stay open on the fresh preview and name the ones that stayed.
      const deleted = new Set(res.deleted ?? [])
      const stayed = (previewIds ?? []).filter(id => !deleted.has(id))
      if (stayed.length > 0) {
        setNotice(root
          ? i18nT('pages.chatSidebar.some_folders_stayed', { folders: fmtList(stayed.map(id => folderPath(folders, id))) })
          : i18nT('pages.chatSidebar.some_folders_kept'))
        return
      }
      onClose()
    },
    onError: (e) => {
      const { message, report } = thrownNotice(e, i18nT('components.errorBoundary.something_went_wrong'))
      setError(message); setErrorReport(report)
    },
  })
  const title = root
    ? i18nT(closeOnly ? 'pages.chatSidebar.close_all_sessions_in_title' : rootKept ? 'pages.chatSidebar.close_sessions_in_title' : 'pages.chatSidebar.close_sessions_and_delete_title', { name: root.name })
    : i18nT('pages.chatSidebar.clean_up_empty_folders')
  const footer = (
    <div className="flex flex-wrap items-center gap-2 justify-end">
      {/* Disabled mid-run: closing the dialog would not stop the run. */}
      <Btn className="text-[12px] px-3 py-1" disabled={cleanup.isPending} onClick={onClose}>{i18nT('pages.chatSidebar.cancel')}</Btn>
      {(closeOnly ? toClose.length > 0 : preview.isSuccess && (rows.length > 0 || toClose.length > 0)) && (
        <Btn
          danger
          className="text-[12px] px-2 py-1 whitespace-nowrap"
          data-testid="folder-cleanup-confirm"
          disabled={cleanup.isPending || (!closeOnly && preview.isFetching) || countingWorkers}
          {...(paneOnline ? {} : offlineProps(false, i18nT('utils.offline.close_sessions')))}
          onClick={() => { void closeAfterRecount() }}
        >{root
          ? (closeOnly
            ? i18nT(cleanup.isPending ? 'pages.chatSidebar.closing_sessions' : 'pages.chatSidebar.close_all_sessions')
            : rootKept
            ? i18nT(cleanup.isPending ? 'pages.chatSidebar.closing_sessions' : 'pages.chatSidebar.close_sessions')
            : i18nT(cleanup.isPending ? 'pages.chatSidebar.closing_and_deleting' : 'pages.chatSidebar.close_and_delete'))
          : (cleanup.isPending ? i18nT('pages.chatSidebar.deleting_folders') : i18nT('pages.chatSidebar.delete_empty_folders', { count: rows.length }))}</Btn>
      )}
    </div>
  )
  return (
    <Modal
      open
      onClose={onClose}
      dismissDisabled={cleanup.isPending}
      maxWidth={520}
      ariaLabel={title}
      title={<span className="inline-flex items-center gap-1.5">{closeOnly ? <XCircle size={16} aria-hidden="true" /> : <FolderX size={16} aria-hidden="true" />}{title}</span>}
      footer={footer}
    >
      <div className="text-sm" data-testid="folder-cleanup-panel">
      <div className="text-muted text-[12px] mb-2">{i18nT(root ? (closeOnly ? 'pages.chatSidebar.close_all_sessions_explainer' : rootKept ? 'pages.chatSidebar.close_sessions_explainer' : 'pages.chatSidebar.close_sessions_and_delete_explainer') : 'pages.chatSidebar.empty_folders_explainer')}</div>
      {root && rootKept && !closeOnly && (
        <div className="text-[12px] text-text mb-2" data-testid="folder-cleanup-root-kept">
          {i18nT(ROOT_KEPT_LINE[rootKept], { name: root.name })}
        </div>
      )}
      {root ? toClose.length > 0 && (
        <div className="mb-2">
          <GroupHeading label={i18nT('pages.chatSidebar.sessions_to_close')} count={toClose.length} />
          <div ref={attachSessions} className={`max-h-40 overflow-y-auto rounded-md border border-border bg-bg-elevated p-1.5 ${sessionEdges.bottom ? MORE_BELOW_MASK : ''}`} data-testid="folder-cleanup-sessions">
            <div ref={attachSessionsContent}>
            {toClose.map((s, i) => {
              const path = `${folderPath(folders, s.folder_id ?? '')} / ${sessionDisplayTitle(s)}`
              return (
                <div key={s.key} className="text-[12px] text-muted py-0.5 px-1">
                  <TruncatedText full={path} className="block" />
                  {notes[i] && <div className="text-[11px] text-warn" data-testid="folder-cleanup-busy">{notes[i]}</div>}
                  {workerCountFailed(s.key) && (
                    // Wrapped, so the hand-off takes its own line in this narrow row.
                    <ErrorNotice message={i18nT('pages.chatSidebar.worker_count_failed')} variant="inline" askAgent onHandoff={onClose} className="flex-wrap" messageClassName="grow basis-[calc(100%-2rem)]" testId="folder-cleanup-workers-error" />
                  )}
                </div>
              )
            })}
            </div>
          </div>
        </div>
      ) : (
        <label className="flex items-center gap-2 text-[12px] text-muted mb-2 cursor-pointer">
          <input type="checkbox" checked={includeTopLevel} onChange={e => setIncludeTopLevel(e.target.checked)} aria-label={i18nT('pages.chatSidebar.include_top_level_folders')} data-testid="folder-cleanup-top-level" />
          {i18nT('pages.chatSidebar.include_top_level_folders')}
        </label>
      )}
      <div className="text-[12px] text-muted mb-3">
        {closeOnly
          ? toClose.length === 0 && i18nT('pages.chatSidebar.no_sessions_to_close')
          : preview.isLoading
          ? i18nT('pages.chatSidebar.checking')
          : preview.isError
            ? (
              <span className="inline-flex items-center gap-2 flex-wrap">
                <ErrorNotice message={i18nT('pages.chatSidebar.failed_to_load_preview')} variant="inline" askAgent onHandoff={onClose} testId="folder-cleanup-preview-error" />
                <Btn className="text-[12px] px-2 py-0.5" onClick={() => preview.refetch()}>{i18nT('pages.chatSidebar.retry')}</Btn>
              </span>
            )
            : rows.length === 0
              ? (root ? toClose.length === 0 && i18nT('pages.chatSidebar.nothing_to_close_or_delete') : i18nT('pages.chatSidebar.no_empty_folders'))
              : (<>
                {root && <GroupHeading label={i18nT('pages.chatSidebar.folders_to_delete')} count={rows.length} />}
                <div className="max-h-40 overflow-y-auto rounded-md border border-border bg-bg-elevated p-1.5" data-testid="folder-cleanup-list">
                  {rows.map(r => (
                    <div key={r.id} className="flex items-center gap-1 text-[12px] text-muted py-0.5 px-1">
                      <TruncatedText full={r.path} />
                      {archived[r.id] ? (
                        <span
                          className="ml-auto shrink-0 inline-flex items-center gap-0.5 text-[11px] opacity-60"
                          title={i18nT('pages.chatSidebar.archived_sessions_kept', { count: archived[r.id] })}
                          aria-label={i18nT('pages.chatSidebar.archived_sessions_kept', { count: archived[r.id] })}
                          data-testid="folder-cleanup-archived"
                        ><Clock size={11} aria-hidden="true" />{i18nT('pages.chatSidebar.archived_count', { count: archived[r.id] })}</span>
                      ) : null}
                    </div>
                  ))}
                </div>
              </>)}
      </div>
      {notice && <div className="text-[12px] text-muted mb-2" role="status" data-testid="folder-cleanup-notice">{notice}</div>}
      <ErrorNotice message={error} report={errorReport} askAgent onHandoff={onClose} className="mb-2" testId="folder-cleanup-error" />
      </div>
    </Modal>
  )
}
