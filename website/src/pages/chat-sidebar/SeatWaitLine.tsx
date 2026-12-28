import { Hourglass } from 'lucide-react'
import { startWaitText } from '../chat/startWait'

/** The status line of a conductor idle at its cap of open sessions: the starts it dispatched
 *  wait for one to close. `lineCls` and `iconPx` are the row's own status-line class and glyph
 *  size, so this line matches the lines around it. */
export function SeatWaitLine({ wait, lineCls, iconPx }: { wait: string | undefined; lineCls: string; iconPx: number }) {
  const text = startWaitText(wait)
  return (
    <div className={lineCls} title={text ?? undefined} data-testid="session-seat-wait">
      <Hourglass size={iconPx} className="shrink-0" aria-hidden />
      <span className="truncate">{text}</span>
    </div>
  )
}
