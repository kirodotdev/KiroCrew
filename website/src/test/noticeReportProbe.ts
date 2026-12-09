/**
 * Test helper for gatewayNoticeReports.*.test.tsx: records the props every
 * `ErrorNotice` and `ErrorNoticeMenuItem` renders with, so a test can drive a
 * site's gateway failure and check the notice the person sees carries that
 * failure's report. Use it as:
 *
 *   vi.mock('../components/ErrorNotice', async (importOriginal) =>
 *     (await import('./noticeReportProbe')).probeErrorNotice(await importOriginal()))
 *
 * The real components still render; the probe only watches their props.
 */
import { ApiError } from '../api/apiError'
import { attachReport, recordError, type ErrorReport } from '../utils/errorReport'

export interface SeenNotice {
  kind: 'notice' | 'menu'
  message: string | null | undefined
  report: ErrorReport | undefined
  testId?: string
}

const seen: SeenNotice[] = []

/** Every notice and hand-off menu item rendered since the last `resetSeenNotices`. */
export function seenNotices(): readonly SeenNotice[] {
  return seen
}

export function resetSeenNotices(): void {
  seen.length = 0
}

/** The last render of a notice whose message contains `text` (a string or a pattern). */
export function lastNotice(text: string | RegExp, kind: SeenNotice['kind'] = 'notice'): SeenNotice | undefined {
  const match = (m: string | null | undefined) => !!m && (typeof text === 'string' ? m.includes(text) : text.test(m))
  return [...seen].reverse().find(n => n.kind === kind && match(n.message))
}

/** A gateway call that failed with `status`, as `api/client.ts` reports it: an `ApiError`
 *  journaled as an `api` failure, with the report pinned on it. */
export function gatewayFailure(status: number, endpoint: string, message = `gateway ${status}`, body = '{}'): ApiError {
  return attachReport(new ApiError(status, message, body), recordError({ source: 'api', message, status, endpoint }))
}

type NoticeModule = typeof import('../components/ErrorNotice')

/** Wraps the real module's notice and menu item with a recorder. */
export function probeErrorNotice(real: NoticeModule): NoticeModule {
  const Notice = real.default
  const MenuItem = real.ErrorNoticeMenuItem
  function ProbedNotice(props: Parameters<typeof Notice>[0]) {
    seen.push({ kind: 'notice', message: props.message, report: props.report, testId: props.testId })
    return Notice(props)
  }
  function ProbedMenuItem(props: Parameters<typeof MenuItem>[0]) {
    seen.push({ kind: 'menu', message: props.message, report: props.report })
    return MenuItem(props)
  }
  return { ...real, default: ProbedNotice as typeof Notice, ErrorNoticeMenuItem: ProbedMenuItem as typeof MenuItem }
}
