/** "Close all" behind a sleeping-sessions row: which of its sessions the press
 *  may close, and the dialog that lists them and closes them on one confirm. */
import type { RefObject } from 'react'
import { shallowEqual } from 'react-redux'
import { useQuery } from '@tanstack/react-query'
import { XCircle } from 'lucide-react'
import { cronJobsQuery } from '../../api/cronJobsQuery'
import Modal from '../../components/Modal'
import { MORE_BELOW_MASK } from '../../components/ModelEffortDropdown'
import TruncatedText from '../../components/TruncatedText'
import { Btn } from '../../components/ui'
import { useScrollEdgesY } from '../../hooks/useScrollEdges'
import { crewOf } from '../../hooks/useInstanceSessions'
import { cachedViewerIds } from '../../hooks/sharedCrew/cachedViewer'
import { joinSentences } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { closeBusyReasons, openWorkerCount } from '../../lib/closeBusyGate'
import { jobsLine, otherStarter, reasonLine, reportingJobNames, runningTasksLine } from '../../lib/closeConfirmPrompt'
import { closeSessionsForReopen } from '../../lib/closedSessionUndo'
import { readsOffline, readsOfflineNow, useOfflineNow } from '../../lib/offlineReading'
import { useAppDispatch, useAppSelector, useAppStore, type RootState } from '../../store'
import { offlineProps } from '../../utils/offline'
import { sessionDisplayTitle } from '../../utils/sessionDisplayTitle'
import { isPeerRow } from './rowIdentity'
import { opensElsewhereOf } from './rows'
import type { Slot } from './types'

/** The sleeping rows "Close all" closes: the ones whose own row shows a ✕.
 *  A peer row and a row that opens on another page belong to someone else's
 *  lifecycle, and an adopted remote-crew row is only released from this
 *  machine through its labelled menu item, so none of them is closed here. */
export function sleepingCloseTargets(staleSlots: readonly Slot[]): Slot[] {
  return staleSlots.filter(s => !isPeerRow(s) && !crewOf(s) && opensElsewhereOf(s) === null)
}

/** Whether "Close all" closes `slotKey` itself. A session with open workers
 *  closes them with it, and how many is the server's answer that its own ✕
 *  reads at the press, so such a session is closed from its own row. */
export function closesWithoutWorkers(state: RootState, slotKey: string): boolean {
  return openWorkerCount(state, slotKey) === 0
}

function starterLine(name: string | null): string[] {
  return name === null ? [] : [i18nT('hooks.useSessionActions.close_confirm.reason_other_starter', { name })]
}

/**
 * Lists every session the press closes, each with the live work its row ✕
 * would ask about, and closes them all on Close. The list is the caller's live
 * one, so a session that wakes while the dialog is open leaves it, and the
 * dialog goes with its row once none is left. Each close is the row ✕'s
 * (`deleteSlot`): the session moves to Older Sessions and can be reopened.
 */
export function CloseSleepingDialog({ sessions, kept, returnFocusTo, onClose }: {
  sessions: readonly Slot[]
  /** How many of the row's sleeping sessions stay open because they have open workers. */
  kept: number
  /** The expander button: the Close all button is drawn only while the row holds focus. */
  returnFocusTo: RefObject<HTMLElement | null>
  onClose: () => void
}) {
  const dispatch = useAppDispatch()
  const store = useAppStore()
  // Busy lines make rows tall, so the capped list can hide a session it will
  // close: fade its bottom edge while more rows sit below.
  const [attachList, listEdges, , attachListContent] = useScrollEdgesY<HTMLDivElement>()
  // Read once, as the row ✕ reads it: a chat someone else started closes for
  // everyone, so its row says who started it, as that ✕'s prompt does.
  const viewerIds = cachedViewerIds()
  // The running background tasks a close stops come from the chat's cached task
  // list, as the row ✕'s prompt reads them.
  const busy = useAppSelector(state => sessions.map(s => joinSentences([
    ...starterLine(otherStarter(state, s.key, viewerIds)),
    ...closeBusyReasons(state, s.key).map(reasonLine),
    runningTasksLine(state, s.key),
  ])), shallowEqual)
  // The cached job list, never fetched from here: a row names the scheduled
  // jobs that report to it.
  const { data: cronJobs } = useQuery({ ...cronJobsQuery, enabled: false })
  const notes = sessions.map((s, i) => joinSentences([busy[i], jobsLine(reportingJobNames(s.key, cronJobs), 'close')]))
  const title = i18nT('pages.chatSidebar.stale_close_all_title', { count: sessions.length })
  // An embedded pane whose link is down refuses the close, as the row ✕ does:
  // `deleteSlot` drops each row before the write is refused.
  const offlineNow = useOfflineNow()
  const offline = readsOffline() && offlineNow
  const confirm = () => {
    const state = store.getState()
    if (readsOfflineNow(state.dashboard)) return
    // Read at the press: a session that started a worker since the list drew stays open.
    const close = sessions.filter(s => closesWithoutWorkers(state, s.key)).map(s => s.key)
    if (close.length > 0) closeSessionsForReopen(dispatch, store.getState, close)
    onClose()
  }
  const footer = (
    <div className="flex flex-wrap items-center gap-2 justify-end">
      <Btn className="text-[12px] px-3 py-1" onClick={onClose}>{i18nT('pages.chatSidebar.cancel')}</Btn>
      {/* Says the count, like the title: the folder menu's "Close all sessions"
          closes awake sessions too, and this closes only the sleeping ones. */}
      <Btn
        danger className="text-[12px] px-2 py-1 whitespace-nowrap" data-testid="stale-close-all-confirm"
        {...(offline ? offlineProps(false, i18nT('utils.offline.close_sessions')) : {})}
        onClick={confirm}
      >
        {title}
      </Btn>
    </div>
  )
  return (
    <Modal
      open
      onClose={onClose}
      maxWidth={520}
      ariaLabel={title}
      returnFocusTo={returnFocusTo}
      title={<span className="inline-flex items-center gap-1.5"><XCircle size={16} aria-hidden="true" />{title}</span>}
      footer={footer}
    >
      <div className="text-sm" data-testid="stale-close-all-dialog">
        <div className="text-muted text-[12px] mb-2">{i18nT('pages.chatSidebar.stale_close_all_explainer')}</div>
        {kept > 0 && <div className="text-muted text-[12px] mb-2" data-testid="stale-close-all-kept">{i18nT('pages.chatSidebar.stale_close_all_kept', { count: kept })}</div>}
        <div ref={attachList} className={`max-h-60 overflow-y-auto rounded-md border border-border bg-bg-elevated p-1.5 ${listEdges.bottom ? MORE_BELOW_MASK : ''}`} data-testid="stale-close-all-list">
          <div ref={attachListContent}>
            {sessions.map((s, i) => (
              <div key={s.key} className="text-[12px] text-muted py-0.5 px-1" data-testid="stale-close-all-row">
                <TruncatedText full={sessionDisplayTitle(s)} className="block" />
                {notes[i] && <div className="text-[11px] text-warn" data-testid="stale-close-all-busy">{notes[i]}</div>}
              </div>
            ))}
          </div>
        </div>
      </div>
    </Modal>
  )
}
