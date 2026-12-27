/** A conductor mode root's crew summary line on its session row. Moved out of
 *  `SessionRow.tsx`; a title-only card's crew mark (`CompactCrewMarks`) reads the
 *  same `useCrewRootAttention` counts, so the two never disagree, and a
 *  title-only card mounts this line `failedOnly`, so a failed crew read shows the
 *  same notice and hand-off at rest as on the full card. */
import type { ReactNode } from 'react'
import { Hourglass } from 'lucide-react'
import type { CrewWorkFacts } from '../../types'
import { CrewRowAttention } from '../../components/crew/CrewRowCounts'
import { useCrewRootAttention } from '../../components/crew/useCrewRootAttention'
import { CrewStateWord, type CrewRowOwnState } from './CrewRowState'
import { startWaitText } from '../chat/startWait'
import ErrorNotice from '../../components/ErrorNotice'
import { useNoticeHidden } from '../../hooks/useOutageStand'
import { i18nT } from '../../i18n/t'

/** A conductor mode root's status line: "N needs you", "N stalled" (plus who
 *  stalled longest), "N running", or "Done" -- only what applies. With no crew
 *  and nothing owed it shows *fallback*, the row's usual line, or what the crew
 *  waits for when nothing runs and a worker's turn waits to start. *failedOnly*
 *  renders the line only while the crew read has failed, nothing otherwise. */
export function CrewRootSummaryLine({ root, fallback, own = null, work, rootOwes = 0, dot = null, lineCls, failedOnly = false }: {
  root: string; lineCls: string; fallback: ReactNode; own?: CrewRowOwnState | null; /** The row's unread dot, kept in front of the status. */ dot?: ReactNode
  /** The root's ledger in brief (`crew_work`): what waits on a person, what stalled. */
  work?: CrewWorkFacts | null
  /** The root itself holds an approval or a question for the person. */
  rootOwes?: number
  /** A title-only card: the line exists only to show a failed crew read. */
  failedOnly?: boolean
}) {
  // The server's groups (the worker list API), so the row, the panel, the
  // breadcrumb and the reply's status row agree (`useCrewRootAttention`). Only
  // what needs attention is drawn (CrewRowAttention); the full counts live in
  // the tooltip. A failed poll says so in the status line.
  const { failed, paused, total, done, running, needsYou, stalled, stalledName, stalledForMs, startWait, title } = useCrewRootAttention(root, work, rootOwes)
  const readHidden = useNoticeHidden(failed ? i18nT('commandCenter.workers_error') : null, true)
  if (failedOnly && (!failed || readHidden)) return null
  // Finished only when the main chat is settled too, and, with a ledger, the gateway's run verdict says done.
  const allDone = (work?.run ? work.run.settled === 'done' : total > 0 && done === total) && !own
  // An interrupted turn or a stalled goal loop of the main chat is said first.
  const ownFirst = !paused && own && (own.kind === 'paused' || own.kind === 'stalled') ? own : null
  // Nothing needs attention and the crew is not finished (or paused): the row's usual line.
  if (!failed && !paused && !ownFirst && !allDone && needsYou === 0 && stalled === 0 && running === 0) {
    const waitText = own && own.kind !== 'waiting' ? null : startWaitText(startWait)
    if (!waitText) return <>{fallback}</>
    return (
      <div className={`${lineCls} text-muted`} title={title} data-testid="crew-root-start-wait">{dot}
        <Hourglass size={11} className="shrink-0" aria-hidden />
        <span className="truncate">{waitText}</span>
      </div>
    )
  }
  // The failed read is the outage the ConnectionBanner says: the row's usual line.
  if (failed && readHidden && !own) return <>{fallback}</>
  return (
    <div className={lineCls} data-testid="crew-root-summary">{dot}
      {/* The row's own state outranks a failed crew read: it is said first. */}
      {failed && own && <CrewStateWord kind={own.kind} title={own.title} />}
      {!failed && ownFirst && <CrewStateWord kind={ownFirst.kind} title={ownFirst.title} />}
      {failed ? (
        <ErrorNotice variant="inline" askAgent className="min-w-0" messageClassName="truncate" messageTooltip={i18nT('commandCenter.workers_error')} message={i18nT('commandCenter.workers_error')} read />
      ) : (
        <CrewRowAttention needsYou={needsYou} stalled={stalled} running={running} done={allDone} paused={paused}
          stalledName={stalled > 0 ? stalledName : undefined} stalledForMs={stalled > 0 ? stalledForMs : undefined} title={title} />
      )}
    </div>
  )
}
