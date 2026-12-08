import { useEffect, useLayoutEffect, useRef, useState, type KeyboardEvent as ReactKeyboardEvent, type ReactNode, type RefObject } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { useLocation } from 'react-router-dom'
import { Trans } from 'react-i18next'
import MarkdownRenderer from './MarkdownRenderer'
import ErrorNotice from './ErrorNotice'
import InfoTip from './InfoTip'
import { InAppUpdateFlow } from '../pages/settings/AboutPanelUpdateFlow'
import { updateInfoQuery } from '../api/updateInfoQuery'
import { failedWithNoData } from '../api/queryState'
import { useIsPolicyGoverned } from '../utils/updateSwitches'
import { Download, X, Copy, Check } from 'lucide-react'

import { api, ApiError } from '../api/client'
import { WorkConfirmDeclined } from '../utils/workInFlight'
import { useAppSelector, useAppStore } from '../store'
import { sseStatus } from '../store/dashboardSlice'
import type { StatusData } from '../types'
import { i18nT } from '../i18n/t'
import { copyToClipboard } from '../utils/clipboard'
import { updateAffordance } from '../utils/updateAffordance'
import { shouldNudge, snoozeRecord, skipRecord, type UpdateNudgeRecord, type UpdateNudgeVerdict } from '../utils/updateNudge'
import { foldStableStamp } from '../utils/displayVersion'
import { belowFloor, containerImagePromptDue, stagedConsumesOffer } from '../utils/releaseVersion'
import { editionOwnsUpdatePrompts, type UpdateState } from '../hooks/useUpdateSubscription'
import { useDialogFocusTrap } from '../hooks/useDialogFocusTrap'
import { useUpdateReminders } from '../hooks/useUpdateReminders'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../hooks/useEscapeLayer'
import { escapeFromAnotherDialog } from './chat-input/escapeOwners'
import { reportForError } from '../utils/errorReport'
import { RELEASE_DIALOG_FRAME, ReleaseNotesBox } from './ReleaseNotesDialog'
import { useScrollEdgesY } from '../hooks/useScrollEdges'
import { MORE_BELOW_MASK } from './ModelEffortDropdown'
import { WaitGame } from './laundry/WaitGame'

/**
 * Proactive "update found" modal — the one interruption between an update
 * being discovered and the user deciding what to do with it.
 *
 * It fills the gap the passive surfaces leave: the nav dot and the top-bar
 * pill say an update exists, this modal says it ONCE, with the version, the
 * notes, and an explicit action. Interruption policy lives in
 * `utils/updateNudge` and is per-version: "Remind me tomorrow" (also what a
 * plain dismissal writes, so closing the modal never means being re-asked on
 * the next reload) and "Skip this version" both persist to gateway config,
 * so the decision holds across browsers and the desktop app.
 *
 * Two sources feed one surface:
 * - Desktop (Electron): a live `found`/`available` payload in the shared
 *   ['update-state'] cache. Replayed payloads never open it — same contract
 *   as UpdateModal. Primary action = consent to download; progress then
 *   lives on the top-bar pill and UpdateModal takes over at `downloaded`.
 * - Gateway: `update_available === true` on the status frame. The primary
 *   action follows `updateAffordance`: in-process apply for a checkout,
 *   host-local arm/approve for a managed venv, and the installer command only
 *   where neither in-app path is available. A container never reports an
 *   update; below the minimum version it is offered the command that pulls
 *   the newer image.
 *
 * Download consent stays with the user in every path: nothing downloads or
 * installs from merely showing this modal.
 */

/** How long the primary button ignores clicks after an arm made here turns it
 *  into "Restart to update", so the second click of a double click on "Update
 *  when I restart" cannot restart the gateway. */
const RESTART_GUARD_MS = 1_000

function getUpdateApi(): UpdateAPI | undefined {
  return window.updateAPI
}

/**
 * Can this renderer actually start the download? An older preload paired with
 * a newer renderer may expose updateAPI without `download` (the same skew
 * useUpdateSubscription documents for getInfo) — a popup whose primary button
 * silently no-ops is worse than no popup, so such an install is treated like
 * a no-affordance gateway install and never interrupted.
 */
function desktopCanDownload(): boolean {
  return typeof getUpdateApi()?.download === 'function'
}

type Candidate = {
  source: 'desktop' | 'gateway'
  version: string
  /** What the popup PRINTS — the promoted-stamp fold of `version` on the
   *  stable channel. `version` itself stays raw: it keys the per-version
   *  snooze/skip records, and a fold there would make dismissing `0.4.0`
   *  swallow the next release's `0.4.0rcN` candidate too. */
  displayVersion: string
  /** Gateway only: the candidate IS the running version (a git checkout
   *  that is only behind its upstream), so the text names no version. */
  sameAsRunning?: boolean
  notes?: string
  /** Gateway only: which action the primary slot offers. `restart`: the new version
   *  is already installed beside the running one, and only a restart is left. */
  affordance?: 'apply' | 'arm' | 'command' | 'restart'
  command?: string
  /** Gateway only: a container image to pull. `command` is the pull command,
   *  and there are no notes to fetch. */
  image?: boolean
}

/**
 * `onRestartingChange`: told whether the dialog is on screen in its restart wait, where it offers the wait game, so the shell
 *   can keep the host-offline cover from mounting a second one behind it.
 * `held`: another update dialog (What's new) is on screen. The popup stays
 * mounted, so its per-version session state survives, and opens once released.
 */
