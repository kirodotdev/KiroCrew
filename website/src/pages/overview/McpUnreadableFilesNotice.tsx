/**
 * The line the MCP servers list shows for each MCP config file it skipped:
 * one that is not UTF-8 text (Windows PowerShell 5.1's `>` writes UTF-16), is
 * not JSON, or cannot be opened. Such a file adds no rows, so without this line
 * its servers are just missing. The reason is the gateway's own text.
 *
 * Above them, one line while the gateway cannot write the agent config at all: a
 * server then reads Connected here, and no chat gets it.
 */
import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { api } from '../../api/client'
import ErrorNotice from '../../components/ErrorNotice'
import { i18nT } from '../../i18n/t'
import type { McpUnreadableFiles } from '../../types'
import { isPermanentRefusal } from './McpShareRefusedNotice'

export default function McpUnreadableFilesNotice({
  listReadAt,
  className = '',
  stagedChanges = false,
}: {
  /**
   * When the servers list was last read (its query's `dataUpdatedAt`, 0 before
   * the first read). Keyed on it, so a re-read of the list re-reads this too and
   * a repaired file drops its line when its servers appear.
   */
  listReadAt: number
  className?: string
  /** The host page holds staged edits that are not applied yet, so the chat hand-off is off. */
  stagedChanges?: boolean
}) {
  const { data, isError, error } = useQuery<McpUnreadableFiles>({
    queryKey: ['mcp-unreadable-files', listReadAt],
    queryFn: () => api.mcpUnreadableFiles(),
    enabled: listReadAt > 0,
    placeholderData: keepPreviousData,
  })
  // A gateway without the route (404) has nothing to report, as before it existed.
  if (isError && !isPermanentRefusal(error)) {
    return (
      <ErrorNotice
        className={className}
        message={i18nT('pages.overview.mcpTab.unreadable_files_failed')}
        read
        askAgent={!stagedChanges}
        testId="mcp-unreadable-files-error"
      />
    )
  }
  return (
    <>
      {data?.agent_config_blocked && (
        <ErrorNotice
          className={className}
          message={i18nT('pages.overview.mcpTab.agent_config_blocked', { reason: data.agent_config_blocked })}
          askAgent={!stagedChanges}
          testId="mcp-agent-config-blocked"
        />
      )}
      {(data?.files ?? []).map(entry => (
        <ErrorNotice
          key={entry.file}
          className={className}
          message={i18nT('pages.overview.mcpTab.unreadable_file', { file: entry.file, reason: entry.reason })}
          askAgent={!stagedChanges}
          testId="mcp-unreadable-file"
        />
      ))}
    </>
  )
}
