/**
 * Settings -> Remote Crew -> Add Crew -> Set up a new Crew: the two cards of the
 * built-in EC2 launcher, the AWS prerequisites checklist (with the account inputs
 * it probes) and the launch form. Presentational only: `RemoteCrewPanel.tsx`
 * owns every form value and callback (the launch form reads only the connection
 * flag itself), so the form keeps its state while the Add Crew modal closes and
 * reopens.
 */
import type { UseQueryResult } from '@tanstack/react-query'
import { Trans } from 'react-i18next'
import { AlertTriangle, CheckCircle, ChevronDown, ExternalLink, RefreshCw, Rocket } from 'lucide-react'
import { ApiError, type CloudIdentity, type CloudPreflight } from '../../api/client'
import { Card, Btn } from '../../components/ui'
import { useConnected, useGatewayConnecting } from '../../hooks/useConnected'
import { offlineProps } from '../../utils/offline'
import ErrorNotice from '../../components/ErrorNotice'
import InfoTip from '../../components/InfoTip'
import { ssoStartUrlRefusalText } from '../../components/ssoStartUrlRefusal'
import { ContainerHostProfile } from '../../components/agentHarness/ContainerHostProfile'
import { CopyCommand } from '../../components/agentHarness/CopyCommand'
import { parseErrorCode, parseErrorField, reportForError, type ErrorReport } from '../../utils/errorReport'
import { i18nT } from '../../i18n/t'
import {
  awsCliRefusalCopy, awsCliRefusalReport, awsCredentialCauseCopy, credentialHelperMissingSentence, envCredentialsSentence, pluginLeftOffSentence, pluginMissingSteps, pluginRefusalCopy, pluginRefusalReport,
} from './remoteCrewPluginRefusal'
import { PRICE_REGION, PRICING_CALCULATOR_URL, SIZE_TIERS, X86_TIERS, type LauncherPolicy, type SizeTier } from './remoteCrewPanelModel'
import { CopyPolicyAction, PrereqRow, SizeCard, type CopyAnswer } from './RemoteCrewPanelLaunch'
import { CustomInstanceTypePicker } from './RemoteCrewPanelCustomType'

/** The copy button pressed: a checklist row's, or the card's of the launch with that id. */
export type CopyTarget = 'command' | 'policy' | `launch:${string}`
export type CopyAnswers = Partial<Record<CopyTarget, CopyAnswer>>

