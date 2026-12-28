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
 *  row's own probe error does. It is left out with its hint when the row already
 *  shows that same error under a title that names it, so nothing is said twice; the
 *  time stays.
 *  Absent `lastError` (no failure on record) renders nothing, and neither does a
 *  server that is connected now: a key just fixed must not sit under its old refusal
 *  until the next list read drops the record. */
export default function McpLastFailure({ row, askAgent = true }: { row: McpServer; /** Off while edits are staged: a hand-off would drop them. */ askAgent?: boolean }) {
  if (!row.lastError || row.status === 'ok') return null
  // The store keeps the first 400 characters of an error, so a long probe error is
  // shown above whole and the saved copy is its start.
  const shownAbove = row.status === 'error' && !!row.error?.startsWith(row.lastError)
  return (
    <div className="text-[13px] text-muted break-words" data-testid="mcp-last-failure">
      <div>{i18nT('pages.overview.mcpTab.last_failed', { when: timeAgo(row.lastFailedAt ?? 0) })}</div>
      {shownAbove ? null : (
        <ErrorNotice variant="inline" actionPlacement="below-on-phone" message={row.lastError} askAgent={askAgent} testId="mcp-last-failure-error" />
      )}
      {row.lastErrorHint && !shownAbove ? (
        <div className="text-warn" data-testid="mcp-last-failure-hint">
          {HINTS[row.lastErrorHint]()}
        </div>
      ) : null}
    </div>
  )
}
