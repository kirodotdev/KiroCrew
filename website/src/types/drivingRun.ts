/** A sub-agent of this chat that drove a window, as its card needs it. */
export interface DrivingRun {
  id: string
  /** The run's own session: the key its relayed screenshots carry. */
  session: string
  name: string
  /** When its first call that reached a window began, ms on the gateway's clock. */
  since: number
  /** When the run started, on the same clock. */
  started: number
  /** The row of this chat the gateway stamped as the run's place. */
  row?: { mid: string; ts: string }
  /** For a nested run, the run above it that this chat started. */
  top?: string
  running: boolean
}
