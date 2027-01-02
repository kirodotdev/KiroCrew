/**
 * The "How to fix" section of the Sandbox unavailable gate, split out of
 * `KiroPrerequisiteGate.tsx` to keep that file under the line cap.
 */
import type { ReactNode } from 'react'
import { ExternalLink } from 'lucide-react'
import { i18nT } from '../i18n/t'
import { LINUX_SANDBOX_GUIDE_URL } from '../utils/docsLink'
import { CopyCommand } from './agentHarness'
import { ContainerHostProfile } from './agentHarness/ContainerHostProfile'
import { WslSwitch } from './agentHarness/WslSwitch'

// Docs section that explains every user-namespace denial mechanism and the
// AppArmor profile `service install` writes. Linked from the gate so the screen
// is a starting point rather than a dead end (issue #1660).
const SANDBOX_DOCS_URL = LINUX_SANDBOX_GUIDE_URL

/**
 * The remedy for one `sandbox_remedy` token.
 *
 * The backend probe knows WHICH step failed — either unshare, or the mount that
 * makes the new namespace private — and with which errno, and those identify
 * the host mechanism — so the gate can name the actual fix instead of showing
 * `errno 1 (EPERM)` and a retry button. An unrecognised or empty token renders
 * nothing, and the screen falls back to the doctor pointer, which is still
 * strictly more than the bare errno it replaced.
 *
 * Exactly ONE command per mechanism, deliberately. The AppArmor case previously
 * also offered `aa-exec -p kirocrew-userns` for a hand-started gateway, which is
 * worse than no advice: entering a named profile is not permitted for an
 * unconfined user, and `aa-exec` execs the command anyway instead of failing, so
 * the user gets a remedy that looks applied and changes nothing. The profile is
 * attached by systemd (`AppArmorProfile=`), so installing the service is the
 * only path that actually applies it — and the desktop app reuses an existing
 * gateway on the port, so the service covers that install too. The container
 * mount case shows the one switch twice only because Docker and Kubernetes
 * spell it differently; both blocks apply the same change.
 *
 * Each command sits directly inside a `<pre>` rather than in a data structure:
 * a shell command is not copy, and `pre` is the i18n gate's documented
 * exemption for a literal that must not be translated.
 */

