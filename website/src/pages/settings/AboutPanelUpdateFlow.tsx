/**
 * The About panel's update ACTIONS, each a self-contained control: the arm-and-approve
 * step-up a managed-venv gateway runs (`InAppUpdateFlow`), the request card an agent's
 * update ask raises on a packaged desktop install (`AgentUpdateRequestCard`), the
 * two-step `RestartGatewayButton`, and `copyCommand` plus the arm timings they share.
 * `AboutPanel.tsx` re-exports the five of these it exported before
 * (`AGENT_REQUEST_POLL_MS`, `AgentUpdateRequestCard`, `InAppUpdateFlow`,
 * `RestartGatewayButton`, `resolveUnarmedPhase`), so their importers keep that path.
 */
import { useEffect, useId, useRef, useState } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { RefreshCw, AlertCircle, GitBranch, ArrowUp, X, Download, Copy } from 'lucide-react'
import { Btn } from '../../components/ui'
import { useAppDispatch, useAppSelector, useAppStore } from '../../store'
import { WorkConfirmDeclined } from '../../utils/workInFlight'
import { useRestartRefusal } from '../../hooks/useRestartRefusal'
import { setUpdateProgress } from '../../store/dashboardSlice'
import { api, ApiError } from '../../api/client'
import { copyToClipboard } from '../../utils/clipboard'
import { usePaneOnline } from '../../lib/offlineReading'
import { offlineProps } from '../../utils/offline'
import ErrorNotice from '../../components/ErrorNotice'
import InfoTip from '../../components/InfoTip'
import { selectUpdateInstalling } from '../../components/UpdatePill'
import { reportForError, type ErrorReport } from '../../utils/errorReport'
import { i18nT } from '../../i18n/t'
import { fmtRelative } from '../../i18n/format'

/**
 * How long a primed Restart button stays armed.
 *
 * Long enough to read the changed label and click again, short enough that an
 * armed control does not sit there as a trap for an unrelated click a minute
 * later.
 */
const ARM_TIMEOUT_MS = 5000

/**
 * Consecutive `armStatus` poll failures before the armed panel says so. One or
 * two misses are the normal cost of a 5s poll on a flaky link and the local
 * countdown covers them; a run of them means the approval landing can no
 * longer be observed, which the user must hear rather than wait on forever.
 */
const ARM_POLL_FAILURE_THRESHOLD = 3

/**
 * True once ARM_POLL_FAILURE_THRESHOLD `armStatus` polls in a row have failed, each
 * counted once after its retries. Not `failureCount`: React Query restarts it at every
 * fetch, and the dashboard's retry policy gives a 5xx a single retry, so it stops at 2.
 */
export function useArmPollFailing({ dataUpdatedAt, errorUpdateCount }: { dataUpdatedAt: number; errorUpdateCount: number }): boolean {
  // Any answer ends the run, so the count restarts from the errors seen at the last one.
  const [runStart, setRunStart] = useState({ dataUpdatedAt, errorUpdateCount })
  if (runStart.dataUpdatedAt !== dataUpdatedAt) setRunStart({ dataUpdatedAt, errorUpdateCount })
  const failedPolls = runStart.dataUpdatedAt === dataUpdatedAt ? errorUpdateCount - runStart.errorUpdateCount : 0
  return failedPolls >= ARM_POLL_FAILURE_THRESHOLD
}
/**
 * How long `applying` waits for the apply's first progress push. An approval
 * starts the apply at once and it pushes within seconds, so an arm that went
 * away early with no push in this window was not approved (the request was
 * dismissed, or a restarted gateway forgot it), and the panel returns to its
 * start state instead of narrating an update that is not running.
 */
export const APPLY_START_GRACE_MS = 30_000
/**
 * How often the About panel asks the gateway whether an agent has requested an
 * update. Exported for tests, which shrink it to land several consecutive
 * failures inside a test budget without touching the failure threshold.
 */
export const AGENT_REQUEST_POLL_MS = { value: 5000 }

/**
 * Whether an approved in-app update of `offered` waits only for a restart:
 * 'installed' beside the running version, or 'armed' to install at the next
 * start (a gateway that runs from the stable link). Read from the status frame,
 * never a card's own phase, so a reload keeps it, and only a cancelled arm
 * brings Update back. Only the offered version counts: a Check that found a
 * newer build keeps its Update, even while the frame names the staged one.
 */
export function useInstalledAndWaiting(offered: string): 'installed' | 'armed' | null {
  const staged = useAppSelector(s =>
    s.dashboard.status?.update_restart_ready === true ? s.dashboard.status?.update_restart_ready_version || '' : '')
  const armed = useAppSelector(s => s.dashboard.status?.update_armed_version) || ''
  if (!offered) return null
  return staged === offered ? 'installed' : armed === offered ? 'armed' : null
}

/**
 * Copy a command and report the OUTCOME. `copyToClipboard` resolves `false`
 * when the legacy fallback fails without throwing (plain-HTTP remote gateway —
 * exactly the deployment these commands target) and rejects when both paths
 * are dead; either way painting "Copied" would tell the user their shell paste
 * is ready when the clipboard still holds something else.
 */
export async function copyCommand(
  text: string,
  setCopied: (v: boolean) => void,
  setFailed: (v: boolean) => void,
): Promise<void> {
  let ok = false
  try {
    ok = await copyToClipboard(text)
  } catch {
    ok = false
  }
  setCopied(ok)
  setFailed(!ok)
}

