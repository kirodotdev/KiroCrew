import type { ReactNode } from 'react'
import { ArrowRight, Package, RefreshCw, ShieldAlert } from 'lucide-react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { api, type AcpBackendProbe, type KasBundleStatus, type KiroPrerequisiteStatus } from '../api/client'
import { ACP_BACKEND_KAS, acpBackendName } from '../api/acpBackend'
import { fmtPercent } from '../i18n/format'
import { i18nT } from '../i18n/t'
import { KAS_ENGINE_IDLE_POLL_MS, KAS_ENGINE_INSTALL_POLL_MS } from './kasEnginePoll'
import ErrorNotice from './ErrorNotice'
import StatusNotice from './StatusNotice'
import { SetupShell } from './KiroPrerequisiteSetupShell'
import { Btn, Card } from './ui'
import { AgentDetailActions, AgentNotReadyDetail, type AgentNotReadyReason } from './agentHarness'

/** Same cache entry the app-level engine notice and Settings read. */
const KAS_BUNDLE_QUERY_KEY = ['kas-bundle'] as const

/** The KAS row as the setup screen reads it when `/api/acp-backends` gave none. */
const KAS_ROW_UNREAD: AcpBackendProbe = {
  id: ACP_BACKEND_KAS,
  policy_id: ACP_BACKEND_KAS,
  selectable: true,
  independent_setup: false,
  installed: 'unknown',
  missing_components: [],
  install_command: '',
  restart_required: false,
}

/**
 * First-run setup for KAS on Crew's own engine (an LTS build's bundle route).
 * That route runs no kiro-cli, so this screen never offers Kiro CLI: it says why
 * KAS cannot start yet. The engine first: while the gateway downloads it the
 * screen shows the download and waits; a failed download shows its error with
 * Retry (none on a host that cannot run the engine). Otherwise the reason the
 * setup check found (sandbox, agent specs, engine missing or unverified), with
 * Check again where pressing it can help; for an agent spec problem Check again
 * rewrites the specs, as the spec repair card's does.
 */
