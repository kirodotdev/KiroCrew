/**
 * Which transcript rows the live-browser card (`BrowserLiveCard`) anchors on.
 * Kept apart from the card, so the transcript can tell a browser turn without
 * loading the card itself: that loads with the first turn that draws one
 * (`lazyLiveCards.tsx`).
 */
import type { ChatMessage } from '../../types'
import { mcpIdentityFromTitle } from '../../utils/toolCallTitle'
import { isToolCallRow, stripToolCallLead } from '../../lib/toolRowContract'

/** The `browser` tool row: the trusted name when the gateway stamped one, else the pill text.
 *
 * The tool is a managed-MCP tool, so a real row reads `Tool: @kirocrew-core/browser`
 * (the `@server/tool` form every MCP call arrives in) and a stamped name may carry
 * the server too. Both spellings are the one tool; a bare `browser` is kept for the
 * built-in shape and the fixtures. Any other MCP spelling a backend uses (an ACP
 * backend writes `mcp__server__tool`) is read by the shared `mcpIdentityFromTitle`.
 * opencode has no `_meta` identity and fuses the title as `kirocrew-core_browser`,
 * so Crew's own server is accepted fused as well (issue #36264). claude-agent-acp
 * titles an MCP call `<server>: <tool>` and the row carries no stamped name, so
 * `kirocrew-core: browser` is accepted too. The server half is spelled out, not a
 * wildcard: another server's `open_browser` must never anchor this card. */
const BROWSER_ROW_RE = /^(?:@(?:[\w.-]+\/)?)?browser(?:\s|$)/
const FUSED_BROWSER_ROW_RE = /^kirocrew-core(?:_+|:\s+)browser(?:\s|$)/
const NAMESPACED_BROWSER_RE = /(?:^|\/|::|___)browser$/
function namesBrowser(name: string): boolean {
  const mcp = mcpIdentityFromTitle(name)
  return mcp ? mcp.tool === 'browser' : NAMESPACED_BROWSER_RE.test(name)
}
export function isBrowserToolMessage(msg: ChatMessage): boolean {
  if (msg.role !== 'tool') return false
  const trusted = msg.meta?.tool_name
  if (typeof trusted === 'string' && trusted) return namesBrowser(trusted)
  if (!isToolCallRow(msg.content)) return false
  const label = stripToolCallLead(msg.content)
  if (BROWSER_ROW_RE.test(label) || FUSED_BROWSER_ROW_RE.test(label)) return true
  const pill = label.match(/^(\S+)(?:\s|$)/)
  return !!pill && mcpIdentityFromTitle(pill[1])?.tool === 'browser'
}

/** What a turn's card anchors on: the first browser row's call id, else its timestamp. */
export function browserLiveAnchor(msg: ChatMessage): { key: string; ts: number | null } {
  const id = msg.meta?.tool_call_id
  const key = typeof id === 'string' && id ? `call:${id}` : `ts:${msg.ts ?? ''}`
  const n = msg.ts ? Number(msg.ts) : NaN
  // Server timestamps are seconds (a float string); an ISO string parses too.
  const ts = Number.isFinite(n) ? n * 1000 : msg.ts ? Date.parse(msg.ts) : NaN
  return { key, ts: Number.isFinite(ts) ? ts : null }
}
