import ErrorNotice from '../../components/ErrorNotice'
import { i18nT } from '../../i18n/t'
import type { McpServer } from '../../types'
import { timeAgo } from '../../utils/timeAgo'

const HINTS = {
  command_not_found: () => i18nT('pages.overview.mcpTab.last_error_hint_command_not_found'),
  auth_rejected: () => i18nT('pages.overview.mcpTab.last_error_hint_auth_rejected'),
  env_missing: () => i18nT('pages.overview.mcpTab.last_error_hint_env_missing'),
  timeout: () => i18nT('pages.overview.mcpTab.last_error_hint_timeout'),
} as const

/** When a server's latest failed probe happened, what it said, and one fix hint.
 *
 *  The saved error goes through `ErrorNotice` with the agent hand-off, as the
 *  row's own probe error does. It is left out when the row already shows that
 *  same error, so the sentence does not appear twice; the time and the hint stay.
 *  Absent `lastError` (no failure on record) renders nothing. */
export default function McpLastFailure({ row }: { row: McpServer }) {
  if (!row.lastError) return null
  // The store keeps the first 400 characters of an error, so a long probe error is
  // shown above whole and the saved copy is its start.
  const shownAbove = row.status === 'error' && !!row.error?.startsWith(row.lastError)
  return (
    <div className="mt-0.5 text-[12px] text-muted break-words" data-testid="mcp-last-failure">
      <div>{i18nT('pages.overview.mcpTab.last_failed', { when: timeAgo(row.lastFailedAt ?? 0) })}</div>
      {shownAbove ? null : (
        <ErrorNotice variant="inline" message={row.lastError} askAgent messageClassName="break-words" testId="mcp-last-failure-error" />
      )}
      {row.lastErrorHint ? (
        <div className="text-warn" data-testid="mcp-last-failure-hint">
          {HINTS[row.lastErrorHint]()}
        </div>
      ) : null}
    </div>
  )
}