function remedySteps(remedy: string, distro?: string): ReactNode {
  switch (remedy) {
    case 'apparmor_userns':
      return (
        <ul className="mt-2 list-none space-y-3">
          <li className="text-sm leading-relaxed text-muted">
            {i18nT('components.kiroPrerequisiteGate.remedy_apparmor_service_install')}
            <p className="mt-2">{i18nT('components.kiroPrerequisiteGate.sandbox_fix_needs_administrator')}</p>
            <CopyCommand>
              <code>kirocrew service install</code>
            </CopyCommand>
          </li>
        </ul>
      )
    case 'container_apparmor_userns':
      return (
        <div className="mt-2 text-sm leading-relaxed text-muted">
          <ContainerHostProfile />
        </div>
      )
    case 'max_user_namespaces':
      return (
        <ul className="mt-2 list-none space-y-3">
          <li className="text-sm leading-relaxed text-muted">
            {i18nT('components.kiroPrerequisiteGate.remedy_max_user_namespaces')}
            <CopyCommand>
              <code>sudo sysctl -w user.max_user_namespaces=15000</code>
            </CopyCommand>
          </li>
        </ul>
      )
    case 'userns_cap_zero':
      // The probe read the cap as 0, so the fix is certain: raise it now, and
      // persist it so a reboot does not put the host back at 0.
      return (
        <ul className="mt-2 list-none space-y-3">
          <li className="text-sm leading-relaxed text-muted">
            {i18nT('components.kiroPrerequisiteGate.remedy_userns_cap_zero')}
            <CopyCommand>
              <code>sudo sysctl -w user.max_user_namespaces=15000</code>
            </CopyCommand>
            <CopyCommand>
              <code>{"echo 'user.max_user_namespaces=15000' | sudo tee /etc/sysctl.d/99-userns.conf"}</code>
            </CopyCommand>
          </li>
        </ul>
      )
    case 'userns_denied':
      return (
        <ul className="mt-2 list-none space-y-3">
          <li className="text-sm leading-relaxed text-muted">
            {i18nT('components.kiroPrerequisiteGate.remedy_userns_denied')}
            <CopyCommand>
              <code>sudo sysctl -w kernel.unprivileged_userns_clone=1</code>
            </CopyCommand>
          </li>
        </ul>
      )
    case 'mount_denied':
      // Both namespaces were granted and the launcher's first mount was refused:
      // a container runtime's default AppArmor profile (`deny mount`), which
      // Kubernetes applies on AppArmor nodes with no seccomp filter at all. The
      // fix is the container's policy, not the host, and needs no privilege —
      // the process already owns every capability inside its own namespace.
      // Two blocks, one switch: Docker and the Pod field are the same change
      // spelled for the two runtimes an operator can be on, and each pastes as
      // something usable on its own: the two flags drop into any `docker run`
      // line the operator already has, and the Pod block is real nested YAML,
      // not a dotted path, so it drops into a manifest as-is. The
      // `kirocrew-seccomp.json` profile the Docker flags name is explained by
      // the Linux sandbox guide linked below, which the now-shorter remedy
      // keeps in view. Each block carries a one-word caption so the reader
      // knows which of the two is theirs before copying.
      return (
        <ul className="mt-2 list-none space-y-3">
          <li className="text-sm leading-relaxed text-muted">
            {i18nT('components.kiroPrerequisiteGate.remedy_mount_denied')}
            <p className="mt-2 text-[11px] font-semibold uppercase tracking-[0.14em] text-muted">
              {i18nT('components.kiroPrerequisiteGate.remedy_mount_denied_docker')}
            </p>
            <CopyCommand>
              <code>--security-opt apparmor=unconfined --security-opt seccomp=kirocrew-seccomp.json</code>
            </CopyCommand>
            <p className="mt-2 text-[11px] font-semibold uppercase tracking-[0.14em] text-muted">
              {i18nT('components.kiroPrerequisiteGate.remedy_mount_denied_pod')}
            </p>
            <CopyCommand>
              <code className="whitespace-pre">{'securityContext:\n  appArmorProfile:\n    type: Unconfined'}</code>
            </CopyCommand>
          </li>
        </ul>
      )
    case 'no_user_ns':
      return (
        <p className="mt-2 text-sm leading-relaxed text-muted">
          {i18nT('components.kiroPrerequisiteGate.remedy_no_user_ns')}
        </p>
      )
    case 'wsl_no_user_ns':
      return (
        <div className="mt-2 text-sm leading-relaxed text-muted">
          <WslSwitch distro={distro} />
        </div>
      )
    default:
      return null
  }
}

export function SandboxRemedy({ remedy, transient, distro }: {
  remedy: string
  transient: boolean
  /** The status's `wsl_distro_name`: fills in the WSL switch command. */
  distro?: string
}) {
  const steps = remedySteps(remedy, distro)
  return (
    <div className="mt-4 w-full max-w-lg text-left">
      {/* The heading only appears when there IS a fix to show. Over a section
          holding nothing but the diagnostic command it would promise a remedy it
          does not deliver. On the transient path the steps are conditional — the
          host may simply be busy — so the heading says so rather than asserting a
          fix the user may not need. */}
      {steps ? (
        <>
          <p className="text-[11px] font-semibold uppercase tracking-[0.14em] text-muted">
            {transient
              ? i18nT('components.kiroPrerequisiteGate.if_this_keeps_happening')
              : i18nT('components.kiroPrerequisiteGate.how_to_fix')}
          </p>
          {steps}
        </>
      ) : null}
      <p className="mt-2 text-sm leading-relaxed text-muted">
        {i18nT('components.kiroPrerequisiteGate.run_kirocrew_doctor_on_the_gateway_host_for_a_ful')}
      </p>
      <CopyCommand>
        <code>kirocrew doctor</code>
      </CopyCommand>
      <a
        className="mt-2 inline-flex items-center gap-1.5 text-[13px] font-medium text-accent hover:underline focus-ring"
        href={SANDBOX_DOCS_URL}
        rel="noopener noreferrer"
        target="_blank"
      >
        {i18nT('components.kiroPrerequisiteGate.linux_sandbox_guide')}
        <ExternalLink className="lucide-inline" />
      </a>
    </div>
  )
}
