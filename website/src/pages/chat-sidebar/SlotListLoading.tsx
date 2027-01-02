/** What the session list shows while it may still be missing chats: skeleton rows in an
 *  empty lane, and one line at the foot of the sidebar until the list is complete. */
import { Loader2 } from 'lucide-react'
import { Skeleton } from '../../components/ui'
import { i18nT } from '../../i18n/t'
import { fmtNumber } from '../../i18n/format'
import { useAppSelector } from '../../store'
import { selectSlotListLoadingLine } from '../../store/dashboardSlice'

const TITLE_WIDTHS = ['70%', '52%', '64%', '45%', '58%']

/** Placeholder rows for a lane whose chats have not arrived. */
export function SlotListSkeleton({ rows = TITLE_WIDTHS.length }: { rows?: number }) {
  return (
    <div className="flex flex-col gap-4 px-3 py-3" data-testid="slot-list-skeleton" aria-hidden="true">
      {TITLE_WIDTHS.slice(0, rows).map(width => (
        <div key={width} className="flex flex-col gap-2">
          <Skeleton className="h-3 motion-reduce:animate-none" style={{ width }} />
          <Skeleton className="h-2.5 w-1/3 motion-reduce:animate-none" />
        </div>
      ))}
    </div>
  )
}

/** The foot line. It sits outside the lanes, so no row moves when it comes or goes. */
export function SlotListLoadingLine() {
  const loading = useAppSelector(selectSlotListLoadingLine)
  const restoring = useAppSelector(s => s.dashboard.slotsRestoring)
  if (!loading) return null
  return (
    <div className="flex shrink-0 items-center gap-2 px-3 py-2 text-[12px] text-muted" data-testid="slot-list-loading">
      <Loader2 size={14} className="shrink-0 animate-spin motion-reduce:animate-none" aria-hidden="true" />
      <span role="status">{i18nT('pages.chatPage.loading')}</span>
      {/* Outside the live region: a screen reader hears "Loading" once, not every count. */}
      {restoring && restoring[1] > 0 && (
        <span className="ml-auto tabular-nums" data-testid="slot-list-loading-count">
          {i18nT('pages.chat.taskProgressBar.done_of_total', { done: fmtNumber(restoring[0]), total: fmtNumber(restoring[1]) })}
        </span>
      )}
    </div>
  )
}