export function KasBundleSetup({
  status,
  probe,
  reason,
  specReason,
  rejectedSpecs = [],
  rejectionDetail = '',
  backendsLoading,
  backendsFailed,
  onRetryBackends,
  onRecheck,
  rechecking,
  stillMissing = false,
  recheckError,
  retrying,
  onRetry,
  onRepair,
  repairing,
  repairError,
  footer,
  header,
  workloadPodNoSandbox = false,
}: {
  status: KiroPrerequisiteStatus
  probe: AcpBackendProbe | undefined
  reason: AgentNotReadyReason | null
  /** A spec fault, kept apart from `reason`, which may name an earlier cause. */
  specReason: AgentNotReadyReason | null
  /** The spec files the engine refused, and its own words for why. */
  rejectedSpecs?: string[]
  rejectionDetail?: string
  backendsLoading: boolean
  backendsFailed: boolean
  onRetryBackends: () => void
  onRecheck: () => void
  rechecking: boolean
  /** The last Check again finished and the engine's row still reads missing. */
  stillMissing?: boolean
  recheckError: string | null
  retrying: boolean
  onRetry: () => void
  /** Rewrite Kiro Crew's agent specs (the owner-only repair POST). */
  onRepair: () => void
  repairing: boolean
  repairError: string
  footer?: ReactNode
  /** Shown above the card: a failed config read and its retry. */
  header?: ReactNode
  /** A team Crew pod with no sandbox: the sandbox reason names the setting. */
  workloadPodNoSandbox?: boolean
}) {
  const qc = useQueryClient()
  const name = acpBackendName({ id: ACP_BACKEND_KAS })
  const engineQuery = useQuery<KasBundleStatus>({
    queryKey: KAS_BUNDLE_QUERY_KEY,
    queryFn: () => api.kasBundleStatus(),
    retry: false,
    refetchInterval: query => (query.state.data?.installing
      ? KAS_ENGINE_INSTALL_POLL_MS
      : KAS_ENGINE_IDLE_POLL_MS),
  })
  const retryMut = useMutation({
    mutationFn: () => api.kasBundleInstall(),
    // A poll still in flight would write the older answer over this one.
    onSuccess: async data => {
      await qc.cancelQueries({ queryKey: KAS_BUNDLE_QUERY_KEY })
      qc.setQueryData(KAS_BUNDLE_QUERY_KEY, data)
    },
  })
  const engine = engineQuery.data
  const installing = engine?.installing === true || retryMut.isPending
  // A host that cannot run the engine says so before any install is tried.
  const engineError = engine && !engine.installed ? (engine.error || engine.host_unsupported || '') : ''
  const retryError = retryMut.isError
    ? i18nT('components.kasEngineNotice.retry_failed', {
        reason: retryMut.error instanceof Error ? retryMut.error.message : String(retryMut.error),
      })
    : ''
  const recheckable = reason === 'missing' || reason === 'restart_required' || reason === 'unverified'
  // A spec fault keeps the repair on Check again even when another cause is shown first.
  const specs = specReason !== null

  let body: ReactNode
  let reasonShown = false
  if (engineQuery.isError) {
    // The engine's state is unknown: say so rather than show a stale download.
    body = (
      <ErrorNotice
        message={i18nT('pages.developer.kasBundleCard.status_unavailable')}
        testId="kas-setup-engine-status-error"
        noHandoffReason="this setup gate stands before the chat, and the agent the hand-off would open is the one whose engine state is unknown"
        footer={(
          <Btn type="button" onClick={() => { void engineQuery.refetch() }}>
            {i18nT('components.kiroPrerequisiteGate.try_again')}
          </Btn>
        )}
      />
    )
  } else if (installing) {
    const { done, total } = engine?.progress ?? { done: 0, total: 0 }
    body = (
      <StatusNotice
        tone="info"
        message={total > 0
          ? i18nT('components.kasEngineNotice.downloading_progress', { percent: fmtPercent(done / total) })
          : i18nT('components.kasEngineNotice.downloading')}
        testId="kas-setup-engine-downloading"
      />
    )
  } else if (engineError) {
    body = (
      <ErrorNotice
        title={i18nT('components.kasEngineNotice.failed_title')}
        message={retryError ? `${engineError}\n${retryError}` : engineError}
        messagePlacement="below"
        actionPlacement="below"
        footer={engine?.host_unsupported ? undefined : (
          <div className="mt-1.5">
            <Btn type="button" primary onClick={() => retryMut.mutate()} data-testid="kas-setup-engine-retry">
              {i18nT('components.kasEngineNotice.retry')}
            </Btn>
          </div>
        )}
        testId="kas-setup-engine-failed"
        noHandoffReason="this setup gate stands before the chat, and the agent the hand-off would open is the one whose engine failed to install"
      />
    )
  } else if (reason && (probe || specs)) {
    reasonShown = true
    body = (
      <div className="space-y-2" data-testid="kas-setup-reason">
        {/* A spec reason never reads the probe row; the stand-in covers a failed row read. */}
        <AgentNotReadyDetail
          reason={reason}
          name={name}
          probe={probe ?? KAS_ROW_UNREAD}
          sandboxRemedy={status.sandbox_remedy}
          wslDistro={status.wsl_distro_name}
          sandboxFixCommand={status.sandbox_fix_command}
          workloadPodNoSandbox={workloadPodNoSandbox}
        />
        {specs && specReason !== reason && (
          <AgentNotReadyDetail reason={specReason} name={name} probe={probe ?? KAS_ROW_UNREAD} />
        )}
        {specReason === 'agent_specs_rejected' && rejectedSpecs.length > 0 && (
          <div data-testid="kas-setup-rejected-specs">
            <p className="text-[11px] font-semibold uppercase tracking-[0.14em] text-muted">
              {i18nT('components.kiroPrerequisiteGate.rejected')}
            </p>
            <pre className="mt-1 overflow-x-auto whitespace-pre-wrap break-words rounded-lg bg-bg p-3 text-xs text-muted">
              {rejectedSpecs.join('\n')}
            </pre>
            {/* Verbatim: the loader's own reason, the one thing a bug report needs. */}
            <ErrorNotice
              nested
              className="mt-2 text-[12px]"
              message={rejectionDetail || null}
              testId="kas-setup-rejection-detail"
              noHandoffReason="this setup gate stands before the chat, and the agent the hand-off would open cannot load the rejected spec"
            />
          </div>
        )}
        {recheckable && (
          <>
            <AgentDetailActions name={name} busy={rechecking} switching={false} onRecheck={onRecheck} rechecking={rechecking} stillMissing={stillMissing} />
            <ErrorNotice
              nested
              className="text-[12px]"
              message={recheckError}
              testId="kas-setup-recheck-error"
              noHandoffReason="this setup gate stands before the chat, and the agent the hand-off would open is the one that cannot start"
            />
          </>
        )}
      </div>
    )
  } else if (backendsFailed) {
    body = (
      <ErrorNotice
        message={i18nT('components.kiroPrerequisiteGate.could_not_check_coding_agent')}
        testId="kas-setup-probe-error"
        noHandoffReason="this setup gate stands before the chat, and with no confirmed ready harness there is no agent to diagnose the probe failure"
        footer={<Btn type="button" onClick={onRetryBackends}>{i18nT('components.kiroPrerequisiteGate.try_again')}</Btn>}
      />
    )
  } else if (backendsLoading) {
    body = (
      <p className="text-[13px] text-muted" aria-live="polite">
        {i18nT('components.kiroPrerequisiteGate.other_agents_checking')}
      </p>
    )
  }

  // The sandbox is the missing step (off a pod, whose hint names a setting): the aside and card lead with it.
  const sandboxLead = reasonShown && reason === 'sandbox_blocked' && !workloadPodNoSandbox
  return (
    // Else no aside body: the default names a Kiro CLI install, and the card says what to do.
    <SetupShell
      asideHeadline={sandboxLead ? i18nT('components.kiroPrerequisiteGate.sandbox_unavailable') : undefined}
      asideBody={sandboxLead ? i18nT('components.kiroPrerequisiteGate.kiro_crew_isolates_the_agent_in_an_os_level_sand') : ''}
    >
      <>
        <div className="mb-7">
          <div className="mb-3 flex items-center gap-2 text-[12px] font-semibold tracking-[0.14em] text-accent">
            <span className="uppercase">{i18nT('components.kiroPrerequisiteGate.setup')}</span>
            <ArrowRight className="lucide-inline" />
            <span>{i18nT('components.kiroPrerequisiteGate.gateway_host')}</span>
          </div>
          <h1 className="text-3xl font-bold tracking-tight text-text-strong">
            {i18nT('components.kiroPrerequisiteGate.set_up_kiro_agent', { name })}
          </h1>
        </div>
        {header}
        <Card className="border-accent/60 shadow-[0_10px_35px_var(--accent-glow)]" data-testid="kas-setup">
          <h2 className="flex items-center gap-2 text-base font-semibold text-text-strong">
            <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-accent-subtle text-accent">
              {sandboxLead ? <ShieldAlert className="lucide-inline" /> : <Package className="lucide-inline" />}
            </span>
            {sandboxLead ? i18nT('components.kiroPrerequisiteGate.sandbox_unavailable') : name}
          </h2>
          <p className="mt-2 text-sm leading-relaxed text-muted">
            {i18nT('components.kiroPrerequisiteGate.configured_agent_not_ready', { name })}
          </p>
          {body && <div className="mt-4">{body}</div>}
          {/* One Check again per card: a recheckable reason carries its own above. */}
          {!installing && !(recheckable && reasonShown && !specs) && (
            <div className="mt-4 flex items-center gap-2">
              <Btn
                type="button"
                disabled={retrying || repairing}
                onClick={specs ? onRepair : onRetry}
                data-testid="kas-setup-check-again"
              >
                <RefreshCw className={`lucide-inline ${retrying || repairing ? 'animate-spin' : ''}`} />
                {i18nT('components.kiroPrerequisiteGate.check_again')}
              </Btn>
            </div>
          )}
          {/* Beside the button that runs the repair, whatever the body shows. */}
          {specs && (
            <ErrorNotice
              nested
              className="mt-2 text-[12px]"
              message={repairError || null}
              testId="kas-setup-repair-error"
              noHandoffReason="this setup gate stands before the chat, and the agent the hand-off would open cannot load its specs"
            />
          )}
        </Card>
        {footer}
      </>
    </SetupShell>
  )
}