/**
 * Restart control with a two-step confirm.
 *
 * A restart drops every active session, so it must not fire on a single stray
 * click — but it is also recoverable (the gateway comes straight back), which is
 * why this is an armed button rather than the typed-token treatment reserved for
 * bulk-destructive actions.
 *
 * The arm auto-expires: an armed control left on screen becomes a trap for the
 * next click minutes later, when the user has forgotten what they armed. The
 * timer is cleared on unmount so a restart that navigates away cannot fire
 * `setState` on a dead component.
 *
 * Rendered at two call sites with the same behaviour and different emphasis, so
 * the confirm step cannot drift between them.
 *
 * `armedNote` is a line shown beside the button only while it is armed, and the
 * armed button's description, for a caller whose restart loses something the
 * user can still see (an unsaved form). Without it the button renders alone.
 *
 * `label` replaces the resting "Restart gateway" text, for a step whose one
 * button names what the restart brings ("Restart to use vX"). The confirm and
 * restarting texts are the same at every call site.
 *
 * `className` styles the resting button only; the armed step keeps its warn fill.
 */
export function RestartGatewayButton({
  primary,
  pending,
  restarting,
  onConfirm,
  testId,
  disabled,
  describedBy,
  armedNote,
  label,
  className,
}: {
  primary?: boolean
  pending: boolean
  restarting: boolean
  onConfirm: () => void
  testId: string
  /** Hold the restart back for a reason the caller shows beside it. */
  disabled?: boolean
  /** Id of the element that says why the button is disabled. */
  describedBy?: string
  armedNote?: string
  label?: string
  className?: string
}) {
  const [armed, setArmed] = useState(false)
  const noteId = useId()
  useEffect(() => {
    if (!armed) return
    const timer = window.setTimeout(() => setArmed(false), ARM_TIMEOUT_MS)
    return () => window.clearTimeout(timer)
  }, [armed])

  const busy = pending || restarting
  // An embedded pane offline cannot reach the gateway it would restart.
  const paneOnline = usePaneOnline()
  // A hold that lands mid-confirm drops the armed step, so the button never
  // comes back already one click from restarting (state adjusted in render,
  // React's pattern for a prop change; it settles in one pass).
  if ((disabled || !paneOnline) && armed) setArmed(false)
  const live = armed && !disabled
  const showNote = live && !!armedNote
  return (
    <>
      <Btn
        primary={primary && !live}
        className={live ? '!bg-[var(--warn)] !text-[var(--warn-fg)] hover:!opacity-80' : className}
        disabled={busy || disabled}
        aria-describedby={showNote ? noteId : describedBy}
        data-testid={testId}
        {...(paneOnline ? {} : offlineProps(false, i18nT('utils.offline.restart_gateway')))}
        // No static aria-label: the visible text IS the accessible name, and it is
        // what changes to announce the armed step. Pinning the label to "Restart
        // gateway" made a screen reader say the same thing on both clicks, hiding
        // the confirm from exactly the users who cannot see the colour change.
        onClick={() => {
          if (busy || disabled || !paneOnline) return
          if (!live) { setArmed(true); return }
          setArmed(false)
          onConfirm()
        }}
      >
        <RefreshCw size={13} className={`lucide-inline ${busy ? 'animate-spin' : ''}`} /> {restarting
          ? i18nT('pages.settings.aboutPanel.restarting')
          : live
            ? i18nT('pages.settings.aboutPanel.restart_confirm')
            : label || i18nT('pages.settings.aboutPanel.restart_gateway')}
      </Btn>
      {showNote && <span id={noteId} className="ml-2 text-[12px] text-warn-text">{armedNote}</span>}
    </>
  )
}

/** The in-app update flow for a managed-venv install (RFC OQ7 step-up).
 *
 * One line and one button per step (decision entry "the update panel is one
 * line and one button per step"). A newer release of this build's own channel
 * installs with the click: the gateway answers `status: "applying"` and the panel
 * shows the install's progress line. Every other arm (a channel move, a
 * downgrade, an overridden update source, a policy-managed host) records the
 * request server-side and yields the ONE command that can approve it, run on the
 * gateway host, where reading the nonce file proves an identity a dashboard
 * session does not have. The nonce itself never reaches this client.
 *
 * The phase machine is what keeps the post-approval story visible: a consumed
 * request (the poll answering `armed: false`) is the APPROVAL landing, so the
 * panel narrates `applying` from the shared update-progress push instead of
 * silently reverting to the Update button; a `failed` push pins the failure
 * with a retry, and no push at all within APPLY_START_GRACE_MS ends the
 * attempt, since an arm that vanished without approval starts nothing. Expiry is decided only by the local countdown reaching zero,
 * so a poll racing the consume can never misread an approval as an expiry.
 */
/**
 * Decide what an ARMED panel's poll answer of `armed: false` means. The wire
 * shape is ambiguous: a consumed request (approval landed) and a server-side
 * TTL lapse both read `armed: false`. A throttled background tab misses its
 * 1s countdown ticks, so the decremented counter alone would misread the
 * tab's own expiry as an approval and show "applying" forever — the decision
 * compares the absolute wall-clock deadline instead.
 */
export function resolveUnarmedPhase(deadlineMs: number, now: number): 'expired' | 'applying' {
  return now >= deadlineMs ? 'expired' : 'applying'
}

/**
 * The structured `code` of an arm refusal, or null when the body carries none.
 *
 * Read off the `code`, not the message: the message is the gateway's English
 * copy, reworded at will, and matching it would silently stop working the next
 * time it is. Any status: the refusals are 409s, but a failed write of the
 * request is a 500 with its own code. The body is the raw response, so a
 * non-JSON body (a proxy error page) must not throw here — an unreadable body
 * simply carries no code.
 */
