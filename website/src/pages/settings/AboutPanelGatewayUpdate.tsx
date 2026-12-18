/**
 * The About panel's Updates card for a gateway install (no Electron shell) and the
 * state behind it: the check, apply, restart and channel-switch state
 * (`useAboutPanelGatewayUpdate`), the card body that offers the update or the check
 * (`AboutPanelGatewayUpdates`), and the apply confirm (`AboutPanelUpdateConfirm`). The
 * controls it places come from `AboutPanelUpdateFlow.tsx`; `AboutPanel.tsx` derives the
 * verdicts it shares with the hero card and passes them in.
 */
import { useEffect, useRef, useState } from 'react'
import { useMutation, type QueryClient } from '@tanstack/react-query'
import { RefreshCw, CheckCircle2, GitBranch, ArrowUp, Package, X, Copy } from 'lucide-react'
import { Btn } from '../../components/ui'
import InfoTip from '../../components/InfoTip'
import MarkdownRenderer from '../../components/MarkdownRenderer'
import { api, ApiError } from '../../api/client'
import { adoptCheckedAutoUpdate, configReads } from '../../hooks/useGatewayAutoUpdate'
import ErrorNotice from '../../components/ErrorNotice'
import { dirtyWorktreeChanged } from '../../utils/dirtyWorktree'
import { CopyCommand } from '../../components/agentHarness/CopyCommand'
import { i18nT } from '../../i18n/t'
import { WorkConfirmDeclined } from '../../utils/workInFlight'
import { useAppSelector, useAppStore } from '../../store'
import { selectUpdateInstalling } from '../../components/UpdatePill'
import { containerImageUpdateDue } from '../../utils/releaseVersion'
import { InAppUpdateFlow, RestartGatewayButton, copyCommand, useInstalledAndWaiting } from './AboutPanelUpdateFlow'
import { AboutPanelUpdateChanges } from './AboutPanelUpdateChanges'
import { useDialogFocusTrap } from '../../hooks/useDialogFocusTrap'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../../hooks/useEscapeLayer'
import { escapeFromAnotherDialog } from '../../components/chat-input/escapeOwners'
import { useRestartRefusal } from '../../hooks/useRestartRefusal'
import { reportForError, type ErrorReport } from '../../utils/errorReport'

// The confirm's own Escape layer owns its Escape (it refuses while an apply or
// restart is in flight), so the trap is wired with Escape off and a stable
// no-op in its place.
const NO_ESCAPE = () => {}

/**
 * Why the GATEWAY update check produced no verdict.
 *
 * Distinct from `updateErrorText` in AboutPanel.tsx, which speaks for the Electron updater's
 * download/install lifecycle. These codes come from `/api/update/check` and mean
 * "the comparison did not happen" — never "you are up to date".
 *
 * An unrecognised code deliberately falls back to the generic reason instead of
 * being dropped: a newer gateway paired with an older bundle must still say the
 * check failed rather than silently render the success line.
 */
const GATEWAY_CHECK_ERROR_KEYS: Record<string, string> = {
  feed_unreachable: 'pages.settings.aboutPanel.update_check_error_feed_unreachable',
  feed_malformed: 'pages.settings.aboutPanel.update_check_error_feed_malformed',
  git_fetch_failed: 'pages.settings.aboutPanel.update_check_error_git_fetch_failed',
  git_read_failed: 'pages.settings.aboutPanel.update_check_error_git_read_failed',
  version_unparseable: 'pages.settings.aboutPanel.update_check_error_version_unparseable',
  // Not failures: this gateway is not the update surface for the install it is
  // running inside. A desktop bundle embeds this same backend, so it reaches this
  // code and must defer to the Electron updater; a container is replaced by
  // pulling a new image; Windows refuses a security policy's update commands.
  managed_by_app: 'pages.settings.aboutPanel.update_check_managed_by_app',
  managed_by_image: 'pages.settings.aboutPanel.update_check_managed_by_image',
  commands_unsupported: 'pages.settings.aboutPanel.update_check_commands_unsupported',
}

function gwCheckErrorText(code: string): string {
  const key = GATEWAY_CHECK_ERROR_KEYS[code]
  return i18nT(key || 'pages.settings.aboutPanel.update_check_error_unknown')
}

/**
 * The gateway update flow's state: the last check's verdict, the apply and restart
 * requests, the channel switch and the manual-update command box's copy flags.
 * `AboutPanel` calls it once per render, ahead of the verdicts it derives from this
 * state for the hero card and the Updates card.
 */
/** The background check's answer, from the status frame. */
export interface BackgroundCheck {
  /** `update_last_checked_at`: when the last check finished, epoch seconds. */
  checkedAt: number | null
  /** `update_check_status`. */
  status: string | undefined
}