export default function UpdateFoundModal({ held = false, onRestartingChange }: { held?: boolean; onRestartingChange?: (restarting: boolean) => void } = {}) {
  const queryClient = useQueryClient()
  const { data: desktop } = useQuery<UpdateState | null>({
    queryKey: ['update-state'],
    queryFn: () => null,
    enabled: false, // populated by useUpdateSubscription (shell/appShell.tsx)
    staleTime: Infinity,
  })

  const gwAvailable = useAppSelector(s => s.dashboard.status?.update_available === true)
  const gwVersion = useAppSelector(s => s.dashboard.status?.update_latest_version) || ''
  // Backend-folded sibling for DISPLAY (clean base on the stable channel).
  // Raw fallback below covers a gateway that predates the field.
  const gwVersionDisplay = useAppSelector(s => s.dashboard.status?.update_latest_version_display) || ''
  const runningVersion = useAppSelector(s => s.dashboard.status?.version) || ''
  const gwCanApply = useAppSelector(s => s.dashboard.status?.update_can_apply)
  const gwCanArm = useAppSelector(s => s.dashboard.status?.update_can_arm)
  const gwCommand = useAppSelector(s => s.dashboard.status?.update_command) || ''
  const gwRequired = useAppSelector(s => s.dashboard.status?.update_required === true)
  // The unattended paths never restart a running gateway: a staged update waits
  // for the person's restart, and this is where they take it.
  const gwRestartReady = useAppSelector(s => s.dashboard.status?.update_restart_ready === true)
  const gwRestartReadyVersion = useAppSelector(s => s.dashboard.status?.update_restart_ready_version) || ''
  // A versionless note covers assets_gone and older gateways. A versioned note
  // counts only when the staged version is the raw offer: a restart reaches it
  // then. Any other staged version keeps the install action: an older one
  // because a restart would start it instead of the offer, a newer one because
  // it was staged from another lane and a restart would skip the switch
  // (`stagedConsumesOffer`).
  const gwRestartReadyForOffer = gwRestartReady
    && (!gwRestartReadyVersion || stagedConsumesOffer(gwRestartReadyVersion, gwVersion))
  // The person armed the update: it applies at the next start, never while the
  // gateway runs. Only their own restart (or quit) brings it in.
  const gwArmedVersion = useAppSelector(s => s.dashboard.status?.update_armed_version) || ''
  // The last boot-time apply failed and the old version is running.
  const gwApplyError = useAppSelector(s => s.dashboard.status?.pending_apply_error) || ''
  // A policy `updates` provider owns this install's update (its own command).
  const gwManagedByCommand = useAppSelector(s => s.dashboard.status?.update_managed_by === 'command')
  const gwMinVersion = useAppSelector(s => s.dashboard.status?.update_min_version) || ''
  // Only the release feed's floor requires the update. Absent reads as false:
  // a gateway that does not say so may be under the administrator's floor.
  const gwFeedFloorOnly = useAppSelector(s => s.dashboard.status?.update_required_by_policy === false)
  const gwBundledByApp = useAppSelector(s => s.dashboard.status?.update_bundled_by_app === true)
  // A container's gateway defers its check, so it never offers a build. It
  // names the newer image it confirmed can be pulled, and the command for it.
  const gwImagePromptDue = useAppSelector(s => containerImagePromptDue(s.dashboard.status))
  const gwImageVersion = useAppSelector(s => s.dashboard.status?.update_image_version) || ''
  const gwImageCommand = useAppSelector(s => s.dashboard.status?.update_image_command) || ''
  // True when the policy provider governs this bundled install.
  // Read from the main-process-confirmed update-state (useIsPolicyGoverned).
  const gwPolicyManaged = useIsPolicyGoverned()

  // When the user enabled background auto-download, the Electron main process
  // starts the download itself right after `found` — a consent popup whose
  // "nothing downloads until you choose" line is false for the frame it
  // flashes. Those users chose the quiet flow: the staged-build modal at
  // `downloaded` is their prompt. Absent/older bridges report no preference
  // and keep the popup. Read again each time a build is found, since another
  // window may have changed the preference since it was last read
  // (`staleTime: 0`); not on focus, since the popup is gated on that read.
  const buildFound = !!desktop && (desktop.state === 'found' || desktop.state === 'available')
  const infoQ = useQuery({
    ...updateInfoQuery,
    enabled: buildFound,
    staleTime: 0,
    refetchOnWindowFocus: false,
  })
  const bridgeInfo = infoQ.data
  // Each found build waits for a read of its own: a later poll that finds a
  // build again (the feed reports `checking` in between) must not open the
  // popup on the answer an earlier find read. Enabling the query starts that
  // read; a build found while it was already enabled starts none, so ask,
  // joining a read in flight rather than cancelling it. The read resolves
  // whether it succeeded or failed.
  const foundKey = buildFound ? (desktop?.version ?? '') : null
  const [readForKey, setReadForKey] = useState<string | null>(null)
  const { refetch: rereadInfo } = infoQ
  useEffect(() => {
    if (foundKey === null) return
    let current = true
    void rereadInfo({ cancelRefetch: false }).then(() => { if (current) setReadForKey(foundKey) })
    return () => { current = false; setReadForKey(null) }
  }, [foundKey, rereadInfo])
  // The preference could not be read: the popup still asks, and says why it
  // cannot tell whether a download already started.
  // A failed re-read leaves the older answer cached; it does not describe this
  // build, so it counts as unread too.
  const preferenceUnread = failedWithNoData(infoQ)
    || (infoQ.data !== undefined && infoQ.errorUpdatedAt > infoQ.dataUpdatedAt)

  // A required container image takes priority: a local desktop update cannot
  // satisfy the connected container's floor.
  // When a security policy provider governs the install, the Electron feed lane
  // stands down (feed-lane.js), so the desktop candidate is skipped here too.
  // It is skipped as well when the edition's own update widget owns the prompts
  // (editionOwnsUpdatePrompts): that widget offers the found build itself.
  // Candidacy waits for a read finished since this build was found (or for it
  // to fail), otherwise the popup opens for a frame on a stale preference and
  // then vanishes when the current one lands.
  const preferenceSettled = foundKey !== null && readForKey === foundKey && (bridgeInfo !== undefined || preferenceUnread)
  let candidate: Candidate | null = null
  if (gwImagePromptDue) {
    // Only with an image that reaches the minimum version: a prompt that
    // cannot be closed must name something that ends it.
    candidate = {
      source: 'gateway', version: gwImageVersion, displayVersion: gwImageVersion,
      affordance: 'command', command: gwImageCommand, image: true,
    }
  } else if (!gwPolicyManaged && !editionOwnsUpdatePrompts(desktop) && desktop && buildFound && !desktop.replayed && desktop.version && desktopCanDownload() && preferenceSettled && (preferenceUnread || bridgeInfo?.autoDownload !== true)) {
    // Desktop-reported version never crosses the gateway, so the fold is
    // computed locally, keyed on the followed channel like the backend's.
    candidate = {
      source: 'desktop', version: desktop.version,
      displayVersion: foldStableStamp(desktop.version, bridgeInfo?.channel),
      notes: desktop.notes,
    }
  } else if (gwAvailable && gwVersion) {
    const afford = updateAffordance({
      updateAvailable: true, canApply: gwCanApply, canArm: gwCanArm, command: gwCommand,
    })
    if (afford !== 'none') {
      candidate = {
        source: 'gateway', version: gwVersion,
        displayVersion: gwVersionDisplay || gwVersion,
        sameAsRunning: gwVersion === runningVersion,
        // An in-app arm of THIS offer for the next start (a gateway on the
        // stable link) leaves only the restart too; a mandatory dialog must not
        // keep the arm step, which then has no button.
        affordance: gwRestartReadyForOffer || (afford === 'apply' && !!gwArmedVersion)
          || (afford === 'arm' && gwArmedVersion === gwVersion) ? 'restart' : afford,
        command: gwCommand,
      }
    }
  }

  // The persisted per-version verdict. Only fetched once a candidate exists,
  // so the browser-idle path costs nothing.
  const { data: record, isSuccess: recordLoaded } = useQuery<UpdateNudgeRecord>({
    queryKey: ['mc-config-update-nudge'],
    queryFn: async () => {
      const cfg = await api.kirocrewConfig() as { dashboard?: { update_nudge?: UpdateNudgeRecord } }
      return cfg?.dashboard?.update_nudge ?? {}
    },
    enabled: !!candidate,
    staleTime: 60_000,
  })

  // Keyed to the version, not a boolean: dismissing 0.5.0 must not consume
  // the one proactive prompt 0.6.0 is owed when it arrives in this same
  // long-lived window (the desktop app's normal lifetime is days).
  const [dismissedVersion, setDismissedVersion] = useState('')
  const sessionDismissed = !!candidate && dismissedVersion === candidate.version
  // The failure notice's "Ask the agent" hand-off soft-navigates to chat, which
  // this full-screen modal would otherwise cover -- the click would look like
  // it did nothing. Handing off closes the modal for this page session only
  // (nothing is persisted, so it comes back on the next load). The hand-off
  // is offered on a voluntary update only; a mandatory one never sets this.
  const [handedOffVersion, setHandedOffVersion] = useState('')
  const handedOff = !!candidate && handedOffVersion === candidate.version
  const [copied, setCopied] = useState(false)
  const [copyError, setCopyError] = useState('')
  const [restarting, setRestarting] = useState(false)
  // The body scrolls inside a height-capped dialog (the restart wait adds the game below the fold): the fade says more sits below.
  const [attachBody, bodyEdges, , attachBodyContent] = useScrollEdgesY<HTMLDivElement>()
  const [applyError, setApplyError] = useState('')
  const [persistError, setPersistError] = useState('')

  // Mandatory update (below the governance pin or the release feed's
  // breaking-change floor): the modal loses every dismissal affordance —
  // no X, no Escape, no backdrop click, no snooze/skip — and opens without
  // waiting for the per-version verdict record, because no verdict can
  // apply. It never blocks the gateway itself; the enforcement surface is
  // this prompt staying up.
  // The desktop app's feed is published apart from the one that declares the
  // release feed's floor, so its build can still be below it. Installing that
  // build would not end the prompt, so it stays an ordinary one that can be
  // closed. Only for the app's own bundled gateway: one it does not bundle,
  // and the administrator's floor, lock as they always did.
  const required = !!candidate && gwRequired
    && !(gwFeedFloorOnly && gwBundledByApp && candidate.source === 'desktop' && belowFloor(candidate.displayVersion, gwMinVersion))

  // Waiting for the record before opening is what makes "skip 0.5.0" hold
  // across reloads: opening optimistically would flash the modal at every
  // user who already skipped.
  // The agent hand-off is one more dismissal, so it is confined to the
  // voluntary branch: a mandatory prompt that a failed apply could wave away
  // would enforce nothing.
  // Settings > About shows voluntary updates with their notes and controls,
  // so the popup stands down there. The desktop About page draws a gateway
  // update only when a policy provider governs the install; an attached
  // gateway it does not bundle (adopted or remote) keeps the popup.
  // Mandatory updates still enforce their non-dismissible prompt.
  // "Remind me about updates" turned off (Settings > About) keeps a voluntary
  // popup shut. It waits for that read like it waits for the record, so it
  // never opens on the default for a person who turned reminders off; a read
  // that fails leaves reminders on. Read only once a candidate exists, like
  // the record, so the browser-idle path still costs nothing.
  const reminders = useUpdateReminders({ enabled: !!candidate })
  const onAboutPage = useLocation().pathname.replace(/\/+$/, '') === '/settings/about'
  const aboutShowsCandidate = candidate?.source === 'desktop' || !getUpdateApi() || gwPolicyManaged
  const open = !!candidate && !held && (required || !onAboutPage || !aboutShowsCandidate)
    && (required || (
      !handedOff
      && reminders.settled
      && reminders.on
      && recordLoaded
      && !sessionDismissed
      && shouldNudge(candidate.version, record, Date.now() / 1000)
    ))
  // The restart wait offers the game only while the dialog is on screen, so that is the fact the shell is told.
  useEffect(() => {
    onRestartingChange?.(restarting && open)
    return () => onRestartingChange?.(false)
  }, [restarting, open, onRestartingChange])

  // Gateway notes are fetched only when the modal actually opens: the status
  // frame deliberately omits the changelog blob, and GET /api/update/check
  // can run a real check per call — affordable once per shown version, not per
  // status tick.
  const { data: gwCheck } = useQuery({
    queryKey: ['update-found-notes', candidate?.version ?? ''],
    queryFn: () => api.checkUpdate(),
    enabled: open && candidate?.source === 'gateway' && !candidate.image,
    staleTime: Infinity,
  })

  const persist = useMutation({
    mutationFn: async (rec: UpdateNudgeVerdict) => {
      // ONE atomic PATCH of the whole record. Per-field writes would open a
      // crash window (old verdict paired with a new version) and let two
      // concurrent dashboards interleave fields into a verdict nobody
      // expressed — the record only means anything as a unit.
      const cfg = await api.patchConfig('dashboard.update_nudge', rec) as
        { dashboard?: { update_nudge?: UpdateNudgeRecord } } | undefined
      return cfg?.dashboard?.update_nudge
    },
    // Cache the record the PATCH answered with: the route merges this verdict
    // into the saved skips, so a later candidate in this page session reads
    // the gateway's record, not this verdict alone, and needs no second read
    // that could fail. Cancel any in-flight refetch first — a focus-refetch
    // started before the click would otherwise resolve after this write and
    // put the pre-verdict record back.
    onSuccess: async (stored) => {
      await queryClient.cancelQueries({ queryKey: ['mc-config-update-nudge'] })
      if (stored) queryClient.setQueryData(['mc-config-update-nudge'], stored)
      else void queryClient.invalidateQueries({ queryKey: ['mc-config-update-nudge'] })
    },
  })

  // The gateway's apply endpoint answers `updating` BEFORE the work runs and
  // reports the rest (pull, build, pip, restart) over the update_progress
  // stream. A failure there — pip refusing the merged revision, a pull that
  // cannot fast-forward — would otherwise leave this modal on "restarting…"
  // for a restart that is never coming.
  const gwProgress = useAppSelector(s => s.dashboard.updateProgress)

  // This modal's own apply attempt: open from the click that sends the POST
  // until a synchronous rejection or a terminal progress step ends it. It is
  // NOT the POST's pending state — the gateway answers `updating` before the
  // worker runs, but the worker's own frames can still arrive before that
  // answer does (a merge that fails at once pushes `pulling` then `error` in
  // milliseconds), and an attempt that only opened on the answer would read
  // that failure as stale and spin forever. The ref is what the mutation
  // callbacks consult, because they run from closures older than the state.
  const attemptRef = useRef(false)
  const [attemptActive, setAttemptActive] = useState(false)
  const sawLiveStepRef = useRef(false)
  // Set by a click on "Update when I restart"; read by the restart guard below.
  const armClickedRef = useRef(false)
  // The status the store held when the arm was clicked; read when the arm answers.
  const statusAtClickRef = useRef<StatusData | null>(null)
  const beginAttempt = () => {
    attemptRef.current = true
    sawLiveStepRef.current = false
    setAttemptActive(true)
  }
  const endAttempt = () => {
    attemptRef.current = false
    setAttemptActive(false)
    setRestarting(false)
  }

  // Read at the moment a Restart request fails, not from this render's closure.
  const appStore = useAppStore()
  const gwApply = useMutation({
    // Update ARMS the update for the next start and restarts nothing; Restart goes
    // through the client's one work-in-flight confirmation (`api/client/updates.ts`).
    // The intent is fixed by the click (the mutate variable), never re-read from the
    // affordance: a status frame that reports the update armed flips the affordance
    // to 'restart' while the arm's own response is still on its way.
    mutationFn: (kind: 'arm' | 'restart') => (kind === 'restart' ? api.restartGateway() : api.applyUpdate()),
    // The attempt may already have ended on a terminal step that beat the
    // answer here; re-raising the restarting latch then would hide the
    // failure that just rendered. An armed update has nothing more to wait for.
    onSuccess: (data, kind) => {
      if (kind === 'arm') {
        endAttempt()
        // The restart guard below engages even when a status push already
        // reported the arm while the request was in flight: the answer can still
        // land between the two clicks of a double click.
        // The gateway writes the arm before it answers 202 {armed, version}, so
        // record that answer in the status store now instead of waiting for the
        // next status push (up to 5 s later). The store stays the one source of
        // truth, and the next push overwrites it as usual. Only when no frame
        // has replaced the status since the click: a frame that did is newer
        // than this answer (it may already show the arm, or its cancel).
        const answer = data as { armed?: boolean; version?: string } | undefined
        const current = appStore.getState().dashboard.status
        if (answer?.armed === true && answer.version && current && current === statusAtClickRef.current) {
          appStore.dispatch(sseStatus({ ...current, update_armed_version: answer.version }))
        }
      } else if (attemptRef.current) setRestarting(true)
    },
    onError: (e: unknown, kind) => {
      if (kind === 'arm') armClickedRef.current = false
      // The person declined the "work is running" confirmation: a quiet cancel.
      if (e instanceof WorkConfirmDeclined) {
        endAttempt()
        return
      }
      // A bare network failure is the gateway restarting out from under the
      // POST (the success path) only for a Restart request, and only once the
      // dashboard socket has dropped too: the gateway answers the Restart
      // before it restarts, so a failed request with the socket still connected
      // means the gateway is up and no restart is coming. Arming restarts
      // nothing, so there a transport failure is a plain failure to surface;
      // a server rejection (ApiError) means no worker ran. Either way the
      // attempt is over, so Dismiss and retry come back.
      // shortcut: a restart started elsewhere (another tab, Settings, the CLI)
      // can exec while this request is in flight, and its rejection can land
      // before the socket's close; the popup then shows "Update failed" during
      // a real restart until the reconnect reloads this tab. Upgrade to a
      // bounded re-check on the next disconnect if that window shows up.
      if (e instanceof ApiError || kind === 'arm' || appStore.getState().dashboard.connected) {
        endAttempt()
        setApplyError(
          (e instanceof ApiError && e.message) || i18nT('components.updateFoundModal.update_failed'),
        )
      } else if (attemptRef.current) {
        setRestarting(true)
      }
    },
  })

  // When the primary button turns into "Restart to update" after an arm
  // clicked here was answered, it ignores clicks for RESTART_GUARD_MS: the
  // same button now restarts the gateway, and the second click of a double
  // click on "Update when I restart" must not do that. A layout effect, so the
  // button is never painted enabled in between.
  const primaryIsRestart = candidate?.source === 'gateway' && candidate.affordance === 'restart'
  const [restartGuard, setRestartGuard] = useState(false)
  useLayoutEffect(() => {
    if (!armClickedRef.current || gwApply.isPending || !primaryIsRestart) return
    armClickedRef.current = false
    setRestartGuard(true)
  }, [primaryIsRestart, gwApply.isPending])
  useEffect(() => {
    if (!restartGuard) return
    const t = setTimeout(() => setRestartGuard(false), RESTART_GUARD_MS)
    return () => clearTimeout(t)
  }, [restartGuard])

  // Take the armed update back: the next start applies nothing.
  const gwCancelArm = useMutation({ mutationFn: () => api.disarmUpdate() })

  // Any dismissal is a snooze, never a plain close: an un-persisted dismiss
  // would re-interrupt on the next reload, and nagging is the one behaviour
  // this modal must not have. The close is gated on the PATCH succeeding —
  // closing optimistically would silently discard a failed write and produce
  // exactly that re-nag, with the user believing they answered.
  // Synchronous in-flight latch. `persist.isPending` only updates on the
  // NEXT render, so a handler run before that render (an Escape pressed right
  // after the click) still reads false while a PATCH is in flight — letting
  // Escape overwrite a pending skip with a snooze. A ref is immune to stale
  // closures: it is set before mutate() returns and read at call time.
  const persistInFlight = useRef(false)
  const verdict = (rec: UpdateNudgeVerdict) => {
    if (!candidate || restarting || persistInFlight.current) return
    // After a write already failed, dismissal degrades to session-only: the
    // user has SEEN the couldn't-save note, so closing without persistence is
    // informed — while re-gating every close on a write that keeps failing
    // holds a full-screen modal hostage over a config file.
    if (persistError) {
      setDismissedVersion(rec.version)
      return
    }
    persistInFlight.current = true
    persist.mutate(rec, {
      onSuccess: () => setDismissedVersion(rec.version),
      onError: () => setPersistError(i18nT('components.updateFoundModal.could_not_save_choice')),
      onSettled: () => { persistInFlight.current = false },
    })
  }
  const dismiss = () => { if (candidate && !required) verdict(snoozeRecord(candidate.version, Date.now() / 1000)) }
  const skip = () => { if (candidate && !required) verdict(skipRecord(candidate.version)) }

  // Escape snoozes through the page-wide Escape stack (#25202): the modal
  // opens over whatever was open, so one Escape closes only it. The layer is
  // armed in the commit that shows the modal (useEscapeLayer registers in a
  // layout effect), so a press made the moment it appears is not missed. A
  // required update has no layer, as it had no listener. A press from inside
  // another dialog in front (one that portals above this prompt) is that
  // dialog's.
  const dialogRef = useRef<HTMLDivElement>(null)
  useEscapeLayer(open && !required, e => {
    if (escapeFromAnotherDialog(e, dialogRef.current)) return 'yield'
    dismiss()
    return 'take'
  }, ESCAPE_PRIORITY.dialog)

  // Surface a background apply failure in the same slot a synchronous
  // rejection uses, and drop the restarting latch so the buttons come back:
  // the user can read the reason, retry, or dismiss. Only during this modal's
  // own attempt — an unrelated failed step from the About panel must not
  // rewrite a modal that never started an update — and only after a live step
  // of THIS attempt has been seen: the store holds the previous attempt's
  // terminal step until the worker's first push replaces it, so a retry would
  // otherwise read its predecessor's failure the instant it is clicked. The
  // worker always announces a live step before it can fail, and each frame is
  // its own store update, so the live step is observed even when the failure
  // follows it within the same millisecond.
  const gwProgressStep = gwProgress?.step ?? ''
  const gwProgressDetail = gwProgress?.detail ?? ''
  useEffect(() => {
    if (!attemptActive) return
    if (gwProgressStep !== 'failed' && gwProgressStep !== 'error') {
      if (gwProgressStep) sawLiveStepRef.current = true
      return
    }
    if (!sawLiveStepRef.current) return
    endAttempt()
    setApplyError(gwProgressDetail || i18nT('components.updateFoundModal.update_failed'))
  }, [attemptActive, gwProgressStep, gwProgressDetail])

  // A save failure is a verdict on ONE version's write, not a permanent
  // downgrade to session-only dismissal: left sticky, the NEXT release's
  // snooze/skip would silently bypass persistence and be lost on reload.
  const candidateVersion = candidate?.version ?? ''
  useEffect(() => {
    setPersistError('')
    setApplyError('')
    setCopyError('')
  }, [candidateVersion])

  // "Copied" is transient feedback, not a latch.
  useEffect(() => {
    if (!copied) return
    const t = setTimeout(() => setCopied(false), 2000)
    return () => clearTimeout(t)
  }, [copied])

  if (!open || !candidate) return null

  const notes = (candidate.source === 'gateway' ? gwCheck?.changes : candidate.notes)?.trim() || ''

  const copyCandidateCommand = async () => {
    const command = candidate.command || ''
    setCopyError('')
    setCopied(false)
    try {
      if (await copyToClipboard(command)) {
        setCopied(true)
        return
      }
    } catch {
      // The shared notice below gives the user the same recovery action for a
      // rejected Clipboard API call and a false legacy fallback result.
    }
    setCopyError(
      i18nT('pages.settings.aboutPanel.copy_failed_select_the_command_and_copy_it_manually'),
    )
  }

  const primary = () => {
    if (candidate.source === 'desktop') {
      // Consent to download. Progress rides the shared ['update-state'] cache
      // (top-bar pill), and the existing UpdateModal interrupts at
      // `downloaded` — the state change also closes this modal by itself.
      getUpdateApi()?.download?.()
      setDismissedVersion(candidate.version)
    } else if (candidate.affordance === 'apply' || candidate.affordance === 'restart') {
      setApplyError('')
      beginAttempt()
      armClickedRef.current = candidate.affordance === 'apply'
      statusAtClickRef.current = appStore.getState().dashboard.status
      gwApply.mutate(candidate.affordance === 'restart' ? 'restart' : 'arm')
    }
  }

  return (
    // The scrim is presentation, not a control: an ARIA button must not
    // contain interactive descendants, and with programmatic focus never
    // landing here a scrim keydown handler is unreachable anyway. Click-to-
    // dismiss needs no role; Escape covers keyboard dismissal.
    //
    // z-[65]: this modal renders inside the App shell's `relative z-[1]` root
    // (NOT portaled to the body-level overlay root like Modal), so it must sit above every
    // chat-page layer it would otherwise paint under -- the sessions flyout
    // (z-[59]), its drawer morph (z-[60]), the focus-peek rail toggle (z-[61])
    // and the focus-mode rail (inline z 62/63) -- and below the shell's z-[70]
    // toast/menu band and its z-[100] full-screen takeovers. Modal.tsx's z-[100]
    // is not the reference: it portals to a separate stacking context, while a
    // z-[100] here would tie a DOM-earlier takeover and win on document order.
    <div
      className="fixed inset-0 z-[65] bg-bg/80 backdrop-blur-xs flex items-center justify-center animate-rise p-safe"
      role="presentation"
      onClick={e => { if (e.target === e.currentTarget && !required) dismiss() }}
    >
      <UpdateFoundDialog
        dialogRef={dialogRef}
        label={required
          ? i18nT('components.updateFoundModal.update_required')
          : i18nT('components.updateFoundModal.update_available')}
      >
        <div className="flex items-center justify-between px-4 py-2.5 border-b border-border bg-bg-elevated">
          <div className="flex items-center gap-2">
            <Download className="lucide-inline text-accent" size={16} />
            <span className="text-sm font-semibold text-text">
              {required
                ? i18nT('components.updateFoundModal.update_required')
                : i18nT('components.updateFoundModal.update_available')}
            </span>
            {/* Where this update waits once the dialog is put away: a hint, not
                a step, so it sits in the info button beside the title. */}
            {!required && <InfoTip text={i18nT('components.updateFoundModal.you_can_update_anytime_from_settings_about')} />}
          </div>
          {!required && (
            <button
              type="button"
              className="text-muted hover:text-text cursor-pointer bg-transparent border-none disabled:opacity-50"
              onClick={dismiss}
              disabled={restarting || persist.isPending}
              aria-label={i18nT('components.updateFoundModal.dismiss')}
            >
              <X size={16} />
            </button>
          )}
        </div>

        <div ref={attachBody} data-testid="update-found-body" className={`min-h-0 overflow-y-auto px-4 py-3 text-sm text-text ${bodyEdges.bottom ? MORE_BELOW_MASK : ''}`}>
          <div ref={attachBodyContent}>
          {/* No body sentence where the one button names the version (the in-app
              Update): the title and that button say it all. */}
          {!(candidate.source === 'gateway' && candidate.affordance === 'arm') && (
          <p>
            {/* One interpolated key, not fixed JSX fragments: the version slot
                sits in locale-specific positions (sentence-medial in ja/ko,
                after the noun in ru), which hard-coded fragment order and
                ASCII joiner spaces cannot express. The bold wrapper is the
                NUMBERED tag <0> because the catalog integrity gate forbids
                letter-named closing tags in values. */}
            {candidate.sameAsRunning
              ? i18nT('pages.settings.aboutPanel.a_newer_version_is_available')
              : (
                <Trans
                  i18nKey="components.updateFoundModal.version_is_available"
                  values={{ version: candidate.displayVersion }}
                  components={[<span key="v" className="font-semibold" />]}
                />
              )}
          </p>
          )}
          {required && (
            // Why the modal cannot be dismissed. `update_min_version` is
            // non-empty whenever `update_required` is true (both authorities
            // return a floor or return not-required), so the note always
            // names the floor.
            <p data-testid="update-required-note" className="mt-2 text-[12px] text-danger">
              {i18nT('components.updateFoundModal.this_version_is_below_minimum', { version: gwMinVersion })}
            </p>
          )}
          {notes && (
            // MarkdownRenderer, matching Settings › About's changelog box:
            // gateway notes come straight from CHANGELOG.md — headers, bold,
            // nested lists — and a real release runs dozens of lines, so a
            // plain pre-wrap paragraph would print raw markdown syntax.
            <ReleaseNotesBox testId="update-found-notes" className="mt-2 max-h-[60vh] text-[13px] text-muted">
              <MarkdownRenderer content={notes} />
            </ReleaseNotesBox>
          )}
          {candidate.source === 'desktop' && (preferenceUnread ? (
            <ErrorNotice variant="inline" className="mt-2" message={i18nT('pages.settings.aboutPanel.auto_download_unreadable')}
              askAgent={!required} onHandoff={required ? undefined : () => setHandedOffVersion(candidate.version)}
              testId="update-found-preference-error" />
          ) : null)}
          {candidate.source === 'gateway' && candidate.affordance === 'arm' && (
            <div className="mt-2">
              <InAppUpdateFlow
                version={candidate.displayVersion}
                rawVersion={candidate.version}
                onHandoff={required ? undefined : () => setHandedOffVersion(candidate.version)}
                askAgent={!required}
              />
            </div>
          )}
          {candidate.image && (
            <p data-testid="update-found-image-note" className="mt-2 text-[12px] text-muted">
              {i18nT('components.updateFoundModal.this_container_pull_then_recreate')}
            </p>
          )}
          {candidate.source === 'gateway' && candidate.affordance === 'command' && (
            <code data-testid="update-found-command" className="block mt-2 text-[12px] bg-bg border border-border rounded-md px-2 py-1.5 overflow-x-auto whitespace-nowrap">
              {candidate.command}
            </code>
          )}
          {/* Agent handoff is session-only for voluntary prompts. A mandatory
              prompt keeps every dismissal path disabled. */}
          <ErrorNotice
            variant="inline"
            className="mt-2"
            message={applyError || null}
            askAgent={!required}
            onHandoff={required ? undefined : () => setHandedOffVersion(candidate.version)}
            testId="update-found-action-error"
          />
          <ErrorNotice
            variant="inline"
            className="mt-2"
            message={copyError || null}
            askAgent={!required}
            onHandoff={required ? undefined : () => setHandedOffVersion(candidate.version)}
            testId="update-found-copy-error"
          />
          {required && applyError && candidate.affordance === 'apply' && gwCommand && (
            // Escape hatch for the worst state: a mandatory update whose
            // in-process apply keeps failing would otherwise strand the user
            // behind this modal with only a retry button. The installer
            // command (already on the status frame) is the way out via a
            // terminal; the modal clears on its own once the gateway
            // restarts on the new version.
            <code data-testid="update-required-fallback-command" className="block mt-2 text-[12px] bg-bg border border-border rounded-md px-2 py-1.5 overflow-x-auto whitespace-nowrap">{gwCommand}</code>
          )}
          <ErrorNotice
            variant="inline"
            className="mt-2"
            message={persistError || null}
            askAgent={!required}
            onHandoff={required ? undefined : () => setHandedOffVersion(candidate.version)}
            testId="update-found-persist-error"
          />
          {restarting && <p className="mt-2 text-[12px] text-muted">{i18nT('components.updateFoundModal.updating_and_restarting')}</p>}
          {/* The gateway is down until it comes back on the new version: something to do meanwhile. */}
          {restarting && <WaitGame surface="card" className="mt-3 h-[min(15rem,32dvh)]" />}
          {candidate.affordance === 'restart' && !restarting && (
            <p data-testid="update-restart-ready-note" className="mt-2 text-[12px] text-muted">
              {gwArmedVersion && !gwRestartReadyForOffer
                ? i18nT('components.updateFoundModal.update_armed_note')
                : i18nT('components.updateFoundModal.update_installed_restart_note')}
              {gwArmedVersion && (
                <button
                  type="button"
                  data-testid="update-cancel-armed"
                  className="ml-2 underline text-muted hover:text-text bg-transparent border-none p-0 text-[12px] cursor-pointer"
                  onClick={() => gwCancelArm.mutate()}
                  disabled={gwCancelArm.isPending}
                >
                  {i18nT('components.updateFoundModal.cancel_update')}
                </button>
              )}
            </p>
          )}
          <ErrorNotice
            variant="inline"
            className="mt-2"
            message={gwApplyError ? i18nT('components.updateFoundModal.update_apply_failed', { error: gwApplyError }) : null}
            askAgent={!required}
            onHandoff={required ? undefined : () => setHandedOffVersion(candidate.version)}
            testId="update-apply-error-note"
          />
          <ErrorNotice
            variant="inline"
            className="mt-2"
            message={gwCancelArm.isError ? i18nT('components.updateFoundModal.cancel_update_failed') : null}
            report={gwCancelArm.isError ? reportForError(gwCancelArm.error) : undefined}
            askAgent={!required}
            onHandoff={required ? undefined : () => setHandedOffVersion(candidate.version)}
            testId="update-cancel-armed-error"
          />
          {!required && (
          <p className="mt-2 text-[12px] flex items-center gap-3">
            {/* Skip lives with the low-emphasis prose, keeping the footer at
                its two-action maximum — a three-button footer row makes the
                dismissal read as the primary choice. */}
            <button
              type="button"
              className="underline text-muted hover:text-text bg-transparent border-none p-0 text-[12px] cursor-pointer disabled:opacity-50 shrink-0"
              onClick={skip}
              disabled={restarting || persist.isPending}
            >
              {candidate.source === 'gateway' && gwManagedByCommand
                ? i18nT('components.updateFoundModal.dont_remind_me_about_version', { version: candidate.displayVersion })
                : i18nT('components.updateFoundModal.skip_this_version')}
            </button>
          </p>
          )}
          </div>
        </div>

        {/* flex-wrap: two localized buttons (de runs long) can exceed a 320px
            footer's content box; wrapping stacks them instead of clipping the
            leading action. */}
        <div className="flex flex-wrap items-center justify-end gap-2 px-4 py-2.5 border-t border-border bg-bg-elevated">
          {!required && (
          <button
            type="button"
            className="px-3 py-1.5 text-sm rounded-md border border-border text-text hover:border-border-strong bg-transparent cursor-pointer disabled:opacity-50"
            onClick={dismiss}
            disabled={restarting || persist.isPending}
          >
            {i18nT('components.updateFoundModal.remind_me_tomorrow')}
          </button>
          )}
          {candidate.source === 'gateway' && candidate.affordance === 'command' ? (
            <button
              type="button"
              className="flex items-center gap-1.5 px-3 py-1.5 text-sm rounded-md bg-accent text-accent-fg hover:opacity-90 cursor-pointer"
              onClick={copyCandidateCommand}
            >
              {copied ? <Check size={14} className="lucide-inline" /> : <Copy size={14} className="lucide-inline" />}
              {copied ? i18nT('components.updateFoundModal.copied') : i18nT('components.updateFoundModal.copy_command')}
            </button>
          ) : candidate.source === 'gateway' && candidate.affordance === 'arm' ? null : (
              <button
                type="button"
                className="px-3 py-1.5 text-sm rounded-md bg-accent text-accent-fg hover:opacity-90 cursor-pointer disabled:opacity-50"
                onClick={primary}
                disabled={gwApply.isPending || restarting || (restartGuard && primaryIsRestart)}
              >
                {candidate.source === 'desktop'
                  ? i18nT('components.updateFoundModal.download')
                  : restarting || gwApply.isPending
                    ? i18nT('components.updateFoundModal.updating')
                    : candidate.affordance === 'restart'
                      ? i18nT('components.updateFoundModal.restart_to_update')
                      : i18nT('components.updateFoundModal.update_when_i_restart')}
              </button>
            )}
        </div>
      </UpdateFoundDialog>
    </div>
  )
}

