/**
 * Whether an embedded pane is offline right now, for code below React and the
 * store (the API client, the query client). Kept apart from offlineReading,
 * which reads the Redux store, so a store-free import graph (the App SDK
 * composer reaches the API client) stays store-free. The one always-mounted
 * watcher feeds it through offlineReading's `noteConnection`.
 */
import { isEmbeddedPane } from './embedded'
import { i18nT } from '../i18n/t'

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

/** The refusal's own type, so a caller can show its translated reconnect line
 *  and still tell it from a native fetch `TypeError`. */
export class OfflineWriteRefusal extends TypeError {}

/** What a write gets while an embedded pane is offline: it fails at once, as an
 *  unreachable gateway would, so no caller's request waits and lands on
 *  reconnect. The API client returns it before sending. */
export function offlineWriteRefusal(): Promise<never> {
  return Promise.reject(new OfflineWriteRefusal(i18nT('utils.offline.gateway_offline_reconnect', { action: i18nT('utils.offline.send') })))
}
