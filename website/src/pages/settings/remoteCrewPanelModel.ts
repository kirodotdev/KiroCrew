/**
 * Settings -> Remote Crew: the launch-job predicates, the remembered launch-form
 * keys, the size tiers the launcher offers (from utils/crewSizeTiers),
 * and the sentences a sign-in failure is shown as. Pure logic, no JSX; read by
 * `RemoteCrewPanel.tsx` and its two component owners.
 */
import { queryOptions } from '@tanstack/react-query'
import {
  api,
  type LaunchJob,
} from '../../api/client'
import {
  BUILTIN_PROVISIONER_ID,
  launchIsInFlight,
} from '../../utils/remoteCrew'
import { i18nT } from '../../i18n/t'
import type { SizeTier } from '../../utils/crewSizeTiers'

/** A launch job the user is still waiting on (not yet a switchable crew). The
 *  status list is the shared one in utils/remoteCrew, so the Members page's
 *  cloud panel and this one classify a launch the same way. */
export const isInProgress = (j: LaunchJob) => launchIsInFlight(j.status)

/** The launcher policy, read before its copy button shows: Safari refuses a
 *  clipboard write that starts after the click has waited on the network. */
export const launcherPolicyQuery = queryOptions({
  queryKey: ['cloud', 'iam-policy'], queryFn: () => api.cloudIamPolicy(), retry: false,
})
export type LauncherPolicy = Awaited<ReturnType<typeof api.cloudIamPolicy>>

/** Remembered across navigation — see the state declarations for why. */
export const CLOUD_PROFILE_KEY = 'mc-cloud-profile'
export const CLOUD_REGION_KEY = 'mc-cloud-region'
// The launch form's third input. Persisted like the two above rather than held in
// the component, because every way out of this panel unmounts it — the agent
// hand-off's navigation, a sidebar click, the back button — and a size picked and
// then silently reset to the recommended default is a launch the user did not ask
// for.
export const CLOUD_SIZE_KEY = 'mc-cloud-size'
// Which provisioner the setup tab is drawing. Persisted for the same reason as
// the three fields above — every way out of this panel unmounts it, and silently
// reverting to the built-in EC2 launcher would put the user in front of a
// different form (and a different bill) than the one they chose.
export const CLOUD_PROVISIONER_KEY = 'mc-cloud-provisioner'
export const DEFAULT_REGION = 'us-east-1'

/** What the repeat-launch guard compares: the launch body with the provider the
 *  gateway will use filled in. An omitted id means the built-in one there, so a
 *  provider list that loads after a launch does not make the same settings look new. */
export function launchGuardKey(body: { provider_id?: string }): string {
  // provider_id goes first either way: JSON.stringify keeps insertion order.
  return JSON.stringify({ provider_id: BUILTIN_PROVISIONER_ID, ...body })
}

/** A launch that has reached a final state — nothing more will happen to it. */
const TERMINAL: LaunchJob['status'][] = ['done', 'failed', 'cancelled']
export const isTerminal = (j: LaunchJob) => TERMINAL.includes(j.status)

/** A cancelled launch whose instance is still being deleted: the gateway keeps the
 *  rollback step active until AWS confirms the delete (or it fails). */
export const isRemoving = (j: LaunchJob) => j.status === 'cancelled' && j.steps.some(st => st.state === 'active')

/** A cancelled launch keeps its My Crews row while its instance is deleted, and
 *  for LAUNCH_CARD_SHOWN_MS after the job's last write, so the row ends on how
 *  the removal went instead of vanishing while AWS is still deleting. */
export const cancelledRowShown = (j: LaunchJob, nowMs: number) =>
  j.status === 'cancelled' && (isRemoving(j) || j.updated_at * 1000 + LAUNCH_CARD_SHOWN_MS > nowMs)

/** The connect (register) step ran — the crew exists under My Crews, so a
 *  sign-in can be re-run against it rather than provisioning anything. */
export const isRegistered = (j: LaunchJob) => j.steps.some(st => st.key === 'connect' && st.state === 'done')

/** Connect is saved just before the import is activated, so a poll can also
 *  catch the signed-in, registered crew with its import still pending. */
export const isImportingMemory = (j: LaunchJob) => !isTerminal(j) && j.steps.some(st =>
  st.key === 'memory_import' && (st.state === 'active' ||
    (st.state === 'pending' && j.signin_detected === true && isRegistered(j))))

export const signinRetryInFlight = (j: LaunchJob) => !isTerminal(j) && isRegistered(j) && !isImportingMemory(j)

/** A launch whose host is being removed, or was, whatever the job is still doing:
 *  a sign-in retry can be waiting on a code for a machine that is being deleted. */
export const hostIsGoing = (j: LaunchJob) => !!j.removal_requested_at || !!j.removed_at

/** A host whose removal is under way: asked, not yet confirmed, and not failing. A
 *  failing one keeps its crew row's controls, so the owner can still act on it. */
export const hostBeingRemoved = (j: LaunchJob) => hostIsGoing(j) && !j.removed_at && !j.removal_failures

