import { RefreshCw, ShieldAlert } from 'lucide-react'
import type { AcpBackendProbe } from '../api/client'
import { acpBackendName } from '../api/acpBackend'
import { Btn, Card } from './ui'
import { AgentNotReadyDetail } from './agentHarness'
import { i18nT } from '../i18n/t'

/**
 * The setup page's lead card when Kiro Agent is configured and the host cannot
 * give it its sandbox: it sits above "Get Kiro CLI", because installing Kiro
 * CLI gives the host no sandbox, and names the sandbox and its fix. Its Check
 * again re-reads the setup status, which carries the sandbox verdict.
 */
export default function KasSandboxBlockedCard({
  probe,
  sandboxRemedy,
  busy,
  onRetry,
}: {
  probe: AcpBackendProbe
  sandboxRemedy: string
  busy: boolean
  onRetry: () => void
}) {
  return (
    <Card className="mb-5 border-accent/60 shadow-[0_10px_35px_var(--accent-glow)]" data-testid="kas-sandbox-blocked-card">
      <h2 className="flex items-center gap-2 text-base font-semibold text-text-strong">
        <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-accent-subtle text-accent">
          <ShieldAlert className="lucide-inline" />
        </span>
        {i18nT('components.kiroPrerequisiteGate.sandbox_unavailable')}
      </h2>
      <div className="mt-2">
        <AgentNotReadyDetail
          reason="sandbox_blocked"
          name={acpBackendName(probe)}
          probe={probe}
          sandboxRemedy={sandboxRemedy}
        />
      </div>
      <div className="mt-4 flex items-center gap-2">
        <Btn type="button" disabled={busy} onClick={onRetry}>
          <RefreshCw className={`lucide-inline ${busy ? 'animate-spin' : ''}`} />
          {i18nT('components.kiroPrerequisiteGate.check_again')}
        </Btn>
      </div>
    </Card>
  )
}