/** The AWS prerequisites card: profile and Region inputs, then the checklist they produce. */
export function PrereqCard({
  profile, setProfile, region, setRegion, regionOk, runCheck, checkedProfile, checkedRegion, checkStale,
  preflightQuery, errMsg, copyPolicy, copyCommand, copies,
}: {
  profile: string
  setProfile: (v: string) => void
  region: string
  setRegion: (v: string) => void
  regionOk: boolean
  runCheck: () => void
  checkedProfile: string
  checkedRegion: string
  checkStale: boolean
  preflightQuery: UseQueryResult<CloudPreflight>
  errMsg: (e: unknown, fallback: string) => string
  copyPolicy: (policy: LauncherPolicy) => void
  copyCommand: (command: string) => Promise<void>
  copies: CopyAnswers
}) {
  const preflight = preflightQuery.data
  // The gateway could not run the `aws` CLI at all: this host has no sandbox
  // for it. Keyed on the code, so the sentence is the reader's language, and the
  // no-result line below must not blame credentials nobody read.
  const preflightNoSandbox = preflightQuery.error instanceof ApiError
    && parseErrorCode(preflightQuery.error.body) === 'sandbox_unavailable'
  // Only `no_backend` means this host has no sandbox: `transient` clears on a
  // retry, and `foreign_sandbox` is an outer sandbox around a host that has one.
  const preflightSandboxKind = preflightNoSandbox && preflightQuery.error instanceof ApiError
    ? parseErrorField(preflightQuery.error.body, 'kind')
    : undefined
  // A cap the probe read as 0 is named for any kind: the ENOSPC verdict is
  // `transient`, but no moment clears a disabled cap.
  const preflightSandboxRemedy = preflightNoSandbox && preflightQuery.error instanceof ApiError
    ? parseErrorField(preflightQuery.error.body, 'remedy')
    : undefined
  // An AppArmor denial comes with its fix, spelled by the gateway for this launch
  // (an AppImage has no `kirocrew` on PATH), so the alert offers it to copy.
  const preflightFixCommand = preflightSandboxRemedy === 'apparmor_userns' && preflightQuery.error instanceof ApiError
    ? parseErrorField(preflightQuery.error.body, 'fix_command')
    : undefined
  // In a container the fix is on its host, so the alert carries the setup screen's steps.
  const preflightHostProfile = preflightSandboxRemedy === 'container_apparmor_userns'
  // Found but refused is not "not installed": the install command would put the
  // same refused file back, so the plugin row says why it was refused instead.
  const pluginRefusal = preflight ? pluginRefusalCopy(preflight) : null
  const pluginMissing = preflight ? pluginMissingSteps(preflight) : null
  const pluginLeftOff = preflight ? pluginLeftOffSentence(preflight) : null
  // The same for an `aws` CLI the gateway found and refused: the credentials row
  // says why, instead of the CLI's "not found" error and its install link.
  const cliRefusal = preflight ? awsCliRefusalCopy(preflight) : null
  // A cause the gateway named (no CLI, no such profile, a Region not enabled) leads the
  // credentials row in plain words.
  const credentialCause = preflight ? awsCredentialCauseCopy(preflight, checkedRegion) : null
  // That cause, a credential helper the CLI cannot find, or env credentials, as the
  // sentence that leads the row; '' when none applies (the CLI's text leads then).
  const credentialsSentence = !preflight || (preflight.reachable && preflight.account) || cliRefusal
    ? ''
    : credentialCause
      ? credentialCause.failure
      : preflight.credential_helper_missing
        ? credentialHelperMissingSentence(preflight.credential_helper_missing)
        : preflight.env_credentials ? envCredentialsSentence() : ''
  // Under such a sentence the CLI's own text is seldom needed: it folds behind
  // Details (#32095), and the hand-off still carries it.
  const credentialsOutput = (credentialsSentence && preflight?.detail) || undefined
  const credentialsReport: ErrorReport | undefined = credentialsOutput ? {
    id: 'remote-crew-credentials',
    at: Date.now(),
    source: 'system',
    message: credentialsSentence,
    detail: credentialsOutput,
    endpoint: '/api/cloud/preflight',
    route: window.location.pathname,
  } : undefined
  // The service calls run with the profile's credentials, so when those did not
  // resolve none of them ran: the rows say so instead of blaming a permission.
  // A call that ran and failed is an error, so it goes through `failure`.
  // The three rows share one sentence, so the hand-off names the check and what it ran against (profile "" = default).
  const serviceFailureReport = (flag: string): ErrorReport => ({
    id: `remote-crew-${flag}`,
    at: Date.now(),
    source: 'system',
    message: i18nT('pages.settings.remoteCrewPanel.service_missing'),
    detail: JSON.stringify({ [flag]: false, profile: checkedProfile, region: checkedRegion }),
    endpoint: '/api/cloud/preflight',
    route: window.location.pathname,
  })
  const serviceRow = (reachable: boolean, flag: string) => !preflight?.reachable
    ? { ok: null, detail: i18nT('pages.settings.remoteCrewPanel.service_not_checked') }
    : reachable
      ? { ok: true, detail: i18nT('pages.settings.remoteCrewPanel.service_ok') }
      : { ok: false, detail: '', failure: i18nT('pages.settings.remoteCrewPanel.service_missing'), failureReport: serviceFailureReport(flag) }
  // Copy policy JSON only on a CloudFormation call that ran and failed.
  const cloudformationRow = serviceRow(!!preflight?.cloudformation_reachable, 'cloudformation_reachable')
  // AWS prerequisites — the account inputs live HERE, above the rows they
  // produce. The check runs against this profile/region, so showing the
  // verdict first and the inputs in a later card inverted cause and effect:
  // a red "credentials expired" row gave no hint that it had probed a
  // different profile than the one the reader had in mind. These same two
  // values are also what the launch below uses.
  return (
    <Card>
      <div className="flex items-center gap-2 mb-3 text-text font-medium">
        <CheckCircle className="lucide-inline" /> {i18nT('pages.settings.remoteCrewPanel.before_you_start')}
      </div>
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 mb-3">
        <label htmlFor="cloud-profile" className="flex flex-col gap-1 text-[13px] text-muted">
          {i18nT('pages.settings.instancesPanel.aws_profile')}
          <input
            id="cloud-profile"
            aria-label={i18nT('pages.settings.instancesPanel.aws_profile')}
            className="bg-bg-elevated border border-border rounded-md px-3 py-2 text-text text-sm outline-hidden focus-ring"
            value={profile}
            onChange={e => setProfile(e.target.value)}
            onBlur={runCheck}
            placeholder={i18nT('pages.settings.instancesPanel.default_credential_chain')}
          />
        </label>
        <label htmlFor="cloud-region" className="flex flex-col gap-1 text-[13px] text-muted">
          {i18nT('pages.settings.remoteCrewPanel.region')}
          <input
            id="cloud-region"
            aria-label={i18nT('pages.settings.remoteCrewPanel.region')}
            className="bg-bg-elevated border border-border rounded-md px-3 py-2 text-text text-sm outline-hidden focus-ring aria-invalid:border-danger"
            value={region}
            onChange={e => setRegion(e.target.value)}
            onBlur={runCheck}
            placeholder={i18nT('pages.settings.remoteCrewPanel.region_placeholder')}
            required
            aria-invalid={!regionOk}
            aria-describedby={regionOk ? undefined : 'cloud-region-error'}
          />
          {!regionOk && (
            <span id="cloud-region-error" className="text-[12px] text-danger">
              {i18nT('pages.settings.remoteCrewPanel.region_required')}
            </span>
          )}
        </label>
      </div>
      <p className="mb-3 text-[12px] text-muted">
        {checkedProfile
          ? checkedRegion
            ? i18nT('pages.settings.remoteCrewPanel.checking_against', { profile: checkedProfile, region: checkedRegion })
            : i18nT('pages.settings.remoteCrewPanel.checking_against_no_region', { profile: checkedProfile })
          : checkedRegion
            ? i18nT('pages.settings.remoteCrewPanel.checking_against_default', { region: checkedRegion })
            : i18nT('pages.settings.remoteCrewPanel.checking_against_default_no_region')}
        {checkStale ? <span className="block text-warn-text">{i18nT('pages.settings.remoteCrewPanel.results_stale')}</span> : null}
      </p>
      {/* Rendered independently of `preflight`: a failed RE-check keeps the
          previous result in cache, and the rows below would otherwise paint
          that stale verdict as if the check had just passed. askAgent ON:
          the launch form on this tab keeps every entry the reader has not
          launched with (see the diagnosis notice above), so the navigation
          destroys nothing, and a preflight that cannot even run is exactly
          the credential/CLI problem the agent can look into. */}
      {preflightQuery.isError && (
        <ErrorNotice
          className="mb-2"
          message={preflightNoSandbox
            ? preflightSandboxRemedy === 'userns_cap_zero'
              ? i18nT('pages.settings.remoteCrewPanel.aws_check_userns_cap_zero')
              : preflightSandboxKind === 'transient'
                ? i18nT('pages.settings.remoteCrewPanel.aws_check_sandbox_busy')
                : preflightSandboxKind === 'foreign_sandbox'
                  ? i18nT('pages.settings.remoteCrewPanel.aws_check_outer_sandbox')
                  : preflightFixCommand
                    ? i18nT('pages.settings.remoteCrewPanel.aws_check_apparmor_userns')
                    : preflightHostProfile
                      ? i18nT('pages.settings.remoteCrewPanel.aws_check_container_apparmor_userns')
                      : i18nT('pages.settings.remoteCrewPanel.aws_check_no_sandbox')
            : errMsg(preflightQuery.error, i18nT('pages.settings.remoteCrewPanel.credentials_bad'))}
          footer={preflightFixCommand
            ? <CopyCommand><code>{preflightFixCommand}</code></CopyCommand>
            : preflightHostProfile ? <ContainerHostProfile /> : undefined}
          report={preflightNoSandbox ? reportForError(preflightQuery.error) : undefined}
          askAgent
        />
      )}
      {preflightQuery.isLoading ? (
        <ul className="m-0 p-0 list-none" aria-busy="true">
          {[
            i18nT('pages.settings.remoteCrewPanel.prereq_credentials'),
            i18nT('pages.settings.remoteCrewPanel.prereq_ec2'),
            i18nT('pages.settings.remoteCrewPanel.prereq_cloudformation'),
            i18nT('pages.settings.remoteCrewPanel.prereq_ssm'),
            i18nT('pages.settings.remoteCrewPanel.plugin'),
          ].map(title => (
            <PrereqRow key={title} pending ok={null} title={title} detail={i18nT('pages.settings.remoteCrewPanel.checking')} />
          ))}
        </ul>
      ) : preflight ? (
        <ul className="m-0 p-0 list-none">
          <PrereqRow
            ok={preflight.reachable && !!preflight.account}
            stale={checkStale}
            title={i18nT('pages.settings.remoteCrewPanel.prereq_credentials')}
            detail={preflight.reachable && preflight.account
              ? checkedProfile
                ? i18nT('pages.settings.remoteCrewPanel.credentials_ok', { profile: checkedProfile, account: preflight.account })
                : i18nT('pages.settings.remoteCrewPanel.credentials_ok_default', { account: preflight.account })
              : ''}
            failure={preflight.reachable && preflight.account
              ? undefined
              : cliRefusal
                ? cliRefusal.failure
                : credentialsSentence || preflight.detail || i18nT('pages.settings.remoteCrewPanel.credentials_bad')}
            failureDetail={cliRefusal?.failureDetail}
            failureOutput={credentialsOutput}
            failureReport={cliRefusal ? awsCliRefusalReport(preflight, cliRefusal) : credentialsReport}
            steps={cliRefusal?.steps ?? credentialCause?.steps}
            onRecheck={runCheck}
            rechecking={preflightQuery.isFetching}
          />
          <PrereqRow {...serviceRow(preflight.ec2_reachable, 'ec2_reachable')} stale={checkStale} title={i18nT('pages.settings.remoteCrewPanel.prereq_ec2')} />
          <PrereqRow {...cloudformationRow} stale={checkStale} title={i18nT('pages.settings.remoteCrewPanel.prereq_cloudformation')} extraAction={cloudformationRow.ok !== false ? undefined : <CopyPolicyAction answer={copies.policy} onCopy={copyPolicy} region={checkedRegion} />} error={copies.policy?.error} />
          <PrereqRow {...serviceRow(preflight.ssm_reachable, 'ssm_reachable')} stale={checkStale} title={i18nT('pages.settings.remoteCrewPanel.prereq_ssm')} />
          <PrereqRow
            ok={preflight.session_manager_plugin}
            stale={checkStale}
            attention={pluginLeftOff !== null}
            title={i18nT('pages.settings.remoteCrewPanel.plugin')}
            detail={preflight.session_manager_plugin
              ? pluginLeftOff ?? i18nT('pages.settings.remoteCrewPanel.plugin_ok')
              : i18nT('pages.settings.remoteCrewPanel.plugin_missing')}
            failure={pluginRefusal?.failure}
            failureDetail={pluginRefusal?.failureDetail}
            failureReport={pluginRefusal ? pluginRefusalReport(preflight, pluginRefusal) : undefined}
            steps={pluginRefusal?.steps ?? pluginMissing ?? undefined}
            commandNote={pluginRefusal?.commandNote}
            command={preflight.session_manager_plugin ? undefined : (preflight.session_manager_plugin_command || undefined)}
            onCopyCommand={
              preflight.session_manager_plugin || !preflight.session_manager_plugin_command
                ? undefined
                : () => { void copyCommand(preflight.session_manager_plugin_command as string) }
            }
            copied={copies.command?.copied}
            error={copies.command?.error}
            onRecheck={preflight.session_manager_plugin ? undefined : runCheck}
            rechecking={preflightQuery.isFetching}
          />
        </ul>
      ) : (
        <div className="text-[13px] text-muted py-1">
          {/* The failure itself renders above, independent of this branch;
              this is the no-result state with its Re-check. A check that
              failed to run read no credentials, so it must not blame them. */}
          {preflightQuery.isError
            ? i18nT('pages.settings.remoteCrewPanel.check_not_run')
            : i18nT('pages.settings.remoteCrewPanel.credentials_bad')}
          <div className="mt-2"><Btn onClick={runCheck} disabled={preflightQuery.isFetching}><RefreshCw className={`lucide-inline${preflightQuery.isFetching ? ' animate-spin' : ''}`} /> {preflightQuery.isFetching ? i18nT('pages.settings.remoteCrewPanel.checking') : i18nT('pages.settings.remoteCrewPanel.re_check')}</Btn></div>
        </div>
      )}
      <p className="mt-3 text-[12px] text-muted flex items-start gap-1.5">
        <CheckCircle size={13} className="mt-0.5 shrink-0 text-ok" /> {i18nT('pages.settings.remoteCrewPanel.profile_name_only')}
      </p>
    </Card>
  )
}

