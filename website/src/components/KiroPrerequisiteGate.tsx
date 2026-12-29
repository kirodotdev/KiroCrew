import { useEffect, useRef, useState, type ReactNode } from 'react'
import { type QueryClient, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  AlertTriangle,
  ArrowRight,
  Boxes,
  ChevronDown,
  Download,
  ExternalLink,
  Loader2,
  Package,
  RefreshCw,
  ShieldCheck,
  Sparkles,
} from 'lucide-react'
import {
  ApiError,
  api,
  type AcpBackendProbe,
  type KiroPrerequisiteStatus,
} from '../api/client'
import { ACP_BACKEND_KAS, ACP_BACKEND_KIRO, KIRO_HARNESS_BACKENDS, acpBackendName, acpProbeConfirmsUse, agentChoiceSaved, configuredAcpBackend, setupMarkerErrorBody, setupMarkerErrorMessage } from '../api/acpBackend'
import { clearCachedModels } from '../providers/adapters/acp'
import { safeGetItem, safeRemoveItem, safeSetItem } from '../utils/safeStorage'
import { SETUP_COMPLETE_KEY, rememberedSetupComplete } from '../utils/setupComplete'
import { LINUX_SANDBOX_GUIDE_URL } from '../utils/docsLink'
import { Btn, Card, SendBtn } from './ui'
import ErrorNotice from './ErrorNotice'
import { outsideAppSaveFailureText } from '../api/apiError'
import RevealOnShow from './RevealOnShow'
import KasLoginGate from './KasLoginGate'
import { KiroInstallCommands, knownPlatform } from './agentHarness/KiroInstallCommands'
import FirstRunSignInHold, { useFirstRunSignInHold } from './FirstRunSignInHold'
import RelockNotice, { BARE_LOGIN_COMMAND } from './KiroPrerequisiteRelockNotice'
import RemoteCrewSetupSkip from './RemoteCrewSetupSkip'
import { AgentSpecsMissing, AgentSpecsRejected } from './KiroPrerequisiteAgentSpecs'
import { LtsSignInRequired, SessionSignInRequired, SetupScreenUnlessOffline, SetupShell } from './KiroPrerequisiteSetupShell'
import { LeftForSettingsContext, SettingsExitContext } from './KiroPrerequisiteSettingsExit'
import { KasBundleSetup } from './KiroPrerequisiteKasSetup'
import SignInCommands, { KiroCliCheckAgain } from './KiroCliSignInCommands'
import { KIRO_PREREQUISITE_KEY, kiroPrerequisiteIsBlocking, useKiroPrerequisite } from '../hooks/useKiroPrerequisite'
import {
  AgentDetailActions,
  AgentNotReadyDetail,
  AgentPickerRow,
  AgentStatusBadge,
  CopyCommand,
  WorkloadPodSandboxHint,
  localizedServerCopy,
  type AgentNotReadyReason,
} from './agentHarness'

import { Trans } from 'react-i18next'
import { i18nT } from '../i18n/t'
import { signInSentence } from '../api/signInCommand'
// The shared status read: `hooks/useKiroPrerequisite` owns it, the chat's
// kiro-cli sign-in row reads the same entry.
const QUERY_KEY = KIRO_PREREQUISITE_KEY
export { knownPlatform }
export { kiroPrerequisiteIsBlocking, kiroPrerequisiteRefetchInterval } from '../hooks/useKiroPrerequisite'


// renders them as the first sentence of a paragraph — terminate them so the
// next sentence does not read as one run-on line.
export function asSentence(message: string): string {
  const trimmed = message.trim()
  if (!trimmed) return trimmed
  return /[.!?:;…]$/.test(trimmed) ? trimmed : `${trimmed}.`
}

function OwnerSetupRequired({
  retrying,
  onRetry,
  kasBundle = false,
}: {
  retrying: boolean
  onRetry: () => void
  /** KAS on Crew's own engine (LTS): the owner installs nothing, so the text
   *  asks them to finish setup and names no Kiro CLI install. */
  kasBundle?: boolean
}) {
  // When the re-auth banner is up, this viewer IS the owner on a session that
  // predates the configured owner id — "ask the owner" would tell them they
  // cannot fix what one sign-in fixes. Swap the body for the banner's own
  // remedy so the two surfaces give ONE instruction. Same event pair App.tsx
  // subscribes to; the seed probes the banner ELEMENT rather than importing
  // api/client's isAuthBannerShown, because this gate renders in suites that
  // mock that module wholesale — one boolean is not worth coupling the gate's
  // module graph (and every such mock factory) to the full client.
  const [authRequired, setAuthRequired] = useState<boolean>(
    () => typeof document !== 'undefined' && document.getElementById('mc-session-expired') !== null,
  )
  useEffect(() => {
    const onRequired = () => setAuthRequired(true)
    const onCleared = () => setAuthRequired(false)
    window.addEventListener('mc-auth-required', onRequired)
    window.addEventListener('mc-auth-cleared', onCleared)
    return () => {
      window.removeEventListener('mc-auth-required', onRequired)
      window.removeEventListener('mc-auth-cleared', onCleared)
    }
  }, [])
  return (
    <SetupShell asideBody={kasBundle ? '' : undefined}>
      <>
        <div className="flex h-11 w-11 items-center justify-center rounded-xl bg-accent-subtle text-accent">
          <ShieldCheck className="lucide-inline" />
        </div>
        <p className="mt-6 text-[12px] font-bold uppercase tracking-[0.16em] text-accent">
          {authRequired
            ? i18nT('components.kiroPrerequisiteGate.sign_in_required')
            : i18nT('components.kiroPrerequisiteGate.gateway_setup_required')}
        </p>
        <h1 className="mt-2 text-3xl font-bold tracking-tight text-text-strong">
          {authRequired
            ? i18nT('components.kiroPrerequisiteGate.sign_in_again_to_continue')
            : i18nT('components.kiroPrerequisiteGate.the_gateway_owner_needs_to_finish_setup')}
        </h1>
        {authRequired ? (
          <ErrorNotice
            className="mt-3 max-w-lg text-left"
            message={signInSentence(i18nT('api.client.stale_owner_session_sign_in_again'))}
            testId="kiro-gate-stale-owner-sign-in"
            noHandoffReason="this gate stands between the user and the chat the hand-off would open, and the dashboard sign-in that chat needs is the credential the gateway refused"
          />
        ) : (
          <p className="mt-3 max-w-lg text-sm leading-relaxed text-muted">
            {kasBundle
              ? i18nT('components.kiroPrerequisiteGate.ask_the_owner_to_finish_setup')
              : i18nT('components.kiroPrerequisiteGate.ask_the_kiro_crew_owner_to_install_kiro_cli_and')}
          </p>
        )}
        {/* "Check again" re-probes readiness, which cannot change for this
            viewer until they sign back in — a retry that cannot succeed is a
            false affordance, so the re-auth state carries no button and the
            banner remains the single action. */}
        {!authRequired && (
          <div className="mt-6">
            <Btn type="button" disabled={retrying} onClick={onRetry}>
              <RefreshCw className={`lucide-inline ${retrying ? 'animate-spin' : ''}`} />
              {i18nT('components.kiroPrerequisiteGate.check_again')}
            </Btn>
          </div>
        )}
      </>
    </SetupShell>
  )
}

/**
 * A deployment policy denies every agent harness: no session can start, for the
 * owner or anyone else, so this names the refusal instead of a setup step. Read
 * from the prerequisite status alone (`policy_denies_every_harness`), so it
 * needs no harness row and holds when that read fails.
 */
function PolicyDeniedSetup({ refusal, retrying, onRetry }: {
  /** The spawn's own sentence, verbatim (server-owned, as `sign_in_remedy`). */
  refusal: string
  retrying: boolean
  onRetry: () => void
}) {
  return (
    <SetupShell asideBody="">
      <div data-testid="kiro-gate-policy-denied">
        <div className="flex h-11 w-11 items-center justify-center rounded-xl bg-accent-subtle text-accent">
          <ShieldCheck className="lucide-inline" />
        </div>
        <h1 className="mt-6 text-3xl font-bold tracking-tight text-text-strong">
          {i18nT('components.kiroPrerequisiteGate.agent_policy_denied')}
        </h1>
        {refusal ? (
          <p className="mt-3 max-w-lg text-sm leading-relaxed text-muted" role="status">{refusal}</p>
        ) : null}
        <div className="mt-6">
          <Btn type="button" disabled={retrying} onClick={onRetry}>
            <RefreshCw className={`lucide-inline ${retrying ? 'animate-spin' : ''}`} />
            {i18nT('components.kiroPrerequisiteGate.check_again')}
          </Btn>
        </div>
      </div>
    </SetupShell>
  )
}

// Local memory of first-run completion, so a COLD load (empty React Query
// cache) can tell a returning user from a genuine first run before — or
// without — a successful status response. The gateway remains the authority:
// this only ever suppresses first-run setup chrome for someone the gateway
// already confirmed had completed setup, and it never grants session
// readiness (that stays server-driven via `ready`). See `utils/setupComplete`.
// Set once a status names an LTS build, so a later load whose status read fails
// still offers no Kiro CLI: the edition is known only from a status.
const LTS_EDITION_KEY = 'kirocrew:lts-edition'

// The status read was refused for a lapsed dashboard sign-in, not by a proxy.
// `isAuthExpiredError` inline: the gate's suites mock api/client wholesale.
function dashboardSignInLapsed(error: unknown): boolean {
  return error instanceof ApiError && error.authRequired && !error.edgeChallenge
}

function SetupStatusError({
  message,
  retrying,
  onRetry,
  allowRemoteSetup = false,
  noKiroCli = false,
}: {
  message: string
  retrying: boolean
  onRetry: () => void
  allowRemoteSetup?: boolean
  /** An LTS build: the check is not about Kiro CLI, and nothing offers it. */
  noKiroCli?: boolean
}) {
  return (
    <SetupShell asideBody={noKiroCli ? '' : undefined}>
      <>
        <div className="flex h-11 w-11 items-center justify-center rounded-xl bg-danger/10 text-danger-text">
          <AlertTriangle className="lucide-inline" />
        </div>
        <p className="mt-6 text-[12px] font-bold uppercase tracking-[0.16em] text-danger">
          {i18nT('components.kiroPrerequisiteGate.setup_check_unavailable')}
        </p>
        <h1 className="mt-2 text-3xl font-bold tracking-tight text-text-strong">
          {noKiroCli
            ? i18nT('components.kiroPrerequisiteGate.the_gateway_returned_an_unexpected_error')
            : i18nT('components.kiroPrerequisiteGate.we_could_not_check_kiro_cli')}
        </h1>
        {/* Try again is the remedy. */}
        <ErrorNotice
          className="mt-3 max-w-lg text-left"
          message={asSentence(message)}
          testId="kiro-gate-status-error"
          noHandoffReason="this gate stands between the user and the chat the hand-off would open, and kiro-cli, the agent runtime, could not even be checked, so there is no agent to hand it to"
        />
        <p className="mt-3 max-w-lg text-sm leading-relaxed text-muted">
          {i18nT('components.kiroPrerequisiteGate.retry_the_gateway_check_before_starting_a_sessio')}
        </p>
        <div className="mt-6">
          <SendBtn type="button" disabled={retrying} onClick={onRetry}>
            <RefreshCw className={`lucide-inline ${retrying ? 'animate-spin' : ''}`} />{' '}
            {i18nT('components.kiroPrerequisiteGate.try_again')}
          </SendBtn>
        </div>
        {allowRemoteSetup && <RemoteCrewSetupSkip />}
      </>
    </SetupShell>
  )
}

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