export function useAboutPanelGatewayUpdate(queryClient: QueryClient, background: BackgroundCheck) {
  const [gwChanges, setGwChanges] = useState('')
  const [gwTarget, setGwTarget] = useState('')
  // Display-only sibling of gwTarget, folded to the clean release version on
  // stable. Never used for raw status matching or as the installed build target.
  const [gwTargetDisplay, setGwTargetDisplay] = useState('')
  const [gwFound, setGwFound] = useState(false)
  // Commit distance from the tracked upstream, straight from the check payload.
  // Only a git checkout ever reports non-zero values; both stay 0 elsewhere.
  const [gwAhead, setGwAhead] = useState(0)
  const [gwBehind, setGwBehind] = useState(0)
  // The honesty trio, straight from /api/update/check.
  //
  // `gwChecked` is what licenses the "you're on the latest version" line. It used
  // to be enough that the request returned 200 — but for a wheel install the
  // backend's check never actually ran, so a check that did nothing reported an
  // out-of-date install as up to date. A 200 is now only a transport success;
  // `checked` is the verdict, and `gwError` names why there is none.
  const [gwChecked, setGwChecked] = useState(false)
  const [gwError, setGwError] = useState('')
  // The newest answer a check in THIS tab got (the Check button or a channel
  // switch, which re-runs the check): when it finished, on the backend's own
  // clock, and whether it failed. Null = this tab has not checked. A later
  // background check (a newer status-frame stamp) supersedes it.
  // `report` is the failed request's own report when the answer is one: it goes
  // with the answer, so a newer answer (a channel switch's check) never hands
  // the agent an older request's failure.
  const [local, setLocal] = useState<{ at: number; failed: boolean; report?: ErrorReport } | null>(null)
  // An answer with no stamp of its own (a request that failed outright, an
  // older gateway, a check superseded by a channel switch) is dated at the
  // newest stamp seen so far, this tab's previous answer included: newer than
  // every answer already known, older than any later one.
  const recordLocal = (failed: boolean, d?: { last_checked_at?: unknown }, report?: ErrorReport) => {
    const stamp = typeof d?.last_checked_at === 'number' ? d.last_checked_at : null
    setLocal(prev => ({ at: stamp ?? Math.max(prev?.at ?? 0, background.checkedAt ?? 0), failed, report }))
  }
  // Why there is no verdict when nothing FAILED: this gateway is not the update
  // surface for the install it runs inside. Separate from `gwError` because
  // rendering a deferral under "Couldn't check for updates" would be its own
  // lie — nothing broke, the update arrives through a different surface.
  const [gwUnavailableReason, setGwUnavailableReason] = useState('')
  // A container's newer release, named only when the gateway confirmed its
  // image can be pulled. Availability only: nothing here can apply it.
  const [gwImageVersion, setGwImageVersion] = useState('')
  const [gwImageNotesUrl, setGwImageNotesUrl] = useState('')
  // Null = not yet known from a check; the redux status flag AboutPanel.tsx reads carries the
  // same fact for the pre-check case.
  const [gwSelfUpdatable, setGwSelfUpdatable] = useState<boolean | null>(null)
  const [gwChannel, setGwChannel] = useState('')
  // Server-supplied reason for a refused switch; '' means 'no detail, use the generic line'.
  const [gwChannelError, setGwChannelError] = useState('')
  const [gwCommand, setGwCommand] = useState('')
  const [gwCommandCopied, setGwCommandCopied] = useState(false)
  const [gwCommandCopyFailed, setGwCommandCopyFailed] = useState(false)
  const [showConfirm, setShowConfirm] = useState(false)
  const [applyError, setApplyError] = useState('')
  // The report behind a refusal the notice words from the catalog, kept with the
  // text it belongs to: the transport filed it under the gateway's own message,
  // which `ErrorNotice` cannot find by the text it shows. Other writers of
  // `applyError` outside this hook leave it as is, and a text it does not match
  // ignores it; the restart failures below clear it.
  const [applyReport, setApplyReport] = useState<{ message: string; report?: ErrorReport } | null>(null)
  // The apply was refused because the checkout has uncommitted changes: the
  // error then carries guided copy, and a stash command renders beneath it.
  const [applyDirty, setApplyDirty] = useState(false)
  const [restarting, setRestarting] = useState(false)
  const gwCheck = useMutation({
    // Only ever run from a click, so it is the manual check.
    mutationFn: () => api.checkUpdate({ manual: true }),
    // Where the saved switch's entry stood, so a late answer cannot overwrite a newer read.
    onMutate: () => configReads(queryClient),
    onSuccess: (d, _vars, readsWhenSent) => {
      setGwChanges(d?.changes || '')
      // `latest_version` is the field the gateway actually emits; `version` is
      // read as a fallback only because it is what some older payloads carried.
      const target = d?.latest_version || d?.version
      if (target) setGwTarget(String(target))
      // Same contract as the channel-switch handler below: adopt the
      // display-only folded sibling (empty when the gateway predates it).
      setGwTargetDisplay(typeof d?.latest_version_display === 'string' ? d.latest_version_display : '')
      // Derive availability from the check response itself, not only the redux
      // status flag (which refreshes on a slower WS status push). Otherwise a
      // check that finds an update could still show "You're on the latest
      // version" until the flag catches up.
      setGwFound(d?.update_available === true)
      setGwChecked(d?.check_status === 'succeeded')
      recordLocal(typeof d?.error_code === 'string', d)
      // Adopted unconditionally (0 when absent) so one check's divergence can
      // never survive into the next check's verdict.
      setGwAhead(typeof d?.commits_ahead === 'number' ? d.commits_ahead : 0)
      setGwBehind(typeof d?.commits_behind === 'number' ? d.commits_behind : 0)
      // A DEFERRAL is not a failure: a desktop bundle reporting "the app
      // updates itself" has not malfunctioned, and its reason has its own slot.
      // Only `error_code` may render as an error.
      setGwError(typeof d?.error_code === 'string' ? d.error_code : '')
      setGwUnavailableReason(
        typeof d?.unavailable_reason === 'string' ? d.unavailable_reason : ''
      )
      setGwImageVersion(typeof d?.image_available_version === 'string' ? d.image_available_version : '')
      setGwImageNotesUrl(
        typeof d?.image_release_notes_url === 'string'
          && d.image_release_notes_url.startsWith('https://github.com/kirodotdev/KiroCrew/releases/tag/')
          ? d.image_release_notes_url
          : ''
      )
      setGwChannel(typeof d?.channel === 'string' ? d.channel : '')
      setGwCommand(
        typeof d?.remediation?.command === 'string' ? d.remediation.command : ''
      )
      setGwCommandCopied(false)
      setGwCommandCopyFailed(false)
      if (typeof d?.can_apply === 'boolean') setGwSelfUpdatable(d.can_apply)
      // The check read the saved switch too, which another tab or the CLI may
      // have changed: adopt it, unless a save or a read has moved it since.
      adoptCheckedAutoUpdate(queryClient, d, readsWhenSent)
    },
    // The request itself failed: that is now the newest answer, so an earlier
    // check's verdict and reason must not outlive it.
    onError: (e: unknown) => {
      setGwChecked(false)
      setGwFound(false)
      setGwAhead(0)
      setGwBehind(0)
      setGwError('')
      setGwUnavailableReason('')
      setGwImageVersion('')
      setGwImageNotesUrl('')
      recordLocal(true, undefined, reportForError(e))
    },
  })
  // Update ARMS the update for the next start (`POST /api/update`): nothing
  // installs and nothing restarts now. The status frame then carries
  // `update_armed_version`, which the card below renders.
  const gwApply = useMutation({
    mutationFn: () => api.applyUpdate(),
    onSuccess: () => {
      setApplyError('')
      setApplyDirty(false)
      setShowConfirm(false)
    },
    onError: (e: unknown) => {
      const changed = dirtyWorktreeChanged(e)
      setApplyDirty(changed !== null)
      const message = changed !== null
        ? i18nT('pages.settings.aboutPanel.update_refused_dirty_worktree', { changed })
        : e instanceof ApiError ? (e.message || i18nT('pages.settings.aboutPanel.update_failed')) : i18nT('pages.settings.aboutPanel.update_failed')
      setApplyError(message)
      setApplyReport({ message, report: reportForError(e) })
    },
  })
  // Take the armed update back: the next start applies nothing.
  const gwCancelArm = useMutation({ mutationFn: () => api.disarmUpdate() })
  // Restart WITHOUT updating: the missing half of the non-self-updatable flow.
  // After the user runs the copied installer command in a terminal, the running
  // gateway is still executing the old code and had no in-app way to reload.
  //
  // The gateway answers the restart before it restarts, so a request that fails
  // while this tab's socket is still connected means no restart is coming: it
  // is a failure like an ApiError. Only a failure after the socket dropped is
  // the restart itself. Read at failure time, not from this render's closure.
  const appStore = useAppStore()
  const restartRefusal = useRestartRefusal(detail => {
    setRestarting(false)
    setApplyReport(null)
    setApplyError(detail || i18nT('pages.settings.aboutPanel.restart_failed'))
  })
  const gwRestart = useMutation({
    mutationFn: () => api.restartGateway(),
    onMutate: () => restartRefusal.begin(),
    onSuccess: () => setRestarting(true),
    onError: (e: unknown) => {
      setApplyDirty(false)
      // The person declined the "work is running" confirmation: a quiet cancel.
      if (e instanceof WorkConfirmDeclined) return restartRefusal.end()
      if (e instanceof ApiError || appStore.getState().dashboard.connected) {
        restartRefusal.end()
        setApplyReport(null)
        setApplyError((e instanceof ApiError && e.message) || i18nT('pages.settings.aboutPanel.restart_failed'))
      } else setRestarting(true)
    },
  })
  // Gateway channel switch (stable | insider | nightly). Unlike the desktop
  // switcher this is a THREE-way control: cli.sh publishes and installs all
  // three lanes, so every one of them is a real destination for a wheel install.
  // Refuses on a git checkout or an externally managed layout (409), which is
  // why the control is only rendered when the backend reported a channel.
  const gwChannelMutation = useMutation({
    mutationFn: (next: string) => api.setUpdateChannel(next),
    onMutate: () => { setGwChannelError(''); return configReads(queryClient) },
    onError: (e: unknown) => {
      // The backend's 409s carry the only actionable detail there is ("a git
      // checkout follows its git remote", or the externally-managed guidance
      // naming the real update surface). A bare "Couldn't switch channel" leaves
      // the user with no next step, so surface the server's reason when it gave
      // one and fall back to the generic line when it did not.
      setGwChannelError(e instanceof ApiError ? (e.message || '') : '')
    },
    onSuccess: (d, _vars, readsWhenSent) => {
      // The response is the re-run check against the new channel, so adopt it
      // wholesale rather than leaving the previous lane's verdict on screen.
      //
      // These MUST stay the same field names `gwCheck.onSuccess` reads: both
      // handlers consume the same update-check contract, and when this one was
      // left on the old names a successful switch that FOUND an update wrote
      // `gwFound=false` / `gwChecked=false` and blanked the target — silently
      // discarding the very verdict the switch was made to get.
      if (typeof d?.channel === 'string') setGwChannel(d.channel)
      // The previous lane's notes would otherwise survive and make Update skip its fresh check.
      setGwChanges(d?.changes || '')
      setGwFound(d?.update_available === true)
      setGwChecked(d?.check_status === 'succeeded')
      recordLocal(typeof d?.error_code === 'string', d)
      setGwAhead(typeof d?.commits_ahead === 'number' ? d.commits_ahead : 0)
      setGwBehind(typeof d?.commits_behind === 'number' ? d.commits_behind : 0)
      // Only `error_code` may render as an error; a deferral is not a failure.
      setGwError(typeof d?.error_code === 'string' ? d.error_code : '')
      setGwCommand(typeof d?.update_command === 'string' ? d.update_command : '')
      setGwCommandCopied(false)
      setGwCommandCopyFailed(false)
      setGwTarget(typeof d?.latest_version === 'string' ? d.latest_version : '')
      setGwTargetDisplay(typeof d?.latest_version_display === 'string' ? d.latest_version_display : '')
      if (typeof d?.can_apply === 'boolean') setGwSelfUpdatable(d.can_apply)
      adoptCheckedAutoUpdate(queryClient, d, readsWhenSent)
    },
  })
  // Which answer is newest, local or background, decided once here for the hero
  // and the card alike. Equal stamps are the same check, and the local answer
  // carries its reason, so a tie goes to it.
  const newestIsLocal = local !== null
    && !(background.checkedAt !== null && background.checkedAt > local.at)
  const newestCheckFailed = newestIsLocal ? local.failed : background.status === 'failed'
  const newestCheckSucceeded = newestIsLocal ? gwChecked : background.status === 'succeeded'

  // Discard the whole local answer when a newer background check supersedes it.
  // In particular, cached notes must not skip the Update button's fresh check
  // or appear in a confirmation naming the background check's target.
  const resetCheck = gwCheck.reset
  useEffect(() => {
    if (local === null || newestIsLocal) return
    setLocal(null)
    setGwChanges('')
    setGwTarget('')
    setGwTargetDisplay('')
    setGwFound(false)
    setGwAhead(0)
    setGwBehind(0)
    setGwChecked(false)
    setGwError('')
    setGwUnavailableReason('')
    setGwSelfUpdatable(null)
    setGwChannel('')
    setGwCommand('')
    setGwCommandCopied(false)
    setGwCommandCopyFailed(false)
    resetCheck()
  }, [local, newestIsLocal, resetCheck])

  return {
    newestIsLocal, newestCheckFailed, newestCheckSucceeded,
    gwChanges, gwTarget, gwTargetDisplay, gwFound, gwAhead, gwBehind, gwChecked, gwError,
    gwUnavailableReason, gwImageVersion, gwImageNotesUrl, gwSelfUpdatable, gwChannel, gwChannelError, gwCommand, gwCommandCopied,
    setGwCommandCopied, gwCommandCopyFailed, setGwCommandCopyFailed, showConfirm, setShowConfirm,
    applyError, setApplyError, applyDirty, restarting, setRestarting, gwCheck, gwApply, gwRestart,
    gwChannelMutation, gwCancelArm,
    applyErrorReport: applyReport !== null && applyReport.message === applyError ? applyReport.report : undefined,
    checkErrorReport: newestIsLocal ? local?.report : undefined,
  }
}