function armRefusalCode(e: ApiError): string | null {
  try {
    const code = (JSON.parse(e.body) as { code?: unknown })?.code
    return typeof code === 'string' ? code : null
  } catch {
    return null
  }
}

/**
 * The user-facing line for an arm refusal code, or null for a code this bundle
 * does not know (a newer gateway's), whose own message is shown instead.
 * `arm_no_longer_offered`: nothing newer is available. `arm_offer_withdrawn`: the
 * clicked upgrade was withdrawn and the lane now sits below the running build, so
 * "already up to date" would be contradicted by the channel-move offer the next
 * status frame shows. `arm_check_failed` and `update_check_pending` (the gateway has
 * no check result yet, or the arm's own re-check failed): the
 * offer stands and trying again is the remedy; its line names the button by
 * `startLabel`, the button's own translated label at the time of the click.
 *
 * A `switch` with a literal key per arm, so the i18n key gate can resolve every key.
 */
function armRefusalText(code: string | null, startLabel: string): string | null {
  switch (code) {
    case 'arm_no_longer_offered': return i18nT('pages.settings.aboutPanel.arm_no_longer_offered')
    case 'arm_offer_withdrawn': return i18nT('pages.settings.aboutPanel.arm_offer_withdrawn')
    case 'arm_check_failed':
    case 'update_check_pending': return i18nT('pages.settings.aboutPanel.arm_check_failed', { label: startLabel })
    case 'arm_no_verdict': return i18nT('pages.settings.aboutPanel.arm_no_verdict')
    case 'arm_below_min_version': return i18nT('pages.settings.aboutPanel.arm_below_min_version')
    case 'arm_policy_managed':
    case 'arm_blocked_by_policy': return i18nT('pages.settings.aboutPanel.updates_managed_by_policy')
    case 'arm_wrong_shape': return i18nT('pages.settings.aboutPanel.arm_wrong_shape')
    case 'arm_failed': return i18nT('pages.settings.aboutPanel.arm_failed')
    default: return null
  }
}

/** The refusals that say the offer this arm was made against is gone. */
function isOfferGoneCode(code: string | null): boolean {
  return code === 'arm_no_longer_offered' || code === 'arm_offer_withdrawn'
}

