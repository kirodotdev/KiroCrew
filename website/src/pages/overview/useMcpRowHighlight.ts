import { useEffect, useRef, useState } from 'react'
import { useLocation, useSearchParams } from 'react-router-dom'
import { centerWhileSettling } from '../../hooks/useSettingHighlight'
import { useRenderedLocationIsCurrent } from '../../hooks/useRenderedLocationIsCurrent'
import type { McpServer } from '../../types'

/** `?mcp-server=<name>` opens the MCP Servers list on that server's row, wherever the
 *  page is shown. */
export const MCP_SERVER_PARAM = 'mcp-server'
/** The same link as older ones spell it. Not read in Settings, where `highlight`
 *  names a setting and Settings takes it off the address first. */
const LEGACY_PARAM = 'highlight'

/**
 * The server a link names (a Bot's "open this server"): once the list has
 * loaded, its row is marked and scrolled into view, and the param is dropped.
 * A filter that hides the row is cleared; a name the list does not have marks
 * nothing. Returns the marked name and the ref its row takes.
 *
 * `state` is that of the list's last read. A cached list still re-reading settles
 * nothing: a server a Bot just added is missing from it until that read lands. After
 * a failed read the rows on screen can be opened, and any other name waits.
 */
export function useMcpRowHighlight(
  servers: McpServer[],
  state: 'reading' | 'read' | 'failed',
  shown: McpServer[],
  setFilter: (q: string) => void,
  /** The row the link named is on the list: open it. */
  onFound: (server: McpServer) => void,
  /** When the list was last read, and how to read it again. */
  readAt: number,
  reread: () => void,
) {
  const [params, setParams] = useSearchParams()
  const inSettings = useLocation().pathname.startsWith('/settings')
  const wanted = params.get(MCP_SERVER_PARAM) ?? (inSettings ? null : params.get(LEGACY_PARAM))
  const renderedLocationIsCurrent = useRenderedLocationIsCurrent()
  const [highlighted, setHighlighted] = useState<string | null>(null)
  const rowRef = useRef<HTMLDivElement>(null)
  // When this link was first seen. A page that has just added a server links to it
  // while the list on screen is still the one from before, so a name missing from a
  // list older than the link is waited for, not dropped.
  const seen = useRef<{ name: string; at: number } | null>(null)
  const onFoundRef = useRef(onFound)
  onFoundRef.current = onFound
  const rereadRef = useRef(reread)
  rereadRef.current = reread
  useEffect(() => {
    // A render that still carries the previous location would write the
    // replace over the entry a click just made; the newer render runs this again.
    if (wanted === null) { seen.current = null; return }
    if (seen.current?.name !== wanted) seen.current = { name: wanted, at: Date.now() }
    if (state === 'reading' || !renderedLocationIsCurrent()) return
    const found = servers.find(s => s.name === wanted)
    if (!found && state === 'failed') return
    if (!found && readAt < seen.current.at) { setHighlighted(null); rereadRef.current(); return }
    if (found && !shown.some(s => s.name === wanted)) setFilter('')
    setHighlighted(found ? wanted : null)
    if (found) onFoundRef.current(found)
    setParams(prev => {
      const next = new URLSearchParams(prev)
      next.delete(MCP_SERVER_PARAM)
      if (!inSettings) next.delete(LEGACY_PARAM)
      return next
    }, { replace: true })
  }, [wanted, inSettings, state, readAt, servers, shown, setFilter, setParams, renderedLocationIsCurrent])
  useEffect(() => {
    if (highlighted !== null && rowRef.current) return centerWhileSettling(rowRef.current)
  }, [highlighted])
  return { highlighted, rowRef }
}