export type AboutPanelGatewayUpdateState = ReturnType<typeof useAboutPanelGatewayUpdate>

/** The raw version this page offers: this tab's own check while it is the newest
 * answer, else the background check's from the status frame. */
export function offeredGatewayTarget(gwUpdate: AboutPanelGatewayUpdateState, gwStatusLatest: string): string {
  return gwUpdate.newestIsLocal ? gwUpdate.gwTarget : gwStatusLatest
}

// Defined beside the flow, which reads the same rule to leave its `done` phase.
export { useInstalledAndWaiting }

/**
 * The Updates card body for a gateway install (no Electron shell): the update offer or
 * the check, the auto-update switch the panel passes in, and the standing Restart row.
 */
export function AboutPanelGatewayUpdates({
  gwUpdate,
  showUpdate,
  channelMovePending,
  showManualUpdate,
  effectiveGwCanArm,
  effectiveCommand,
  effectiveGwChannel,
  gwChannelMovePending,
  gwManagedByCommand,
  gwStatusLatest,
  gwStatusLatestDisplay,
  runningVersion,
  gwDiverged,
  gwDivergedText,
  botName,
  autoUpdateSwitch,
  restartControls = true,
}: {
  gwUpdate: AboutPanelGatewayUpdateState
  showUpdate: boolean
  channelMovePending: boolean
  showManualUpdate: boolean
  effectiveGwCanArm: boolean
  effectiveCommand: string
  effectiveGwChannel: string
  gwChannelMovePending: boolean
  gwManagedByCommand: boolean
  gwStatusLatest: string
  gwStatusLatestDisplay: string
  /** The running build's raw version, to tell a behind-only checkout's target apart. */
  runningVersion: string
  gwDiverged: boolean
  gwDivergedText: string
  botName: string
  autoUpdateSwitch: React.ReactNode
  /**
   * False in the desktop app when its card renders its own Restart row: the
   * app restarts the gateway it supervises, and this body's `POST /api/restart`
   * replaces that gateway in place, out from under the supervisor.
   */
  restartControls?: boolean
}) {
  const {
    gwChanges, gwTargetDisplay: localTargetDisplay, gwChecked, gwError, gwUnavailableReason,
    gwImageVersion, gwImageNotesUrl, gwCommandCopied,
    setGwCommandCopied, gwCommandCopyFailed, setGwCommandCopyFailed, setShowConfirm, applyError,
    setApplyError, restarting, setRestarting, gwCheck, gwRestart, newestIsLocal, newestCheckFailed,
  } = gwUpdate
  const gwTarget = offeredGatewayTarget(gwUpdate, gwStatusLatest)
  const gwTargetDisplay = newestIsLocal ? localTargetDisplay : gwStatusLatestDisplay
  // A git checkout that is only behind its upstream reports the version it
  // already runs as the target, so the text names no version then.
  const namedTarget = gwTarget && gwTarget !== runningVersion ? gwTarget : ''
  // The version the update brings, from this tab's check or the background one.
  const shownTarget = namedTarget
    ? (gwTargetDisplay || namedTarget)
    : (gwStatusLatestDisplay || gwStatusLatest) !== runningVersion ? (gwStatusLatestDisplay || gwStatusLatest) : ''
  // The update a person armed (applies at the next start) and the error the last
  // boot-time apply left, from the status frame.
  const imageVersion = useAppSelector(s => containerImageUpdateDue(s.dashboard.status) ? s.dashboard.status?.update_image_version || '' : '')
  const imageCommand = useAppSelector(s => s.dashboard.status?.update_image_command) || ''
  const imageUpdate = imageVersion ? { version: imageVersion, command: imageCommand } : null
  const armedVersion = useAppSelector(s => s.dashboard.status?.update_armed_version) || ''
  const pendingApplyError = useAppSelector(s => s.dashboard.status?.pending_apply_error) || ''
  // A restart brings in a new build: one is staged, or the served bundle is gone.
  const restartReady = useAppSelector(s => s.dashboard.status?.update_restart_ready === true)
  // Installed or armed for the next start: either way only a restart starts it,
  // so neither offers Update again. The armed note above explains an arm.
  const offerWaiting = useInstalledAndWaiting(gwTarget)
  const installedWaiting = offerWaiting === 'installed'
  const restartReadyVersion = installedWaiting ? gwTarget : ''
  const installing = useAppSelector(selectUpdateInstalling)
  // A headless Windows desktop install checks the desktop app's own feed, whose
  // answer carries no changelog lines, as a policy provider's does: an empty
  // answer there says nothing about the update.
  const desktopFeedCheck = useAppSelector(s => s.dashboard.status?.update_managed_by) === 'electron'
  const checkCarriesNoChanges = gwManagedByCommand || desktopFeedCheck
  // The version the In-app Update button names, and whether the step's one
  // button names a version at all: when it does, the button is the step's
  // whole statement and no "is available" line repeats it.
  const armLabelVersion = gwTargetDisplay || gwStatusLatestDisplay || gwTarget || gwStatusLatest
  const buttonNamesVersion = showManualUpdate
    ? effectiveGwCanArm && !!armLabelVersion
    : !!namedTarget
  // Whether the update card below draws its own Restart: the installed and
  // armed steps, and the installer card with a command. The in-app flow, the
  // policy note and a command-less installer card draw none.
  const cardHasRestart = showManualUpdate
    && (effectiveGwCanArm ? !!offerWaiting : !gwManagedByCommand && !!effectiveCommand)
  return (
    <div className="flex flex-col gap-2.5">
      {armedVersion && (
        <p className="text-[13px] text-muted" data-testid={effectiveGwCanArm && offerWaiting === 'armed' ? 'about-update-armed-restart' : 'about-update-armed-note'}>
          {effectiveGwCanArm && offerWaiting === 'armed'
            ? i18nT('pages.settings.aboutPanel.update_armed_restart', { version: gwTargetDisplay || armedVersion })
            : i18nT('components.updateFoundModal.update_armed_note')}
          <button
            type="button"
            data-testid="about-update-cancel-armed"
            className="ml-2 underline text-muted hover:text-text bg-transparent border-none p-0 text-[13px] cursor-pointer"
            onClick={() => gwUpdate.gwCancelArm.mutate()}
            disabled={gwUpdate.gwCancelArm.isPending}
          >
            {i18nT('components.updateFoundModal.cancel_update')}
          </button>
        </p>
      )}
      <ErrorNotice
        message={gwUpdate.gwCancelArm.isError ? i18nT('components.updateFoundModal.cancel_update_failed') : null}
        report={gwUpdate.gwCancelArm.isError ? reportForError(gwUpdate.gwCancelArm.error) : undefined}
        askAgent
        testId="about-update-cancel-armed-error"
      />
      {pendingApplyError && (
        <ErrorNotice
          message={i18nT('components.updateFoundModal.update_apply_failed', { error: pendingApplyError })}
          askAgent
          testId="about-update-apply-error"
        />
      )}
      {(showUpdate || channelMovePending) ? (
        <>
          {/* The available step's one line, only where its button names no
              version (an installer command, a policy-managed install). The
              installing step has its own progress line in the flow below. */}
          {showUpdate && !buttonNamesVersion && !(effectiveGwCanArm && (offerWaiting || installing)) && (
            <p className="text-sm text-muted flex items-center gap-1.5">
              {/* Named from the background check too, so the reader learns which
                  version before running a check of their own. */}
              <ArrowUp size={13} className="lucide-inline text-accent" /> {shownTarget
                ? i18nT('pages.settings.aboutPanel.named_update_available', { name: botName || 'Kiro Crew', version: shownTarget })
                : <>{i18nT('pages.settings.aboutPanel.a_new_version')} {i18nT('pages.settings.aboutPanel.is_available')}</>}
            </p>
          )}
          {showManualUpdate ? (
            effectiveGwCanArm && installedWaiting ? (
              <div className="flex flex-col gap-2" data-testid="in-app-update-installed">
                {restartControls && (
                  <>
                    <div>
                      {/* The installed step is its one button, which names the
                          version; what a restart costs is said on the confirm
                          step, beside it. */}
                      <RestartGatewayButton
                        primary
                        pending={gwRestart.isPending}
                        restarting={restarting}
                        onConfirm={() => { setApplyError(''); gwRestart.mutate() }}
                        testId="gateway-restart-installed"
                        armedNote={i18nT('pages.settings.aboutPanel.restart_stops_replies')}
                        label={i18nT('pages.settings.aboutPanel.restart_to_use_version', { version: gwTargetDisplay || restartReadyVersion })}
                      />
                    </div>
                    <ErrorNotice message={applyError} report={gwUpdate.applyErrorReport} askAgent testId="gateway-restart-installed-error" />
                  </>
                )}
              </div>
            ) : effectiveGwCanArm && offerWaiting === 'armed' ? (
              restartControls ? (
                <div className="flex flex-col gap-2">
                  <div>
                    <RestartGatewayButton
                      primary
                      pending={gwRestart.isPending}
                      restarting={restarting}
                      onConfirm={() => { setApplyError(''); gwRestart.mutate() }}
                      testId="gateway-restart-armed"
                    />
                  </div>
                  <ErrorNotice message={applyError} report={gwUpdate.applyErrorReport} askAgent testId="gateway-restart-armed-error" />
                </div>
              ) : null
            ) : effectiveGwCanArm ? (
              <InAppUpdateFlow
                version={armLabelVersion}
                rawVersion={gwTarget}
                isChannelMove={gwChannelMovePending}
              />
            ) : gwManagedByCommand ? (
              // A policy-pinned command provider owns this update, and a
              // check-only pin has no in-app apply. The installer copy
              // below would tell the user to run the exact mechanism the
              // policy exists to bypass — and they might actually do it,
              // fighting the managed install.
              <p className="text-[13px] text-muted" data-testid="policy-managed-update-note">
                {i18nT('pages.settings.aboutPanel.updates_managed_by_policy')}
              </p>
            ) : (
            // This install cannot replace its own code (a `cli.sh` wheel
            // install, not a git checkout), so there is no Update button to
            // offer — pressing one would 409. Show the command that does
            // work instead. The channel is spelled out in it deliberately:
            // the installer defaults to stable and never reads the channel
            // file, so a bare re-run would silently move this install to a
            // different lane.
            <div className="flex flex-col gap-2" data-testid="manual-update-instructions">
              <p className="text-[13px] text-muted">
                {effectiveGwChannel
                  ? i18nT('pages.settings.aboutPanel.this_install_updates_by_re_running_the_installer_channel', { channel: effectiveGwChannel })
                  : i18nT('pages.settings.aboutPanel.this_install_updates_by_re_running_the_installer')}
              </p>
              {effectiveCommand && (
                <>
                  <div className="p-2.5 bg-bg rounded-lg border border-border font-mono text-[12px] text-text break-all"
                    data-testid="manual-update-command">
                    {effectiveCommand}
                  </div>
                  <div className="flex items-center gap-2 flex-wrap">
                    {/* copyToClipboard, not navigator.clipboard directly: the
                        Clipboard API is unavailable on a plain-HTTP remote
                        gateway — exactly the deployment this command targets —
                        and flipping the label regardless would tell the user
                        their shell paste is ready when the clipboard still
                        holds something else. Await it, then confirm. */}
                    <Btn onClick={() => copyCommand(effectiveCommand, setGwCommandCopied, setGwCommandCopyFailed)}>
                      <Copy size={13} className="lucide-inline" /> {gwCommandCopied
                        ? i18nT('pages.settings.aboutPanel.copied')
                        : i18nT('pages.settings.aboutPanel.copy_command')}
                    </Btn>
                    {/* The step the flow used to end without. The installer
                        replaced the code on disk; this process is still
                        running the old version until it re-execs. Primary
                        once the command has been copied, because that is
                        when restarting is the actual next action. */}
                    {restartControls && (
                      <RestartGatewayButton
                        primary={gwCommandCopied}
                        pending={gwRestart.isPending}
                        restarting={restarting}
                        onConfirm={() => { setApplyError(''); gwRestart.mutate() }}
                        testId="gateway-restart"
                      />
                    )}
                  </div>
                  {/* Below the Copy/Restart row, not inside it: the hand-off
                      link counts as a third action there
                      (max-two-buttons-per-row). askAgent on: the command is
                      still on screen above. */}
                  {gwCommandCopyFailed && (
                    <ErrorNotice
                      variant="inline"
                      message={i18nT('pages.settings.aboutPanel.copy_failed_select_the_command_and_copy_it_manually')}
                      askAgent
                      testId="manual-update-copy-error"
                    />
                  )}
                  <p className="text-[12px] text-muted">
                    {i18nT('pages.settings.aboutPanel.restart_after_installer_note')}
                  </p>
                  {/* askAgent on: a refused restart leaves nothing unsaved —
                      the installer already ran in the user's terminal. */}
                  <ErrorNotice message={applyError} report={gwUpdate.applyErrorReport} askAgent testId="manual-update-restart-error" />
                </>
              )}
            </div>
            )
          ) : (
            <div>
              <Btn primary onClick={() => { if (!gwChanges) gwCheck.mutate(); setApplyError(''); setRestarting(false); setShowConfirm(true) }}>
                {/* Whole-sentence keys, not "Update" + " to vX": the version
                    does not follow the verb in every language. */}
                <ArrowUp size={13} className="lucide-inline" /> {namedTarget
                  ? i18nT('pages.settings.aboutPanel.update_to_version', { version: namedTarget })
                  : i18nT('pages.settings.aboutPanel.update_when_i_restart')}
              </Btn>
            </div>
          )}
          {showUpdate && (
            <AboutPanelUpdateChanges
              notes={newestIsLocal ? gwChanges : ''}
              sinceBuild
              checked={!showManualUpdate && !checkCarriesNoChanges && newestIsLocal && gwCheck.isSuccess}
              version={gwTargetDisplay || gwStatusLatestDisplay || namedTarget || gwStatusLatest}
              // A checkout that applies its own update: its check carries the
              // changelog lines, and this tab has not run the newest one yet.
              // A command-managed install's provider check carries none, nor
              // does a headless desktop install's feed check.
              onLoad={!showManualUpdate && !checkCarriesNoChanges && (!newestIsLocal || !gwCheck.isSuccess) ? () => gwCheck.mutate() : undefined}
              loading={gwCheck.isPending}
            />
          )}
        </>
      ) : (
        <>
          {/* The Check for updates button sits in the install card above. */}
          {/* A 200 is transport success, NOT a verdict: `checked` is the
              verdict. Gating the success line on it is the fix for the
              original bug, where a wheel install's no-op check rendered
              "you're on the latest version" while being two releases
              behind. An unrecognised error code still lands here (in the
              error branch), never in the success branch. */}
          {gwCheck.isSuccess && newestIsLocal && gwChecked && !gwError && !gwUnavailableReason && !showUpdate && (
            gwDiverged ? (
              /* The third verdict: diverged. "No update available" here is
                 the no-auto-apply safety property doing its job, not
                 currency, so saying "latest version" would be false in the
                 other direction. Counts plus the manual next step, and
                 deliberately NO apply button: this panel's Update button
                 POSTs /api/update, whose git path is a bare `git pull` — an
                 unrequested merge into the diverged branch (the unattended
                 auto-update path is the `git reset --hard` that would
                 discard the commits outright; both are wrong here). */
              <span className="text-warn text-[13px] flex items-start gap-1.5" role="status" data-testid="diverged">
                <GitBranch size={13} className="lucide-inline shrink-0 mt-0.5" aria-hidden />
                <span>{gwDivergedText}</span>
              </span>
            ) : (
              <span className="text-ok text-[13px] flex items-center gap-1.5" data-testid="up-to-date"><CheckCircle2 size={13} className="lucide-inline" /> {i18nT('pages.settings.aboutPanel.you_re_on_the_latest_version')}</span>
            )
          )}
          {!imageUpdate && gwCheck.isSuccess && newestIsLocal && !!gwUnavailableReason && gwImageVersion && (
            <span className="text-sm text-muted flex items-center gap-1.5 flex-wrap" data-testid="container-image-available">
              <ArrowUp size={13} className="lucide-inline text-accent" aria-hidden />
              {i18nT('pages.settings.aboutPanel.update_check_image_available', { version: gwImageVersion })}
              {gwImageNotesUrl && (
                <a href={gwImageNotesUrl} target="_blank" rel="noopener noreferrer" className="underline hover:text-text">
                  {i18nT('pages.settings.aboutPanel.update_check_image_release_notes')}
                </a>
              )}
            </span>
          )}
          {/* A container below its minimum version, with an image that can be
              pulled: the only place its pull command shows, since nothing pops up. */}
          {imageUpdate && (
            <div className="flex flex-col gap-1.5" data-testid="container-image-required">
              <span className="text-sm text-muted flex items-center gap-1.5 flex-wrap">
                <ArrowUp size={13} className="lucide-inline text-accent" aria-hidden />
                {i18nT('pages.settings.aboutPanel.update_check_image_available', { version: imageUpdate.version })}
              </span>
              <CopyCommand><code>{imageUpdate.command}</code></CopyCommand>
            </div>
          )}
          {gwCheck.isSuccess && newestIsLocal && !!gwUnavailableReason && (
            <span className="text-muted text-[13px] flex items-center gap-1.5" data-testid="check-not-applicable"><Package size={13} className="lucide-inline" /> {gwCheckErrorText(gwUnavailableReason)}</span>
          )}
          {/* askAgent on: a failed read; the Check button above is the retry.
              Keyed on the NEWEST answer, so a failed background check gets the
              notice too (no reason: the status frame carries none), and a
              newer success clears an older failure. */}
          {newestCheckFailed && (
            <ErrorNotice
              variant="inline"
              message={`${i18nT('pages.settings.aboutPanel.couldn_t_check_for_updates_2')}${newestIsLocal && gwError ? `: ${gwCheckErrorText(gwError)}` : ''}`}
              // The text is the catalog's, so a request that failed passes its report.
              report={gwUpdate.checkErrorReport}
              askAgent
              testId="check-failed"
            />
          )}
        </>
      )}
      {autoUpdateSwitch}

      {/* Standing maintenance action, NOT gated on an update being
          available. Restarting is how this install picks up code that
          already changed on disk — a re-run installer, a `pip install -e .`
          during development, a config change that needs a fresh process —
          and none of those imply a pending release. Keeping it out of the
          update branch is the difference between a control that is there
          when needed and one that only appears when an update happens to
          be offered.

          Hidden only while the update card draws its own Restart wired to
          the same mutation: two identical buttons a few rows apart read as
          two different actions. Every other update card draws none, and a
          restart is the next step there. */}
      {restartControls && !cardHasRestart && (
        <div className="pt-2.5 border-t border-border" data-testid="gateway-restart-row">
          {/* The button names the action, so it stands alone at the row's
              start. A restart cuts off a reply in progress, so that cost stays
              visible under the button; the info button beside it holds the
              rest. When this restart brings in an update (armed, or ready to
              start) the update line replaces both: it changes what the click
              does and names the same cost. No version: the armed and staged
              ones are raw build strings. */}
          <div className="flex items-center gap-1.5">
            <div className="shrink-0">
              <RestartGatewayButton
                pending={gwRestart.isPending}
                restarting={restarting}
                onConfirm={() => { setApplyError(''); gwRestart.mutate() }}
                testId="gateway-restart-standing"
              />
            </div>
            {armedVersion || restartReady ? (
              <span className="text-sm text-muted ml-1.5" data-testid="gateway-restart-row-note">
                {i18nT('pages.settings.aboutPanel.restart_loads_waiting_update')}
              </span>
            ) : (
              <span data-testid="gateway-restart-row-tip">
                <InfoTip text={i18nT('pages.settings.aboutPanel.restart_row_note')} />
              </span>
            )}
          </div>
          {!(armedVersion || restartReady) && (
            <p className="mt-1 text-[12px] text-muted" data-testid="gateway-restart-row-consequence">
              {i18nT('pages.settings.aboutPanel.restart_row_consequence')}
            </p>
          )}
        </div>
      )}
      {/* The in-flow button renders its own error inside the update card;
          this one has no card, so the shared error surfaces here. Gated on
          the SAME condition as the row itself -- keying it on `showUpdate`
          instead left a self-updatable install with a pending update showing
          the row while swallowing its error, so a rejected restart gave the
          user no feedback whatsoever. */}
      {/* askAgent on: a refused restart of a standing action; nothing on
          this card is a draft. */}
      {restartControls && !cardHasRestart && (
        <ErrorNotice message={applyError} report={gwUpdate.applyErrorReport} askAgent testId="gateway-restart-error" />
      )}
    </div>
  )
}

