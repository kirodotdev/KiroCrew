import type { AcpBackendProbe } from '../../api/client'
import { AgentInstallDetail } from './AgentDetail'
import { CopyCommand } from './CopyCommand'
import { ContainerHostProfile } from './ContainerHostProfile'
import { WslSwitch } from './WslSwitch'
import { ExternalLink } from 'lucide-react'
import { i18nT } from '../../i18n/t'

/**
 * Why a harness cannot start a session yet, one value per cause a setup screen
 * knows how to explain. The screen picks the value; this module only words it,
 * so the picker row and the configured-agent notice say the same thing for the
 * same cause.
 */
export type AgentNotReadyReason =
  | 'not_offered'
  | 'policy_denied'
  | 'missing'
  | 'restart_required'
  | 'unverified'
  | 'sandbox_off'
  | 'sandbox_blocked'
  | 'agent_specs_missing'
  | 'agent_specs_rejected'

/**
 * The explanation for one {@link AgentNotReadyReason}, with the command that
 * fixes it where there is one. Commands are `<code>` children, never catalog
 * values: a translated command cannot be typed.
 */
// The Docker guide's section on a team Crew pod with no inner sandbox.
const CONTAINER_BOUNDARY_DOCS_URL =
  'https://github.com/kirodotdev/KiroCrew/blob/main/docs/guides/docker.md' +
  '#a-team-crew-pod-the-container-is-the-boundary'

/** On a team Crew pod with no sandbox: the setting that makes the container the
 *  only boundary, its command, a restart, and the guide's pod section. */
export function WorkloadPodSandboxHint() {
  return (
    <div className="space-y-2" data-testid="workload-pod-no-sandbox">
      <p>{i18nT('components.kiroPrerequisiteGate.workload_pod_no_sandbox')}</p>
      <CopyCommand><code>kirocrew config set agent.sandbox_allow_unsandboxed_exec true</code></CopyCommand>
      <a
        className="inline-flex items-center gap-1.5 text-[13px] font-medium text-accent hover:underline focus-ring"
        href={CONTAINER_BOUNDARY_DOCS_URL}
        rel="noopener noreferrer"
        target="_blank"
      >
        {i18nT('components.kiroPrerequisiteGate.container_boundary_guide')}
        <ExternalLink className="lucide-inline" />
      </a>
    </div>
  )
}

