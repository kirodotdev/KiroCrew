/** The notice for a sidebar action whose request threw (#60983).
 *  An `ApiError` carries the gateway's reason or the translated line
 *  `friendlyErrText` built, and an offline refusal carries the translated
 *  reconnect instruction, so both are shown. Any other throw (a fetch `TypeError`,
 *  a JSON parse `SyntaxError`) is English internals, so the action's own
 *  translated `fallback` shows instead. The report is the request's own, for the
 *  Ask the agent hand-off, which cannot find it from the fallback text. */
import { ApiError } from '../api/apiError'
import { OfflineWriteRefusal } from '../lib/paneOffline'
import { reportForError, type ErrorReport } from './errorReport'

export function thrownNotice(e: unknown, fallback: string): { message: string; report: ErrorReport | undefined } {
  return { message: (e instanceof ApiError || e instanceof OfflineWriteRefusal) && e.message ? e.message : fallback, report: reportForError(e) }
}
