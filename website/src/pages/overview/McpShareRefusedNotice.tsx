/**
 * What the MCP servers list says of a server that is set to share and is not shared.
 *
 * One that waits for an approval is asked about, and its link opens that question:
 * the count on MCP Servers leads to this list. One that cannot be approved is named
 * only; the Sharing view shows its reason and its Remove button.
 */
import { useQuery } from '@tanstack/react-query'
import { Link, useSearchParams } from 'react-router-dom'
import { api, type McpManagedServer } from '../../api/client'
import ErrorNotice from '../../components/ErrorNotice'
import StatusNotice from '../../components/StatusNotice'
import { fmtList, joinSentences } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { waitingForApproval, type GatewayStatus } from '../settings/mcpManagementModel'
import { MCP_GATEWAY_STATUS_QUERY_KEY, STATUS_POLL_MS, isPermanentRefusal, refusedShares } from './mcpShareRefusedQuery'

/** Customize → MCP Servers on its Sharing view, where a refused launch is approved. */
export const MCP_MANAGEMENT_PATH = '/capabilities?tab=mcp-servers&view=sharing'

// Re-exported so this path stays the import path its callers use.
export { STATUS_POLL_MS, refusedShares, isPermanentRefusal } from './mcpShareRefusedQuery'

/** To the Sharing view of the page this is on, in Settings as in Customize. The list
 *  stays mounted behind it, so switches that wait for Apply are kept. */
function SharingLink({ review, children }: { review?: boolean; children: string }) {
  const [params] = useSearchParams()
  const next = new URLSearchParams(params)
  next.set('view', 'sharing')
  if (review) next.set('review', '1')
  return <Link to={{ search: next.toString() }} className="text-accent hover:underline">{children}</Link>
}

export default function McpShareRefusedNotice({
  className = '',
  stagedChanges = false,
}: {
  className?: string
  /** The page holds staged edits that are not applied yet: the chat hand-off is then
   *  off, because it would leave the page and drop them. */
  stagedChanges?: boolean
}) {
  // Same key as MCP Management, so one cached read serves both. Polled while
  // mounted: a gateway restart can record a new refusal behind an open tab, and
  // the shared client caches with no expiry. A permanent refusal stops the poll.
  const { data: status, isError, error } = useQuery<GatewayStatus>({
    queryKey: MCP_GATEWAY_STATUS_QUERY_KEY,
    queryFn: () => api.mcpGatewayStatus(),
    retry: (count, err) => !isPermanentRefusal(err) && count < 1,
    refetchInterval: query => (isPermanentRefusal(query.state.error) ? false : STATUS_POLL_MS),
  })
  const { data: servers } = useQuery<{ servers: McpManagedServer[] }>({
    queryKey: ['mcpGatewayServers'],
    queryFn: () => api.mcpGatewayServers(),
  })
  if (isError && !isPermanentRefusal(error)) {
    return (
      <ErrorNotice
        className={className}
        message={i18nT('pages.overview.mcpTab.share_status_failed')}
        read
        askAgent={!stagedChanges}
        testId="mcp-share-status-error"
      />
    )
  }
  const waiting = waitingForApproval(servers?.servers ?? [], status?.launch_refused).map(s => s.name)
  // The rest: too many launches, a launch with no approvable identity, or a name the
  // server list does not have.
  const names = refusedShares(status).filter(name => !waiting.includes(name))
  return (
    <>
      {waiting.length > 0 && (
        <StatusNotice
          className={className}
          message={joinSentences([i18nT('pages.mcpManagement.approval_title', { count: waiting.length }), i18nT('pages.mcpManagement.approval_body')])}
          testId="mcp-share-waiting"
          footer={
            <span className="flex flex-wrap items-center gap-x-3">
              <span className="break-all">{fmtList(waiting, { style: 'narrow' })}</span>
              <SharingLink review>{i18nT('pages.mcpManagement.review_approve')}</SharingLink>
            </span>
          }
        />
      )}
      {/* Nothing failed: the gateway is keeping these servers inside each chat, and
          their tools work there, so this is quiet info, not a warning or an error. */}
      {names.length > 0 && (
        <StatusNotice
          tone="info"
          className={className}
          message={i18nT('pages.overview.mcpTab.share_refused', { count: names.length, names: fmtList(names, { style: 'narrow' }) })}
          testId="mcp-share-refused"
          footer={<span className="block"><SharingLink>{i18nT('pages.overview.mcpTab.share_refused_review')}</SharingLink></span>}
        />
      )}
    </>
  )
}