/** The apply confirm a gateway install opens: the changelog, then the update itself. */
export function AboutPanelUpdateConfirm({
  gwUpdate,
  gwDiverged,
  gwDivergedText,
  runningVersion,
}: {
  gwUpdate: AboutPanelGatewayUpdateState
  gwDiverged: boolean
  gwDivergedText: string
  /** The running build's raw version: a target equal to it is not named. */
  runningVersion: string
}) {
  const {
    gwChanges, gwTarget: localTarget, setShowConfirm, applyError, applyDirty, restarting, gwCheck, gwApply, newestIsLocal,
  } = gwUpdate
  const gwStatusLatest = useAppSelector(s => s.dashboard.status?.update_latest_version) || ''
  const gwTarget = newestIsLocal ? localTarget : gwStatusLatest
  // Focus moves in on open, Tab stays inside, focus returns on close.
  const dialogRef = useRef<HTMLDivElement>(null)
  useDialogFocusTrap(dialogRef, NO_ESCAPE, { handleEscape: false })
  // Escape closes the dialog (unless an apply/restart is in flight) through the
  // page-wide Escape stack (#25202): the dialog opens over the page, so one
  // press closes only it. While an apply or restart is in flight the press is
  // not the dialog's, so it passes on, as it used to travel on. A press from
  // inside another dialog in front is that dialog's.
  useEscapeLayer(true, e => {
    if (escapeFromAnotherDialog(e, dialogRef.current)) return 'yield'
    if (gwApply.isPending || restarting) return 'pass'
    setShowConfirm(false)
    return 'take'
  }, ESCAPE_PRIORITY.dialog)
  return (
    // eslint-disable-next-line jsx-a11y/click-events-have-key-events, jsx-a11y/no-noninteractive-element-interactions -- backdrop click-to-dismiss is a supplementary mouse affordance; the keyboard path is this dialog's Escape layer plus the Close button, and making the dialog surface itself a tab stop would put a stop in front of its own content
    <div ref={dialogRef} className="fixed inset-0 z-[100] flex items-center justify-center bg-bg/60 backdrop-blur-xs animate-rise p-safe"
         role="dialog" aria-modal="true" aria-label={i18nT('pages.settings.aboutPanel.update')}
         onClick={() => { if (!gwApply.isPending && !restarting) setShowConfirm(false) }}>
      {/* eslint-disable-next-line jsx-a11y/click-events-have-key-events, jsx-a11y/no-noninteractive-element-interactions -- the only handler is a propagation guard keeping a click inside the panel from reaching the backdrop's dismiss; it performs no action, so there is no keyboard equivalent to provide */}
      <div role="document" className="bg-card border border-border rounded-xl p-6 max-w-md w-full mx-4 shadow-xl" onClick={e => e.stopPropagation()}>
        <div className="flex justify-between items-center mb-3">
          {/* Whole-sentence key, not "Update" + " to vX": the version does
              not follow the verb in every language. Diverged drops the
              version — there is nothing to update to. */}
          <div className="text-sm font-bold text-text-strong flex items-center gap-1.5"><Package size={15} className="lucide-inline" /> {gwTarget && gwTarget !== runningVersion && !gwDiverged
            ? i18nT('pages.settings.aboutPanel.update_to_version', { version: gwTarget })
            : i18nT('pages.settings.aboutPanel.update')}</div>
          {/* aria-disabled, not disabled: while the update runs every other
              control is gone or disabled, and a disabled Close would leave the
              focus trap with nothing to hold, so Tab would walk out. The
              onClick guard below is what refuses the close. */}
          <button aria-label={i18nT('pages.settings.aboutPanel.close')} className="text-muted hover:text-text cursor-pointer bg-transparent border-none aria-disabled:opacity-40 aria-disabled:cursor-default" aria-disabled={gwApply.isPending || restarting} onClick={() => { if (!gwApply.isPending && !restarting) setShowConfirm(false) }}><X size={15} /></button>
        </div>
        {gwCheck.isPending ? (
          <div className="text-[13px] text-muted flex items-center gap-1.5 mb-4"><RefreshCw size={13} className="lucide-inline animate-spin" /> {i18nT('pages.settings.aboutPanel.loading_changelog')}</div>
        ) : gwDiverged ? (
          /* The modal opened from a STALE update flag, and the check it
             fired came back diverged: there is nothing to apply, and the
             backend path behind the button below is a bare `git pull` — a
             silent merge into the user's branch. Say why instead. */
          <p className="text-[13px] text-warn mb-4" data-testid="diverged-modal">{gwDivergedText}</p>
        ) : gwChanges ? (
          <>
            <div className="text-[12px] font-medium text-muted uppercase tracking-wider mb-2">{i18nT('pages.settings.aboutPanel.what_s_new')}</div>
            <div className="p-3 bg-bg rounded-lg border border-border max-h-56 overflow-y-auto mb-4 text-[13px] text-text"><MarkdownRenderer content={gwChanges} /></div>
          </>
        ) : (
          <p className="text-[13px] text-muted mb-4">{i18nT('pages.settings.aboutPanel.a_newer_version_is_available')}</p>
        )}
        {/* The restart warning describes the apply below; a diverged modal
            offers no apply, so warning about its restart would keep the
            update promise the body just withdrew. */}
        {!gwDiverged && (
          <p className="text-[12px] text-muted mb-3">{i18nT('pages.settings.aboutPanel.update_installs_at_next_restart')}</p>
        )}
        {/* askAgent on: the apply's inputs are all server-side (a 409 dirty
            tree, a 400) and this dialog holds no draft. `ErrorNotice` exposes
            no onHandoff, but the hand-off navigates away and unmounts this
            panel — modal included — so nothing is left sitting over the chat. */}
        <ErrorNotice className="mb-3" message={applyError} report={gwUpdate.applyErrorReport} askAgent testId="update-apply-error" />
        {applyDirty && applyError && (
          <div className="mb-3" data-testid="update-dirty-stash-command">
            <CopyCommand><code>git stash push -u -m "before kirocrew update"</code></CopyCommand>
          </div>
        )}
        {gwCheck.isPending ? (
          /* The pre-apply check is still running: its answer may be
             "diverged", so an enabled apply button here is a race the user
             can win against their own safety check. Hold the action until
             the verdict lands (the server enforces the same precondition,
             so this is honesty, not the only line of defense). */
          <Btn className="w-full justify-center" disabled>
            <RefreshCw size={13} className="lucide-inline animate-spin" /> {i18nT('pages.settings.aboutPanel.checking_for_updates')}
          </Btn>
        ) : gwDiverged ? (
          <Btn className="w-full justify-center" data-testid="diverged-modal-close" onClick={() => setShowConfirm(false)}>
            {i18nT('pages.settings.aboutPanel.close')}
          </Btn>
        ) : (
          <Btn primary className="w-full justify-center" disabled={gwApply.isPending} onClick={() => gwApply.mutate()}>
            {gwApply.isPending ? <><RefreshCw size={13} className="lucide-inline animate-spin" /> {i18nT('pages.settings.aboutPanel.updating')}</> : i18nT('pages.settings.aboutPanel.update_when_i_restart')}
          </Btn>
        )}
      </div>
    </div>
  )
}
