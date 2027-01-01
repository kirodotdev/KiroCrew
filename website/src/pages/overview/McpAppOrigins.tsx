import { i18nT } from '../../i18n/t'
import type { McpAppOrigins as Origins } from '../../types'

/** The kinds in the order the frame's policy lists them, each with its label. */
const KINDS = [
  ['connectDomains', 'pages.mcpServers.app_origins_connect'],
  ['resourceDomains', 'pages.mcpServers.app_origins_resource'],
  ['frameDomains', 'pages.mcpServers.app_origins_frame'],
  ['baseUriDomains', 'pages.mcpServers.app_origins_base'],
] as const

const REASONS: Record<string, string> = {
  too_broad: 'pages.mcpServers.app_origins_reason_too_broad',
  not_an_origin: 'pages.mcpServers.app_origins_reason_not_an_origin',
  not_a_string: 'pages.mcpServers.app_origins_reason_not_a_string',
  too_long: 'pages.mcpServers.app_origins_reason_too_long',
  too_many: 'pages.mcpServers.app_origins_reason_too_many',
  local_address: 'pages.mcpServers.app_origins_reason_local_address',
}

function Origin({ children }: { children: string }) {
  return <code className="[overflow-wrap:anywhere] font-mono text-[12px]">{children}</code>
}

/**
 * The sites a server's MCP Apps may reach, as the frames were given them, and the
 * declared entries that were not allowed. Read-only: the owner sees them here and
 * nothing asks them to approve one (see `kiro_crew.mcp_app_origins`).
 */
export default function McpAppOrigins({ origins }: { origins: Origins }) {
  const dropped = origins.rejected ?? []
  const more = origins.rejectedOmitted ?? 0
  return (
    <div className="flex flex-col gap-2" data-testid="mcp-app-origins">
      {KINDS.map(([kind, label]) => {
        const list = origins[kind] ?? []
        if (!list.length) return null
        return (
          <div key={kind} className="flex flex-col" data-kind={kind}>
            <span className="text-muted">{i18nT(label)}</span>
            {list.map(o => <Origin key={o}>{o}</Origin>)}
          </div>
        )
      })}
      {(dropped.length > 0 || more > 0) && (
        <div className="flex flex-col text-warn-text" data-testid="mcp-app-origins-dropped">
          <span>{i18nT('pages.mcpServers.app_origins_dropped')}</span>
          {dropped.map(d => (
            <span key={`${d.field}:${d.value}`}>
              {i18nT('pages.mcpServers.app_origins_dropped_item', {
                value: d.value,
                reason: REASONS[d.reason] ? i18nT(REASONS[d.reason]) : d.reason,
              })}
            </span>
          ))}
          {more > 0 && (
            <span data-testid="mcp-app-origins-dropped-more">{i18nT('pages.mcpServers.app_origins_dropped_more', { count: more })}</span>
          )}
        </div>
      )}
    </div>
  )
}