/** The launches whose "source archive left in S3" notice was closed in this browser,
 *  so each is said once. Newest last; only the last 50 are kept. */
export const SOURCE_LEFT_SEEN_KEY = 'mc-cloud-source-left-seen'

export function readSeenSourceLeft(): string[] {
  try {
    const v: unknown = JSON.parse(localStorage.getItem(SOURCE_LEFT_SEEN_KEY) ?? '[]')
    return Array.isArray(v) ? v.filter((x): x is string => typeof x === 'string').slice(-50) : []
  } catch {
    return []
  }
}

export function writeSeenSourceLeft(ids: string[]): void {
  try {
    localStorage.setItem(SOURCE_LEFT_SEEN_KEY, JSON.stringify(ids.slice(-50)))
  } catch {
    // Storage off or full: the notice is closed for this page only.
  }
}

/** A launch that created a crew but whose Kiro sign-in never confirmed. Such a
 *  crew is registered (Stop / Delete work) but a chat on it fails with "not
 *  logged in", so it must not read as ready to connect. One that is going has no
 *  machine to sign in on. */
export const needsSignin = (j: LaunchJob) =>
  isTerminal(j) && !!j.instance_id && !hostIsGoing(j) && j.signin_detected !== true && isRegistered(j) && !signinSkipped(j)

/** The owner chose to launch without the Kiro sign-in. A crew on another agent
 *  harness works without one, so this is not "Needs sign-in": the crew can sign
 *  in later from its own Settings. */
export const signinSkipped = (j: LaunchJob) => j.signin_skipped === true && j.signin_detected !== true

/** A finished launch's card closes by itself this long after its last write. */
export const LAUNCH_CARD_SHOWN_MS = 120_000

/** Ids of the finished launch cards closed in this browser, so a reload does not
 *  bring one back. Newest last; only the last 50 are kept. */
export const LAUNCH_DISMISSED_KEY = 'mc-cloud-launch-dismissed'
const LAUNCH_DISMISSED_MAX = 50

/** A card the reader may close: the launch finished, its crew is registered with no
 *  error, and its sign-in is confirmed with no code left, so it needs nothing more.
 *  A failed, cancelled or running launch, or one still waiting on sign-in, keeps it. */
export const launchCardDismissable = (j: LaunchJob) =>
  j.status === 'done' && isRegistered(j) && !j.error &&
  j.signin_detected === true && !j.signin && !needsSignin(j)

/** A card with a close control: a finished card that needs nothing more, or a
 *  failed one. Only the first closes by itself (`LAUNCH_CARD_SHOWN_MS`); a failed
 *  card stays, across leaving the page, until it is closed or the next launch
 *  replaces it. Closing a failed launch that left nothing (`left_nothing`) also
 *  deletes its record on the gateway, unless an app launched it. */
export const launchCardClosable = (j: LaunchJob) => launchCardDismissable(j) || j.status === 'failed'

export function readDismissedLaunches(): string[] {
  try {
    const v: unknown = JSON.parse(localStorage.getItem(LAUNCH_DISMISSED_KEY) ?? '[]')
    return Array.isArray(v)
      ? v.filter((x): x is string => typeof x === 'string').slice(-LAUNCH_DISMISSED_MAX)
      : []
  } catch {
    return []
  }
}

export function writeDismissedLaunches(ids: string[]): void {
  try {
    localStorage.setItem(LAUNCH_DISMISSED_KEY, JSON.stringify(ids.slice(-LAUNCH_DISMISSED_MAX)))
  } catch {
    // Storage full or off: the card still closes for this page.
  }
}

/** When the newest failed launch card closed in this browser was created (epoch
 *  seconds). No finished launch from then or before gets the card back, so closing
 *  one does not bring up an older one the panel would otherwise fall back to. */
export const LAUNCH_CLOSED_BEFORE_KEY = 'mc-cloud-launch-closed-before'

export function readLaunchesClosedBefore(): number {
  try {
    const v = Number(localStorage.getItem(LAUNCH_CLOSED_BEFORE_KEY))
    return Number.isFinite(v) ? v : 0
  } catch {
    return 0
  }
}

export function writeLaunchesClosedBefore(createdAt: number): void {
  try {
    localStorage.setItem(LAUNCH_CLOSED_BEFORE_KEY, String(createdAt))
  } catch {
    // Storage full or off: the card still closes for this page.
  }
}

/** Whether the Connect step's icon should read as waiting rather than done.
 *  What it answers is "is this crew signed in", NOT "is this job over" — a
 *  registered crew waiting on a code is unsigned for the whole approval, which
 *  is most of the time a user spends looking at the card. */
export const connectWaiting = (j: LaunchJob) => isRegistered(j) && j.signin_detected !== true && !signinSkipped(j)

/** The launch chose a company (IAM Identity Center) identity, so its code is
 *  approved through the organization's portal and not the Builder ID one.
 *  A job from an older gateway carries no `login_target` at all, which means
 *  Builder ID — it must not be told it has a company account it never had. */
