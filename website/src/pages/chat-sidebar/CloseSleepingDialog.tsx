/** "Close all" behind a sleeping-sessions row: which of its sessions the press
 *  may close, and the dialog that lists them and closes them on one confirm. */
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
import { jobsLine, otherStarter, reasonLine, reportingJobNames, workersLine } from '../../lib/closeConfirmPrompt'
import { closeSessionsForReopen } from '../../lib/closedSessionUndo'
import { store, useAppDispatch, useAppSelector } from '../../store'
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
export function CloseSleepingDialog({ sessions, onClose }: { sessions: readonly Slot[]; onClose: () => void }) {
  const dispatch = useAppDispatch()
  // Busy lines make rows tall, so the capped list can hide a session it will
  // close: fade its bottom edge while more rows sit below.
  const [attachList, listEdges, , attachListContent] = useScrollEdgesY<HTMLDivElement>()
  // Read once, as the row ✕ reads it: a chat someone else started closes for
  // everyone, so its row says who started it, as that ✕'s prompt does.
  const viewerIds = cachedViewerIds()
  const busy = useAppSelector(state => sessions.map(s => joinSentences([
    ...starterLine(otherStarter(state, s.key, viewerIds)),
    ...closeBusyReasons(state, s.key).map(reasonLine),
    // The server's count is not read here; the line says workers close with it.
    ...(openWorkerCount(state, s.key) > 0 ? [workersLine(null)] : []),
  ])), shallowEqual)
  // The cached job list, never fetched from here: a row names the scheduled
  // jobs that report to it.
  const { data: cronJobs } = useQuery({ ...cronJobsQuery, enabled: false })
  const notes = sessions.map((s, i) => joinSentences([busy[i], jobsLine(reportingJobNames(s.key, cronJobs), 'close')]))
  const title = i18nT('pages.chatSidebar.stale_close_all_title', { count: sessions.length })
  const closeAll = () => {
    closeSessionsForReopen(dispatch, store.getState, sessions.map(s => s.key))
    onClose()
  }
  const footer = (
    <div className="flex flex-wrap items-center gap-2 justify-end">
      <Btn className="text-[12px] px-3 py-1" onClick={onClose}>{i18nT('pages.chatSidebar.cancel')}</Btn>
      {/* Says the count, like the title: the folder menu's "Close all sessions"
          closes awake sessions too, and this closes only the sleeping ones. */}
      <Btn danger className="text-[12px] px-2 py-1 whitespace-nowrap" data-testid="stale-close-all-confirm" onClick={closeAll}>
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
      title={<span className="inline-flex items-center gap-1.5"><XCircle size={16} aria-hidden="true" />{title}</span>}
      footer={footer}
    >
      <div className="text-sm" data-testid="stale-close-all-dialog">
        <div className="text-muted text-[12px] mb-2">{i18nT('pages.chatSidebar.stale_close_all_explainer')}</div>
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
