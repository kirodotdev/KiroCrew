import { Lock } from 'lucide-react'
import { ApiError } from '../../api/apiError'
import { i18nT } from '../../i18n/t'

/** Whether the gateway refused a request because the organization's policy does
 *  not allow this server or source. */
export function isBlockedByPolicy(err: unknown): boolean {
  if (!(err instanceof ApiError) || err.status !== 403) return false
  try { return JSON.parse(err.body)?.code === 'blocked_by_policy' } catch { return false }
}

/** A refusal by policy is a rule, not a failure: it says who can change it. */
export default function McpPolicyNote({ reason, className = '' }: { reason?: string; className?: string }) {
  return (
    <p className={`m-0 flex gap-2 rounded-lg border border-border bg-bg-elevated px-3 py-2 text-[13px] text-text ${className}`} data-testid="mcp-policy-blocked">
      <Lock size={14} className="mt-0.5 shrink-0 text-muted" aria-hidden="true" />
      <span>{reason || i18nT('pages.mcpServers.reason_blocked')} {i18nT('pages.mcpServers.ask_admin')}</span>
    </p>
  )
}
