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

/** Whether *m* is the row naming servers that wait for the organization sign-in. */
export function isOrganizationSignInNeeded(m: ChatMessage): boolean {
  const meta = m.meta as { kind?: unknown } | undefined
  return m.role === 'notice' && meta?.kind === 'mcp_organization_sign_in_needed'
}

/** Where the organization sign-in notice sends a person: the row at the top of MCP Servers. */
export const ORGANIZATION_SIGN_IN_HREF = '/capabilities?tab=mcp-servers'

function OpenRowLink({ href, testId, label }: { href: string; testId: string; label: string }) {
  const navigate = useNavigate()
  return (
    <Btn
      type="button"
      data-testid={testId}
      className="whitespace-nowrap border-0 bg-transparent p-0 text-[inherit] underline underline-offset-2 hover:bg-transparent hover:text-text focus-visible:text-text"
      onClick={() => navigate(href)}
    >
      {label}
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
  const link = <OpenRowLink href={clientSecretHref(server)} testId="mcp-client-secret-open" label={i18nT('pages.chat.gatewayNotice.mcp_client_secret_open')} />
  return <NoticeCard content={content} tone="warn" action={routed ? link : undefined} />
})

/**
 * The chat row naming MCP servers that wait for the organization sign-in, with a
 * link to the organization sign-in row at the top of MCP Servers. Its copy names
 * no place, so a host with no router (an app's embedded chat) gets the same link
 * as a plain anchor that opens the dashboard in a new tab.
 */
export const McpOrganizationSignInNeededNotice = memo(function McpOrganizationSignInNeededNotice({ content }: { content: string }) {
  useLanguageGeneration()
  const routed = useInRouterContext()
  const label = i18nT('pages.chat.gatewayNotice.mcp_organization_sign_in_open')
  const link = routed
    ? <OpenRowLink href={ORGANIZATION_SIGN_IN_HREF} testId="mcp-org-sign-in-open" label={label} />
    : (
      <a href={ORGANIZATION_SIGN_IN_HREF} target="_blank" rel="noopener noreferrer" data-testid="mcp-org-sign-in-open" className="whitespace-nowrap underline underline-offset-2 hover:text-text">
        {label}
      </a>
    )
  return <NoticeCard content={content} tone="warn" action={link} />
})
