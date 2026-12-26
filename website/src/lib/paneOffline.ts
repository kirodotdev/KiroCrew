/**
 * Whether an embedded pane is offline right now, for code below React and the
 * store (the API client, the query client). Kept apart from offlineReading,
 * which reads the Redux store, so a store-free import graph (the App SDK
 * composer reaches the API client) stays store-free. The one always-mounted
 * watcher feeds it through offlineReading's `noteConnection`.
 */
import { isEmbeddedPane } from './embedded'

const READS_OFFLINE = isEmbeddedPane()
let offline = false

/** Whether this page reads offline at all: an embedded pane. */
export function paneReadsOffline(): boolean {
  return READS_OFFLINE
}

/** True while an embedded pane's socket is down. False in a top-level page. */
export function paneOfflineNow(): boolean {
  return READS_OFFLINE && offline
}

/** Set by offlineReading's `noteConnection`, and by its test reset. */
export function notePaneOffline(next: boolean): void {
  offline = next
}