export function AgentNotReadyDetail({
  reason,
  name,
  probe,
  workloadPodNoSandbox = false,
  sandboxRemedy = '',
  wslDistro,
  sandboxFixCommand,
}: {
  reason: AgentNotReadyReason
  name: string
  probe: AcpBackendProbe
  /** A workload pod with no sandbox backend and no unsandboxed opt-in, for a harness
   *  that opt-in unblocks: name the setting. */
  workloadPodNoSandbox?: boolean
  /** The prerequisite status's `sandbox_remedy` token: an AppArmor userns denial
   *  names its one fix, which needs sudo from the gateway's own account. */
  sandboxRemedy?: string
  /** The status's `wsl_distro_name`: fills in the WSL switch command. */
  wslDistro?: string
  /** The status's `sandbox_fix_command`: an AppImage's own command, shown for
   *  `service install` on an AppArmor denial and for `doctor` on any other failure. */
  sandboxFixCommand?: string
}) {
  switch (reason) {
    case 'not_offered':
      return (
        <p className="text-[13px] leading-relaxed text-text">
          {i18nT('pages.developer.agentBackendTab.not_offered_by_this_build')}
        </p>
      )
    case 'policy_denied':
      // The server's own sentence, verbatim (as `sign_in_remedy`): the spawn's refusal.
      return (
        <p className="text-[13px] leading-relaxed text-text" role="status" data-testid="agent-policy-denied">
          {probe.policy_refusal || i18nT('components.kiroPrerequisiteGate.agent_policy_denied')}
        </p>
      )
    case 'missing':
      return <AgentInstallDetail name={name} probe={probe} />
    case 'restart_required':
      return (
        <p className="text-[13px] leading-relaxed text-text">
          {i18nT('components.kiroPrerequisiteGate.agent_restart_required_detail', { name })}
        </p>
      )
    case 'unverified':
      return (
        <p className="text-[13px] leading-relaxed text-text">
          {i18nT('components.kiroPrerequisiteGate.agent_unverified_detail', { name })}
        </p>
      )
    case 'sandbox_off':
      // Same blocked verdict as 'sandbox_blocked', different cause: no doctor
      // command, because nothing it measures can turn a setting back on.
      return (
        <p className="text-[13px] leading-relaxed text-text" role="status">
          {i18nT('components.kiroPrerequisiteGate.sandbox_off_agent_detail', { name })}
        </p>
      )
    case 'sandbox_blocked':
      // Native Windows cannot run this harness at all, so a host check or a
      // host fix is no next step: the sentence names the ones there are.
      if (probe.sandbox_refusal === 'platform')
        return (
          <p className="text-[13px] leading-relaxed text-text" role="status">
            {i18nT('components.kiroPrerequisiteGate.sandbox_windows_agent_detail', { name })}
          </p>
        )
      return (
        <div className="space-y-2 text-[13px] leading-relaxed text-text" role="status">
          <p>
            {i18nT('components.kiroPrerequisiteGate.sandbox_blocked_agent_detail', { name })}
          </p>
          {workloadPodNoSandbox && <WorkloadPodSandboxHint />}
          {sandboxRemedy === 'apparmor_userns' && (
            <div data-testid="sandbox-blocked-admin-fix">
              {sandboxFixCommand
                ? <><p>{i18nT('components.kiroPrerequisiteGate.sandbox_fix_appimage')}</p><CopyCommand><code>{sandboxFixCommand}</code></CopyCommand></>
                : <><p>{i18nT('components.kiroPrerequisiteGate.sandbox_fix_needs_administrator')}</p><CopyCommand><code>kirocrew service install</code></CopyCommand></>}
            </div>
          )}
          {sandboxRemedy === 'container_apparmor_userns' && (
            <div data-testid="sandbox-blocked-container-fix">
              <ContainerHostProfile />
            </div>
          )}
          {sandboxRemedy === 'wsl_no_user_ns' && (
            <div data-testid="sandbox-blocked-wsl-fix">
              <WslSwitch distro={wslDistro} />
            </div>
          )}
          {/* An AppImage puts no `kirocrew` on the PATH: only its own command can run there. */}
          {!(sandboxFixCommand && sandboxRemedy === 'apparmor_userns') && (
            <>
              <p className="text-muted">
                {i18nT('components.kiroPrerequisiteGate.run_kirocrew_doctor_on_the_gateway_host_for_a_ful')}
              </p>
              <CopyCommand><code>{sandboxFixCommand ?? 'kirocrew doctor'}</code></CopyCommand>
            </>
          )}
        </div>
      )
    case 'agent_specs_missing':
      // The installer's own spec step: it writes the specs on a first run too,
      // where no repair card is shown yet.
      return (
        <div className="space-y-2 text-[13px] leading-relaxed text-text" role="status">
          <p>{i18nT('components.kiroPrerequisiteGate.configured_agent_specs_missing', { name })}</p>
          <CopyCommand><code>kirocrew setup --agent-only</code></CopyCommand>
        </div>
      )
    case 'agent_specs_rejected':
      return (
        <div className="space-y-2 text-[13px] leading-relaxed text-text" role="status">
          <p>{i18nT('components.kiroPrerequisiteGate.configured_agent_specs_rejected', { name })}</p>
          <p className="text-muted">
            {i18nT('components.kiroPrerequisiteGate.remedy_spec_rejected_rewrite')}
          </p>
          <CopyCommand><code>kirocrew setup --agent-only --clean</code></CopyCommand>
        </div>
      )
  }
}