export function InAppUpdateFlow({
  version,
  rawVersion,
  isChannelMove,
  onHandoff,
  askAgent = true,
}: {
  /**
   * The label on the Arm button, sent with the click as `offered`. The gateway
   * never arms it: it arms its own fresh raw `latest_version`, and reads
   * `offered` only to tell an upgrade click from a channel-move click. So this is
   * safe to pass folded and MUST be: the raw candidate of a promoted stable
   * release reads `0.4.1rc1`, and a button offering to "update to 0.4.1rc1" on
   * the stable channel names a prerelease that the user did not choose.
   */
  version: string
  /** Raw offered build for exact status matching; labels may fold stable versions. */
  rawVersion?: string
  /**
   * True when the target is the followed lane's release rather than a newer
   * build — i.e. this arm performs a channel MOVE, which is a downgrade by
   * construction (`channel_move_pending` is only true when the running build is
   * newer). Labelling that "Update to v0.4.1" while running v0.5.0rc3 is the
   * same direction-blind copy this change exists to remove.
   */
  isChannelMove?: boolean
  /** Close an overlay host after Ask Agent successfully navigates to chat. */
  onHandoff?: () => void
  /** Disable hand-off where an enforcement overlay must remain visible. */
  askAgent?: boolean
}) {
  const [phase, setPhase] = useState<'idle' | 'armed' | 'applying' | 'done' | 'failed' | 'expired' | 'ended'>('idle')
  const [armed, setArmed] = useState<{
    approveCommand: string
    /**
     * What the gateway ACTUALLY armed, folded for display. Not the same as the
     * `version` prop: the gateway re-checks the feed before arming, so a panel
     * whose verdict is hours old can offer v1 and arm the newer v2. The armed
     * copy names this one, or the approval installs a version the UI never
     * mentioned. Empty for a gateway that predates the field, and for an arm
     * adopted from the status read, which carries only the raw version.
     */
    versionDisplay: string
    /**
     * The version the button offered WHEN CLICKED. Captured rather than read
     * from the `version` prop: the arm's own re-check refreshes the cached
     * verdict, the next status frame moves the prop to the armed version, and a
     * note comparing against the live prop would vanish while it is being read.
     */
    offered: string
    expiresIn: number
    // Absolute wall-clock deadline. The decremented counter is display-only:
    // a throttled background tab fires the 1s tick rarely, so the counter can
    // sit far above zero long after the server TTL lapsed — every expiry
    // DECISION compares against this deadline instead.
    deadlineMs: number
  } | null>(null)
  // Mirror of `armed` for effects that must READ it without depending on it
  // (see the poll-decision effect below).
  const armedRef = useRef(armed)
  useEffect(() => {
    armedRef.current = armed
  }, [armed])
  // When this copy last put the "Update to" offer up; Infinity once it arms
  // itself. The arm is one gateway record shown by every copy of this flow, so a
  // copy showing the offer adopts a live arm another copy made, but only from an
  // answer read since then: an older one can predate an approval or expiry.
  const idleSince = useRef(Date.now())
  const [cmdCopied, setCmdCopied] = useState(false)
  const [cmdCopyFailed, setCmdCopyFailed] = useState(false)
  // The version a one-click install is installing, for the progress line before
  // the install's first frame names it.
  const [installing, setInstalling] = useState('')
  // The report rides with the message: a refusal worded from the catalog no longer
  // matches the journal entry the transport filed under the gateway's message,
  // and the agent hand-off needs that entry's endpoint, status and body.
  const [armError, setArmError] = useState<{ message: string; report?: ErrorReport }>({ message: '' })
  // The gateway refused to arm because the offer this panel is showing is gone.
  // Local, not derived from the status push: the refusal is a FRESHER fact than the
  // frame that produced the offer, and waiting for the push to catch up is exactly
  // the window where the panel contradicts itself. Reset when a new version is
  // offered (below) so one refusal cannot latch the control away for the session.
  const [offerVoid, setOfferVoid] = useState(false)
  // A NEW offer also retires an `arm_no_longer_offered` notice: it said nothing is
  // available, and left up it would sit above the new offer's button contradicting
  // it. Every other notice stays until the next click. `arm_offer_withdrawn`'s copy
  // announces exactly that next offer ("…which appears here"), and any other
  // failure (`arm_failed`, `arm_below_min_version`, …) can follow the arm's own
  // re-check moving the offer, so retiring it would erase why the click failed.
  const noticeRetiredByNextOffer = useRef(false)
  useEffect(() => {
    setOfferVoid(false)
    // A finished apply belongs to the version it installed: a newer offer gets
    // its own Update.
    setPhase(p => (p === 'done' ? 'idle' : p))
    if (noticeRetiredByNextOffer.current) setArmError({ message: '' })
    noticeRetiredByNextOffer.current = false
  }, [version])
  // The gateway's apply narrates over the shared update-progress push; render
  // it inline so the armed copy's "progress appears here" is literally true.
  const progress = useAppSelector(st => st.dashboard.updateProgress)
  // The start button's label, read by the button and by the `arm_check_failed`
  // notice that tells the user to press it again.
  const startLabel = version
    ? i18nT(isChannelMove
      ? 'pages.settings.aboutPanel.switch_to_version'
      : 'pages.settings.aboutPanel.update_to_version', { version })
    : i18nT('pages.settings.aboutPanel.update_when_i_restart')
  const dispatch = useAppDispatch()
  const appStore = useAppStore()
  const queryClient = useQueryClient()
  const arm = useMutation({
    // The offered version rides as the mutation variable so `onSuccess` records
    // what THIS click was made against (see `armed.offered`).
    // A click starts a fresh narrative, so progress left by a PRIOR attempt is
    // cleared BEFORE the request: a one-click install pushes its first frame as
    // soon as it starts, which can land before this answer does. Progress of an
    // install still running is not a prior attempt's: the gateway refuses this
    // click (`arm_busy`), and the running install's frames stay on screen.
    mutationFn: (offered: string) => {
      if (!selectUpdateInstalling(appStore.getState())) dispatch(setUpdateProgress(null))
      return api.armUpdate(offered)
    },
    onSuccess: (res, offered) => {
      if (res.status === 'applying' || res.status === 'armed') {
        // One click installed it (a newer release of this build's own channel):
        // no host approval, so the panel goes straight to the install's progress.
        // `armed` is a gateway on the stable link: it installs at the next start,
        // and its `done` frame has already been pushed.
        setArmError({ message: '' })
        setInstalling(res.version_display || offered)
        setPhase(res.status === 'armed' ? 'done' : 'applying')
      } else if (res.armed && res.approve_command) {
        setArmError({ message: '' })
        // A fresh arm starts a fresh narrative: clear any progress left by a
        // PRIOR attempt. Without this, a stale `failed` push instantly
        // bounces the new armed panel back to the failure screen, making
        // "Try again" a dead loop until some new push overwrites it.
        dispatch(setUpdateProgress(null))
        const expiresIn = res.expires_in ?? 600
        setArmed({
          approveCommand: res.approve_command,
          versionDisplay: res.version_display || '',
          offered,
          expiresIn,
          deadlineMs: Date.now() + expiresIn * 1000,
        })
        setPhase('armed')
        // Seed the shared arm-status read with this arm: copies showing the offer
        // adopt it now, and the poll below never mistakes an earlier `armed: false`
        // for this arm's approval. The seed can render before `phase` updates, so
        // stop adopting first: adopting its own arm would drop `versionDisplay`.
        // A read still in flight began before this arm; cancelling it (which
        // reverts synchronously) keeps its answer from landing over the seed.
        idleSince.current = Infinity
        void queryClient.cancelQueries({ queryKey: ['update-arm-status'] })
        queryClient.setQueryData(['update-arm-status'], {
          armed: true, managed_by: 'kirocrew', request_id: res.request_id, version: res.version,
          version_display: res.version_display, expires_in: expiresIn, approve_command: res.approve_command,
        })
      } else {
        setArmError({ message: res.error || i18nT('pages.settings.aboutPanel.update_failed') })
      }
    },
    onError: (e: unknown) => {
      // Every refusal the gateway codes is stated in the user's language; a code
      // this bundle does not know keeps the gateway's own detail.
      const code = e instanceof ApiError ? armRefusalCode(e) : null
      noticeRetiredByNextOffer.current = code === 'arm_no_longer_offered'
      setArmError({
        message: armRefusalText(code, startLabel)
          ?? (e instanceof ApiError ? e.message : i18nT('pages.settings.aboutPanel.update_failed')),
        report: reportForError(e),
      })
      // An offer-gone refusal is itself proof the offer is void: the gateway sends
      // it only when its own verdict says the clicked offer is gone. So stop
      // presenting the offer immediately (see the button below for why it must go)
      // rather than leaving it up until a later status frame happens to unmount
      // it. Every other refusal leaves the offer and its button up, so the click
      // can be tried again.
      if (isOfferGoneCode(code)) setOfferVoid(true)
      // NOT ALSO refetching the status here, though that would clear the page
      // heading and the "Update available" badge in the same beat. Refetching
      // (`api.status()` + `dispatch(sseStatus(...))`) makes the gateway's own verdict
      // arrive early (it already says nothing is available — that is why this
      // refusal fired), the whole offer unmounts, and the refusal NOTICE unmounts
      // with it, because the notice lives inside the offer. The user's click would
      // then remove the button and explain nothing, which is the report-as-a-bug
      // failure; a heading that lags one status frame is not. Fixing both at once
      // means hoisting the explanation above the offer's mount condition, which is
      // a page-level change rather than a panel one.
    },
  })
  // Countdown + liveness poll while ARMED. The count is cosmetic (the server
  // enforces the TTL); the poll is what notices the request being consumed —
  // approval happens in a terminal this tab cannot see.
  const isArmed = phase === 'armed'
  const canStart = phase === 'idle' || phase === 'expired' || phase === 'ended'
  useEffect(() => {
    if (!isArmed) return
    const tick = setInterval(() => {
      setArmed(a => {
        if (!a) return a
        // Derive the remaining time from the absolute deadline so a
        // throttled tab that missed ticks recovers the true remainder.
        const left = Math.ceil((a.deadlineMs - Date.now()) / 1000)
        if (left > 0) return { ...a, expiresIn: left }
        setPhase('expired')
        return a
      })
    }, 1000)
    return () => clearInterval(tick)
  }, [isArmed])
  // Liveness poll through react-query, enabled only while armed: a consumed
  // request (armed: false) is the approval landing. A single error is left to
  // retry on the next interval — the local countdown keeps running regardless —
  // but a run of ARM_POLL_FAILURE_THRESHOLD consecutive failures is surfaced
  // in the armed panel, because past that point the approval can land unseen.
  const armStatusQuery = useQuery({
    queryKey: ['update-arm-status'],
    queryFn: () => api.armStatus(),
    enabled: isArmed,
    refetchInterval: 5000,
  })
  const armPollFailing = useArmPollFailing(armStatusQuery)
  const polled = armStatusQuery.data
  const polledAt = armStatusQuery.dataUpdatedAt
  const refetchArmStatus = armStatusQuery.refetch
  // Each time the offer goes up (mount, Try again, an expiry, an apply that never
  // started), read the arm again: the dashboard's queries never go stale on their
  // own, and a refetch cancels any read that began before this moment.
  useEffect(() => {
    if (!canStart) return
    idleSince.current = Date.now()
    void refetchArmStatus()
  }, [canStart, refetchArmStatus])
  // Adopt a live in-app arm while the offer is up. The packaged-app lane
  // (`managed_by: 'electron'`) is the agent request card's, never this flow's. An
  // approval consumes the arm, so a live one postdates any progress in the store:
  // clear it as the arm click does.
  useEffect(() => {
    if (!canStart || polledAt < idleSince.current) return
    if (!polled?.armed || polled.managed_by !== 'kirocrew' || !polled.approve_command) return
    const expiresIn = polled.expires_in ?? 600
    dispatch(setUpdateProgress(null))
    setArmed({
      approveCommand: polled.approve_command,
      // What the pending record installs, never this copy's offer: the arm's own
      // re-check may have armed a newer release than the button named.
      versionDisplay: polled.version_display || polled.version || '',
      offered: version,
      expiresIn,
      deadlineMs: polledAt + expiresIn * 1000,
    })
    setPhase('armed')
  }, [canStart, polled, polledAt, version, dispatch])
  useEffect(() => {
    if (!isArmed || !polled) return
    if (!polled.armed) {
      // See resolveUnarmedPhase: consumed and expired are indistinguishable
      // on the wire, so the absolute deadline decides. Read the armed state
      // through a ref rather than an effect dependency -- an `armed`
      // dependency plus the re-anchor branch below (which builds a fresh
      // object every poll) would re-run this effect off its own write,
      // looping the render.
      const a = armedRef.current
      setPhase(a ? resolveUnarmedPhase(a.deadlineMs, Date.now()) : 'applying')
    } else if (typeof polled.expires_in === 'number') {
      const expiresIn = polled.expires_in
      // The server is authoritative for the TTL: re-anchor the deadline --
      // but only when the remainder actually moved, so a same-second poll
      // answer does not mint a fresh object and re-trigger consumers.
      setArmed(a =>
        a && a.expiresIn !== expiresIn
          ? { ...a, expiresIn, deadlineMs: Date.now() + expiresIn * 1000 }
          : a
      )
    }
  }, [isArmed, polled])
  // The apply's OUTCOME arrives on the progress push, not the poll.
  const progressStep = progress?.step
  useEffect(() => {
    if (phase !== 'applying' && phase !== 'armed') return
    if (progressStep === 'failed' || progressStep === 'error') setPhase('failed')
    // The apply finished. "Installed, restart to use it" is the status frame's
    // fact (`update_restart_ready`): the next status push carries it, and the
    // card above then renders Restart in place of this flow.
    else if (progressStep === 'done') setPhase('done')
  }, [progressStep, phase])
  // `done` holds only while the status agrees. The mark is not in the store at
  // the `done` push, so the frame on screen then is skipped; any later frame that
  // says the offered version neither is installed nor is armed for the next start
  // (a cancelled arm, an install of a version no longer offered) brings back Update.
  const status = useAppSelector(st => st.dashboard.status)
  const offeredInstalled = useInstalledAndWaiting(rawVersion || version)
  const statusAtDone = useRef<typeof status | undefined>(undefined)
  useEffect(() => {
    if (phase !== 'done') {
      statusAtDone.current = undefined
      return
    }
    if (statusAtDone.current === undefined) statusAtDone.current = status
    else if (status !== statusAtDone.current && !offeredInstalled) setPhase('idle')
  }, [phase, status, offeredInstalled])
  // `armed: false` before the deadline is read as the approval, but a dismissed
  // request or a gateway that restarted and forgot the arm answers the same. Only
  // an approval starts an apply, and arming cleared the progress, so `applying`
  // with no push inside the grace window means nothing is being installed.
  const applyStarted = progress != null
  useEffect(() => {
    if (phase !== 'applying' || applyStarted) return
    const timer = window.setTimeout(() => setPhase('ended'), APPLY_START_GRACE_MS)
    return () => window.clearTimeout(timer)
  }, [phase, applyStarted])
  const resetFailure = () => {
    setPhase('idle')
    setArmed(null)
    setCmdCopied(false)
    setCmdCopyFailed(false)
  }
  const runAction = () => {
    if (phase === 'armed' && armed) {
      void copyCommand(armed.approveCommand, setCmdCopied, setCmdCopyFailed)
      return
    }
    if (phase === 'failed') {
      resetFailure()
      return
    }
    if (phase !== 'applying') arm.mutate(version)
  }
  const rootTestId = phase === 'armed'
    ? 'in-app-update-armed'
    : phase === 'applying'
      ? 'in-app-update-applying'
      : phase === 'done'
        ? 'in-app-update-done'
        : phase === 'failed'
          ? 'in-app-update-failed'
          : 'in-app-update'

  return (
    <div className="flex flex-col gap-2" data-testid={rootTestId}>
      {/* Installing: one line. What happens next (the new version starts at
          the next restart, this page keeps working) is in the info button. */}
      {phase === 'applying' && (
        <p className="text-[13px] text-muted flex items-center gap-1.5 break-all" data-testid="apply-progress" role="status">
          <RefreshCw size={13} className="lucide-inline animate-spin shrink-0" />
          {i18nT('pages.settings.aboutPanel.installing_version', { version: installing || version })}
          <InfoTip text={i18nT('pages.settings.aboutPanel.applying_restart_note')} />
        </p>
      )}

      {/* `done` shows nothing of its own: the status read that follows puts the
          card's one Restart button here, and an arm for the next start shows
          its note above. */}

      {phase === 'failed' && (
        <ErrorNotice
          message={progress?.detail || i18nT('pages.settings.aboutPanel.update_failed')}
          askAgent={askAgent}
          onHandoff={onHandoff}
        />
      )}

      {canStart && (
        <>
          {phase === 'expired' && (
            <p className="text-[12px] text-muted" data-testid="arm-expired-note">
              {i18nT('pages.settings.aboutPanel.approval_window_expired')}
            </p>
          )}
          {phase === 'ended' && (
            <p className="text-[12px] text-muted" data-testid="arm-ended-note">
              {i18nT('pages.settings.aboutPanel.arm_ended_without_update', { label: startLabel })}
            </p>
          )}
          {/* The available step is the card's one line and this flow's one button:
              no intro and no installer fold-out (decision entry "the update panel
              is one line and one button per step"). Once the gateway has said the
              offer no longer exists, the button (below) stands down and this notice
              is the only claim left. What this component CANNOT reach is the
              "Update available" badge in the header and the heading above this
              panel: those are rendered from the status push, so they clear on its
              next frame rather than instantly. askAgent on: arming persists nothing
              client-side. */}
          <ErrorNotice message={armError.message} report={armError.report} askAgent={askAgent} onHandoff={onHandoff} testId="arm-error" />
        </>
      )}

      {phase === 'armed' && armed && (
        <>
          {/* The host-approval step: one line, the one command, and Copy (the
              button below). The line names WHAT was armed, not what the button
              offered: the gateway re-checks the feed as it arms, so on a panel
              whose verdict has gone stale the two differ, and the approval
              installs this one. The approval window still closes (the poll and
              the deadline decide `expired`), but no countdown is shown. */}
          <p className="text-[13px] text-text flex items-center gap-1.5" data-testid="armed-version">
            {/* The line names what the approval installs: the version the
                gateway armed. Why it takes the host is in the info button. */}
            {i18nT(isChannelMove
              ? 'pages.settings.aboutPanel.armed_run_this_to_switch'
              : 'pages.settings.aboutPanel.armed_run_this_to_install',
            { version: armed.versionDisplay || armed.offered })}
            <InfoTip text={i18nT('pages.settings.aboutPanel.armed_why_host')} />
          </p>
          <div className="p-2.5 bg-bg rounded-lg border border-border font-mono text-[12px] text-text break-all"
            data-testid="approve-command">
            {armed.approveCommand}
          </div>
          {cmdCopyFailed && (
            <ErrorNotice
              variant="inline"
              message={i18nT('pages.settings.aboutPanel.copy_failed_select_the_command_and_copy_it_manually')}
              askAgent={askAgent}
              onHandoff={onHandoff}
              testId="arm-copy-error"
            />
          )}
          {/* `error`, not `failureReason`: React Query clears the reason when each
              poll starts and keeps the error until the next answer. */}
          {armPollFailing && (
            <ErrorNotice
              variant="inline"
              message={i18nT('pages.settings.aboutPanel.arm_status_poll_failing')}
              report={reportForError(armStatusQuery.error)}
              askAgent={askAgent}
              onHandoff={onHandoff}
              testId="arm-poll-error"
            />
          )}
        </>
      )}

      {/* "You're already up to date" under a live "Update to v0.4.7" button is two
          contradictory statements on one screen, and the button is the dangerous
          half: pressing it can only fail the same way again. So a void offer takes
          the action away. Installing has its progress line and no button: there is
          nothing to press until it ends. */}
      {!(canStart && offerVoid) && phase !== 'done' && phase !== 'applying' && (
      <div>
        <Btn
          key="update-action"
          data-testid="in-app-update-action"
          primary={canStart}
          onClick={runAction}
          disabled={arm.isPending}
        >
          {phase === 'armed' ? (
            <><Copy size={13} className="lucide-inline" /> {cmdCopied
              ? i18nT('pages.settings.aboutPanel.copied')
              : i18nT('pages.settings.aboutPanel.copy_command')}</>
          ) : phase === 'failed' ? (
            i18nT('pages.settings.aboutPanel.try_again')
          ) : arm.isPending ? (
            /* Arming re-checks the feed before it answers, so this click can wait on
               a network round trip. Disabled alone reads as a dead button, so say
               what the wait is for -- the same spinner+label pair the status line
               and the Download button already use. */
            <><RefreshCw size={13} className="lucide-inline animate-spin" /> {i18nT('pages.settings.aboutPanel.checking_for_updates')}</>
          ) : (
            <>{isChannelMove
              ? <GitBranch size={13} className="lucide-inline" />
              : <ArrowUp size={13} className="lucide-inline" />} {startLabel}</>
          )}
        </Btn>
      </div>
      )}
    </div>
  )
}

