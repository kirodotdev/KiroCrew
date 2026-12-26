import { useEffect, useRef, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { centerWhileSettling } from '../../hooks/useSettingHighlight'
import { useRenderedLocationIsCurrent } from '../../hooks/useRenderedLocationIsCurrent'
import type { McpServer } from '../../types'

/** `?highlight=<server name>` opens the MCP Servers list on that server's row,
 *  the way `/settings/<tab>?highlight=<id>` opens a setting's row. */
export const MCP_HIGHLIGHT_PARAM = 'highlight'

/**
 * The server a link names (a Bot's "open this server"): once the list has
 * loaded, its row is marked and scrolled into view, and the param is dropped.
 * A filter that hides the row is cleared; a name the list does not have marks
 * nothing. Returns the marked name and the ref its row takes.
 *
 * `loaded` must mean a settled read, not a cached list still re-reading: a
 * server a Bot just added is missing from the cache until that read lands.
 */
export function useMcpRowHighlight(
  servers: McpServer[],
  loaded: boolean,
  shown: McpServer[],
  setFilter: (q: string) => void,
) {
  const [params, setParams] = useSearchParams()
  const wanted = params.get(MCP_HIGHLIGHT_PARAM)
  const renderedLocationIsCurrent = useRenderedLocationIsCurrent()
  const [highlighted, setHighlighted] = useState<string | null>(null)
  const rowRef = useRef<HTMLTableRowElement>(null)
  useEffect(() => {
    // A render that still carries the previous location would write the
    // replace over the entry a click just made; the newer render runs this again.
    if (wanted === null || !loaded || !renderedLocationIsCurrent()) return
    const found = servers.some(s => s.name === wanted)
    if (found && !shown.some(s => s.name === wanted)) setFilter('')
    setHighlighted(found ? wanted : null)
    setParams(prev => {
      const next = new URLSearchParams(prev)
      next.delete(MCP_HIGHLIGHT_PARAM)
      return next
    }, { replace: true })
  }, [wanted, loaded, servers, shown, setFilter, setParams, renderedLocationIsCurrent])
  useEffect(() => {
    if (highlighted !== null && rowRef.current) return centerWhileSettling(rowRef.current)
  }, [highlighted])
  return { highlighted, rowRef }
}