function remedySteps(remedy: string): React.ReactNode {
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
      // The switch is a command, so it gets a copy button like every other one.
      return (
        <ul className="mt-2 list-none space-y-3">
          <li className="text-sm leading-relaxed text-muted">
            {i18nT('components.kiroPrerequisiteGate.remedy_wsl_no_user_ns')}
            <CopyCommand>
              <code>{'wsl --set-version <distribution name> 2'}</code>
            </CopyCommand>
          </li>
        </ul>
      )
    default:
      return null
  }
}

function SandboxRemedy({ remedy, transient }: { remedy: string; transient: boolean }) {
  const steps = remedySteps(remedy)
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

function SandboxUnavailable({
  failureKind,
  detail,
  remedy,
  retrying,
  onRetry,
  allowRemoteSetup,
  workloadPod = false,
}: {
  failureKind: string
  detail: string
  remedy: string
  retrying: boolean
  onRetry: () => void
  allowRemoteSetup: boolean
  /** `workloadPodNoSandbox`: a team Crew pod with no sandbox and no opt-in. */
  workloadPod?: boolean
}) {
  // One honest title for every kind and every engine route — the agent
  // sandbox could not be started — with the body carrying the mechanism,
  // because the remedies diverge sharply. A transient failure clears on retry
  // and must NOT push the user toward disabling their own isolation; a foreign
  // outer sandbox means this host's sandbox is fine; only 'no_backend' is a
  // host-level verdict.
  //
  // The generic no_backend sentence ("this host provides no OS-level sandbox")
  // is FALSE under the Ubuntu AppArmor restriction: user namespaces work, the
  // kernel just denied the second step. It is equally false for a container
  // that granted both namespaces and then refused the launcher's first mount.
  // Those two mechanisms therefore override the body. The other tokens leave
  // it alone — for them the host genuinely offers no usable namespace, and
  // their remedy step carries the specifics.
  //
  // A cap the probe read as 0 wins for every kind: the ENOSPC verdict stays
  // transient (never cached), but its cause is certain, so neither the
  // temporary-limit body nor the generic no-sandbox one describes it.
  const capZero = remedy === 'userns_cap_zero'
  const body = capZero
    ? i18nT('components.kiroPrerequisiteGate.userns_cap_zero_body')
    : failureKind === 'transient'
      ? i18nT('components.kiroPrerequisiteGate.the_check_hit_a_temporary_limit_and_was_not_cach')
      : failureKind === 'foreign_sandbox'
        ? i18nT('components.kiroPrerequisiteGate.another_sandbox_already_confines_kiro_crew_so_it')
        : remedy === 'apparmor_userns'
          ? i18nT('components.kiroPrerequisiteGate.this_host_allows_user_namespaces_but_the_kernel_d')
          : remedy === 'mount_denied'
            ? i18nT('components.kiroPrerequisiteGate.this_container_grants_namespaces_but_refuses_mount')
            : i18nT('components.kiroPrerequisiteGate.this_host_provides_no_os_level_sandbox_so_kiro_c')
  // A momentary failure that clears on retry should not be dressed in the same
  // alarm red as a host-level verdict — the body immediately walks that back. A
  // disabled cap is a host-level verdict whatever the kind, so it is not one.
  const transient = failureKind === 'transient' && !capZero
  const tone = transient ? 'bg-accent-subtle text-accent' : 'bg-danger/10 text-danger-text'
  const eyebrowTone = transient ? 'text-accent' : 'text-danger'
  return (
    <SetupShell
      asideHeadline={i18nT('components.kiroPrerequisiteGate.sandbox_unavailable')}
      asideBody={i18nT('components.kiroPrerequisiteGate.kiro_crew_isolates_the_agent_in_an_os_level_sand')}
      footer={
        <Btn type="button" disabled={retrying} onClick={onRetry}>
          <RefreshCw className={`lucide-inline ${retrying ? 'animate-spin' : ''}`} />
          {i18nT('components.kiroPrerequisiteGate.check_again')}
        </Btn>
      }
    >
      <>
        <div className={`flex h-11 w-11 items-center justify-center rounded-xl ${tone}`}>
          <AlertTriangle className="lucide-inline" />
        </div>
        <p className={`mt-6 text-[12px] font-bold uppercase tracking-[0.16em] ${eyebrowTone}`}>
          {i18nT('components.kiroPrerequisiteGate.sandbox_unavailable')}
        </p>
        <h1 className="mt-2 text-3xl font-bold tracking-tight text-text-strong">
          {i18nT('components.kiroPrerequisiteGate.the_agent_sandbox_could_not_be_started')}
        </h1>
        <ErrorNotice
          className="mt-3 max-w-lg text-left"
          message={body}
          testId="kiro-gate-sandbox-body"
          noHandoffReason="this gate stands between the user and the chat the hand-off would open, and the agent sandbox is what failed to start, so every agent spawn on this host is refused and that chat could not run"
        />
        {/* A foreign outer sandbox means this host is fine, so host remedies
            there would be advice to break a working setup. A transient failure
            still shows one when the probe named a mechanism: the cap case is
            reported transient forever, so suppressing it here was the difference
            between a fixable host and a dead end. */}
        {(failureKind === 'no_backend' || (transient && remedy) || capZero) && (
          <SandboxRemedy remedy={remedy} transient={transient} />
        )}
        {failureKind === 'no_backend' && workloadPod && (
          <div className="mt-5 w-full max-w-lg text-left text-[13px] leading-relaxed text-text">
            <WorkloadPodSandboxHint />
          </div>
        )}
        {detail ? (
          <div className="mt-5 w-full max-w-lg text-left">
            <p className="text-[11px] font-semibold uppercase tracking-[0.14em] text-muted">
              {i18nT('components.kiroPrerequisiteGate.technical_detail')}
            </p>
            <pre className="mt-1 overflow-x-auto whitespace-pre-wrap break-words rounded-lg bg-bg-elevated p-3 text-xs text-muted">
              {detail}
            </pre>
          </div>
        ) : null}
        {allowRemoteSetup && <RemoteCrewSetupSkip />}
      </>
    </SetupShell>
  )
}

function CliOutdated({
  updateCommand,
  bundledCli,
  updateError,
  updating,
  retrying,
  onUpdate,
  onRetry,
  allowRemoteSetup,
}: {
  updateCommand: string
  /** The desktop app's own copy, which the gateway refuses to self-update. */
  bundledCli: boolean
  updateError: string
  updating: boolean
  retrying: boolean
  onUpdate: () => void
  onRetry: () => void
  allowRemoteSetup: boolean
}) {
  // The CLI is installed but too old to expose the `acp` subcommand Kiro Crew
  // launches every session through — so it would fail at session-create rather
  // than here. The probe runs for a signed-out CLI too, so this card says
  // nothing about sign-in: a "signed in" claim here would be false for that
  // reader. The remedy is an UPDATE in place, not a reinstall, and unlike the
  // install/sign-in steps Kiro Crew CAN run this one for the user (it is the
  // CLI's own self-update). We therefore offer a button that runs it AND show
  // the command for anyone who would rather run it on the host themselves.
  return (
    <SetupShell
      asideHeadline={i18nT('components.kiroPrerequisiteGate.kiro_cli_update_needed')}
      asideBody={i18nT('components.kiroPrerequisiteGate.this_kiro_cli_is_too_old_for_the_acp_command')}
      footer={
        <div className="flex items-start justify-between gap-4">
          <div className="min-w-0">
            <SendBtn type="button" disabled={updating || retrying} onClick={onUpdate}>
              <Download className={`lucide-inline ${updating ? 'animate-pulse' : ''}`} />
              {updating
                ? i18nT('components.kiroPrerequisiteGate.updating_kiro_cli')
                : i18nT('components.kiroPrerequisiteGate.update_kiro_cli')}
            </SendBtn>
            {/* The button really runs the update: `update_cli` spawns the CLI's
                own `update` subcommand on the gateway host. Not said for the
                desktop app's bundled copy, which the gateway refuses to update
                in place (it ships inside the signed app), so the claim would be
                false there. The command is verbatim in a <code>, interpolated
                rather than a catalog value: a translated command cannot be run. */}
            {!bundledCli && (
              <p className="mt-2 mb-0 text-[12px] leading-relaxed text-muted" data-testid="kiro-gate-update-runs-on-host">
                <Trans
                  i18nKey="components.kiroPrerequisiteGate.update_kiro_cli_runs_on_host"
                  values={{ command: updateCommand }}
                  components={[<code key="command" />]}
                />
              </p>
            )}
          </div>
          <Btn type="button" disabled={updating || retrying} onClick={onRetry}>
            <RefreshCw className={`lucide-inline ${retrying ? 'animate-spin' : ''}`} />
            {i18nT('components.kiroPrerequisiteGate.check_again')}
          </Btn>
        </div>
      }
    >
      <>
        <div className="flex h-11 w-11 items-center justify-center rounded-xl bg-accent-subtle text-accent">
          <Download className="lucide-inline" />
        </div>
        <p className="mt-6 text-[12px] font-bold uppercase tracking-[0.16em] text-accent">
          {i18nT('components.kiroPrerequisiteGate.kiro_cli_update_needed')}
        </p>
        <h1 className="mt-2 text-3xl font-bold tracking-tight text-text-strong">
          {i18nT('components.kiroPrerequisiteGate.your_kiro_cli_is_out_of_date')}
        </h1>
        <p className="mt-3 max-w-lg text-sm leading-relaxed text-muted">
          {i18nT('components.kiroPrerequisiteGate.kiro_cli_is_installed_but_too_old')}
        </p>
        {/* Kiro Crew runs the update for the user via the button below, but the
            command is shown too — some hosts prefer to run it themselves, and it
            is the one thing a support conversation needs. Verbatim in a <code>,
            never a catalog value: a translated command cannot be run. */}
        <div className="mt-5 w-full max-w-lg text-left">
          <p className="text-[11px] font-semibold uppercase tracking-[0.14em] text-muted">
            {i18nT('components.kiroPrerequisiteGate.update_command_label')}
          </p>
          <CopyCommand>
            <code>{updateCommand}</code>
          </CopyCommand>
        </div>
        {/* Verbatim and untranslated: it names why the self-update did not
            complete (ErrorNotice's body is whitespace-pre-wrap, so the CLI
            output keeps its shape). It appears in place after the button press
            with no route change, which is what role="alert" is for. */}
        <ErrorNotice
          className="mt-4 w-full max-w-lg text-left text-xs"
          messageClassName="font-mono"
          title={i18nT('components.kiroPrerequisiteGate.the_update_attempt_failed')}
          message={updateError || null}
          testId="kiro-gate-update-error"
          noHandoffReason="kiro-cli, the agent runtime, is what is outdated here, and this gate hides the chat the hand-off would open"
        />
        {updateError ? (
          <p className="mt-2 max-w-lg text-left text-[13px] leading-relaxed text-muted">
            {i18nT('components.kiroPrerequisiteGate.attempt_failed_remedy', { action: i18nT('components.kiroPrerequisiteGate.update_kiro_cli') })}
          </p>
        ) : null}
        {allowRemoteSetup && <RemoteCrewSetupSkip />}
      </>
    </SetupShell>
  )
}

// ── Agent choice ─────────────────────────────────────────────────────────────
//
// KAS is the DEFAULT agent, while Kiro CLI remains selectable. This gate asks the
// resolved backend, so Kiro-only checks apply only after an explicit Kiro choice.

/** The config field Settings → Agent Harness owns; the same key is written here. */
const ACP_BACKEND_CONFIG_KEY = 'agent.acp_backend'
/**
 * Kiro CLI as the config and probe rows spell it (`'kiro'`; `''` is "no choice").
 * The one definition lives in acpBackend.ts, beside `isKiroBackend`, so this gate
 * and Settings → Agent Harness cannot drift on what "kiro" is spelled as.
 */
const KIRO_BACKEND = ACP_BACKEND_KIRO
/** Shared with Settings → Agent Harness so a switch made here is what that panel reads. */
const CONFIG_QUERY_KEY = ['kirocrewConfig'] as const
const BACKENDS_QUERY_KEY = ['acpBackends'] as const
/**
 * Poll while the picker is on screen, so an install is noticed without a click.
 * Matched to the server's probe cache (`backend_install.CACHE_TTL_SECONDS`, 30s)
 * like Settings → Agent Harness's `PROBE_REFRESH_MS`: the endpoint serves that cache, so
 * polling faster only returns the same bytes. The per-agent Check again drops
 * the cache for a user who cannot wait.
 */
const BACKENDS_POLL_MS = 30_000

/**
 * Seed the cache with ONE re-probed row and re-read the prerequisite status,
 * which is where the recheck's marker write (`initial_setup_complete`) and the
 * sandbox verdict land. Shared by the picker's Check again and the gate's own
 * marker-persisting recheck so both leave the caches in the same state.
 */
export function applyRecheckedBackend(qc: QueryClient, backend: AcpBackendProbe): void {
  qc.setQueryData<{ backends: AcpBackendProbe[] }>(BACKENDS_QUERY_KEY, prev =>
    prev
      ? {
          backends: prev.backends.some(b => b.id === backend.id)
            ? prev.backends.map(b => (b.id === backend.id ? backend : b))
            : [...prev.backends, backend],
        }
      : { backends: [backend] },
  )
  void qc.invalidateQueries({ queryKey: QUERY_KEY })
}

/**
 * First-run readiness matches record_independent_backend_setup's durable marker
 * rule for independent harnesses: installation must be confirmed, not unknown.
 * The gate, polling and picker share this verdict so only a selectable, active
 * harness whose session could start — the host has an OS sandbox backend, or it
 * permits unsandboxed exec — can finish setup. KAS additionally
 * needs kiro-cli ACP support rather than independent setup eligibility, except
 * on Crew's own engine, which runs no kiro-cli.
 */
export function configuredBackendCanStart(
  status: KiroPrerequisiteStatus | undefined,
  probe: AcpBackendProbe | undefined,
): boolean {
  // The probe row's own verdict is the one Settings > Agent Harness reads too
  // (`acpProbeConfirmsUse`); only the host and setup checks below are this gate's.
  if (!status || !probe || !acpProbeConfirmsUse(probe) || status.sandbox_unavailable
    // A policy that denies every harness leaves KAS listed only as a refusing placeholder.
    || (status.policy_denies_every_harness === true && probe.id === ACP_BACKEND_KAS)
    // A session can start when the host has an OS backend OR it permits
    // unsandboxed exec (platform default / operator opt-in). Fail closed on an
    // older gateway that sends neither field: `=== true` reads undefined as not
    // permitted. An enforced harness is still held back by the
    // `sandbox_blocked_backends` check below whichever way this resolves.
    || !(status.sandbox_backend_available === true
      || status.unsandboxed_exec_permitted === true)) return false
  if (status.sandbox_blocked_backends?.includes(probe.id)) return false
  // KAS on kiro-cli's relay completes first-run setup on the kiro-cli
  // ACP-support rule, the SAME rule record_independent_backend_setup enforces
  // (by the same id) before it writes the marker. On Crew's own engine (the
  // bundle route, `kas_bundle_route`) KAS needs no kiro-cli, so that rule does not
  // apply, as on the server. KAS also loads Kiro Crew's agent specs, so a missing
  // or rejected spec keeps the gate on its repair card.
  if (probe.id === ACP_BACKEND_KAS) {
    return (status.kas_bundle_route === true || status.acp_supported !== false)
      && (status.missing_agent_specs ?? []).length === 0
      && (status.rejected_agent_specs ?? []).length === 0
  }
  return probe.independent_setup === true
}

/**
 * The sandbox is off by CHOICE, not by host failure.
 *
 * `sandbox_facts` (kiro_prerequisite.py) answers two questions at once:
 * `sandbox_backend_available` is whether this host can build an OS sandbox at
 * all, and `sandbox_blocked_backends` is every runtime-enforced harness whose
 * credential mask would not apply at the operator's configured tier. With
 * `agent.sandbox: off` on a host whose sandbox works, the first is true and the
 * second lists every enforced harness — so "this host cannot provide that
 * sandbox" would be false, and Check again / `kirocrew doctor` re-measure a host
 * that is fine. The remedy is the setting, and only the setting.
 */
export function sandboxOffFor(
  status: KiroPrerequisiteStatus | undefined,
  probe: AcpBackendProbe | undefined,
): boolean {
  return !!status && !!probe
    && !status.sandbox_unavailable
    && status.sandbox_backend_available === true
    && (status.sandbox_blocked_backends?.includes(probe.id) ?? false)
}

/** A workload pod (a team Crew deployment) whose host can build no sandbox and
 *  whose operator has not opted into unsandboxed exec: the screen names the setting.
 *  With *backendId*, only for a harness that opt-in unblocks: an enforced one stays in
 *  `sandbox_blocked_backends` with no backend, opt-in or not. */
export function workloadPodNoSandbox(status: KiroPrerequisiteStatus | undefined, backendId?: string): boolean {
  return !!status && status.container_boundary_hint === true
    && status.sandbox_backend_available !== true && status.unsandboxed_exec_permitted !== true
    && !(backendId && status.sandbox_blocked_backends?.includes(backendId))
}

/**
 * Why the setup check found *probe* unable to start, or null when no cause this
 * screen can name holds. One explicit branch per cause, in
 * `configuredBackendCanStart`'s order, and no catch-all: a cause nobody wrote a
 * branch for shows no reason rather than a wrong one (a spec problem must never
 * read as a sandbox the host cannot provide). `sandbox_unavailable`, an
 * outdated Kiro CLI and a failed probe have no branch because each gets its own
 * screen before this one.
 */
export function notReadyReason(
  status: KiroPrerequisiteStatus,
  probe: AcpBackendProbe,
): AgentNotReadyReason | null {
  if (probe.selectable === false) return 'not_offered'
  // A policy that denies every harness: the row is a placeholder whose spawn refuses.
  if (probe.policy_denied === true
    || (status.policy_denies_every_harness === true && probe.id === ACP_BACKEND_KAS)) return 'policy_denied'
  if (probe.installed === 'missing') return 'missing'
  if (probe.restart_required) return 'restart_required'
  if (probe.installed === 'unknown') return 'unverified'
  if (sandboxOffFor(status, probe)) return 'sandbox_off'
  if (!(status.sandbox_backend_available === true || status.unsandboxed_exec_permitted === true)
    || status.sandbox_blocked_backends?.includes(probe.id)) return 'sandbox_blocked'
  if (probe.id === ACP_BACKEND_KAS) {
    if ((status.missing_agent_specs ?? []).length > 0) return 'agent_specs_missing'
    if ((status.rejected_agent_specs ?? []).length > 0) return 'agent_specs_rejected'
  }
  return null
}

/**
 * When the harness probe re-polls. Only while a setup screen is what the user
 * sees: once the dashboard is open — Kiro ready, a returning user, a usable
 * configured agent — the answer that let them through is not re-litigated, and
 * a configured agent that is NOT usable on an established install is reported
 * by its first turn, not by a poll behind a screen nobody is looking at.
 */
export function acpBackendsRefetchInterval(
  status: KiroPrerequisiteStatus | undefined,
  otherBackendConfigured: boolean,
  configured: AcpBackendProbe | undefined,
): number | false {
  if (!kiroPrerequisiteIsBlocking(status)) return false
  if (otherBackendConfigured && configuredBackendCanStart(status, configured)) return false
  return BACKENDS_POLL_MS
}

/** The backends this screen offers as alternatives to Kiro CLI. */
export function otherCodingAgents(backends: AcpBackendProbe[]): AcpBackendProbe[] {
  return backends.filter(
    b => b.independent_setup === true && b.selectable !== false,
  )
}

/**
 * "Use other coding agents": a collapsed alternative to Kiro CLI, modelled on
 * Settings → Agent Harness (same probe, same config key, same install commands).
 * Opened by default when the config names a non-Kiro agent: then this section,
 * not the Kiro cards (which set up Kiro CLI and the KAS default), is what stands
 * between the user and the app. Also opened when the configured Kiro Agent
 * cannot start because the host has no sandbox, unless the pod hint already
 * says so: its notice here is then the only text saying why, and installing
 * Kiro CLI gives the host no sandbox. Choosing an agent writes the config, and
 * the gate opens the dashboard once that agent is usable. Nothing installs here.
 */
function OtherCodingAgents({
  status,
  configured,
  backends,
  loading,
  failed,
  onRetryBackends,
  kasBundle = false,
  kiroCliFallback = true,
}: {
  status: KiroPrerequisiteStatus
  configured: string
  backends: AcpBackendProbe[]
  loading: boolean
  failed: boolean
  onRetryBackends: () => void
  /** KAS on Crew's own engine: the Kiro Agent card above already says why it
   *  cannot start, and there is no Kiro CLI to fall back to, so no notice here. */
  kasBundle?: boolean
  /** Offer "Use Kiro CLI instead"; an LTS build offers no Kiro CLI. */
  kiroCliFallback?: boolean
}) {
  const qc = useQueryClient()
  const others = otherCodingAgents(backends)
  const configuredOther = configured !== KIRO_BACKEND ? configured : ''
  const configuredProbe = backends.find(b => b.id === configuredOther)
  // Taken once at mount (the gate holds until the backends probe answers); a
  // later reason change or probe retry does not reopen it.
  const [open, setOpen] = useState(() => !KIRO_HARNESS_BACKENDS.includes(configured)
    || (configured === ACP_BACKEND_KAS && !!configuredProbe
      && !configuredBackendCanStart(status, configuredProbe)
      && notReadyReason(status, configuredProbe) === 'sandbox_blocked'
      && !workloadPodNoSandbox(status, configuredProbe.id)))
  const [picked, setPicked] = useState<string | null>(null)
  // Resolved every render, like Settings → Agent Harness's highlight: the list arrives
  // after first paint, so seeding state would pin the choice to a guess. With
  // none configured, picked or able to start, no row is selected: preselecting
  // one that cannot start offers a Use button the user cannot press.
  const shownId =
    picked !== null && others.some(b => b.id === picked)
      ? picked
      : others.some(b => b.id === configuredOther)
        ? configuredOther
        : (others.find(b => configuredBackendCanStart(status, b))?.id ?? '')
  const shown = others.find(b => b.id === shownId)

  const switchMut = useMutation({
    mutationFn: (value: string) => api.patchConfig(ACP_BACKEND_CONFIG_KEY, value),
    // Runs on a failure too, when the gateway reports the choice as saved: the
    // config on disk names the new agent whatever the status code says, and a
    // gate that keeps reading the old one holds a usable agent behind setup.
    onSettled: (_data, error) => {
      if (error && !agentChoiceSaved(error)) return
      // Same invalidations as Settings → Agent Harness: a model list cached for the
      // previous agent would otherwise offer models the new one cannot run.
      clearCachedModels()
      void qc.resetQueries({ queryKey: ['available-models'] })
      void qc.resetQueries({ queryKey: ['kiro-usage'] })
      return qc.invalidateQueries({ queryKey: CONFIG_QUERY_KEY })
    },
  })
  // Re-take ONE verdict with the gateway's cached absence dropped first — the
  // only way an install done after boot stops reading "restart needed". The
  // sandbox verdict rides on the prerequisite status, not on the probe, so that
  // is re-read too: a row blocked by the sandbox offers this same button.
  const recheckMut = useMutation({
    onMutate: () => qc.cancelQueries({ queryKey: BACKENDS_QUERY_KEY }),
    mutationFn: (value: string) => api.acpBackendRecheck(value),
    onSuccess: ({ backend }) => applyRecheckedBackend(qc, backend),
    // A 503 `setup_marker_write_failed` carries the fresh probe row: the re-probe
    // itself succeeded and only the marker write did not, so the row is applied
    // exactly as on success. The marker-write message still surfaces below, in
    // place of the generic recheck-failed text.
    onError: error => {
      const row = setupMarkerErrorBody(error)?.backend
      if (row) applyRecheckedBackend(qc, row)
    },
  })

  const panelId = 'other-coding-agents-panel'
  const name = shown ? acpBackendName(shown) : ''
  const busy = switchMut.isPending || recheckMut.isPending
  const markerWriteError = setupMarkerErrorMessage(switchMut.error)
  // What failed is the save, not the agent: the row above the notice can be
  // reporting that same agent installed and ready, and both are true. Each
  // notice names the button that retries it — "Use {{name}}" or "Use Kiro CLI
  // instead" — the way the recheck notice names Check again: a bare "Try
  // again" pointed at a control this screen does not have.
  // A refusal with a way forward (config.json unreadable, a change waiting for
  // review) says what to do in the sentence, with no link: this screen is drawn
  // before the app, so a link would reopen it. The Use button stays the retry.
  const switchErrorFor = (backend: string): string | null =>
    switchMut.isError && switchMut.variables === backend
      ? outsideAppSaveFailureText(switchMut.error, markerWriteError
        ?? (backend === KIRO_BACKEND
          ? i18nT('components.kiroPrerequisiteGate.could_not_switch_to_kiro')
          : i18nT('components.kiroPrerequisiteGate.could_not_save_agent_choice', { name })))
      : null
  // Each Check again shows its own failure, keyed on the agent it rechecked:
  // the notice's for the configured agent, the open row's for that row's.
  const recheckErrorFor = (backend: string, agentName: string): string | null =>
    recheckMut.isError && recheckMut.variables === backend
      ? setupMarkerErrorMessage(recheckMut.error)
        ?? i18nT('components.kiroPrerequisiteGate.agent_recheck_failed', { name: agentName })
      : null
  // The yellow notice below says the configured agent is not ready, and it
  // carries the "switch agents later in Settings > Agent Harness" line with
  // its Use Kiro CLI instead button. The list footer says that same line;
  // while the notice is up the footer would say it twice on one screen.
  const configuredNotReady = !kasBundle && !!(
    configuredOther && configuredProbe && !configuredBackendCanStart(status, configuredProbe)
  )
  // The notice says why, unless the configured agent's own row is the one open
  // below it and already says so. Kiro Agent has no row, so its notice always does.
  const configuredReason = configuredNotReady && configuredProbe && shown?.id !== configuredProbe.id
    ? notReadyReason(status, configuredProbe)
    : null
  // These reasons' copy says "press Check again", so the notice carries that
  // button for the configured agent: the open row's rechecks a different agent.
  const configuredRecheckable = configuredReason === 'missing'
    || configuredReason === 'restart_required'
    || configuredReason === 'unverified'
  // An offered row only ever fails on the causes above; the fallback keeps an
  // unexpected one reading as blocked, as the row always has.
  const shownReason = shown
    ? notReadyReason(status, shown) ?? (configuredBackendCanStart(status, shown) ? null : 'sandbox_blocked')
    : null
  // A team Crew pod's operator rarely opens the panel below, so the one setting
  // that unblocks the configured agent there is shown above it, open or not.
  const podHint = configuredNotReady && !!configuredProbe
    && notReadyReason(status, configuredProbe) === 'sandbox_blocked'
    && workloadPodNoSandbox(status, configuredProbe.id)

  return (
    <>
    {podHint && (
      <div className="mb-5 rounded-xl border border-warn/40 bg-warn-subtle px-4 py-3 text-[13px] leading-relaxed text-text" role="status">
        <WorkloadPodSandboxHint />
      </div>
    )}
    <div className="mb-5 rounded-xl border border-border bg-bg-elevated/40" data-testid="other-coding-agents">
      <button
        type="button"
        aria-expanded={open}
        aria-controls={panelId}
        onClick={() => setOpen(v => !v)}
        className="flex w-full cursor-pointer items-center justify-between gap-3 rounded-xl border-none bg-transparent px-4 py-3 text-left hover:bg-bg-hover focus-ring"
      >
        <span className="flex items-center gap-2 text-sm font-semibold text-text-strong">
          <Boxes className="lucide-inline text-muted" />
          {i18nT('components.kiroPrerequisiteGate.use_other_coding_agents')}
        </span>
        <ChevronDown
          aria-hidden="true"
          strokeWidth={2.5}
          className={`h-6 w-6 shrink-0 text-muted transition-transform ${open ? 'rotate-180' : ''}`}
        />
      </button>
      {open && (
        <div id={panelId} className="space-y-4 border-t border-border px-4 py-4">
          {configuredNotReady && configuredProbe && (
            <div className="rounded-lg border border-warn/40 bg-warn-subtle px-3 py-2.5 text-[13px] leading-relaxed text-text">
              <p>
                {i18nT('components.kiroPrerequisiteGate.configured_agent_not_ready', {
                  name: acpBackendName(configuredProbe),
                })}
              </p>
              {configuredReason && (
                <div className="mt-2 space-y-2" data-testid="configured-agent-not-ready-reason">
                  <AgentNotReadyDetail
                    reason={configuredReason}
                    name={acpBackendName(configuredProbe)}
                    probe={configuredProbe}
                    sandboxRemedy={status.sandbox_remedy} sandboxFixCommand={status.sandbox_fix_command}
                  />
                  {configuredRecheckable && (
                    <>
                      <AgentDetailActions
                        name={acpBackendName(configuredProbe)}
                        busy={busy}
                        switching={false}
                        onRecheck={() => recheckMut.mutate(configuredProbe.id)}
                        rechecking={recheckMut.isPending && recheckMut.variables === configuredProbe.id}
                        stillMissing={recheckMut.isSuccess && recheckMut.variables === configuredProbe.id && configuredProbe.installed === 'missing'}
                      />
                      {/* No hand-off: preserve the unsaved agent choice in picked; this
                          setup gate also hides the chat the hand-off would open. */}
                      <ErrorNotice
                        nested
                        className="text-[12px]"
                        message={recheckErrorFor(configuredProbe.id, acpBackendName(configuredProbe))}
                        testId="configured-agent-recheck-error"
                      />
                    </>
                  )}
                </div>
              )}
              {/* The unverified copy above already ends with the switch-later line. */}
              {configuredReason !== 'unverified' && (
                <p className="mt-1">{i18nT('components.kiroPrerequisiteGate.switch_agent_later_in_settings')}</p>
              )}
              {kiroCliFallback && (
                <Btn
                  type="button"
                  className="mt-2 min-h-9 rounded-lg border-border-strong bg-card px-3 text-[13px] shadow-sm"
                  disabled={busy}
                  onClick={() => switchMut.mutate(KIRO_BACKEND)}
                >
                  {i18nT('components.kiroPrerequisiteGate.use_kiro_cli_instead')}
                </Btn>
              )}
              {/* No hand-off: the switch back to Kiro CLI did not save, and this
                  setup gate hides the chat the hand-off would open. The button
                  above is the retry, so the notice sits beside it. */}
              <ErrorNotice
                nested
                className="mt-2 text-xs"
                message={switchErrorFor(KIRO_BACKEND)}
                testId="use-kiro-instead-error"
              />
            </div>
          )}
          {/* The intro ends "Pick one that is installed on the gateway host",
              so it renders only over a list there is something to pick from.
              Over the empty states — still checking, the probe failed, this
              build offers none — that instruction has nothing to point at, and
              above "offers no other coding agents" it contradicted the line
              below it. Each empty state's own line carries the whole message
              (the failure notice names Settings > Agent Harness itself). */}
          {others.length > 0 && (
            <p className="text-[13px] leading-relaxed text-muted">
              {i18nT('components.kiroPrerequisiteGate.other_agents_intro')}
            </p>
          )}
          {loading && others.length === 0 ? (
            <p className="text-[13px] text-muted" aria-live="polite">
              {i18nT('components.kiroPrerequisiteGate.other_agents_checking')}
            </p>
          ) : failed && others.length === 0 ? (
            <>
              <ErrorNotice
                message={i18nT('components.kiroPrerequisiteGate.other_agents_unavailable')}
                testId="other-agents-probe-error"
                noHandoffReason="this prerequisite gate also blocks /chat, and with no confirmed ready harness there is no agent to diagnose the probe failure"
                footer={<Btn type="button" onClick={onRetryBackends}>{i18nT('components.kiroPrerequisiteGate.try_again')}</Btn>}
              />
            </>
          ) : others.length === 0 ? (
            <p className="text-[13px] text-muted">
              {i18nT('components.kiroPrerequisiteGate.other_agents_none')}
            </p>
          ) : (
            <>
              <fieldset className="mx-0 space-y-2 border-none p-0">
                <legend className="sr-only">
                  {i18nT('components.kiroPrerequisiteGate.other_agents_list_label')}
                </legend>
                {others.map(b => {
                  const selected = b.id === shownId
                  // The detail opens directly under the row it describes, inside
                  // the same outline, so it reads as that agent's panel rather
                  // than a card detached at the foot of the list.
                  const detailId = `other-agent-detail-${b.id}`
                  return (
                    <AgentPickerRow
                      key={b.id}
                      id={b.id}
                      group="other-coding-agent"
                      label={acpBackendName(b)}
                      selected={selected}
                      onSelect={() => setPicked(b.id)}
                      icon={<Sparkles className="lucide-inline shrink-0 text-muted" aria-hidden="true" />}
                      status={
                        <AgentStatusBadge
                          probe={b}
                          blocked={!configuredBackendCanStart(status, b)}
                          sandboxOff={sandboxOffFor(status, b)}
                        />
                      }
                      detailId={detailId}
                      detailTestId="other-agent-detail"
                    >
                      {selected && shown && (
                        <>
                          {shownReason ? (
                            <AgentNotReadyDetail reason={shownReason} name={name} probe={shown} workloadPodNoSandbox={!podHint && workloadPodNoSandbox(status, shown.id)} sandboxRemedy={status.sandbox_remedy} sandboxFixCommand={status.sandbox_fix_command} />
                          ) : (
                            <p className="text-[13px] leading-relaxed text-text">
                              {i18nT('components.kiroPrerequisiteGate.agent_ready_to_use', { name })}
                            </p>
                          )}
                          {/* Server-owned sentence, rendered like Settings → Agent Harness does: it
                              names this harness's own sign-in, which Kiro Crew neither performs nor can check. */}
                          {shown.auth?.signs_in_separately && shown.auth.sign_in_remedy ? (
                            <p className="text-[12px] leading-relaxed text-muted">{localizedServerCopy(shown.auth.sign_in_remedy)}</p>
                          ) : null}
                          {/* Nothing to re-check on an agent that is installed, ready
                              and allowed to start: the only action left is to use it.
                              Nothing to re-check either when the sandbox is off by
                              setting: the host measured fine, so a re-measure cannot
                              change the verdict. */}
                          <AgentDetailActions
                            name={name}
                            onUse={() => switchMut.mutate(shown.id)}
                            useDisabled={!configuredBackendCanStart(status, shown)}
                            busy={busy}
                            switching={switchMut.isPending && switchMut.variables === shown.id}
                            onRecheck={
                              configuredBackendCanStart(status, shown) || sandboxOffFor(status, shown)
                                ? undefined
                                : () => recheckMut.mutate(shown.id)
                            }
                            rechecking={recheckMut.isPending && recheckMut.variables === shown.id}
                            stillMissing={recheckMut.isSuccess && recheckMut.variables === shown.id && shown.installed === 'missing'}
                          />
                          {/* No hand-off: the agent choice failed to save, and this
                              setup gate hides the chat the hand-off would open. The
                              Use button above is the retry, so the notice sits in
                              this row beside it; at the foot of the list it would
                              read as a verdict on whichever row is open. */}
                          {/* The row sits low in the panel's scroll region, so a
                              notice that appears after the press would be below
                              the fold: RevealOnShow brings it whole into view. */}
                          <RevealOnShow when={switchErrorFor(shown.id) ? switchMut.error : null}>
                            <ErrorNotice
                              className="text-xs"
                              message={switchErrorFor(shown.id)}
                              testId="other-agent-switch-error"
                              // Closing it keeps the retry: the Use button stays.
                              onDismiss={() => switchMut.reset()}
                            />
                          </RevealOnShow>
                          {/* No hand-off: preserve the unsaved agent choice; this
                              setup gate also hides the chat the hand-off would open. */}
                          <RevealOnShow when={recheckErrorFor(shown.id, name) ? recheckMut.error : null}>
                            <ErrorNotice
                              className="text-xs"
                              message={recheckErrorFor(shown.id, name)}
                              testId="other-agent-recheck-error"
                            />
                          </RevealOnShow>
                        </>
                      )}
                    </AgentPickerRow>
                  )
                })}
              </fieldset>
              {!configuredNotReady && (
                <p className="text-[12px] leading-relaxed text-muted">
                  {i18nT('components.kiroPrerequisiteGate.switch_agent_later_in_settings')}
                </p>
              )}
            </>
          )}
        </div>
      )}
    </div>
    </>
  )
}

/**
 * The automatic recheck POST (`persistMarkerMut` below) writes the durable
 * `initial_setup_complete` marker when the configured non-Kiro agent flips to
 * ready. This browser is ALREADY admitted to the dashboard when it fires — the
 * gate is rendering `children` — so a failed write (503
 * `setup_marker_write_failed`) is otherwise completely silent to the operator,
 * yet it means every OTHER browser and every non-owner stays stuck on first-run
 * setup until the marker is written. This surfaces it as a notice that floats
 * OVER the running app rather than a full-screen gate — the dashboard is usable
 * and must stay so — with a Retry that re-fires the SAME recheck for the
 * configured backend. The effect never auto-retries; only this button does, so
 * the one-POST-per-flip behaviour is preserved.
 */
export function SetupMarkerWriteNotice({
  failed,
  retrying,
  message,
  onRetry,
}: {
  failed: boolean
  retrying: boolean
  message: string | null
  onRetry: () => void
}) {
  const [dismissed, setDismissed] = useState(false)
  // A dismissal answers the failure the user saw, not every future one, so a
  // genuinely NEW failure re-opens the notice — `failed` only goes false→true
  // on a fresh error (a retry that failed again). The reset is set while
  // rendering, so a Dismiss made once that render commits is not undone.
  const [wasFailed, setWasFailed] = useState(failed)
  if (wasFailed !== failed) {
    setWasFailed(failed)
    if (failed) setDismissed(false)
  }
  if (!failed || dismissed) return null
  return (
    // The wrapper spans the viewport but is click-through (`pointer-events-none`)
    // so the dashboard beneath stays fully operable; only the notice itself
    // (`pointer-events-auto`) takes clicks. Pinned bottom-centre, above the app.
    <div
      className="pointer-events-none fixed left-safe right-safe bottom-safe-offset-4 z-[70] flex justify-center px-4"
      data-testid="kiro-gate-marker-write-error-region"
    >
      {/* No hand-off: this notice floats over the whole running dashboard, so
          the hand-off's navigation to /chat would unmount an unsaved chat
          composition or a half-filled Settings form the user has open beneath
          it. Retry re-fires the marker write in place, losing nothing. */}
      <ErrorNotice
        className="pointer-events-auto w-full max-w-lg shadow-lg"
        title={i18nT('components.kiroPrerequisiteGate.setup_completion_not_recorded')}
        message={message ?? i18nT('components.kiroPrerequisiteGate.setup_marker_retry_body')}
        messagePlacement="below"
        testId="kiro-gate-marker-write-error"
        onDismiss={() => setDismissed(true)}
        footer={
          <Btn type="button" disabled={retrying} onClick={onRetry}>
            <RefreshCw className={`lucide-inline ${retrying ? 'animate-spin' : ''}`} />
            {i18nT('components.kiroPrerequisiteGate.try_again')}
          </Btn>
        }
      />
    </div>
  )
}

export default function KiroPrerequisiteGate({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient()
  // The gateway probes kiro-cli at boot and on explicit request only, so the
  // background poll below reads latched state for free. A user-driven Refresh
  // must still hit the host, so it arms this flag for exactly one fetch.
  // Whether a loaded config runs a Kiro harness, for the poll below; written by
  // an effect once the config query resolves.
  const kiroGatedRef = useRef(false)
  // Set once the app has rendered after a status answer. An LTS relock
  // then keeps the app mounted and adds RelockNotice beside it.
  const appShown = useRef(false)
  const [leftSetup, setLeftSetup] = useState(false) // for Settings; lasts for this page load
  const { statusQuery, checkAgain } = useKiroPrerequisite({ kiroGated: () => kiroGatedRef.current, leftSetup })
  const updateStatus = (status: KiroPrerequisiteStatus) => {
    queryClient.setQueryData(QUERY_KEY, status)
  }
  // The repair is a POST, not a flag on the status GET: the gateway's CSRF check
  // and its SEL audit are both method-scoped, so a spec rewrite driven from a GET
  // would be cross-site triggerable and would leave no audit record. Its response
  // IS the post-repair snapshot, so the result seeds the cache directly.
  const repairMutation = useMutation({
    mutationFn: api.repairKiroPrerequisiteSpecs,
    onSuccess: updateStatus,
  })
  // Same POST rationale as the repair above. This one runs `kiro-cli update` on
  // the host to remedy a CLI too old for the `acp` subcommand; its response is
  // the post-update snapshot, so it seeds the cache directly.
  const updateCliMutation = useMutation({
    mutationFn: api.updateKiroPrerequisiteCli,
    onSuccess: updateStatus,
  })

  // Which agent the gateway is configured to drive. Read only once the Kiro
  // check says "not ready": a ready Kiro install never needs it, and a returning
  // user's load stays exactly as cheap as before. A failed read falls back to
  // the Kiro checks — the behaviour this gate always had — never to a bypass.
  // The LTS login gate refuses both reads below, and the sign-in screen
  // needs neither, so they wait until it opens.
  const ltsLocked = statusQuery.data?.lts_login_required === true
  const signInOnly = statusQuery.data?.lts_sign_in_only === true
  const kiroNotReady = !!statusQuery.data && !statusQuery.data.ready && !ltsLocked
  const signInHold = useFirstRunSignInHold(statusQuery.data, ltsLocked || signInOnly)
  const configQuery = useQuery<{ agent?: { acp_backend?: string } }>({
    queryKey: CONFIG_QUERY_KEY,
    queryFn: () => api.kirocrewConfig(),
    enabled: kiroNotReady,
    retry: false,
  })
  const configuredBackend = configQuery.data
    ? configuredAcpBackend(configQuery.data)
    : undefined
  const otherBackendConfigured = configuredBackend !== undefined && configuredBackend !== KIRO_BACKEND
  const kiroGated = configuredBackend !== undefined && KIRO_HARNESS_BACKENDS.includes(configuredBackend)
  useEffect(() => {
    kiroGatedRef.current = kiroGated
  }, [kiroGated])
  const kiroBlocking = kiroPrerequisiteIsBlocking(statusQuery.data)
  // The harness probe Settings → Agent Harness reads. Needed for two things: to let a
  // configured non-Kiro agent through, and to fill the picker on the first-run
  // screen. `retry: false` because its expected failures (403 non-owner, 404 an
  // older gateway) are permanent answers; the gate then keeps the Kiro checks.
  const backendsQuery = useQuery<{ backends: AcpBackendProbe[] }>({
    queryKey: BACKENDS_QUERY_KEY,
    queryFn: () => api.acpBackends(),
    enabled: kiroNotReady && (otherBackendConfigured || kiroBlocking),
    retry: false,
    staleTime: 0,
    refetchInterval: (query) => !leftSetup && acpBackendsRefetchInterval(
      statusQuery.data,
      otherBackendConfigured,
      query.state.data?.backends.find(b => b.id === configuredBackend),
    ),
  })
  const configuredProbe = otherBackendConfigured
    ? backendsQuery.data?.backends.find(b => b.id === configuredBackend)
    : undefined
  // The Kiro CLI checks below describe Kiro CLI. When the operator chose
  // another agent and it is usable, none of them is about the agent that will
  // actually run, so the dashboard opens.
  const otherBackendReady = !ltsLocked
    && otherBackendConfigured
    && configuredBackendCanStart(statusQuery.data, configuredProbe)

  // The verdict above is read from a read-only poll, but the durable
  // `initial_setup_complete` marker is written only by the config PATCH or the
  // recheck POST (`record_independent_backend_setup`). A PATCH made before the
  // harness was installed writes nothing and is never retried, so a gateway
  // whose config already names an independent harness would be admitted here
  // the moment the install probe flips while the marker stayed false — and
  // every non-owner dashboard user would sit on first-run setup forever. So
  // when the poll admits and the status still says the marker is unwritten,
  // fire the SAME recheck POST Check again makes for that backend, once.
  // Owner-only by construction: the probe this verdict reads comes from
  // `GET /api/acp-backends`, which answers a non-owner with 403, so
  // `otherBackendReady` cannot be true for a viewer the POST would refuse;
  // `setup_allowed === false` is the status's own word for that viewer.
  const persistMarkerMut = useMutation({
    mutationFn: (backend: string) => api.acpBackendRecheck(backend),
    onSuccess: ({ backend }) => applyRecheckedBackend(queryClient, backend),
  })
  // Check again for KAS on Crew's own engine (`KasBundleSetup`): the same
  // re-probe as the picker's, which also writes the marker once KAS can start.
  const kasRecheckMut = useMutation({
    onMutate: () => queryClient.cancelQueries({ queryKey: BACKENDS_QUERY_KEY }),
    mutationFn: (backend: string) => api.acpBackendRecheck(backend),
    onSuccess: ({ backend }) => applyRecheckedBackend(queryClient, backend),
    onError: error => {
      const row = setupMarkerErrorBody(error)?.backend
      if (row) applyRecheckedBackend(queryClient, row)
    },
  })
  const markerUnwritten = otherBackendReady
    && !!statusQuery.data
    && !statusQuery.data.initial_setup_complete
    && statusQuery.data.setup_allowed !== false
  // One POST per (backend, flip), by the effect's own dependencies: it runs
  // when the verdict flips to "can start" with the marker unwritten, or when
  // the configured backend changes while it is. A re-render or a re-poll with
  // the same verdict does not repeat it; a failed POST changes no dependency,
  // so it does not spin — this browser is admitted regardless, exactly as
  // before, and the marker is written by the next explicit Check again in
  // Settings → Agent Harness. The verdict dropping back to "cannot start" and
  // returning is a new flip, and is meant to fire again.
  const persistMarker = persistMarkerMut.mutate
  useEffect(() => {
    if (markerUnwritten && configuredBackend) persistMarker(configuredBackend)
  }, [markerUnwritten, configuredBackend, persistMarker])

  // Remember that this gateway has completed first-run setup, so a later COLD
  // load can classify the user before (or without) a successful status
  // response. `ready` implies setup is done, and covers gateways that report
  // readiness without the first-run bit.
  const setupComplete = (!!statusQuery.data
    && (statusQuery.data.initial_setup_complete || statusQuery.data.ready))
    || otherBackendReady
  // A status saying "not set up" (a reset data home) forgets it, unless another
  // agent may still admit (first config/probe fetch) or an LTS lock or the
  // sign-in-only app reports `initial_setup_complete: false` regardless.
  const setupNotDone = !!statusQuery.data && !setupComplete && !ltsLocked && !signInOnly
    && !configQuery.isLoading && !backendsQuery.isLoading
  useEffect(() => {
    if (setupComplete) safeSetItem(SETUP_COMPLETE_KEY, '1')
    else if (setupNotDone) safeRemoveItem(SETUP_COMPLETE_KEY)
  }, [setupComplete, setupNotDone])
  const ltsStatus = statusQuery.data?.kiro_cli_offered === false
    || statusQuery.data?.lts_sign_in_only === true
    || statusQuery.data?.lts_login_required === true
  useEffect(() => {
    if (ltsStatus) safeSetItem(LTS_EDITION_KEY, '1')
  }, [ltsStatus])

  // An unresolved check is UNKNOWN — never "setup required", and never a reason
  // to withhold the dashboard OR to pause sessions. Readiness is latched at
  // gateway boot and refreshed only on explicit request, so it is never fresh
  // enough to disable the composer on: a user who signed in from a terminal
  // would sit behind a dead input box. The turn itself is the authority — a
  // signed-out CLI surfaces as an actionable `kiro-cli login` error card in the
  // transcript, which is the ONLY sign-out signal the dashboard shows.
  //
  // This also removes the first-run flash at its root: rendering the
  // setup-branded shell here would show first-run setup on every launch for as
  // long as the gateway's two kiro-cli subprocesses take to answer.
  // Any admission after the first status answer counts, a failed read included;
  // a lock found before that answer must not leave the app mounted.
  // Every admission goes through the first-run Kiro sign-in hold, so the app keeps
  // one tree position whether or not the hold is on. The hold asks the gateway
  // only from a resolved admission: not while the status is pending, and not
  // while the agent is still `unresolved`.
  const app = (extra?: ReactNode, unresolved = false) => {
    if (!statusQuery.isPending) appShown.current = true
    return (
      <FirstRunSignInHold
        hold={signInHold}
        status={statusQuery.data}
        resolved={!statusQuery.isPending && !unresolved}
        undecided={(statusQuery.isPending || unresolved) && !rememberedSetupComplete()}
      >
        <LeftForSettingsContext.Provider value={leftSetup}>{children}</LeftForSettingsContext.Provider>{extra}
      </FirstRunSignInHold>
    )
  }
  if (statusQuery.isPending) {
    // A browser that never finished setup gets the sign-in screen as soon as a
    // first attempt is refused for its dashboard sign-in, not after the retry:
    // an app mounted meanwhile paints every read it starts failing the same
    // way. A retry that passes (a repaired cookie) still replaces this screen.
    if (!rememberedSetupComplete() && dashboardSignInLapsed(statusQuery.failureReason)) {
      return <SessionSignInRequired />
    }
    return app()
  }
  const retrying = statusQuery.isFetching
  const retryStatus = () => { void checkAgain() }
  // A relock of an app already in use keeps that app mounted and visible, and
  // tells the user to sign in again beside it.
  const relockStatus = ltsLocked && appShown.current ? statusQuery.data : undefined
  // Through `app`, so the app keeps the tree position it had before the relock.
  // The owner may leave an unlocked setup screen for Settings; the app then stays open.
  const leaveSetup = ltsLocked || statusQuery.data?.setup_allowed === false ? null : () => { signInHold.admit(); setLeftSetup(true) }
  const unlessRelocked = (screen: ReactNode) => (relockStatus || leftSetup
    ? app(
      relockStatus && <RelockNotice
        owner={relockStatus.setup_allowed !== false}
        command={relockStatus.lts_sign_in_command}
        exactCommandElsewhere={relockStatus.bundled_cli === true
          || (!!relockStatus.login_command && relockStatus.login_command !== BARE_LOGIN_COMMAND)}
      />,
    )
    : <SetupScreenUnlessOffline statusError={statusQuery.error}><SettingsExitContext.Provider value={leaveSetup}>{screen}</SettingsExitContext.Provider></SetupScreenUnlessOffline>)
  const prerequisite = statusQuery.data

  // An older gateway has no prerequisite API and must retain its existing
  // dashboard behavior.
  if (
    statusQuery.isError
    && !prerequisite
    && statusQuery.error instanceof ApiError
    && statusQuery.error.status === 404
  ) {
    return app()
  }
  // LTS build, nobody signed in: the gateway is a sign-in-only app that
  // serves Crew's own sign-in and nothing else. Once a sign-in lands it says so
  // (`lts_signed_in_restart`) and exits; the user starts Kiro Crew again. In the
  // desktop app (`lts_restarting`) the app starts it again and reloads this window.
  if (signInOnly) {
    const starting = i18nT('components.kiroPrerequisiteGate.your_crew_is_almost_ready')
    const aside = i18nT('components.kiroPrerequisiteGate.lts_sign_in_aside')
    const spinner = (
      <SetupShell asideHeadline={starting} asideBody={aside}>
        <div role="status" aria-label={starting} className="flex justify-center">
          <Loader2 className="h-6 w-6 animate-spin text-muted" aria-hidden="true" />
        </div>
      </SetupShell>
    )
    if (prerequisite?.lts_signed_in_restart === true && prerequisite.lts_restarting === true) {
      return spinner
    }
    // Shown outside KasLoginGate, whatever it last read, so a sign-in made
    // elsewhere (the CLI) still reaches it; the cached status keeps it on screen
    // after the sign-in app has exited.
    if (prerequisite?.lts_signed_in_restart === true) {
      const done = i18nT('components.kiroPrerequisiteGate.lts_signed_in_restart')
      return (
        <SetupShell asideHeadline={starting} asideBody={aside}>
          <div role="status" data-testid="lts-signed-in-restart">
            <div className="flex h-11 w-11 items-center justify-center rounded-xl bg-accent-subtle text-accent">
              <ShieldCheck className="lucide-inline" />
            </div>
            <h1 className="mt-6 text-3xl font-bold tracking-tight text-text-strong">{done}</h1>
            {prerequisite.lts_start_command ? (
              <>
                <p className="mt-3 max-w-lg text-sm leading-relaxed text-muted">
                  {i18nT('components.kiroPrerequisiteGate.lts_start_command_hint')}
                </p>
                {/* The gateway's own command, a code value, never a catalog string. */}
                <div className="mt-3" data-testid="lts-start-command">
                  <CopyCommand>
                    <code>{prerequisite.lts_start_command}</code>
                  </CopyCommand>
                </div>
              </>
            ) : null}
          </div>
        </SetupShell>
      )
    }
    // A lapsed sign-in is still stored, so the sign-in status reads as signed in:
    // open the form over it rather than wait on a sign-in that cannot work.
    return (
      <KasLoginGate organisationOnly startInReauth={prerequisite?.lts_sign_in_lapsed === true}>
        {spinner}
      </KasLoginGate>
    )
  }
  // No usable status: either a live gateway error or an unusable body. Both are
  // "we cannot tell". A RETURNING user keeps their dashboard, fully usable —
  // an unreachable status check is not evidence the CLI is broken, and the turn
  // will report the truth either way. Only a user we have never seen complete
  // setup gets the retry screen, since they may genuinely have no CLI yet.
  if (!prerequisite) {
    if (rememberedSetupComplete()) {
      return app()
    }
    // A check refused for a lapsed dashboard sign-in says nothing about Kiro CLI.
    if (dashboardSignInLapsed(statusQuery.error)) {
      return <SessionSignInRequired />
    }
    const message = statusQuery.isError
      ? (statusQuery.error?.message || i18nT('components.kiroPrerequisiteGate.the_gateway_returned_an_unexpected_error'))
      : i18nT('components.kiroPrerequisiteGate.the_gateway_returned_no_prerequisite_status')
    return (
      <SetupStatusError
        message={message}
        retrying={retrying}
        onRetry={retryStatus}
        noKiroCli={safeGetItem(LTS_EDITION_KEY) === '1'}
      />
    )
  }
  // LTS login gate closed: the gateway refuses every API but sign-in, so
  // none of the bypasses below may hand over the dashboard -- not `ready`, not an
  // established install, not another harness. The first-run screens still run
  // in order, so a missing CLI or a sandbox refusal shows its own remedy before
  // the sign-in step.
  // An LTS gate reads Crew's own vault sign-in, so its sign-in screen names
  // the vault command, never kiro-cli's login and never a kiro-cli install step.
  if (ltsLocked && prerequisite.lts_sign_in_command) {
    return unlessRelocked(
      <LtsSignInRequired
        command={prerequisite.lts_sign_in_command}
        needsStartUrl={prerequisite.lts_sign_in_needs_start_url === true}
        owner={prerequisite.setup_allowed !== false}
        retrying={retrying}
        onRetry={retryStatus}
      />,
    )
  }
  // An LTS build's closed gate shows sign-in, not the app, whatever the
  // probe says about readiness: being ready can mean the login probe passed on an
  // established install, not another harness. The first-run screens still run
  // in order, so a missing CLI or a sandbox refusal shows its own remedy before
  // the sign-in step.
  // A policy that denies every harness, before every branch that could read the
  // listed floor as setup (ready, another harness, the KAS card, the CLI update,
  // the owner-required and status-error screens): owner or not, and whether or
  // not the harness rows were read. An established install keeps its dashboard,
  // as for every other first-run screen; its chat turns name the refusal.
  if (prerequisite.policy_denies_every_harness === true && !prerequisite.initial_setup_complete) {
    return unlessRelocked(
      <PolicyDeniedSetup
        refusal={prerequisite.policy_refusal ?? ''}
        retrying={retrying}
        onRetry={retryStatus}
      />,
    )
  }
  if (prerequisite.ready && !ltsLocked) {
    return app()
  }
  // Which agent will run is still unknown: same rule as the pending status
  // above — an unresolved check never paints setup chrome.
  if (!ltsLocked && (configQuery.isPending || (otherBackendConfigured && backendsQuery.isPending))) {
    return app(undefined, true)
  }
  if (otherBackendReady) {
    // Admitted to the dashboard. If the automatic marker write failed, this is
    // the only surface that can tell the operator, so it rides ALONGSIDE the
    // app (children) instead of replacing it, and its Retry re-fires the same
    // recheck for the configured backend.
    return app(
      <SetupMarkerWriteNotice
        failed={persistMarkerMut.isError}
        retrying={persistMarkerMut.isPending}
        message={setupMarkerErrorMessage(persistMarkerMut.error)}
        onRetry={() => { if (configuredBackend) persistMarker(configuredBackend) }}
      />,
    )
  }
  const status = prerequisite
  // '' when the gateway did not name a platform this screen recognises. Every
  // site below that would print the platform switches to a platform-free line
  // instead of a filler word: "local gateway host" claimed a host the Kiro card
  // then admitted it could not identify.
  const platform = knownPlatform(status.platform)
  // Defensive `?? []`: a gateway older than this field, and every test fixture
  // that builds a partial status object, has no key here.
  const missingSpecs = status.missing_agent_specs ?? []
  // KAS on Crew's own engine (LTS): kiro-cli plays no part, so no screen below
  // offers Kiro CLI; each names the real reason KAS cannot start instead.
  const kasBundle = status.kas_bundle_route === true
  // An LTS build, or nothing here runs kiro-cli (first run included): no screen
  // below offers Kiro CLI, whatever harness is configured.
  const noKiroCli = status.kiro_cli_offered === false || status.kiro_cli_unused === true
  // Nothing configured here runs kiro-cli: Crew's own engine, or another harness
  // in an LTS build. A kiro-cli update or probe failure then stops nothing.
  const kiroCliUnused = kasBundle || status.kiro_cli_unused === true
    || (noKiroCli && configuredBackend !== undefined
    && !KIRO_HARNESS_BACKENDS.includes(configuredBackend))
  const repairError = repairMutation.data?.agent_spec_repair_error
    || (repairMutation.error ? asSentence(repairMutation.error.message) : '')
    || (status.agent_spec_repair_error ?? '')
  const rejectedSpecs = status.rejected_agent_specs ?? []
  // A failed config read, with its retry: no screen below can say which agent runs.
  const configError = configQuery.isError ? (
    // No hand-off: OtherCodingAgents below holds the unsaved radio choice in
    // picked until Use is pressed; navigating would lose it.
    <ErrorNotice
      className="mb-5"
      message={i18nT('components.kiroPrerequisiteGate.could_not_check_coding_agent')}
      testId="kiro-gate-config-error"
      footer={(
        <Btn type="button" disabled={configQuery.isFetching} onClick={() => void configQuery.refetch()}>
          {i18nT('components.kiroPrerequisiteGate.try_again')}
        </Btn>
      )}
    />
  ) : null
  // KAS on Crew's own engine: the Kiro Agent card, never a Kiro CLI screen.
  const kasSetup = () => {
    // `kas_bundle_route` already says KAS is the configured harness, so the KAS
    // row is read even when the config read failed.
    const kasProbe = backendsQuery.data?.backends.find(b => b.id === ACP_BACKEND_KAS)
    const specReason: AgentNotReadyReason | null = missingSpecs.length > 0
      ? 'agent_specs_missing'
      : rejectedSpecs.length > 0 ? 'agent_specs_rejected' : null
    return unlessRelocked(
      <KasBundleSetup
        status={status}
        probe={kasProbe}
        reason={(kasProbe ? notReadyReason(status, kasProbe) : null) ?? specReason}
        specReason={specReason}
        rejectedSpecs={rejectedSpecs}
        rejectionDetail={status.agent_spec_rejection_detail ?? ''}
        workloadPodNoSandbox={workloadPodNoSandbox(status, ACP_BACKEND_KAS)}
        onRepair={() => repairMutation.mutate()}
        repairing={repairMutation.isPending}
        repairError={repairError}
        backendsLoading={backendsQuery.isPending && backendsQuery.fetchStatus !== 'idle'}
        backendsFailed={backendsQuery.isError}
        onRetryBackends={() => { void backendsQuery.refetch() }}
        onRecheck={() => kasRecheckMut.mutate(ACP_BACKEND_KAS)}
        rechecking={kasRecheckMut.isPending}
        stillMissing={kasRecheckMut.isSuccess && kasProbe?.installed === 'missing'}
        recheckError={kasRecheckMut.isError
          ? setupMarkerErrorMessage(kasRecheckMut.error)
            ?? i18nT('components.kiroPrerequisiteGate.agent_recheck_failed', { name: acpBackendName({ id: ACP_BACKEND_KAS }) })
          : null}
        retrying={retrying || configQuery.isFetching}
        onRetry={() => {
          // A failed config read also holds the gate closed: retry it too.
          if (configQuery.isError) void configQuery.refetch()
          retryStatus()
        }}
        header={configError}
        footer={!ltsLocked ? (
          <>
            <div className="mt-5">
              <OtherCodingAgents
                status={status}
                configured={configuredBackend ?? ACP_BACKEND_KAS}
                backends={backendsQuery.data?.backends ?? []}
                loading={backendsQuery.isPending && backendsQuery.fetchStatus !== 'idle'}
                failed={backendsQuery.isError}
                onRetryBackends={() => { void backendsQuery.refetch() }}
                kasBundle
                kiroCliFallback={false}
              />
            </div>
            <RemoteCrewSetupSkip />
          </>
        ) : undefined}
      />,
    )
  }
  // An established install is held on the card while a spec cannot load, as the
  // spec cards below hold one off the bundle route.
  if (kasBundle && status.initial_setup_complete
    && (missingSpecs.length > 0 || rejectedSpecs.length > 0)) {
    return kasSetup()
  }
  // Kiro Crew's own agent specs are absent, so kiro-cli answers every
  // session/set_mode with "Mode '<name>' not found" and not one message can
  // succeed. Placed BEFORE the `initial_setup_complete` bail-out -- the only
  // branch here that hijacks an established install -- and gated ON that same
  // flag, so a GENUINE first run still reaches Install / Sign in instead of a
  // screen offering to repair specs the installer has not written yet.
  //
  // That rule protects against a STALE LATCH: readiness is latched, and blocking
  // an established user on stale state is the failure it avoids. This check is
  // not a latch — it is two `stat` calls made while answering the request, so it
  // cannot be stale, and the condition it reports is total rather than
  // intermittent. It is also the only affordance in the product for repairing
  // this state, so an install without it has no route back.
  // On Crew's own engine the Kiro Agent card below names a spec problem instead:
  // this card's copy is about Kiro CLI.
  if (missingSpecs.length > 0 && status.initial_setup_complete && !kasBundle) {
    return unlessRelocked(
      <AgentSpecsMissing
        specs={missingSpecs}
        repairError={repairError}
        retrying={retrying || repairMutation.isPending}
        onRepair={() => repairMutation.mutate()}
      />
    )
  }
  // Present but refused. Kiro CLI drops a spec it rejects from its agent table,
  // so `--agent kirocrew` resolves to the default agent with none of Kiro Crew's
  // MCP servers -- the same total failure as an absent spec, and the one the
  // stat-only check above cannot see. Ordered AFTER missing for the same reason
  // that check is scoped to present files: one fault should raise one card, and
  // a spec that is absent is not also rejected.
  if (rejectedSpecs.length > 0 && status.initial_setup_complete && !kasBundle) {
    return unlessRelocked(
      <AgentSpecsRejected
        specs={rejectedSpecs}
        reason={status.agent_spec_rejection_detail ?? ''}
        repairError={repairError}
        retrying={retrying || repairMutation.isPending}
        onRepair={() => repairMutation.mutate()}
      />
    )
  }
  // Present, but too OLD to expose the `acp` subcommand every session launches
  // through — so even once signed in it cannot start a single turn (it would
  // fail at session-create). The probe runs whether or not the CLI is signed
  // in, so this branch and its card make no claim about sign-in.
  // `acp_supported === false` is either a probe
  // result or a spawn-proven latch (a session start that rejected
  // `--auth-method`), which an update, Check again, or a replaced binary clears (a
  // `false` default would hide the state on an older gateway that omits the
  // field, so the strict `=== false` is deliberate). Both prove the installed CLI
  // cannot run a session, so it is safe to surface even on an established
  // install — and its remedy is unique:
  // update the CLI in place, which Kiro Crew runs for the user here. Ordered
  // BEFORE the established-install bail-out for the same reason as the spec
  // branches: this is a total failure the chat error card cannot pre-empt, and
  // this screen is the only place that offers the update.
  const updateError = updateCliMutation.data?.cli_update_error
    || (updateCliMutation.error ? asSentence(updateCliMutation.error.message) : '')
    || (status.cli_update_error ?? '')
  // On Crew's own engine the old kiro-cli is not what runs, so it is no reason to
  // stop. On kiro-cli's relay it is, and updating it is the fix.
  if (status.acp_supported === false && !kiroCliUnused) {
    return unlessRelocked(
      <CliOutdated
        updateCommand={status.update_command || 'kiro-cli update'}
        bundledCli={status.bundled_cli === true}
        updateError={updateError}
        updating={updateCliMutation.isPending}
        retrying={retrying}
        onUpdate={() => updateCliMutation.mutate()}
        onRetry={retryStatus}
        allowRemoteSetup={!ltsLocked && !status.initial_setup_complete && status.setup_allowed !== false}
      />
    )
  }
  // Established install, signed out: render NOTHING and pause nothing. The user
  // is not guided to sign in — the chat error card carries that, in context,
  // only when they actually try to use the agent. A persistent banner nagged
  // every surface (including ones that never start a session) for a state the
  // dashboard cannot even keep current.
  if (status.initial_setup_complete && !ltsLocked) {
    return app()
  }
  if (prerequisite.setup_allowed === false) {
    return unlessRelocked(<OwnerSetupRequired retrying={retrying} onRetry={retryStatus} kasBundle={noKiroCli} />)
  }
  // A first-run install whose probe genuinely could not verify the CLI (not the
  // sandbox/timeout/acp branches above, which have their own screens): the
  // backend's last-resort backstop degrades an exception to a 200 not-ready
  // body rather than a 500, so `prerequisite` IS resolved and the earlier
  // `!prerequisite` branch never sees it. Without this the "Setup Check
  // Unavailable" screen had no diagnostic at all (the desktop symptom this
  // covers) — `probe_error`/`probe_status` name the failing probe verbatim.
  // A kiro-cli probe failure says nothing about Crew's own engine, which the
  // Kiro Agent card below covers.
  // In an LTS build only a failed status read stops here: the sandbox and spec
  // facts the screens below read are then unknown.
  if (status.probe_error && (!kiroCliUnused || status.status_check_failed === true)) {
    const withStatus = typeof status.probe_status === 'number'
      ? `${status.probe_error} (exit ${status.probe_status})`
      : status.probe_error
    return unlessRelocked(
      <SetupStatusError
        message={withStatus}
        retrying={retrying}
        onRetry={retryStatus}
        allowRemoteSetup={!ltsLocked}
        noKiroCli={noKiroCli}
      />
    )
  }
  // The CLI is present and executable, but verification runs it INSIDE the
  // sandbox, so a host that cannot build one fails verification. Telling that
  // user to go get Kiro CLI is false on a host whose CLI is installed and signed
  // in, and Kiro's setup page cannot help them. Placed after
  // `initial_setup_complete` deliberately: an established install is not
  // hijacked by a full-screen gate (the chat error card carries it in context,
  // and since the probe names the failing step that message is specific) —
  // this branch only replaces the first-run screen that would otherwise lie.
  // Also on Crew's own engine: this screen names no Kiro CLI step, and it
  // carries the host's own sandbox diagnosis; a spec fault is repaired after.
  if (status.sandbox_unavailable) {
    return unlessRelocked(
      <SandboxUnavailable
        failureKind={status.sandbox_failure_kind}
        detail={status.sandbox_detail}
        remedy={status.sandbox_remedy}
        retrying={retrying}
        onRetry={retryStatus}
        allowRemoteSetup={!ltsLocked}
        workloadPod={workloadPodNoSandbox(status, configuredBackend)}
      />
    )
  }

  if (kasBundle) return kasSetup()
  // An LTS build with another harness configured: that harness's own reason
  // and install command, never the Get Kiro CLI card.
  if (noKiroCli) {
    const name = acpBackendName({ id: configuredBackend ?? ACP_BACKEND_KAS })
    return unlessRelocked(
      <SetupShell asideBody="">
        <>
          <h1 className="mb-7 text-3xl font-bold tracking-tight text-text-strong">
            {i18nT('components.kiroPrerequisiteGate.set_up_kiro_agent', { name })}
          </h1>
          {configError}
          <OtherCodingAgents
            status={status}
            configured={configuredBackend ?? ACP_BACKEND_KAS}
            backends={backendsQuery.data?.backends ?? []}
            loading={backendsQuery.isPending && backendsQuery.fetchStatus !== 'idle'}
            failed={backendsQuery.isError}
            onRetryBackends={() => { void backendsQuery.refetch() }}
            kiroCliFallback={false}
          />
          {!ltsLocked && <RemoteCrewSetupSkip />}
        </>
      </SetupShell>,
    )
  }

  return unlessRelocked(
    <SetupShell>
        <>
          <div className="mb-7">
            <div className="mb-3 flex items-center gap-2 text-[12px] font-semibold tracking-[0.14em] text-accent">
              <span className="uppercase">{i18nT('components.kiroPrerequisiteGate.setup')}</span>
              <ArrowRight className="lucide-inline" />
              {platform ? (
                <span>{platform} {i18nT('components.kiroPrerequisiteGate.gateway')}</span>
              ) : (
                <span>{i18nT('components.kiroPrerequisiteGate.gateway_host')}</span>
              )}
            </div>
            <h1 className="text-3xl font-bold tracking-tight text-text-strong">{i18nT('components.kiroPrerequisiteGate.set_up_kiro')}</h1>
            <p className="mt-2 max-w-xl text-sm leading-relaxed text-muted">
              {/* One sentence in one key, so each language orders the host
                  phrase where its grammar puts it. Two keys rather than an
                  empty {{platform}}: "the  gateway host" leaves a double space
                  in English and a dangling particle elsewhere. */}
              {platform ? (
                <Trans
                  i18nKey="components.kiroPrerequisiteGate.setup_intro"
                  values={{ platform }}
                  components={[<strong key="host" className="font-semibold text-text" />]}
                />
              ) : (
                <Trans
                  i18nKey="components.kiroPrerequisiteGate.setup_intro_unknown_platform"
                  components={[<strong key="host" className="font-semibold text-text" />]}
                />
              )}
            </p>
          </div>

          {configQuery.isError && (
            <>
              {/* No hand-off: OtherCodingAgents below holds the unsaved radio
                  choice in picked until Use is pressed; navigating would lose it.
                  Retry here without discarding that agent selection. */}
              <ErrorNotice
                className="mb-5"
                message={i18nT('components.kiroPrerequisiteGate.could_not_check_coding_agent')}
                testId="kiro-gate-config-error"
                footer={
                  <Btn type="button" disabled={configQuery.isFetching} onClick={() => void configQuery.refetch()}>
                    {i18nT('components.kiroPrerequisiteGate.try_again')}
                  </Btn>
                }
              />
            </>
          )}

          <Card className="border-accent/60 shadow-[0_10px_35px_var(--accent-glow)]">
            <h2 className="flex items-center gap-2 text-base font-semibold text-text-strong">
              <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-accent-subtle text-accent">
                <Package className="lucide-inline" />
              </span>
              {i18nT('components.kiroPrerequisiteGate.get_kiro_cli')}
            </h2>
            {/* The card's first line is the state, in both states: "isn't
                installed yet" or "is installed, finish signing in". It sits
                here, not in a footer below the other agents section, where it
                would read as an afterthought. The card carries no step badge:
                an agent chosen under "Use other coding agents" finishes setup
                without Kiro CLI, so a "Required" tag here would be false. */}
            <p className="mt-2 text-sm leading-relaxed text-muted">
              {status.installed
                ? i18nT('components.kiroPrerequisiteGate.kiro_cli_is_installed_finish_signing_in_to_conti')
                : i18nT('components.kiroPrerequisiteGate.kiro_cli_is_not_installed_yet')}
            </p>
            {/* The one-line installer is SHOWN, never run: Kiro Crew does not
                install Kiro CLI. The setup page stays as the route for every
                other install form (RPM, AppImage, musl) and stays correct as
                those change. */}
            {!status.installed && (
              <div className="mt-4">
                <KiroInstallCommands platform={platform} unzipMissing={status.unzip_missing === true} />
                <a
                  className="mt-3 inline-flex items-center gap-1.5 text-[13px] font-medium text-accent hover:underline focus-ring"
                  href={status.docs_url}
                  target="_blank"
                  rel="noopener noreferrer"
                >
                  {i18nT('components.kiroPrerequisiteGate.open_kiro_cli_setup')}
                  <ExternalLink className="lucide-inline" />
                </a>
                <p className="mt-3 text-[13px] leading-relaxed text-muted" aria-live="polite">
                  {i18nT('components.kiroPrerequisiteGate.this_page_detects_kiro_cli_automatically')}
                </p>
              </div>
            )}
            {/* Keep main's bundled-CLI command rendering when sign-in moves into
                this card, including its shared path and copy controls. */}
            {status.installed && !status.authenticated && <SignInCommands status={status} />}
            {/* The card owns its Check again, the way each other agent's panel
                owns its own: the action sits with the thing it re-checks, not
                in a page footer that read as Kiro-only once other agents were
                on screen. Its label names Kiro CLI because a second, identical
                "Check again" can be open in an agent's panel below, and two
                same-labelled buttons that check different things invite the
                wrong press. The agent panel's is scoped by the row it sits in. */}
            <div className="mt-4 flex items-center gap-2">
              <KiroCliCheckAgain installed={status.installed} busy={statusQuery.isFetching} onClick={retryStatus} />
            </div>
          </Card>

          {/* Choosing another agent writes config, which a closed LTS
              login gate refuses; the Kiro card above is the only way through. */}
          {!ltsLocked && (
          <OtherCodingAgents
            status={status}
            configured={configuredBackend ?? KIRO_BACKEND}
            backends={backendsQuery.data?.backends ?? []}
            loading={backendsQuery.isPending && backendsQuery.fetchStatus !== 'idle'}
            failed={backendsQuery.isError}
            onRetryBackends={() => { void backendsQuery.refetch() }}
          />
          )}
          {/* A desktop user who will only use crews on other machines needs no
              agent here. The closed LTS login gate keeps its one way
              through, as for the other agents above. */}
          {!ltsLocked && <RemoteCrewSetupSkip />}
        </>
    </SetupShell>
  )
}
