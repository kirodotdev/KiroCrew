import { Hourglass } from 'lucide-react'
import { startWaitText } from '../chat/startWait'

interface SeatWaiter { running?: boolean; start_wait?: string }

/** The words for a conductor's dispatched starts that wait for a free session. */
export const seatWaitText = (slot: SeatWaiter): string => startWaitText(slot.start_wait) ?? ''

/** The row state of a conductor idle at its cap of open sessions: the starts it dispatched
 *  wait for one to close. A running turn shows its own work instead. It stands above the
 *  lines of its workers, which say nothing of the ones not started. `lineCls` and `iconPx`
 *  are the row's own status-line class and glyph size, so the line matches those around it. */
export function seatWaitRow(slot: SeatWaiter, lineCls: string, iconPx: number) {
  return {
    key: 'seat_wait',
    when: !slot.running && slot.start_wait === 'seat',
    build: () => (
      <div className={lineCls} title={seatWaitText(slot)} data-testid="session-seat-wait">
        <Hourglass size={iconPx} className="shrink-0" aria-hidden />
        <span className="truncate">{seatWaitText(slot)}</span>
      </div>
    ),
  }
}