// Escape is this modal's layer on the Escape stack, which a required update
// never arms, so the trap is wired with Escape off and a stable no-op in its place.
const NO_ESCAPE = () => {}

/**
 * Keep keystrokes inside the dialog away from the page's global shortcuts, as
 * `Modal` does: one of those would open a second overlay whose own trap then
 * fights this one for focus. Escape is left alone; the Escape stack answers it.
 */
function isolateKeys(e: ReactKeyboardEvent) {
  if (e.key !== 'Escape') e.stopPropagation()
}

/**
 * The "update found" dialog node. Mounted only while the dialog is open, so the
 * focus trap's focus-in and focus-restore run on the dialog's own open and close.
 */
function UpdateFoundDialog({ dialogRef, label, children }: { dialogRef: RefObject<HTMLDivElement>; label: string; children: ReactNode }) {
  // Tab stays inside and focus returns on close.
  useDialogFocusTrap(dialogRef, NO_ESCAPE, { handleEscape: false })
  // Focus lands on the dialog node rather than its first control, so opening
  // it puts no focus ring on a button. Declared after the trap, so it runs
  // after the trap's focus-in and the trap still holds the element to restore.
  useEffect(() => {
    dialogRef.current?.focus()
  }, [dialogRef])
  return (
    // eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions -- the handler only stops keystrokes reaching page shortcuts; it performs no action, so there is nothing for a keyboard user to reach
    <div
      ref={dialogRef}
      tabIndex={-1}
      className={`${RELEASE_DIALOG_FRAME} overflow-hidden outline-hidden`}
      role="dialog"
      aria-modal="true"
      aria-label={label}
      onKeyDown={isolateKeys}
    >
      {children}
    </div>
  )
}