/**
 * The installed step for a surface that hosts `InAppUpdateFlow` outside the About
 * card (the What's-new dialog): one button, "Restart to use vX". The About card and
 * the update dialog have their own restart controls; this is the same two-step
 * `RestartGatewayButton`, and `api.restartGateway` asks first when work would be cut.
 */
export function InstalledRestartStep({ version, onHandoff }: {
  /** Installed beside the running one, or armed to install at the next start: either way the restart brings it. */
  version: string
  /** Close the hosting overlay after Ask Agent navigates to chat. */
  onHandoff?: () => void
}) {
  const appStore = useAppStore()
  const [restarting, setRestarting] = useState(false)
  const [error, setError] = useState<{ message: string; report?: ErrorReport }>({ message: '' })
  // The 200 only hands the restart to its worker, which can still refuse it; that
  // verdict arrives as an `error`/`failed` progress step, as the About card hears it.
  // The worker can refuse before the 200 reaches this tab; a refused attempt must
  // not be reopened by its own late answer.
  const refusedRef = useRef(false)
  const restartRefusal = useRestartRefusal(detail => {
    refusedRef.current = true
    setRestarting(false)
    setError({ message: detail || i18nT('pages.settings.aboutPanel.restart_failed') })
  })
  const restart = useMutation({
    mutationFn: () => api.restartGateway(),
    onMutate: () => {
      refusedRef.current = false
      restartRefusal.begin()
    },
    onSuccess: () => { if (!refusedRef.current) setRestarting(true) },
    onError: (e: unknown) => {
      // The person declined the "work is running" confirmation: a quiet cancel.
      if (e instanceof WorkConfirmDeclined) return restartRefusal.end()
      // A failure while this tab is still connected means no restart is coming;
      // after the socket dropped it is the restart itself.
      if (e instanceof ApiError || appStore.getState().dashboard.connected) {
        restartRefusal.end()
        setError({ message: (e instanceof ApiError && e.message) || i18nT('pages.settings.aboutPanel.restart_failed'), report: reportForError(e) })
      } else setRestarting(true)
    },
  })
  return (
    <div className="flex flex-col gap-2" data-testid="in-app-update-installed">
      <div>
        <RestartGatewayButton
          primary
          pending={restart.isPending}
          restarting={restarting}
          onConfirm={() => { setError({ message: '' }); restart.mutate() }}
          testId="gateway-restart-installed"
          armedNote={i18nT('pages.settings.aboutPanel.restart_stops_replies')}
          label={i18nT('pages.settings.aboutPanel.restart_to_use_version', { version })}
        />
      </div>
      <ErrorNotice message={error.message} report={error.report} askAgent onHandoff={onHandoff} testId="gateway-restart-installed-error" />
    </div>
  )
}