export const isSsoLaunch = (j: LaunchJob) => !!j.login_target?.start_url

/** What Cancel actually destroys, which is not one thing.
 *
 *  During a sign-in retry the click only stops the Kiro sign-in — the instance and
 *  the crew row survive, and the job goes back to done. On a launch that has not
 *  registered yet it removes the instance being created. One word for both left
 *  the reader unable to tell which, so the label names the blast radius. The
 *  accessible name carries it too: an aria-label that still said "Cancel setup"
 *  would take the distinction back away from the readers who need it most. */
export function cancelCopy(job: LaunchJob) {
  // The import has no mid-write cancel. After it returns, cancel can remove the stack.
  if (isImportingMemory(job)) return null
  return isRegistered(job)
    ? {
      label: i18nT('pages.settings.remoteCrewPanel.cancel_sign_in'),
      aria: i18nT('pages.settings.remoteCrewPanel.cancel_sign_in_of', { tag: job.tag }),
      // Reading the label was the ONLY way to tell the two apart, so the reader
      // had to read carefully every time to avoid deleting the machine. The
      // destructive one is the danger button; this one is not.
      danger: false,
    }
    : {
      label: i18nT('pages.settings.remoteCrewPanel.cancel_remove_instance'),
      aria: i18nT('pages.settings.remoteCrewPanel.cancel_setup_remove_of', { tag: job.tag }),
      danger: true,
    }
}

export { HOURS_PER_MONTH, PRICE_REGION, SIZE_TIERS, X86_TIERS, type SizeTier } from '../../utils/crewSizeTiers'

// Full literal keys per tier so the i18n key-reference gate can verify them
// statically (a map-field indirection is opaque to it).
export const tierLabel = (key: SizeTier['family']) =>
  key === 'light'
    ? i18nT('pages.settings.remoteCrewPanel.tier_light')
    : key === 'balanced'
      ? i18nT('pages.settings.remoteCrewPanel.tier_development')
      : i18nT('pages.settings.remoteCrewPanel.tier_power')
export const tierWhy = (key: SizeTier['family']) =>
  key === 'light'
    ? i18nT('pages.settings.remoteCrewPanel.tier_light_why')
    : key === 'balanced'
      ? i18nT('pages.settings.remoteCrewPanel.tier_development_why')
      : i18nT('pages.settings.remoteCrewPanel.tier_power_why')

export const PRICING_CALCULATOR_URL = 'https://calculator.aws'
/** The CLI flag a size card names. It is typed into a terminal, so it is a code
 *  constant rendered verbatim, never a catalog value a translation could change. */
export const SIZE_FLAG = '--size'
// NOTE: the session-manager-plugin install command is NOT hardcoded here. It has to
// match the platform of the machine running the gateway — which may be a Linux host
// while this dashboard is open on a Mac — so the preflight response carries it.

/** A gateway failure in words a reader can act on.
 *
 *  `errMsg` yields whatever the transport said — "Failed to fetch", "504 Gateway
 *  Timeout", "NetworkError when attempting to fetch resource" — and pasting that
 *  into a sentence tells the reader nothing they can do. A recognised shape is
 *  replaced by a WHOLE sentence of its own (never a fragment dropped into another
 *  string: that is untranslatable). Anything unrecognised returns null, and the
 *  caller falls back to the message that carries the raw detail — a wrong guess
 *  is worse than the transport's own words.
 */
/** Whether the failure means the GATEWAY itself did not answer.
 *
 *  The agent chat is served by the same gateway, so a hand-off in this state
 *  offers a chat that cannot load. Same predicate as the unreachable sentence, so
 *  the copy and the hand-off decision can never disagree.
 */
export function gatewayIsDown(detail: string): boolean {
  return /failed to fetch|networkerror|network error|load failed|err_connection|unreachable|econnrefused/.test(
    detail.toLowerCase(),
  )
}

export function failureSentence(detail: string): string | null {
  const d = detail.toLowerCase()
  if (gatewayIsDown(d)) {
    return i18nT('pages.settings.remoteCrewPanel.failure_unreachable')
  }
  // Status codes and timeout wording only. A bare "gateway" would swallow every
  // message that merely NAMES the gateway ("disk quota exceeded on the gateway"),
  // which is the case this function must pass through untouched.
  if (/\b(502|503|504)\b|bad gateway|gateway time-?out|timeout|timed out/.test(d)) {
    return i18nT('pages.settings.remoteCrewPanel.failure_busy')
  }
  if (/\b(401|403)\b|unauthor|forbidden|expired/.test(d)) {
    return i18nT('pages.settings.remoteCrewPanel.failure_signed_out')
  }
  return null
}

/** What the last sign-in fetch/recheck for a job came back with, when it did not
 *  come back with a code. `not_signed_in_yet` is the gateway's 409
 *  `no_signin_pending` on a preserved code: the box was re-probed and the
 *  approval has not landed. `request_failed` is any other failure. */
export type SigninNotice =
  | { kind: 'not_signed_in_yet' }
  | { kind: 'request_failed'; detail: string }
