import { memo } from 'react'
import { useInRouterContext, useNavigate } from 'react-router-dom'

import type { ChatMessage } from '../../types'
import { i18nT } from '../../i18n/t'
import { useLanguageGeneration } from '../../i18n/useLanguageGeneration'
import { clientSecretHref } from '../overview/mcpClientSecretLink'
import NoticeCard from './NoticeCard'
import { Btn } from '../../components/ui'

/** The first server a "needs a client secret" row names (`meta.kind` `mcp_client_secret_needed`), or null. */
export function clientSecretNeededServer(m: ChatMessage): string | null {
  const meta = m.meta as { kind?: unknown; servers?: unknown } | undefined
  if (m.role !== 'notice' || meta?.kind !== 'mcp_client_secret_needed' || !Array.isArray(meta.servers)) return null
  const first = meta.servers.find((s): s is string => typeof s === 'string' && s !== '')
  return first ?? null
}

function OpenRowLink({ server }: { server: string }) {
  const navigate = useNavigate()
  return (
    <Btn
      type="button"
      data-testid="mcp-client-secret-open"
      className="whitespace-nowrap border-0 bg-transparent p-0 text-[inherit] underline underline-offset-2 hover:bg-transparent hover:text-text focus-visible:text-text"
      onClick={() => navigate(clientSecretHref(server))}
    >
      {i18nT('pages.chat.gatewayNotice.mcp_client_secret_open')}
    </Btn>
  )
}

/**
 * The chat row naming MCP servers that wait for a client secret, with a link to
 * the first one's MCP Servers row, which opens its client secret field. `content`
 * is the localized copy (`gatewayNotice.ts`). A host with no router (an app's
 * embedded chat) draws the copy alone.
 */
export default memo(function McpClientSecretNeededNotice({ content, server }: { content: string; server: string }) {
  useLanguageGeneration()
  const routed = useInRouterContext()
  return <NoticeCard content={content} tone="warn" action={routed ? <OpenRowLink server={server} /> : undefined} />
})