const SUBNET_ERROR_ID = 'remote-crew-subnet-error'
const SUBNET_INPUT_ID = 'remote-crew-subnet'
const IDENTITY_REGION_INPUT_ID = 'remote-crew-identity-region'
const IDENTITY_START_URL_ERROR_ID = 'remote-crew-identity-start-url-error'

/** The backend start-URL rule (login_target.normalize_start_url's `reason`) a
 *  typed URL breaks, or 'empty' while the field holds nothing. */
export type StartUrlProblem = 'empty' | 'characters' | 'not_https' | 'credentials' | 'port' | 'not_a_url'

/** Why the server suggests no Kiro identity for the crew. */
export type IdentityUnknownCause = 'no_answer' | 'no_portal' | 'work_account'

/** The launch form: size (a tier or a custom instance type), subnet, the Kiro identity the
 *  crew signs in as, billing note and Launch. */
export function LaunchFormCard({
  profile, region, customType, customTypeOffered, setCustomType, sizeKey, setSizeKey, showMoreSizes, setShowMoreSizes, subnetId, setSubnetId, subnetErr,
  identityQuery, identityChosen, identityUnknownCause, identityRadioShown, identityMode,
  identityStartUrl, identityStartUrlProblem, identityRegion, identityRegionOk, onIdentity,
  launchBuiltin, launchReady, alreadyLaunched, launching, setupRunning, launchFailed,
  launchFailedNothingCreated, launchFailedCrewListed, launchCancelled, identityResolving, identityUnknown,
  identityOk, regionOk, blockingOk, blockingCheck, signinOnLaunch, setSigninOnLaunch,
}: {
  profile: string
  region: string
  /** A custom EC2 instance type that replaces the tier; '' = the tier. */
  customType: string
  /** False on a lane the gateway refuses `instance_type` for: no picker. */
  customTypeOffered: boolean
  setCustomType: (v: string) => void
  sizeKey: SizeTier['key']
  setSizeKey: (k: SizeTier['key']) => void
  showMoreSizes: boolean
  setShowMoreSizes: (f: (v: boolean) => boolean) => void
  subnetId: string
  setSubnetId: (v: string) => void
  /** A launch refused for this subnet, shown under the field. */
  subnetErr: string | null
  identityQuery: UseQueryResult<CloudIdentity>
  identityChosen: boolean
  identityUnknownCause: IdentityUnknownCause | null
  identityRadioShown: boolean
  identityMode: 'builder_id' | 'identity_center'
  identityStartUrl: string
  /** Why the start URL cannot launch, or null when it can. */
  identityStartUrlProblem: StartUrlProblem | null
  identityRegion: string
  identityRegionOk: boolean
  /** The reader's own sign-in choice: marks it chosen and sets the field. */
  onIdentity: (patch: { mode?: 'builder_id' | 'identity_center'; startUrl?: string; region?: string }) => void
  launchBuiltin: () => void
  launchReady: boolean
  alreadyLaunched: boolean
  launching: boolean
  setupRunning: boolean
  launchFailed: boolean
  launchFailedNothingCreated: boolean
  launchFailedCrewListed: boolean
  /** The launch these settings went out with was cancelled. */
  launchCancelled: boolean
  identityResolving: boolean
  identityUnknown: boolean
  identityOk: boolean
  regionOk: boolean
  blockingOk: boolean
  blockingCheck: string | undefined
  /** Sign in to Kiro on the new crew (default on). Off sends `skip_signin`. */
  signinOnLaunch: boolean
  setSigninOnLaunch: (on: boolean) => void
}) {
  // Launch form — profile/region are set in the prerequisites card above,
  // which is the same account this launches into.
  // A tier and a custom type are one choice: picking either clears the other.
  const pickTier = (k: SizeTier['key']) => { setCustomType(''); setSizeKey(k) }
  // '' for an empty field, which the Launch hint already names.
  const startUrlRefusal = ssoStartUrlRefusalText(identityStartUrlProblem)
  // Launching writes to the gateway, so both launch buttons are refused while
  // the dashboard is offline. The form's own choices stay live.
  const online = useConnected()
  const connecting = useGatewayConnecting()
  return (
    <Card>
      <div className="text-text font-medium mb-3">{i18nT('pages.settings.remoteCrewPanel.new_cloud_crew')}</div>

      <div>
        <div className="text-[13px] text-muted mb-2">{i18nT('pages.settings.remoteCrewPanel.size')}</div>
        <p className="text-[12px] text-muted mb-2">{i18nT('pages.settings.remoteCrewPanel.stopped_billing_note')}</p>
        {region.trim() !== PRICE_REGION && (
          <p className="text-[12px] text-muted mb-2">{i18nT('pages.settings.remoteCrewPanel.price_region_note', { priceRegion: PRICE_REGION })}</p>
        )}
        <div className="space-y-2.5">
          {SIZE_TIERS.map(tier => (
            <SizeCard key={tier.key} tier={tier} on={customType === '' && sizeKey === tier.key} onPick={pickTier} />
          ))}
        </div>

        <button
          type="button"
          onClick={() => setShowMoreSizes(v => !v)}
          aria-expanded={showMoreSizes}
          className="mt-2.5 w-full flex items-center gap-2 text-[12px] text-muted px-3 py-2 rounded-md border border-dashed border-border-strong hover:text-text"
        >
          <ChevronDown size={14} aria-hidden="true" className={`transition-transform ${showMoreSizes ? 'rotate-180' : ''}`} /> {i18nT('pages.settings.remoteCrewPanel.more_sizes')}
        </button>
        {showMoreSizes && (
          <>
            <p className="mt-2 text-[12px] text-muted">{i18nT('pages.settings.remoteCrewPanel.more_sizes_hint')}</p>
            <div className="mt-2 space-y-2.5">
              {X86_TIERS.map(tier => (
                <SizeCard key={tier.key} tier={tier} on={customType === '' && sizeKey === tier.key} onPick={pickTier} />
              ))}
            </div>
          </>
        )}
        {customTypeOffered && (
          <CustomInstanceTypePicker profile={profile} region={region} value={customType} onPick={setCustomType} />
        )}
      </div>

      {/* A div, not a <label>: the tip's button must not sit inside the label. */}
      <div className="mt-4 block text-[13px] text-muted">
        <span className="inline-flex items-center gap-1.5">
          <label htmlFor={SUBNET_INPUT_ID}>{i18nT('pages.settings.remoteCrewPanel.subnet')}</label>
          <InfoTip text={i18nT('pages.settings.remoteCrewPanel.subnet_hint')} placement="top" />
        </span>
        <input
          id={SUBNET_INPUT_ID}
          type="text"
          value={subnetId}
          aria-label={i18nT('pages.settings.remoteCrewPanel.subnet')}
          aria-invalid={subnetErr ? true : undefined}
          aria-describedby={subnetErr ? SUBNET_ERROR_ID : undefined}
          onChange={e => setSubnetId(e.target.value)}
          placeholder="subnet-0123456789abcdef0"
          spellCheck={false}
          className="mt-1 w-full px-2 py-1.5 text-[13px] font-mono bg-bg border border-border rounded text-text outline-hidden focus-visible:border-accent"
        />
      </div>
      {/* askAgent ON: the unlaunched subnet draft lives in the store and survives the hand-off.
          The row wraps so the hand-off takes the line under the message in the narrow modal. */}
      {subnetErr && <ErrorNotice id={SUBNET_ERROR_ID} variant="inline" className="mt-1 flex-wrap" messageClassName="grow basis-[calc(100%-2rem)]" message={subnetErr} askAgent />}

      <div className="mt-4">
        <div className="text-[13px] text-muted mb-2">{i18nT('pages.settings.remoteCrewPanel.identity')}</div>
        {/* Default on: a Kiro crew needs it. Off for a crew on another agent
            harness, which works without a Kiro sign-in. */}
        <label className="flex items-start gap-2 text-[13px] text-text cursor-pointer mb-2">
          <input
            type="checkbox"
            className="mt-0.5"
            checked={signinOnLaunch}
            aria-label={i18nT('pages.settings.remoteCrewPanel.sign_in_on_launch')}
            onChange={e => setSigninOnLaunch(e.target.checked)}
            data-testid="launch-signin-toggle"
          />
          <span>
            {i18nT('pages.settings.remoteCrewPanel.sign_in_on_launch')}
            <span className="block text-[12px] text-muted">{i18nT('pages.settings.remoteCrewPanel.sign_in_on_launch_hint')}</span>
          </span>
        </label>
        {signinOnLaunch && (
        <>
          {identityQuery.isError ? (
            <>
              {/* askAgent ON: the launch form keeps every entry the reader has
                  not launched with (crewForms.launch), so the hand-off
                  loses nothing, and a sign-in the gateway could not read is one
                  the agent can look into. The failure is non-blocking: the user
                  can still pick and type the target below. Once they have
                  picked, the notice says the selected option is theirs rather
                  than asking them to choose. */}
              <ErrorNotice
                variant="inline"
                className="mb-2"
                message={i18nT(identityChosen
                  ? 'pages.settings.remoteCrewPanel.identity_unknown_chosen'
                  : 'pages.settings.remoteCrewPanel.identity_lookup_failed')}
                askAgent
              />
            </>
          ) : identityUnknownCause !== null && !(identityChosen && identityUnknownCause === 'work_account') ? (
            <>
              {/* askAgent ON, as above. The server suggests nothing, so no radio
                  is checked until the user picks, and Launch waits for that pick.
                  The notice names the cause the server reported: whoami did not
                  answer, or an Identity Center sign-in was read without its
                  portal address; after a pick it says the choice is theirs. A
                  Work account was read, so after a pick nothing is left to say.
                  `partial`, not red: the form still works, only the preselect
                  is missing. A signed-out kiro-cli no longer lands here. */}
              <ErrorNotice
                variant="inline"
                impact="partial"
                className="mb-2"
                message={i18nT(
                  identityChosen
                    ? 'pages.settings.remoteCrewPanel.identity_unknown_chosen'
                    : identityUnknownCause === 'work_account'
                      ? 'pages.settings.remoteCrewPanel.identity_work_account'
                      : identityUnknownCause === 'no_portal'
                        ? 'pages.settings.remoteCrewPanel.identity_unknown_no_portal'
                        : 'pages.settings.remoteCrewPanel.identity_unknown_no_answer',
                )}
                askAgent
              />
            </>
          ) : null}
          <div className="space-y-2">
            <label className="flex items-start gap-2 text-[13px] text-text cursor-pointer">
              <input
                type="radio"
                name="kiro-identity"
                className="mt-0.5"
                checked={identityRadioShown && identityMode === 'builder_id'}
                aria-label={i18nT('pages.settings.remoteCrewPanel.identity_builder_id')}
                onChange={() => { onIdentity({ mode: 'builder_id' }) }}
                // Re-selecting the already-checked default fires no change
                // event, but it IS the user's explicit choice, and that
                // choice ends the wait for the inherited identity.
                onClick={() => { onIdentity({ mode: 'builder_id' }) }}
              />
              <span>
                {i18nT('pages.settings.remoteCrewPanel.identity_builder_id')}
                <span className="block text-[12px] text-muted">{i18nT('pages.settings.remoteCrewPanel.identity_builder_id_hint')}</span>
              </span>
            </label>
            <label className="flex items-start gap-2 text-[13px] text-text cursor-pointer">
              <input
                type="radio"
                name="kiro-identity"
                className="mt-0.5"
                checked={identityRadioShown && identityMode === 'identity_center'}
                aria-label={i18nT('pages.settings.remoteCrewPanel.identity_center')}
                onChange={() => { onIdentity({ mode: 'identity_center' }) }}
              />
              <span>
                {i18nT('pages.settings.remoteCrewPanel.identity_center')}
                <span className="block text-[12px] text-muted">
                  {identityQuery.data?.discovery !== 'unknown' && identityQuery.data?.identity?.account_type === 'IamIdentityCenter'
                    ? i18nT('pages.settings.remoteCrewPanel.identity_center_inherited')
                    : i18nT('pages.settings.remoteCrewPanel.identity_center_hint')}
                </span>
              </span>
            </label>
            {identityMode === 'identity_center' && (
              <div className="ml-6 space-y-2">
                <label className="block text-[12px] text-muted">
                  {i18nT('pages.settings.remoteCrewPanel.identity_start_url')}
                  <input
                    type="url"
                    value={identityStartUrl}
                    aria-label={i18nT('pages.settings.remoteCrewPanel.identity_start_url')}
                    onChange={e => { onIdentity({ startUrl: e.target.value }) }}
                    placeholder="https://example.awsapps.com/start"
                    spellCheck={false}
                    aria-invalid={startUrlRefusal !== ''}
                    aria-describedby={startUrlRefusal ? IDENTITY_START_URL_ERROR_ID : undefined}
                    className="mt-1 w-full px-2 py-1.5 text-[13px] font-mono bg-bg border border-border rounded text-text outline-hidden focus-visible:border-accent aria-invalid:border-danger"
                  />
                  {/* A typing-time validation hint, not a failed action: a plain line, no alert (AUTOSDE errors-use-error-notice). */}
                  {startUrlRefusal && (
                    <span id={IDENTITY_START_URL_ERROR_ID} className="block mt-1 text-danger">
                      {startUrlRefusal}
                    </span>
                  )}
                </label>
                <div className="block text-[12px] text-muted">
                  <span className="inline-flex items-center gap-1.5">
                    <label htmlFor={IDENTITY_REGION_INPUT_ID}>{i18nT('pages.settings.remoteCrewPanel.identity_region')}</label>
                    <InfoTip text={i18nT('pages.settings.remoteCrewPanel.identity_region_hint')} placement="top" />
                  </span>
                  <input
                    id={IDENTITY_REGION_INPUT_ID}
                    type="text"
                    value={identityRegion}
                    aria-label={i18nT('pages.settings.remoteCrewPanel.identity_region')}
                    onChange={e => { onIdentity({ region: e.target.value }) }}
                    placeholder={i18nT('pages.settings.remoteCrewPanel.region_placeholder')}
                    spellCheck={false}
                    required
                    aria-invalid={!identityRegionOk}
                    aria-describedby={identityRegionOk ? undefined : 'identity-region-error'}
                    className="mt-1 w-full px-2 py-1.5 text-[13px] font-mono bg-bg border border-border rounded text-text outline-hidden focus-visible:border-accent aria-invalid:border-danger"
                  />
                  {!identityRegionOk && (
                    <span id="identity-region-error" className="block mt-1 text-danger">
                      {i18nT('pages.settings.remoteCrewPanel.region_required')}
                    </span>
                  )}
                </div>
              </div>
            )}
          </div>
        </>
        )}
      </div>

      <div className="mt-4 flex items-start gap-2 rounded-md border border-border bg-bg-elevated px-3 py-2.5">
        <AlertTriangle size={15} className="mt-0.5 shrink-0 text-warn" />
        <div className="text-[12px] text-text">
          <Trans i18nKey="pages.settings.remoteCrewPanel.billing_pricing_calculator" components={{ link: (
            <a className="text-accent font-medium hover:underline inline-flex items-center gap-1" href={PRICING_CALCULATOR_URL} target="_blank" rel="noreferrer">
              {i18nT('pages.settings.remoteCrewPanel.pricing_calculator')} <ExternalLink size={12} />
            </a>
          ) }} />
        </div>
      </div>

      <div className="mt-4 flex items-center gap-3 flex-wrap">
        <Btn primary onClick={launchBuiltin} disabled={!launchReady || alreadyLaunched || !online}
          {...offlineProps(online, i18nT('utils.offline.manage_crews'), i18nT('pages.settings.remoteCrewPanel.launch'), connecting)}>
          <Rocket className="lucide-inline" /> {launching ? i18nT('pages.settings.remoteCrewPanel.launching') : i18nT('pages.settings.remoteCrewPanel.launch')}
        </Btn>
        {/* After a launch, Launch stays off for the same settings; this is
            the explicit way to start a second crew with them. It sends the
            launch itself, as its label says. */}
        {alreadyLaunched && !launching && !setupRunning && (
          <Btn onClick={launchBuiltin} disabled={!launchReady || !online}
            {...offlineProps(online, i18nT('utils.offline.manage_crews'), i18nT('pages.settings.remoteCrewPanel.launch_another'))}>
            {i18nT('pages.settings.remoteCrewPanel.launch_another')}
          </Btn>
        )}
        {launchFailed && !launching ? (
          /* No hand-off: the subnet and sign-in choice this retry will send
             live only in this form's state (the store copy was dropped when
             the gateway accepted the launch), so navigating away loses them. */
          <ErrorNotice
            variant="inline"
            message={launchFailedNothingCreated
              ? i18nT('pages.settings.remoteCrewPanel.launch_failed_retry')
              : launchFailedCrewListed
                ? i18nT('pages.settings.remoteCrewPanel.launch_failed_crew_listed')
                : i18nT('pages.settings.remoteCrewPanel.launch_failed_check_crews')}
          />
        ) : (
        <span className="text-[12px] text-muted">
          {setupRunning && !launching
            ? i18nT('pages.settings.remoteCrewPanel.launch_wait_for_setup')
            : launchCancelled && !launching
            ? i18nT('pages.settings.remoteCrewPanel.launch_cancelled_same_settings')
            : alreadyLaunched && !launching
            ? i18nT('pages.settings.remoteCrewPanel.launched_same_settings')
            : signinOnLaunch && identityResolving
            ? identityUnknown
              ? i18nT('pages.settings.remoteCrewPanel.identity_choose')
              : i18nT('pages.settings.remoteCrewPanel.identity_resolving')
            : signinOnLaunch && !identityOk
              ? identityMode === 'identity_center' && startUrlRefusal
                ? startUrlRefusal
                : i18nT('pages.settings.remoteCrewPanel.identity_incomplete')
              : !regionOk
                ? i18nT('pages.settings.remoteCrewPanel.region_required')
                : blockingOk
                  ? i18nT('pages.settings.remoteCrewPanel.ready_in_6')
                  : blockingCheck
                    ? i18nT('pages.settings.remoteCrewPanel.finish_prereq_named', { check: blockingCheck })
                    : i18nT('pages.settings.remoteCrewPanel.finish_prereqs')}
        </span>
        )}
      </div>
    </Card>
  )
}