/** An agent's request that this packaged desktop install be updated (issue #503).
 *
 * The gateway holds a REQUEST — version, who asked, when — and nothing else:
 * no nonce, no token, no endpoint that turns the request into an install. The
 * only control that installs is the click below, which drives the same
 * `update:download` → `update:install` IPC the ordinary update card drives.
 * So the human click IS the approval, made by a person who is present, and an
 * agent that arms a request (and can read it — it is not secret) gains exactly
 * the ability to have this card appear. That is what makes agent
 * self-approval impossible by construction rather than by fence.
 *
 * Rendered only on a packaged install (`managed_by: "electron"` on the arm
 * projection) and only while a request is live. Two answers, side by side: a
 * prompt that offers only the affirmative control for the whole TTL is
 * pressure, not consent, and declining is the cheaper mistake — the agent can
 * ask again and nothing was installed.
 */
export function AgentUpdateRequestCard({
  request,
  foundVersion,
  busy,
  panelError,
  onInstall,
  onDeclined,
}: {
  request: { request_id?: string; version?: string; requested_by?: string; armed_at?: number; expires_in?: number }
  /** What the app's updater actually found, if a check has run. */
  foundVersion?: string
  busy: boolean
  /**
   * A failure the PANEL owns and the card must show, with the failed request's
   * report when there is one: the request poll failing repeatedly, or the
   * download the card started being refused. The card's own Decline failure is
   * tracked inside.
   */
  panelError?: { message: string; report?: ErrorReport }
  onInstall: () => void
  onDeclined: () => void
}) {
  const [error, setError] = useState<{ message: string; report?: ErrorReport }>({ message: '' })
  const decline = useMutation({
    // Bound to the request this card RENDERED: a stale click must not remove a
    // newer request the user has not seen.
    mutationFn: () => api.dismissUpdateArm(request.request_id || ''),
    onSuccess: () => { setError({ message: '' }); onDeclined() },
    onError: (e: unknown) => setError({ message: i18nT('pages.settings.aboutPanel.agent_request_decline_failed'), report: reportForError(e) }),
  })
  // Anchor a deadline on each poll answer and tick locally, so the countdown
  // moves every second instead of jumping with the 5s poll.
  const serverExpires = typeof request.expires_in === 'number' ? request.expires_in : null
  const [deadlineMs, setDeadlineMs] = useState<number | null>(null)
  useEffect(() => {
    setDeadlineMs(serverExpires === null ? null : Date.now() + serverExpires * 1000)
  }, [serverExpires])
  const [nowMs, setNowMs] = useState(() => Date.now())
  useEffect(() => {
    if (deadlineMs === null) return
    const tick = setInterval(() => setNowMs(Date.now()), 1000)
    return () => clearInterval(tick)
  }, [deadlineMs])
  const expiresIn = deadlineMs === null ? null : Math.max(0, Math.floor((deadlineMs - nowMs) / 1000))
  const requested = request.version || ''
  // The requester named a version the feed does not offer. Still the human's
  // call — the card installs what the feed HAS — but say so, or the click
  // would appear to install one thing and install another.
  const differs = !!requested && !!foundVersion && requested !== foundVersion
  const askedAt = typeof request.armed_at === 'number' ? new Date(request.armed_at * 1000) : null
  // The TTL is a day, so a minutes:seconds counter would read "1439:58".
  // Humanize from the deadline instead — "in 24 hours", "in 3 minutes" — and
  // let the same deadline drive the 1 s re-render below.
  const expiresAt = deadlineMs === null ? null : new Date(deadlineMs)
  return (
    <div className="p-3 bg-bg rounded-lg border border-border flex flex-col gap-2" data-testid="agent-update-request">
      <span className="text-[13px] font-medium text-text flex items-center gap-1.5">
        <AlertCircle size={13} className="lucide-inline text-warn" />
        {i18nT('pages.settings.aboutPanel.agent_request_heading')}
      </span>
      <span className="text-[12px] text-muted" data-testid="agent-update-request-body">
        {requested
          ? i18nT('pages.settings.aboutPanel.agent_request_body_version', {
            who: request.requested_by || i18nT('pages.settings.aboutPanel.agent_request_unknown_requester'),
            version: requested,
          })
          : i18nT('pages.settings.aboutPanel.agent_request_body_latest', {
            who: request.requested_by || i18nT('pages.settings.aboutPanel.agent_request_unknown_requester'),
          })}
        {askedAt && !isNaN(askedAt.getTime()) ? ` · ${fmtRelative(askedAt)}` : ''}
      </span>
      {panelError && (
        <ErrorNotice message={panelError.message} report={panelError.report} askAgent testId="agent-update-request-panel-error" />
      )}
      {differs && (
        <span className="text-[12px] text-muted" data-testid="agent-update-request-differs">
          {i18nT('pages.settings.aboutPanel.agent_request_feed_differs', { requested, found: foundVersion })}
        </span>
      )}
      {expiresAt !== null && expiresIn !== null && (
        <span className="text-[12px] text-muted" data-testid="agent-update-request-countdown">
          {i18nT('pages.settings.aboutPanel.agent_request_expires', {
            when: fmtRelative(expiresAt, { now: nowMs, style: 'long' }),
          })}
        </span>
      )}
      <ErrorNotice message={error.message} report={error.report} askAgent testId="agent-update-request-error" />
      <div className="flex items-center gap-2">
        {/* The button names the version it will actually deliver. When the feed
            offers something other than what was requested, "Install & restart"
            alone leaves the one click this card exists for unanswerable —
            the reader cannot tell which version they are saying yes to. */}
        <Btn primary data-testid="agent-update-request-install" disabled={busy || decline.isPending} onClick={onInstall}>
          {busy
            ? <RefreshCw size={13} className="lucide-inline animate-spin" />
            : <Download size={13} className="lucide-inline" />}{' '}
          {foundVersion
            ? i18nT('pages.settings.aboutPanel.agent_request_install_version', { version: foundVersion })
            : i18nT('pages.settings.aboutPanel.agent_request_install')}
        </Btn>
        <Btn data-testid="agent-update-request-decline" disabled={busy || decline.isPending} onClick={() => decline.mutate()}>
          <X size={13} className="lucide-inline" />{' '}
          {i18nT('pages.settings.aboutPanel.agent_request_decline')}
        </Btn>
      </div>
    </div>
  )
}
