/**
 * Settings -> Security -> SSH agent, inside a Coder workspace only: the owner grant
 * that keeps the workspace's `CODER_AGENT_*` variables in what agents run. Coder's git
 * over SSH needs them, so this is where a stopped push is explained and restored.
 * `SecurityPanelSshAgent.tsx` reads the state and renders this row.
 */
import { useMutation } from '@tanstack/react-query'
import { AlertTriangle } from 'lucide-react'
import { Badge, Btn } from '../../components/ui'
import { api } from '../../api/client'
import { i18nT } from '../../i18n/t'
import ErrorNotice from '../../components/ErrorNotice'

export function CoderTokenRow({ granted, onSettled }: { granted: boolean; onSettled: () => void }) {
  const change = useMutation({
    mutationFn: (allow: boolean) => (allow ? api.grantCoderAgentEnv() : api.revokeCoderAgentEnv()),
    onSettled,
  })
  return (
    <div className="mt-4" data-testid="coder-token">
      <div className="text-[13px] font-semibold text-text">{i18nT('pages.settings.securityPanel.coder_token_title')}</div>
      <div className="text-[12px] text-text mt-0.5 leading-relaxed">{i18nT('pages.settings.securityPanel.coder_token_when')}</div>
      <div className="text-[12px] text-muted mt-1 mb-2 leading-relaxed flex items-start gap-1" data-testid="coder-token-risk">
        <AlertTriangle size={12} className="shrink-0 mt-[3px] text-warn" aria-hidden="true" />
        <div className="min-w-0">
          <p>{i18nT('pages.settings.securityPanel.coder_token_risk')}</p>
          <p>{i18nT('pages.settings.securityPanel.ssh_agent_risk_running')}</p>
        </div>
      </div>
      <div className="flex items-start gap-2 border border-border rounded-md px-3 py-2">
        <div className="flex-1 min-w-0">
          <div className="text-[12px] text-text flex items-center gap-1.5 flex-wrap">
            <span>{i18nT('pages.settings.securityPanel.coder_token_row_label')}</span>
            <Badge variant="muted" data-testid="coder-token-state">
              {i18nT(granted
                ? 'pages.settings.securityPanel.ssh_agent_state_allowed'
                : 'pages.settings.securityPanel.ssh_agent_state_not_allowed')}
            </Badge>
          </div>
          {granted && (
            <div className="text-[11px] text-muted mt-0.5">{i18nT('pages.settings.securityPanel.ssh_agent_applies_new_sessions')}</div>
          )}
        </div>
        <Btn
          primary={!granted}
          disabled={change.isPending}
          onClick={() => change.mutate(!granted)}
          data-testid={granted ? 'coder-token-revoke' : 'coder-token-allow'}
        >
          {i18nT(granted
            ? 'pages.settings.securityPanel.coder_token_revoke'
            : 'pages.settings.securityPanel.coder_token_allow')}
        </Btn>
      </div>
      {change.isError && (
        <ErrorNotice variant="inline" className="mt-1.5" message={i18nT('pages.settings.securityPanel.coder_token_save_failed')} askAgent />
      )}
    </div>
  )
}
