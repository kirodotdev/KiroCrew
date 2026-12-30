/** Rebuilding an MCP App frame for a tool row whose live payload is gone.
 *
 *  The live `mcp_app_render` event reaches only a browser attached when the tool
 *  ran, and `chat.mcpApps` is memory-only, so a reload, a reopened chat and an
 *  unattended turn all leave the row without a payload. The backend stamps the
 *  lead row with `meta.mcp_app_ref` (`chat_turn/tool_results.py`), and
 *  `POST /api/mcp-apps/rebuild` returns the payload after it checks the owner,
 *  the session and that the record's claim names this row's `meta.mid`. */
import { apiTransport } from '../api/apiTransport'
import type { ChatMessage } from '../types'
import type { McpAppRenderPayload } from './mcpAppSrcdoc'

/** The spool id a lead row names for its app, or '' when it names none. */
export const rebuildableAppSpool = (msg: Pick<ChatMessage, 'meta'>): string => {
  if (msg.meta?.mcp_app_lead !== true) return ''
  const ref = msg.meta?.mcp_app_ref as { spool_id?: unknown } | undefined
  return typeof ref?.spool_id === 'string' ? ref.spool_id : ''
}

/** Whether a tool row can have its app rebuilt (see `rebuildableAppSpool`). */
export const isRebuildableAppRow = (msg: Pick<ChatMessage, 'meta'>): boolean =>
  rebuildableAppSpool(msg) !== ''

/** What a rebuild ask came back with. `unavailable` is the server saying the app
 *  cannot be shown (expired record, a row the claim does not name, a refused
 *  caller): the row keeps the "not viewable here" notice. `error` is a transport
 *  failure, a server error or an unreadable reply: the app may still exist, so
 *  the row says the load failed and offers a retry. */
export type RebuildResult =
  | { kind: 'app'; payload: McpAppRenderPayload }
  | { kind: 'unavailable' }
  | { kind: 'error' }

export async function fetchRebuiltMcpApp(
  sessionKey: string,
  toolCallId: string,
  spoolId: string,
  mid: string,
  subAgent = '',
): Promise<RebuildResult> {
  try {
    const resp = await apiTransport.request('/api/mcp-apps/rebuild', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Session-Key': sessionKey },
      body: JSON.stringify({ spool_id: spoolId, mid }),
    })
    // The route answers one 404 for every case where the app cannot be shown,
    // and 403 for a refused session or a disabled feature.
    if (resp.status === 404 || resp.status === 403) return { kind: 'unavailable' }
    if (!resp.ok) return { kind: 'error' }
    const body = (await resp.json().catch(() => null)) as { app?: unknown } | null
    const app = body?.app
    if (!app || typeof app !== 'object') return { kind: 'error' }
    // Keyed by this row's own slot and call, as the live event is. A sub-agent's
    // app names that sub-agent from the row's own `meta.sub_agent`, as the live
    // frame did; the record does not carry it.
    return {
      kind: 'app',
      payload: {
        ...(app as McpAppRenderPayload),
        session_key: sessionKey,
        tool_call_id: toolCallId,
        ...(subAgent ? { sub_agent: subAgent } : {}),
      },
    }
  } catch {
    return { kind: 'error' }
  }
}
