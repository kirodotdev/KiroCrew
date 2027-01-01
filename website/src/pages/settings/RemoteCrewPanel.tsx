/**
 * RemoteCrewPanel — Settings → Remote Crew. One page, three sections, and an
 * Add Crew modal:
 *
 *   1. "My Crews" — the machines you can switch to from the top header: the
 *      connected/added instances, any in-progress cloud launch (a durable
 *      gateway job, drawn as a "Setting up" row) and your own relay Crews
 *      (`PersonalRelayCrewRows`, "Private"). Cloud-launched crews are told
 *      apart from hand-added ones by correlating each SSM instance's target id
 *      with a launch job's `instance_id`, so cloud rows can offer the cloud
 *      lifecycle (Stop / Delete-by-tag) that a plain tunnel row cannot.
 *   2. "Shared with me" — the Shared Crews this person can open over the relay
 *      (`SharedCrewsCards`).
 *   3. "Settings" — Auto-connect crews and the default destination crew.
 *
 * "+ Add Crew" opens a modal with two choices: "Set up a new Crew" (an AWS
 * prerequisite checklist from the cloud preflight, a launch form that spins up a
 * cloud-hosted crew on the user's OWN AWS account, then a progress card that
 * polls the launch job) and "Connect a machine you have" (the add form). Both
 * forms' state lives in this panel and the store, so closing the modal keeps it.
 *
 * The instance CRUD (connect / disconnect / diagnose / remove) and the
 * enable/disable gate mirror InstancesPanel; the add-existing form and the
 * StatusBadge are reused from it directly.
 *
 * This file keeps the panel component; its parts live in sibling owners:
 * `remoteCrewPanelModel.ts` (launch-job predicates, size tiers, remembered keys),
 * `RemoteCrewPanelLaunch.tsx` (the launch cards, the Setting up row and the
 * sign-in block), `RemoteCrewPanelSetupCards.tsx` (the setup form's two cards),
 * `RemoteCrewPanelSections.tsx` (the sections and the Add Crew modal) and
 * `RemoteCrewPanelCrewRow.tsx` (one crew row, the turn-API URL field).
 */
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import SharedCrewsCards, { PersonalRelayCrewRows, usePersonalRelayCrews } from '../../components/SharedCrewsCards'
import { subscribeRemoteCrewPanelAdd } from '../../components/remoteCrewsWindowStore'
import {
  Server,
  RefreshCw,
  Stethoscope,
  AlertTriangle,
  Plus,
  X,
} from 'lucide-react'
import {
  api,
  ApiError,
  isAuthExpiredError,
  type InstanceView,
  type LaunchJob,
  type CloudPreflight,
  type CloudCoords,
} from '../../api/client'
import {
  BUILTIN_PROVISIONER_ID,
  WARM_SET_CAP_AUTO_CEILING,
  hasDashboardPane,
  launchIsInFlight,
  usesSsmTransport,
} from '../../utils/remoteCrew'
import { Card, Btn } from '../../components/ui'
import ErrorNotice, { HiddenWhileWaiting } from '../../components/ErrorNotice'
import StatusNotice from '../../components/StatusNotice'
import { useViewerIsNotOwner } from '../../hooks/sharedCrew/useSharedCrew'
import ErrorBoundary from '../../components/ErrorBoundary'
import {
  announceChainedCrew,
  clearChainRefusal,
  readChainRefusal,
  subscribeChainRefusal,
} from '../../lib/chainAnnounce'
import {
  BUILTIN_REMOTE_PROVISIONER_KINDS,
  canRenderRemoteProvisionerKind,
  getRemoteProvisionerRenderer,
} from '../../components/remoteProvisionerRenderers'
import type { ErrorReport } from '../../utils/errorReport'
import { parseErrorCode, parseErrorField, reportForError } from '../../utils/errorReport'
import { saveFailureText } from '../../api/apiError'
import { RawTunnelError, tunnelErrorReport, tunnelErrorSummary } from './remoteCrewTunnelError'
import { reportInstanceFailure } from '../../utils/instanceFailureReport'
import { isInstancesDisabledError } from '../../utils/instancesDisabled'
import { readPersistedString, usePersistedString } from '../../hooks/usePersistedString'
import { readCompanySignIn, rememberCompanySignIn, sameCompanyPortal } from '../../utils/companySignIn'
import { useGatewayPlatform } from '../../hooks/useGatewayPlatform'
import { useSelectInstance } from '../../hooks/useSelectInstance'
import { useLaunchMemorySource } from './useLaunchMemorySource'
import { RemoteCrewWindowsNotice } from './RemoteCrewWindowsNotice'
import { copyToClipboard } from '../../utils/clipboard'
import { useAppDispatch, useAppSelector, useAppStore } from '../../store'
import { removeWarm, setActiveId, setCrewEditForm, setCrewLaunchDraft, dropLaunchedCrewDraft, type CrewLaunchDraft } from '../../store/instancesSlice'
import { setCrewEnabled } from '../../lib/crewEnabled'
import { clearConnectBackoff } from '../../lib/connectBackoff'
import { i18nT } from '../../i18n/t'
import { Trans } from 'react-i18next'
import { AddInstanceForm } from './InstancesPanel'
import { RemoteCrewRestartBanner } from './RemoteCrewPanelRestartBanner'
import { CrewVersionsReadError } from './CrewVersionStatus'
import {
  instanceFormFromView,
} from './InstanceFormFields'
import {
  isInProgress, CLOUD_PROFILE_KEY, CLOUD_REGION_KEY, CLOUD_SIZE_KEY, CLOUD_PROVISIONER_KEY,
  DEFAULT_REGION, launchGuardKey, isTerminal, isRemoving, isRegistered, signinRetryInFlight, needsSignin, hostIsGoing, type SizeTier, SIZE_TIERS, X86_TIERS,
  hostBeingRemoved, readSeenSourceLeft, writeSeenSourceLeft,
  type SigninNotice, cancelledRowShown,
  LAUNCH_CARD_SHOWN_MS, launchCardClosable, launchCardDismissable, readDismissedLaunches, writeDismissedLaunches,
  readLaunchesClosedBefore, writeLaunchesClosedBefore, type LauncherPolicy,
} from './remoteCrewPanelModel'
import {
  CopyPolicyAction, ProvisionerCard, SettingUpRow, LaunchProgressCard, type CopyAnswer,
} from './RemoteCrewPanelLaunch'
import { CREW_SWITCH_HINT_ID, CrewRow } from './RemoteCrewPanelCrewRow'
import { RemoveMemoryChoiceField, useRemoveMemory } from './RemoteCrewPanelRemoveMemory'
import { LaunchFormCard, PrereqCard, type CopyAnswers, type CopyTarget, type IdentityUnknownCause, type StartUrlProblem } from './RemoteCrewPanelSetupCards'
import { AddCrewModal, CrewSection, RemoteCrewSettingsSection, UseRemoteCrewToggle, type AddCrewMode } from './RemoteCrewPanelSections'
export { TurnUrlField } from './RemoteCrewPanelCrewRow'

/** The shape of an AWS Region name, e.g. us-east-1 or us-gov-west-1. The gateway validates it again. */
const AWS_REGION_RE = /^[a-z]{2}(-[a-z]+)+-\d{1,2}$/
/** Account types the server reads but suggests no identity for; any other is 'no_answer'. */
const IDENTITY_UNKNOWN_CAUSES: Partial<Record<string, IdentityUnknownCause>> = {
  IamIdentityCenter: 'no_portal',
  ExternalIdP: 'work_account',
}

export function RemoteCrewPanel({ openAdd = false, onAddClosed, onAddOpenChange }: {
  /** Open with Add a Crew's first step on top. */
  openAdd?: boolean
  /** Add closed or unavailable; keep the panel for a crew, pending launch, or gate. */
  onAddClosed?: (keepPanel: boolean) => void
  /** Let a containing window stand down while Add a Crew owns dismissal/focus. */
  onAddOpenChange?: (open: boolean) => void
} = {}) {
  const queryClient = useQueryClient()
  const dispatch = useAppDispatch()
  // The Add Crew modal: closed (null), choosing, or showing one of its forms.
  // A `kirocrew://remote-crew/add` link remounts this panel to show the add form
  // it filled in, so a mount that finds the link's values not yet taken by the
  // form opens on that form (the same test AddInstanceForm scrolls on).
  const appStore = useAppStore()
  const [addMode, setAddMode] = useState<AddCrewMode | null>(() => {
    const forms = appStore.getState().instances.crewForms
    return forms?.addLink && forms.add === null ? 'connect' : openAdd ? 'choose' : null
  })
  useEffect(() => subscribeRemoteCrewPanelAdd(() => {
    setAddMode(mode => mode ?? 'choose')
  }), [])
  const addOpen = addMode !== null
  // Any provisioner's accepted launch keeps progress visible when Add closes.
  // Reset per opening, independently of the built-in form's de-duplication key.
  const launchAccepted = useRef(false)
  useLayoutEffect(() => { if (addOpen) launchAccepted.current = false }, [addOpen])
  // Match Modal's layout-phase Escape listener: protect the parent before a
  // keystroke can reach it, and release it if this panel unmounts.
  useLayoutEffect(() => {
    onAddOpenChange?.(addOpen)
    return () => onAddOpenChange?.(false)
  }, [addOpen, onAddOpenChange])
  // The setup form's queries run only while it is on screen, as they did on its tab.
  const tab = addMode === 'setup' ? 'setup' : 'crews'

  // Setup-tab form + preflight state. `checkedProfile`/`checkedRegion` are the
  // committed values the preflight ran against, so typing a profile does not
  // hammer AWS on every keystroke — a check fires on first open, on blur, and on
  // the explicit Re-check.
  //
  // Both are persisted: this panel unmounts when you visit another Settings
  // section, and losing the profile meant more than retyping — `checkedProfile`
  // fell back to '', so the next probe silently tested the AWS CLI *default*
  // profile and reported someone else's expired credentials. The committed
  // mirrors seed from the same keys on this first render so the very first probe
  // uses the remembered account. Profile and region are names, not secrets —
  // the panel's own copy promises the profile NAME is all that is kept.
  const [profile, setProfile] = usePersistedString(CLOUD_PROFILE_KEY, '')
  const [region, setRegion] = usePersistedString(CLOUD_REGION_KEY, DEFAULT_REGION)
  const [checkedProfile, setCheckedProfile] = useState(() => readPersistedString(CLOUD_PROFILE_KEY, ''))
  const [checkedRegion, setCheckedRegion] = useState(() => readPersistedString(CLOUD_REGION_KEY, DEFAULT_REGION))
  // Opened when the REMEMBERED size lives inside it. Derived rather than persisted
  // on its own: the extra tiers are behind this disclosure, so a remembered x86
  // size with the section closed would drive the launch while its card was not on
  // screen — a worse failure than the reset, because nothing shows what is selected.
  const [showMoreSizes, setShowMoreSizes] = useState(
    () => X86_TIERS.some(t => t.key === readPersistedString(CLOUD_SIZE_KEY, 'balanced')),
  )
  const [persistedSize, setSizeKey] = usePersistedString(CLOUD_SIZE_KEY, 'balanced')
  // A value written by an older build — or naming a tier since removed — must not
  // select a tier that no longer exists: every card would render unselected while
  // the launch still carried the stale id.
  const sizeKey = (
    SIZE_TIERS.some(t => t.key === persistedSize) || X86_TIERS.some(t => t.key === persistedSize)
      ? persistedSize
      : 'balanced'
  ) as SizeTier['key']
  // The provisioner the setup tab draws. '' means "not chosen yet", which resolves
  // to the first renderable row below.
  const [persistedProvisioner, setProvisionerId] = usePersistedString(CLOUD_PROVISIONER_KEY, '')
  /** What each copy button answered; a press replaces its own answer alone. */
  const [copies, setCopies] = useState<CopyAnswers>({})
  // The Kiro identity the crew signs in as. Preselected from the launching
  // machine's own sign-in (an Identity Center user gets their organization's
  // portal, not the Builder ID one) and overridable; the server re-validates.
  // `identity_region` is the IAM Identity Center region — NOT the EC2 region.
  // Seeded from the reader's own unlaunched choice when the store holds one
  // (crewForms.launch): that choice is theirs, so it counts as touched and the
  // inherited identity does not overwrite it.
  const heldLaunchDraft = useAppSelector(s => s.instances.crewForms?.launch ?? null)
  const [launchDraft] = useState(heldLaunchDraft)
  const identityDraft = launchDraft?.identity ?? null
  const [identityMode, setIdentityMode] = useState<'builder_id' | 'identity_center'>(identityDraft?.mode ?? 'builder_id')
  // With no held draft, the fields start from the last company sign-in submitted
  // on this browser (here or in the Kiro sign-in form), so a reload or gateway
  // restart does not empty them. This fills the fields only; it does not pick the
  // Identity Center option or count as the reader's choice.
  const [identityStartUrl, setIdentityStartUrl] = useState(() => identityDraft?.start_url ?? readCompanySignIn().startUrl)
  const [identityRegion, setIdentityRegion] = useState(() => identityDraft?.region ?? readCompanySignIn().region)
  const [subnetId, setSubnetId] = useState(launchDraft?.subnet_id ?? '')
  // Sign in to Kiro on the new crew. On by default; a crew on another agent
  // harness works without it, so the reader may turn it off.
  const [signinOnLaunch, setSigninOnLaunch] = useState(launchDraft?.signinOnLaunch ?? true)
  // An offered EC2 instance type picked instead of a tier; '' = the tier. Kept
  // in the held draft with the subnet, so a hand-off to the agent keeps it.
  const [customType, setCustomType] = useState(launchDraft?.instance_type ?? '')
  const identityTouched = useRef(identityDraft !== null)
  // Render-visible twin of the ref: an explicit choice must re-render the
  // Launch gate even when it re-selects the already-checked default.
  const [identityChosen, setIdentityChosen] = useState(identityDraft !== null)
  // Every sign-in input the reader touches is their choice, and it ends the
  // wait for the inherited identity.
  const chooseIdentity = (patch: { mode?: 'builder_id' | 'identity_center'; startUrl?: string; region?: string }) => {
    identityTouched.current = true
    setIdentityChosen(true)
    if (patch.mode !== undefined) setIdentityMode(patch.mode)
    if (patch.startUrl !== undefined) setIdentityStartUrl(patch.startUrl)
    if (patch.region !== undefined) setIdentityRegion(patch.region)
  }
  // Only a sign-in choice the reader made is kept: the inherited preselection
  // is read again on the next visit anyway.
  const currentLaunchDraft = useMemo<CrewLaunchDraft | null>(
    () => (subnetId || identityChosen || !signinOnLaunch || customType
      ? {
          subnet_id: subnetId,
          identity: identityChosen ? { mode: identityMode, start_url: identityStartUrl, region: identityRegion } : null,
          ...(!signinOnLaunch ? { signinOnLaunch: false } : {}),
          ...(customType ? { instance_type: customType } : {}),
        }
      : null),
    [subnetId, identityChosen, identityMode, identityStartUrl, identityRegion, signinOnLaunch, customType],
  )
  // Held on every edit, like the add form, so every exit keeps it.
  useEffect(() => { dispatch(setCrewLaunchDraft(currentLaunchDraft)) }, [dispatch, currentLaunchDraft])
  // The draft the last built-in launch was sent with, so its success drops that
  // draft and not one typed while the request was in flight.
  const sentLaunchDraft = useRef<CrewLaunchDraft | null>(null)
  // The exact body of the last built-in launch that the gateway accepted. While
  // the form still holds that same body, Launch stays off: a second click would
  // start a second, identical crew. Changing any field, or choosing "Launch
  // another crew", turns it back on.
  const sentLaunchKey = useRef<string | null>(null)
  const [launchedKey, setLaunchedKey] = useState<string | null>(null)
  const identityQuery = useQuery({
    queryKey: ['cloud-identity'],
    queryFn: api.cloudIdentity,
    // The account can change between two visits, or in a terminal while the form is
    // open: an old answer would keep Builder ID picked for a Work account.
    gcTime: 0,
    staleTime: 0,
    refetchOnWindowFocus: true,
    retry: false,
  })
  useEffect(() => {
    // Follow the inherited identity until the user makes a choice.
    if (identityTouched.current) return
    const suggested = identityQuery.data?.suggested_target
    if (suggested?.start_url) {
      setIdentityMode('identity_center')
      setIdentityStartUrl(suggested.start_url)
      // A remembered region belongs to the remembered portal. When this
      // computer names a different portal, that region would be a guess, so
      // the field goes back to empty and Launch waits for the right one.
      if (!sameCompanyPortal(suggested.start_url, readCompanySignIn().startUrl)) setIdentityRegion('')
    } else if (suggested) {
      setIdentityMode('builder_id')
    }
  }, [identityQuery.data])
  // Mirrors normalize_start_url on the backend, which is the authority: the
  // scheme may be omitted (https is assumed), the host is any valid DNS name
  // (Identity Center portals live in other partitions and on custom domains,
  // not only <org>.awsapps.com), and characters that would be unsafe on the
  // remote shell are refused. The form decides whether Launch is enabled, and
  // names the backend rule a typed URL breaks so the field can say why.
  const identityStartUrlProblem = ((): StartUrlProblem | null => {
    const v = identityStartUrl.trim()
    if (!v) return 'empty'
    if (/[\s"'`$\\;&|<>(){}[\]*?!~#]/.test(v)) return 'characters'
    if (/^[a-z][a-z0-9+.-]*:\/\//i.test(v) && !/^https:\/\//i.test(v)) return 'not_https' // http:, ftp:, ...
    const bare = v.replace(/^https:\/\//i, '')
    const authority = bare.split('/')[0]
    if (authority.includes('@')) return 'credentials'
    if (/:\d+$/.test(authority)) return 'port'
    return /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+(\/[^?#]*)?$/i.test(bare)
      ? null
      : 'not_a_url'
  })()
  const identityStartUrlOk = identityStartUrlProblem === null
  const identityRegionOk = AWS_REGION_RE.test(identityRegion.trim())
  // The EC2 region is checked the same way before Launch: an empty field would
  // otherwise go out as '' and the gateway would quietly pick its own default,
  // while the field's example text made it look like us-east-1 had been chosen.
  const regionOk = AWS_REGION_RE.test(region.trim())
  // Until the launching computer's identity has been READ (or the user has
  // made a choice themselves), the Builder ID default is a placeholder, not a
  // decision: a returning operator with satisfied prerequisites could click
  // Launch inside that window and send no target, and an Identity Center
  // preselection that lands a moment later would have been ignored. A read
  // that could not answer -- the server reports `discovery: 'unknown'`, or the
  // request itself failed -- is the same placeholder: nothing is known about
  // this computer's sign-in, so the inline notice explains it and Launch waits
  // for the user to pick by hand. An Identity Center user whose whoami timed
  // out must not be launched as Builder ID by a preselection they never saw
  // was a guess.
  const identityUnknown = identityQuery.isError || identityQuery.data?.discovery === 'unknown'
  // The server reports the two unknown causes distinctly: `identity` is null
  // when whoami did not answer, and carries the Identity Center account type
  // when the sign-in was read but its portal address was not. The notice names
  // the one that happened rather than handing the user the disjunction.
  // A Work account was read too, but no new Crew can sign in with one.
  const identityUnknownCause: IdentityUnknownCause | null =
    identityQuery.data?.discovery === 'unknown'
      ? IDENTITY_UNKNOWN_CAUSES[identityQuery.data.identity?.account_type ?? ''] ?? 'no_answer'
      : null
  const identityResolving = (identityQuery.isPending || identityUnknown) && !identityChosen
  // While nothing is known and the user has not chosen, no radio renders
  // checked: a checked Builder ID beside a gate that says "choose" reads as a
  // choice already made. A read identity (or the user's own click) shows one.
  const identityRadioShown = identityChosen || !identityUnknown
  const identityOk =
    !identityResolving && (identityMode === 'builder_id' || (identityStartUrlOk && identityRegionOk))
  const loginTargetBody = identityMode === 'identity_center'
    ? { login_target: { license: 'pro' as const, start_url: identityStartUrl.trim(), region: identityRegion.trim() } }
    : {}
  const [activeLaunchId, setActiveLaunchId] = useState<string | null>(null)
  const [confirmDeleteTag, setConfirmDeleteTag] = useState<string | null>(null)
  const [confirmRemoveId, setConfirmRemoveId] = useState<string | null>(null)
  // What Remove does with the crew's memory in the Kiro account.
  const removeMemory = useRemoveMemory()
  // The same choice for Delete on a crew Kiro Crew launched. Its own state: a
  // Remove and a Delete can be waiting for confirmation on two rows at once.
  const deleteMemory = useRemoveMemory()
  // Only one crew is editable at a time: two open forms on the same list would
  // let the user save conflicting ports without ever seeing the clash.
  const [editingId, setEditingId] = useState<string | null>(null)
  // Unsaved work in the open form. Swapping rows would unmount it and lose typed
  // host/port corrections silently, so the swap is refused instead.
  // The unsaved edit itself, keyed by crew — NOT a boolean. The form unmounts
  // whenever the crew list does (switching to the setup tab is enough) AND when
  // the error → agent hand-off navigates out of Settings entirely, and a guard can
  // only refuse the exits it knows about. Holding it in the store rather than in
  // this component means the work outlives every one of those exits without a
  // guard per exit, and without a serialised copy that would have to be
  // re-measured against a server record on the way back.
  // `seq` counts REBASES, and is used as the form's React key: adopting the current
  // record rewrites the draft's values, and a mounted form cannot re-seed itself.
  const editDraft = useAppSelector(s => s.instances.crewForms?.edit ?? null)
  // Which row's Edit was refused, not a bare flag: the refusal has to render at
  // the row the user actually clicked. Shown once at the bottom of the Card it
  // could sit off-screen in a long crew list, so the click looked like a no-op.
  const [editBlockedId, setEditBlockedId] = useState<string | null>(null)
  // Tags whose delete has been accepted by the gateway but not yet confirmed by AWS.
  // The DELETE endpoint returns `cleanup: "pending"` the moment the CloudFormation
  // delete is *requested* — the local registry row is only dropped minutes later, by
  // the gateway's background teardown watcher, once AWS reports DELETE_COMPLETE. Until
  // then the row is still returned by listInstances(), so without this the row simply
  // reappears unchanged after the click and looks like nothing happened. We remember
  // the tag to (a) show a "Deleting…" state on its row and (b) poll the list so the
  // row disappears on its own when the teardown finishes.
  const [deletingTags, setDeletingTags] = useState<Set<string>>(new Set())
  const [actionErr, setActionErr] = useState<string | null>(null)
  // The raw text a connect failure's plain sentence stands in for, shown folded under
  // `actionErr` only while `actionErr` is still that sentence (`for`).
  const [actionErrRaw, setActionErrRaw] = useState<{ for: string; text: string; report?: ErrorReport } | null>(null)
  // A launch refused for its subnet: shown under the Subnet ID field, not at the top.
  const [subnetErr, setSubnetErr] = useState<string | null>(null)
  // A crew connected HERE that the gateway showing this page declined to adopt as
  // a tab of its own. Separate from `actionErr` because the connect succeeded:
  // folding it in would report a working crew as a failed connect.
  // Read from the module store, not from state set by a listener mounted here: the
  // host answers while the user is watching the crew connect, and this panel may
  // be closed by then. See `chainAnnounce.ts`.
  const chainRefusalNotice = useSyncExternalStore(
    subscribeChainRefusal,
    readChainRefusal,
    readChainRefusal,
  )
  const chainRefusal = chainRefusalNotice
    ? chainRefusalNotice.reason || i18nT('pages.settings.instancesPanel.unknown_error')
    : null
  // The last sign-in fetch/recheck outcome, for the job it belongs to. Rendered
  // inside that job's sign-in block, beside the button that produced it.
  const [signinNotice, setSigninNotice] = useState<({ jobId: string } & SigninNotice) | null>(null)
  // `kind` decides the surface: only `warn` (a negative ladder verdict, or the
  // tunnel's own `status.error`) is an error. `ok` / `info` describe a state that
  // has not gone wrong — healthy, or simply not connected yet — and render as a
  // status note, never as a red ErrorNotice with an agent hand-off. Mirrors
  // InstancesPanel's classification.
  // `id`, `wasConnected` and `listAt` (the list's `dataUpdatedAt` when the verdict
  // landed) let the note go once that crew connects after it was taken
  // (auto-connect included): a "not installed" verdict beside a Connected row tells
  // the user to fix what is already fixed.
  const [diagNote, setDiagNote] = useState<{ kind: 'ok' | 'info' | 'warn'; text: string; id: string; wasConnected: boolean; listAt: number } | null>(null)
  // The diagnosis note's own report, so the hand-off carries the ladder's verdict
  // code and probe chain rather than the `id: reason` string on screen. Held as an
  // object because message text is not an identity: two crews unreachable the same
  // way produce byte-identical prose.
  const [diagReport, setDiagReport] = useState<ErrorReport | null>(null)
  const [restartPending, setRestartPending] = useState(false)
  // Set by a turn-off or turn-on made here, so the other state's copy of the switch takes focus.
  const focusSwitch = useRef(false)
  const offSettings = useRef<HTMLDivElement>(null)
  const onSettings = useRef<HTMLDivElement>(null)

  const errMsg = useCallback(
    (e: unknown, fallback: string) => (e instanceof ApiError ? e.message : e instanceof Error ? e.message : fallback),
    [],
  )

  const instancesQuery = useQuery({
    queryKey: ['instances'],
    queryFn: () => api.listInstances(),
    // A delete only *requests* the teardown; the row is dropped later by the gateway's
    // background watcher once AWS confirms. Without polling the list would never
    // refetch again after the click's one invalidation, so the row would sit there
    // until an unrelated refetch. Poll while any delete is in flight, then stop.
    refetchInterval: () => (deletingTags.size > 0 ? 4000 : false),
  })
  // Keyed on the gateway's `instances_disabled` code, not the message text, so
  // an owner-only or Slack-origin 403 shows as a load error, not as "turned off".
  const disabled = isInstancesDisabledError(instancesQuery.error)
  // Only the window's add-only open steps back to the gate. On Settings an add
  // link's values wait in the open form until management is turned on.
  useEffect(() => {
    if (!openAdd || !disabled || !addOpen) return
    setAddMode(null)
    onAddClosed?.(true)
  }, [openAdd, disabled, addOpen, onAddClosed])
  // The relay answers every remote caller `instances_disabled`, and the switch is the host's own config.
  const { notOwner } = useViewerIsNotOwner()
  // The person's own relay Crews are rows of My Crews, whose empty text waits for their list; Shared with me lists the rest.
  const { crews: personalRelayCrews, settled: relayCrewsSettled, refresh: refreshRelayCrews } = usePersonalRelayCrews()
  // Any OTHER failure is a load error, not "you have no crews": rendering the
  // empty state over it would tell the user their crews are gone.
  // Both queries gate the crew list: a row's cloud-vs-manual identity comes from the
  // Enabled (data present, no 403) but not active => the flag was set after the
  // gateway started, so tunnels cannot be opened until it restarts. Connect would
  // return 503. Same distinction InstancesPanel draws.
  const needsRestart = !disabled && instancesQuery.data?.active === false

  const launchesQuery = useQuery({
    queryKey: ['cloud', 'launches'],
    queryFn: () => api.cloudLaunches(),
    // Owner-only; a non-owner 403 just yields no cloud rows.
    enabled: !disabled,
    refetchInterval: q => {
      const jobs = (q.state.data as { jobs?: LaunchJob[] } | undefined)?.jobs ?? []
      return jobs.some(j => isInProgress(j) || isRemoving(j)) ? 4000 : false
    },
  })

  const launches = useMemo(() => launchesQuery.data?.jobs ?? [], [launchesQuery.data])
  const inProgress = useMemo(() => launches.filter(isInProgress), [launches])
  // Moves when the next cancelled launch's row is due to close (`cancelledRowShown`).
  const [rowClock, setRowClock] = useState(() => Date.now())
  useEffect(() => {
    const due = launches
      .filter(j => !isRemoving(j) && cancelledRowShown(j, rowClock))
      .map(j => j.updated_at * 1000 + LAUNCH_CARD_SHOWN_MS)
    if (due.length === 0) return
    const t = setTimeout(() => setRowClock(Date.now()), Math.max(0, Math.min(...due) - Date.now()))
    return () => clearTimeout(t)
  }, [launches, rowClock])

  // An OLDER gateway POSIX-gates the read-only launch-history route too, so a
  // Windows host answers 400 posix_host_required for it. That is not a load
  // failure — the gateway is refusing a capability, not failing to read — and
  // letting it reach `loadError` below replaced the entire crew list, hand-added
  // SSH rows included, with a cloud-provisioning error and no way to connect,
  // edit or remove anything. Current gateways answer the route on every
  // platform; this keeps the panel usable against one that does not.
  //
  // Safe to proceed with no launch history — and it does NOT rest on the host
  // having no cloud crews, which a carried-over config dir would break. The row
  // itself does not assume: an SSM target with no matching job renders as
  // `unverifiedCloud`, keeping the confirm step and the copy about what Remove
  // does not do.
  const cloudUnsupported =
    launchesQuery.error instanceof ApiError &&
    launchesQuery.error.status === 400 &&
    parseErrorCode(launchesQuery.error.body) === 'posix_host_required'

  // Both queries gate the crew list: a row's cloud-vs-manual identity comes from the
  // launch history, and the two destructive actions are NOT interchangeable. Treating
  // absent launch data as [] makes a real cloud crew render as "added by you", whose
  // trash button is a single unconfirmed click that unregisters the instance and
  // leaves the EC2 stack running and billing, invisible to the dashboard. So the list
  // waits until both are known, and surfaces either failure instead of guessing.
  const loadError =
    !disabled && (instancesQuery.isError || (launchesQuery.isError && !cloudUnsupported))
  const authExpired =
    isAuthExpiredError(instancesQuery.error) || isAuthExpiredError(launchesQuery.error)
  // The list notice's text, also given to the Refresh beside it (HiddenWhileWaiting).
  const loadErrorMessage = loadError ? errMsg(instancesQuery.error ?? launchesQuery.error, i18nT('pages.settings.instancesPanel.unknown_error')) : null
  const listLoading = !disabled && (instancesQuery.isLoading || launchesQuery.isLoading)

  // `activeLaunchId` is component state, so navigating away and back loses it while
  // the gateway keeps driving the job. Falling back to the persisted in-progress job
  // is what makes "Keeps running if you leave this page" true for the sign-in step:
  // without it the device code and verification link — the only way to finish setup —
  // are unreachable after a remount, and the user's only recovery is cancel-and-relaunch.
  //
  // A job that FINISHED without a confirmed sign-in needs the same treatment: the
  // gateway keeps its prompt alive on purpose (it clears job.signin only once sign-in
  // is confirmed), so restricting the fallback to in-progress jobs left the surviving
  // code unreachable — the crew is registered but never signed in, and the one screen
  // that could fix it renders nothing.
  //
  // Falling back to the newest persisted job (launches[0] — the API returns them
  // created-at descending) rather than only jobs that still carry a prompt: a launch
  // that FAILED or was reaped on restart has no signin, so gating on `!!j.signin`
  // hid its failure card after a reload — including the "check your crews, it may
  // still be running" warning for a stack that could still be billing.
  const effectiveLaunchId = activeLaunchId ?? inProgress[0]?.id ?? launches[0]?.id ?? null

  const launchStatusQuery = useQuery({
    queryKey: ['cloud', 'launch', effectiveLaunchId],
    queryFn: () => api.cloudLaunchStatus(effectiveLaunchId as string),
    enabled: !!effectiveLaunchId,
    refetchInterval: q => {
      const job = q.state.data as LaunchJob | undefined
      return job && (launchIsInFlight(job.status) || isRemoving(job)) ? 3000 : false
    },
  })
  // The one copy of that launch the whole panel reads: whichever of the polled detail
  // and the list was written later. The poll stops when a launch ends, so what happens
  // to its host after that (a removal) shows in the list alone.
  const launchDetail = useMemo(() => {
    const polled = launchStatusQuery.data ?? null
    const listed = polled ? launches.find(j => j.id === polled.id) : undefined
    return listed && polled && listed.updated_at > polled.updated_at ? listed : polled
  }, [launches, launchStatusQuery.data])

  // Which provisioners this gateway offers, and which of them this frontend can
  // draw. The stock build gets exactly one row (`aws_ec2`, drawn by the cards
  // below), so the selector never appears and this tab is unchanged. Fetched only
  // on the setup tab, because that is the only place it decides anything.
  const provisionersQuery = useQuery({
    queryKey: ['cloud', 'provisioners'],
    queryFn: () => api.cloudProvisioners(),
    enabled: tab === 'setup' && !disabled,
  })

  // Built-in first, then the edition's own in the order the server sent them: the
  // core-drawn launcher is the one every deployment has, so it is the default a
  // user who has never chosen lands on.
  const provisioners = useMemo(() => {
    const rows = provisionersQuery.data?.provisioners ?? []
    const drawable = rows.filter(p => canRenderRemoteProvisionerKind(p.kind))
    const builtin = (BUILTIN_REMOTE_PROVISIONER_KINDS as readonly string[])
    return [...drawable.filter(p => builtin.includes(p.kind)), ...drawable.filter(p => !builtin.includes(p.kind))]
  }, [provisionersQuery.data])

  // A remembered id the gateway no longer offers must not leave the tab drawing
  // nothing: fall back to the first renderable row, exactly as an unset choice
  // does. `null` while the list is unknown (loading or failed), which is what
  // keeps the built-in form the answer in those cases — the stock build never
  // depends on this query succeeding.
  const selectedProvisioner =
    provisioners.find(p => p.id === persistedProvisioner) ?? provisioners[0] ?? null
  // The user chose a lane the gateway has since stopped offering. Surfaced as a
  // line above the form rather than swallowed: the fallback puts them in front
  // of a different form, and a different bill, than the one they picked.
  const staleChoice =
    persistedProvisioner !== '' && provisioners.length > 0 && selectedProvisioner?.id !== persistedProvisioner
  // The gateway answered and none of its lanes is one this frontend can draw
  // (an edition withdrew the built-in and this frontend predates its renderer).
  // Drawing the EC2 cards here would offer a Launch that the server refuses
  // with `unknown_provisioner`; a notice says why there is nothing to launch.
  const noDrawableLane = provisionersQuery.isSuccess && provisioners.length === 0
  // The fallback for an UNKNOWN list is the built-in form, so a failed or
  // still-loading query renders the EC2 cards rather than an empty tab.
  const builtinProvisioner =
    selectedProvisioner === null
    || (BUILTIN_REMOTE_PROVISIONER_KINDS as readonly string[]).includes(selectedProvisioner.kind)
  // A custom type is the built-in lane's alone: the gateway refuses
  // `instance_type` on any other id, a second `aws_ec2`-kind row included. On
  // such a lane the picker is hidden and the pick is not sent; it stays in the
  // draft, so switching back restores it. An UNKNOWN list sends no id, which
  // the gateway reads as the built-in lane.
  const customTypeOffered = selectedProvisioner === null || selectedProvisioner.id === BUILTIN_PROVISIONER_ID
  const launchCustomType = customTypeOffered ? customType : ''
  const registeredProvisioner = builtinProvisioner || selectedProvisioner === null
    ? undefined
    : getRemoteProvisionerRenderer(selectedProvisioner.kind)

  // The built-in launcher is POSIX-only and the server refuses it on Windows
  // before any AWS call, so a known-Windows gateway runs no check at all.
  const windowsGateway = useGatewayPlatform() === 'windows'
  const preflightQuery = useQuery({
    queryKey: ['cloud', 'preflight', checkedProfile, checkedRegion],
    queryFn: () => api.cloudPreflight(checkedProfile || undefined, checkedRegion || undefined),
    // A user with no remembered lane is on the built-in form whatever the list
    // says, so the probe fires at once, as it always did. Only a remembered
    // choice waits for the list: it may resolve to a lane whose form must not
    // trigger an AWS probe at all.
    enabled: tab === 'setup' && !disabled && !noDrawableLane && !windowsGateway
      && (persistedProvisioner === '' || (builtinProvisioner && !provisionersQuery.isLoading)),
  })

  const instances = useMemo(() => instancesQuery.data?.instances ?? [], [instancesQuery.data])
  // Open on a row switches to that crew exactly as its switcher entry does.
  const { selectInstance } = useSelectInstance(instances)
  const warmCap = instancesQuery.data?.warm_set_cap || WARM_SET_CAP_AUTO_CEILING
  // A verdict taken on a connected crew stays: it describes that live connection.
  // Only a list fetched after the verdict counts: the cached one can still say
  // Connected for a tunnel the verdict has just found down.
  const diagCrewNowConnected = !!diagNote && !diagNote.wasConnected
    && instancesQuery.dataUpdatedAt > diagNote.listAt
    && instances.some(i => i.id === diagNote.id && i.status.state === 'connected')
  useEffect(() => {
    if (!diagCrewNowConnected) return
    setDiagNote(null)
    setDiagReport(null)
  }, [diagCrewNowConnected])

  // A draft outlives its form ON PURPOSE, which means it can also outlive the CREW
  // it belongs to: Remove a crew mid-edit and the draft stays keyed by that id, so
  // adding a crew that lands on the same id (ids are derived from the name) would
  // remount the stale draft on a different machine and let Save overwrite settings
  // the user never typed. Anchored to the crew's EXISTENCE rather than to the
  // remove button, so a removal from the CLI, or a cloud Delete, clears it too.
  // Gated on a successful fetch: an errored poll must not be read as "all gone"
  // and throw away unsaved work.
  // Which of the draft's own fields no longer match the crew as it is PERSISTED.
  // The id staying alive is not proof the record did: a crew removed and recreated
  // under the same derived id between two polls never disappears from the list, and
  // a concurrent CLI edit moves the record without touching its id. Both make the
  // draft's baseline a description of something that no longer exists, so the form
  // is told and refuses to save until the user adopts the current record.
  const editExternallyChanged = useMemo(() => {
    if (editDraft === null) return []
    const live = instances.find(i => i.id === editDraft.id)
    if (live === undefined) return []
    const now = instanceFormFromView(live)
    const then = instanceFormFromView(editDraft.draft.baseline)
    // Only the fields that ADDRESS a machine. A label or lifetime someone changed
    // elsewhere cannot make this a different crew, and the baseline diff already
    // stops the save from reverting it — interrupting for that would spend the
    // user's attention on the case that was never dangerous.
    const identifying = ['method', 'sshHost', 'remotePort', 'ssmTarget', 'awsProfile', 'awsRegion'] as const
    return identifying.filter(k => now[k] !== then[k])
  }, [editDraft, instances])

  useEffect(() => {
    // Not while off or re-reading, paused offline included: turning off empties the cached rows,
    // which is not a crew removed.
    if (!instancesQuery.isSuccess || instancesQuery.fetchStatus !== 'idle' || disabled) return
    const live = new Set(instances.map(i => i.id))
    if (editingId !== null && !live.has(editingId)) setEditingId(null)
    if (editDraft !== null && !live.has(editDraft.id)) dispatch(setCrewEditForm(null))
    setEditBlockedId(prev => (prev !== null && !live.has(prev) ? null : prev))
  }, [instances, instancesQuery.isSuccess, instancesQuery.fetchStatus, disabled, editingId, editDraft, dispatch])

  // Re-open the row whose edit is still held: a draft nobody re-mounts is the same
  // loss with an extra step. Runs whenever an unsaved edit exists with no form open
  // — arriving back from the hand-off, and equally after the setup tab unmounted the
  // list. No race with the user's own Cancel, and no guard for one: Cancel drops the
  // held values, so there is nothing left for this to re-open. That is the whole
  // benefit of one source of truth over a stored copy plus component state.
  useEffect(() => {
    if (!instancesQuery.isSuccess || editingId !== null || editDraft === null) return
    if (!instances.some(i => i.id === editDraft.id)) return
    setEditingId(editDraft.id)
  }, [instances, instancesQuery.isSuccess, editingId, editDraft])

  // instance_id → cloud tag, from every EC2 launch job that produced an instance.
  // An SSM instance whose target matches is a cloud crew, and this is its tag.
  // Built-in lane only: the Stop/Start/Delete this map unlocks call the EC2
  // routes, and a job from another provisioner names a resource those routes
  // cannot reach (a lane that needs lifecycle controls contributes its own).
  // A job with no `provider_id` at all can only come from a gateway older than
  // the field (a dev-server build against one); every such job WAS an EC2
  // launch, and dropping it here would let Remove unregister a crew whose stack
  // keeps billing.
  const cloudTagByInstanceId = useMemo(() => {
    const m = new Map<string, string>()
    for (const j of launches) {
      if (j.instance_id && (j.provider_id ?? BUILTIN_PROVISIONER_ID) === BUILTIN_PROVISIONER_ID) m.set(j.instance_id, j.tag)
    }
    return m
  }, [launches])
  // Crews an app (or a lifetime end) is deleting: their rows say so, as for the owner's Delete.
  const removingInstanceIds = useMemo(
    () => new Set(launches.filter(hostBeingRemoved).map(j => j.instance_id).filter(Boolean)),
    [launches],
  )
  // A source archive a cleanup could not delete is said once, until closed.
  const [seenSourceLeft, setSeenSourceLeft] = useState(readSeenSourceLeft)
  const closeSourceLeft = useCallback((id: string) => setSeenSourceLeft(prev => {
    const next = [...prev, id]
    writeSeenSourceLeft(next)
    return next
  }), [])
  // instance_id → its launch job while the Kiro sign-in is missing or being
  // redone. Only the newest job per instance counts (the list is created-at
  // descending), whatever its state: a re-launch onto the same stack that signed
  // in or skipped the sign-in must not let an older unsigned job, with its stale
  // code, stand in for it. The active job is read from `launchDetail`: the list is
  // refetched on demand, the poll every few seconds, and the row must show the code
  // the moment the gateway publishes it.
  const signinJobByInstanceId = useMemo(() => {
    const seen = new Set<string>()
    const m = new Map<string, LaunchJob>()
    for (const j of launches) {
      if (!j.instance_id || seen.has(j.instance_id)) continue
      seen.add(j.instance_id)
      const live = launchDetail?.id === j.id ? launchDetail : j
      if (needsSignin(live) || (!hostIsGoing(live) && signinRetryInFlight(live))) m.set(j.instance_id, live)
    }
    return m
  }, [launches, launchDetail])

  const reloadInstances = useCallback(() => {
    void queryClient.invalidateQueries({ queryKey: ['instances'] })
  }, [queryClient])
  const reloadLaunches = useCallback(() => {
    void queryClient.invalidateQueries({ queryKey: ['cloud', 'launches'] })
  }, [queryClient])

  // A finished job's "not signed in" was written when the launch ended. The crew
  // can be signed in after that (on its own dashboard, in a shell on it), and
  // nothing rewrites the job, so a working crew read "Needs sign-in" forever. Ask
  // the box once per finished job with no live code; the row shows the badge only
  // when the box says it is signed out. Signed in: the gateway corrects the job
  // and the reload drops it. Could not ask (unreachable, a crew on another
  // harness with no Kiro sign-in program): no badge -- nobody checked that its
  // chats fail -- and the failed check itself as a minor notice on the row.
  // Once per job per mount, never a poll.
  const [boxSignin, setBoxSignin] = useState<Record<string, { signedOut: true } | { error: string }>>({})
  const askedBox = useRef(new Set<string>())
  useEffect(() => {
    for (const job of signinJobByInstanceId.values()) {
      if (!isTerminal(job) || job.signin || askedBox.current.has(job.id)) continue
      askedBox.current.add(job.id)
      void Promise.resolve().then(() => api.cloudLaunchSignin(job.id)).then(
        () => reloadLaunches(),
        e => {
          const code = e instanceof ApiError && e.status === 409 ? parseErrorCode(e.body) : null
          if (code === 'signin_already_complete') {
            reloadInstances()
            reloadLaunches()
            // The Set-up card reads this job's own cached copy, which a terminal
            // job never refetches; the manual check invalidates it the same way.
            void queryClient.invalidateQueries({ queryKey: ['cloud', 'launch', job.id] })
            return
          }
          setBoxSignin(prev => ({
            ...prev,
            [job.id]: code === 'no_signin_pending'
              ? { signedOut: true }
              : { error: errMsg(e, i18nT('pages.settings.instancesPanel.unknown_error')) },
          }))
        },
      )
    }
  }, [signinJobByInstanceId, reloadInstances, reloadLaunches, queryClient, errMsg])
  const rowSigninJob = (inst: InstanceView): LaunchJob | undefined =>
    inst.connection_method === 'ssm' && inst.ssm_target ? signinJobByInstanceId.get(inst.ssm_target) : undefined
  const shownSigninJob = (inst: InstanceView): LaunchJob | null => {
    const job = rowSigninJob(inst)
    if (!job) return null
    return !isTerminal(job) || job.signin || 'signedOut' in (boxSignin[job.id] ?? {}) ? job : null
  }
  const signinCheckError = (inst: InstanceView): string | null => {
    const job = rowSigninJob(inst)
    const answer = job ? boxSignin[job.id] : undefined
    return answer && 'error' in answer ? answer.error : null
  }

  // The other half of the announce. When the gateway showing this page refuses a
  // crew we announced, only IT holds the reason -- the depth cap and the cycle
  // guard are its decisions, taken against a registry this pane never sees -- so
  // without this the crew connects here and silently never appears up there. The
  // listener and the sender check live in `chainAnnounce.ts`, which catches the
  // answer whether or not this panel is open; `chainRefusal` above reads it.

  const connectMutation = useMutation({
    mutationFn: (id: string) => api.connectInstance(id),
    // A person asked for this crew, so auto-connect's backoff starts over.
    onMutate: (id: string) => { setActionErr(null); setDiagNote(null); clearConnectBackoff(id) },
    onSuccess: (st, id) => {
      if (st.state !== 'connected') {
        const summary = st.error ? tunnelErrorSummary(st.error_code) : null
        setActionErrRaw(summary && st.error ? { for: summary, text: st.error, report: tunnelErrorReport(st.error) } : null)
        setActionErr(summary || st.error || i18nT('pages.settings.instancesPanel.connection_did_not_complete_try_diagnose_for_det'))
        return
      }
      // Inside a pane, this gateway is itself a crew of the one showing the page,
      // so a crew connected here is reachable from up there only through our hop —
      // and the host never sees our registry. Tell it. A no-op at top level. The
      // notice carries no credential: the host mints its own over the credential
      // it already holds for us.
      const inst = instancesQuery.data?.instances?.find(i => i.id === id)
      // `hasDashboardPane` and not an inline transport test: it is the existing predicate
      // for this exact question and its own docstring gives the reason -- a fargate crew
      // "exposes a turn API on its forwarded port and nothing else: no dashboard, no
      // token", so it gets no switcher tab, no pane and no auto-connect. Every other
      // consumer already asks it; this announce was the one that did not, and a fargate
      // connect DOES supply `local_port`, so the port check alone let one through. The
      // host then persists the row before it ever tries to connect it, and its refusal
      // relay only fires when the gateway raises -- so the row survived as a crew
      // promising a tab that nothing can serve, removable only by hand.
      // `!inst.via_instance_id` for the depth cap, and it has to be asked HERE: the
      // host counts hops in its own registry, where our own hop to this crew is
      // invisible, so its `_chain_refusal` accepts the add and commits the row. Only
      // our gateway can see the extra hop, and it does -- `mint_embed_token` answers
      // `chain_too_deep` for exactly this row -- but by then the host has persisted
      // it, and the refusal relay leaves the row behind. The same field the backend
      // refuses on, so the two ends agree on what "one hop too far" means.
      if (inst && st.local_port && hasDashboardPane(inst) && !inst.via_instance_id) {
        announceChainedCrew({
          id,
          name: inst.name,
          sshHost: inst.connection_method === 'ssh' ? inst.ssh_host : inst.ssm_target,
          remotePort: inst.remote_port,
          port: st.local_port,
        })
      }
    },
    onError: (e, id) => {
      // The flag was turned on after the gateway started, so no tunnel manager
      // exists until a restart. The not-active banner already says how; the error
      // points at it, keyed on the gateway's code, instead of quoting its message.
      if (e instanceof ApiError && parseErrorCode(e.body) === 'instances_manager_unavailable') {
        setActionErr(i18nT('pages.settings.instancesPanel.connect_needs_restart', { id }))
        return
      }
      // A failure the gateway names by code reads as a plain sentence, with its raw
      // text (AWS's own, ARNs included) folded under the notice.
      const raw = errMsg(e, i18nT('pages.settings.instancesPanel.unknown_error'))
      const summary = e instanceof ApiError ? tunnelErrorSummary(parseErrorField(e.body, 'error_code')) : null
      const text = i18nT('pages.settings.instancesPanel.connect_failed', { id, error: summary ?? raw })
      setActionErrRaw(summary ? { for: text, text: raw, report: reportForError(e) ?? tunnelErrorReport(raw) } : null)
      setActionErr(text)
    },
    onSettled: reloadInstances,
  })
  const disconnectMutation = useMutation({
    mutationFn: (id: string) => api.disconnectInstance(id),
    onMutate: () => setActionErr(null),
    onSuccess: (_r, id) => dispatch(removeWarm(id)),
    onError: (e, id) => setActionErr(i18nT('pages.settings.instancesPanel.disconnect_failed', { id, error: errMsg(e, i18nT('pages.settings.instancesPanel.unknown_error')) })),
    onSettled: reloadInstances,
  })
  const crewToggleMutation = useMutation({
    mutationFn: ({ id, enabled }: { id: string; enabled: boolean }) => setCrewEnabled(dispatch, id, enabled),
    onMutate: () => setActionErr(null),
    onError: (e, { id }) => setActionErr(i18nT('pages.settings.remoteCrewPanel.crew_toggle_failed', {
      name: instancesQuery.data?.instances?.find(i => i.id === id)?.name || id,
      error: errMsg(e, i18nT('pages.settings.instancesPanel.unknown_error')),
    })),
    onSettled: reloadInstances,
  })
  const removeMutation = useMutation({
    // The crew deletes its own memory over the connection, so that runs before
    // the disconnect. An erase that stops throws, and the crew stays listed.
    mutationFn: async (id: string) => { await removeMemory.run(id); await api.disconnectInstance(id).catch(() => {}); await api.removeInstance(id) },
    onMutate: () => setActionErr(null),
    onSuccess: (_r, id) => {
      dispatch(removeWarm(id))
      // The crew is gone, so its Diagnose verdict and the remove warning go with it.
      setDiagNote(null)
      setDiagReport(null)
      setConfirmRemoveId(null)
    },
    onError: (e, id) => {
      if (!removeMemory.stopped(e)) setActionErr(i18nT('pages.settings.instancesPanel.remove_failed', { id, error: errMsg(e, i18nT('pages.settings.instancesPanel.unknown_error')) }))
    },
    onSettled: reloadInstances,
  })
  const diagnoseMutation = useMutation({
    mutationFn: (id: string) => api.instanceStatus(id, true),
    onMutate: () => { setActionErr(null); setDiagNote(null); setDiagReport(null) },
    onSuccess: (st, id) => {
      const code = st.diagnosis?.code
      // Two verdicts are BENIGN: `ok`, and `not_connected` — which is `ok: false`
      // on the wire but whose reason is guidance ("click Connect"), not a failure.
      // Neither may label an error surface or reach the failure report.
      const benign = code === 'ok' || code === 'not_connected'
      const failing = st.diagnosis && !benign ? st.diagnosis : undefined
      // Displayed text, most specific first: a FAILING ladder verdict names the
      // broken link, so it wins; otherwise the tunnel's live `status.error`; and
      // only then a benign verdict's own reason. The ladder result is the last
      // RUN, so a stale "All checks passed" / "click Connect" must never label a
      // red notice whose real cause is the live error.
      const reason = failing?.reason || st.error || st.diagnosis?.reason
      // A benign verdict is only benign while the tunnel has no error of its own.
      const kind: 'ok' | 'info' | 'warn' =
        st.error || failing ? 'warn' : code === 'ok' ? 'ok' : code === 'not_connected' ? 'info' : 'warn'
      if (reason) setDiagNote({ kind, text: `${id}: ${reason}`, id, wasConnected: st.state === 'connected', listAt: instancesQuery.dataUpdatedAt })
      // Journal unconditionally, healthy verdict included: the recorder's
      // no-failure path is what clears its de-dup signature, so skipping the call
      // on a healthy diagnose would leave the signature standing and suppress the
      // next identical failure. It returns null when there is nothing to describe.
      // A benign verdict is stripped from the status handed over: the recorder
      // treats any not-ok verdict as a failure, so `not_connected` would otherwise
      // be journaled as a system error (the #11110 defect by another path), and a
      // stale benign verdict beside a live error would decorate that error's
      // report with a probe chain that says nothing is wrong.
      const inst = instances.find(i => i.id === id)
      const { diagnosis: _omitted, ...withoutDiagnosis } = st
      setDiagReport(reportInstanceFailure({
        id,
        name: inst?.name || id,
        transport: inst && usesSsmTransport(inst) ? 'ssm' : 'ssh',
        status: benign ? withoutDiagnosis : st,
        stage: 'connect',
        fallbackMessage: kind === 'warn' ? reason || '' : '',
      }))
    },
    onError: (e, id) => setActionErr(i18nT('pages.settings.instancesPanel.diagnose_failed', { id, error: errMsg(e, i18nT('pages.settings.instancesPanel.unknown_error')) })),
    onSettled: reloadInstances,
  })
  const cancelMutation = useMutation({
    mutationFn: (id: string) => api.cloudLaunchCancel(id),
    onMutate: () => setActionErr(null),
    onError: e => setActionErr(errMsg(e, i18nT('pages.settings.instancesPanel.unknown_error'))),
    // Pending until the list and the launch's polled copy have re-read the job, so
    // "Cancelling…" holds until `cancel_requested` arrives instead of "Yes, remove"
    // coming back between.
    onSettled: (_r, _e, id) => Promise.all([
      queryClient.invalidateQueries({ queryKey: ['cloud', 'launches'] }),
      queryClient.invalidateQueries({ queryKey: ['cloud', 'launch', id] }),
    ]),
  })
  const stopMutation = useMutation({
    mutationFn: (v: { tag: string; coords: CloudCoords }) => api.cloudStop(v.tag, v.coords),
    onMutate: () => setActionErr(null),
    onError: e => setActionErr(errMsg(e, i18nT('pages.settings.instancesPanel.unknown_error'))),
    onSettled: () => { reloadInstances(); reloadLaunches() },
  })
  const startMutation = useMutation({
    mutationFn: (v: { tag: string; coords: CloudCoords }) => api.cloudStart(v.tag, v.coords),
    onMutate: () => setActionErr(null),
    onError: e => setActionErr(errMsg(e, i18nT('pages.settings.instancesPanel.unknown_error'))),
    onSettled: () => { reloadInstances(); reloadLaunches() },
  })
  const deleteMutation = useMutation({
    // Only the crew can delete its memory from the account, so the erase runs to
    // its end before the machine is destroyed. An erase that stops throws: nothing
    // is destroyed and the confirm step stays open with the failure.
    mutationFn: async (v: { tag: string; coords: CloudCoords; id: string }) => {
      await deleteMemory.run(v.id)
      setConfirmDeleteTag(null)
      return api.cloudDestroy(v.tag, v.coords)
    },
    onMutate: () => setActionErr(null),
    // The request only *starts* the teardown (the gateway returns cleanup: "pending");
    // remember the tag so its row shows "Deleting…" and the list polls until the
    // background watcher drops the row once AWS confirms.
    onSuccess: (_r, v) => setDeletingTags(prev => new Set(prev).add(v.tag)),
    onError: e => {
      if (!deleteMemory.stopped(e)) setActionErr(errMsg(e, i18nT('pages.settings.instancesPanel.unknown_error')))
    },
    onSettled: () => { reloadInstances(); reloadLaunches() },
  })
  // Fetches the pending device-code prompt for a job that is already awaiting
  // sign-in. Distinct from the restart below: this asks for the code that exists,
  // that one asks for a new one. Keyed by the job the click named, not by
  // `activeLaunchId` — the crew row offers this too, and there the job being
  // fetched may not be the active launch at all.
  // The job id a row's sign-in buttons act on, or null when it has none. Used to
  // scope the shared mutations' pending state to the row that was clicked.
  const signinJobIdFor = (inst: InstanceView): string | null =>
    inst.connection_method === 'ssm' && inst.ssm_target
      ? signinJobByInstanceId.get(inst.ssm_target)?.id ?? null
      : null
  const signinMutation = useMutation({
    mutationFn: (id: string) => api.cloudLaunchSignin(id),
    onMutate: () => { setActionErr(null); setSigninNotice(null) },
    onError: (e, id) => {
      // "I approved it -- check now" SUCCEEDS as HTTP 409 `signin_already_complete`:
      // the gateway re-probed the box, found the sign-in, and there is no prompt
      // left to return. That is the outcome the user clicked for, not an error.
      // Painting it red told a signed-in user their sign-in had failed.
      const code = e instanceof ApiError && e.status === 409 ? parseErrorCode(e.body) : null
      if (code === 'signin_already_complete') {
        reloadInstances()
        reloadLaunches()
        return
      }
      // The other 409: the box was re-probed and the approval has NOT landed
      // (clicked early, or not yet propagated). The ordinary recheck outcome,
      // not a failure -- and a re-render of the same screen is not an answer, so
      // the block says "not signed in yet" beside the button.
      if (code === 'no_signin_pending') {
        setSigninNotice({ jobId: id, kind: 'not_signed_in_yet' })
        reloadLaunches()
        return
      }
      // Anything else: say so next to the button that was clicked, not only in
      // the panel banner above the size cards.
      setSigninNotice({ jobId: id, kind: 'request_failed', detail: errMsg(e, i18nT('pages.settings.instancesPanel.unknown_error')) })
    },
    onSettled: (_r, _e, id) => { void queryClient.invalidateQueries({ queryKey: ['cloud', 'launch', id] }) },
  })
  // Starts the Kiro sign-in again on a crew that ended up without one. The job
  // becomes the active launch so its card and its row poll the new code live.
  const signinRestartMutation = useMutation({
    mutationFn: (id: string) => api.cloudLaunchSigninRestart(id),
    onMutate: () => { setActionErr(null); setSigninNotice(null) },
    onSuccess: job => { setActiveLaunchId(job.id); reloadLaunches() },
    onError: e => {
      // The route refuses a restart on a crew that is ALREADY signed in with 409
      // `signin_already_complete`. That is the good outcome -- another tab, or the
      // re-probe, confirmed the sign-in -- and painting it red told the reader
      // their crew had failed to sign in when it had just succeeded. Reload so the
      // badge and Connect catch up, and say nothing.
      if (e instanceof ApiError && e.status === 409 && parseErrorCode(e.body) === 'signin_already_complete') {
        reloadInstances()
        reloadLaunches()
        return
      }
      setActionErr(errMsg(e, i18nT('pages.settings.instancesPanel.unknown_error')))
    },
    onSettled: (_r, _e, id) => { void queryClient.invalidateQueries({ queryKey: ['cloud', 'launch', id] }) },
  })
  // Goes on to Connect without the Kiro sign-in. The worker acts on it within a
  // poll, so the card's own poll shows the skipped step.
  const signinSkipMutation = useMutation({
    mutationFn: (id: string) => api.cloudLaunchSigninSkip(id),
    onMutate: () => setActionErr(null),
    onError: e => setActionErr(errMsg(e, i18nT('pages.settings.instancesPanel.unknown_error'))),
    onSettled: (_r, _e, id) => {
      reloadLaunches()
      void queryClient.invalidateQueries({ queryKey: ['cloud', 'launch', id] })
    },
  })
  // Takes its body as VARIABLES rather than closing over the form state: a
  // registered provisioner's form owns its own inputs, and the core cannot read
  // them. The built-in call site passes the panel's own profile/region/size.
  const launchMutation = useMutation({
    mutationFn: (body: Parameters<typeof api.cloudLaunch>[0]) =>
      api.cloudLaunch(body),
    onMutate: () => { setActionErr(null); setSubnetErr(null) },
    onSuccess: job => {
      launchAccepted.current = true
      setActiveLaunchId(job.id)
      reloadLaunches()
      // The built-in form's draft has been used. Only the built-in Launch sets
      // the ref, so a registered provisioner's launch leaves the draft alone.
      if (sentLaunchDraft.current) dispatch(dropLaunchedCrewDraft(sentLaunchDraft.current))
      if (sentLaunchKey.current) setLaunchedKey(sentLaunchKey.current)
    },
    onError: (e, body) => {
      const msg = errMsg(e, i18nT('pages.settings.instancesPanel.unknown_error'))
      // Under the field only while the form is open and still holds the refused subnet.
      if (e instanceof ApiError && parseErrorCode(e.body) === 'invalid_subnet' && addMode === 'setup' && body.subnet_id === subnetId.trim()) setSubnetErr(msg)
      else setActionErr(msg)
    },
    onSettled: () => { sentLaunchDraft.current = null; sentLaunchKey.current = null },
  })
  const enableMutation = useMutation({
    mutationFn: () => api.patchConfig('instances.enabled', true),
    // Returned, so the switch stays busy until the re-read answers.
    onSuccess: () => {
      setRestartPending(true)
      focusSwitch.current = true
      // The focus request belongs to this turn-on only: dropped unless its re-read says on.
      return queryClient.invalidateQueries({ queryKey: ['instances'] }).finally(() => {
        if (queryClient.getQueryState(['instances'])?.status !== 'success') focusSwitch.current = false
      })
    },
    onError: e => setActionErr(saveFailureText(e, errMsg(e, i18nT('pages.settings.instancesPanel.unknown_error')))),
  })

  const busy = connectMutation.isPending
    ? `connect:${connectMutation.variables}`
    : diagnoseMutation.isPending
      ? `diagnose:${diagnoseMutation.variables}`
      : stopMutation.isPending
        // These two take {tag, coords}, so interpolating `variables` directly yielded
        // "stop:[object Object]" — a key no row could ever match, leaving the button
        // label stuck on "Stop" for the whole request. (The row still disabled, since
        // that only tests `!!busy`, which is why this stayed invisible.)
        ? `stop:${stopMutation.variables?.tag}`
        : startMutation.isPending
          ? `start:${startMutation.variables?.tag}`
          : disconnectMutation.isPending || removeMutation.isPending || deleteMutation.isPending || crewToggleMutation.isPending
            ? 'busy'
            : ''

  const runCheck = useCallback(() => {
    setCheckedProfile(profile)
    setCheckedRegion(region)
    void queryClient.invalidateQueries({ queryKey: ['cloud', 'preflight'] })
  }, [profile, region, queryClient])

  // Both copies branch on the boolean `copyToClipboard` returns: a denied
  // clipboard write used to paint "Copied" regardless, which is a false
  // confirmation on exactly the command the user is about to need. Each failure
  // is keyed to its own button so it renders beside it (the checklist sits well
  // below the page-level notices), and the two messages differ because the
  // command IS on screen to select by hand while the policy JSON never is.
  const answerCopy = useCallback((target: CopyTarget, answer: CopyAnswer) => {
    setCopies(all => ({ ...all, [target]: answer }))
    // Only this answer's "Copied" ends: a later press has an answer of its own.
    if (answer.copied) setTimeout(() => setCopies(all => all[target] === answer ? { ...all, [target]: { ...answer, copied: false } } : all), 1500)
  }, [])
  const copyCommand = useCallback(async (command: string) => {
    answerCopy('command', {})
    // try/catch as well as the boolean: the helper resolves `false` when the
    // `execCommand` fallback reports failure, but REJECTS when that fallback
    // throws, and this callback is fire-and-forget at its call site — an
    // unhandled rejection would be a copy that failed with no notice.
    let ok = false
    try {
      ok = await copyToClipboard(command)
    } catch {
      ok = false
    }
    if (!ok) {
      answerCopy('command', { error: i18nT('pages.settings.remoteCrewPanel.copy_failed') })
      return
    }
    answerCopy('command', { copied: true })
  }, [answerCopy])
  const copyPolicy = useCallback(async (target: CopyTarget, {
    policy,
    host_policies_notice: hostPoliciesNotice,
    host_policies_error: hostPoliciesError,
  }: LauncherPolicy) => {
    answerCopy(target, {})
    try {
      if (!(await copyToClipboard(policy))) {
        answerCopy(target, { error: i18nT('pages.settings.remoteCrewPanel.copy_policy_failed') })
        return
      }
      // An edition that attaches host policies needs a second launcher policy the
      // main one has no room for. The gateway's line saying how to get it is
      // status text beside the button; a second policy it could not build is an
      // error.
      answerCopy(target, { copied: true, error: hostPoliciesError, notice: hostPoliciesNotice })
    } catch (e) {
      answerCopy(target, { error: errMsg(e, i18nT('pages.settings.instancesPanel.unknown_error')) })
    }
  }, [answerCopy, errMsg])

  const preflight: CloudPreflight | undefined = preflightQuery.data
  // The platform signal can be missing (still loading, or an older gateway), so
  // the server's own refusal also counts.
  const launcherNeedsPosix = windowsGateway || (preflightQuery.error instanceof ApiError
    && parseErrorCode(preflightQuery.error.body) === 'posix_host_required')
  // The first row, in checklist order, that keeps Launch off: the hint under
  // Launch names it instead of sending the reader through every row.
  const blockingCheck = !preflight
    ? undefined
    : !(preflight.reachable && preflight.account)
      ? i18nT('pages.settings.remoteCrewPanel.prereq_credentials')
      : !preflight.ec2_reachable
        ? i18nT('pages.settings.remoteCrewPanel.prereq_ec2')
        : !preflight.cloudformation_reachable
          ? i18nT('pages.settings.remoteCrewPanel.prereq_cloudformation')
          : !preflight.ssm_reachable
            ? i18nT('pages.settings.remoteCrewPanel.prereq_ssm')
            : !preflight.session_manager_plugin
              ? i18nT('pages.settings.remoteCrewPanel.plugin')
              : undefined
  const blockingOk = !!preflight && blockingCheck === undefined
  // A check runs on blur, so while the typed profile or Region differs from
  // the one checked, the rows below answer for the old values.
  const checkStale = profile !== checkedProfile || region !== checkedRegion

  // Prefer the polled detail, but fall back to the list's copy so the card (and its
  // device code) is present on the very first render after a remount, before the
  // status query has resolved.
  const activeJob = launchDetail ?? inProgress[0] ?? null

  // A finished launch's card (it needs nothing more) closes by its button, or by
  // itself LAUNCH_CARD_SHOWN_MS after its last write, and stays closed after a
  // reload: the closed ids are kept in this browser. Any other card stays.
  const [dismissedLaunches, setDismissedLaunches] = useState<string[]>(readDismissedLaunches)
  const dismissLaunch = useCallback((id: string) => {
    setDismissedLaunches(prev => {
      if (prev.includes(id)) return prev
      const next = [...prev, id]
      writeDismissedLaunches(next)
      return next
    })
  }, [])
  // A failed card closes for good, and so does every finished launch from before
  // it: the panel would otherwise fall back to the newest one left.
  const [closedBefore, setClosedBefore] = useState<number>(readLaunchesClosedBefore)
  const cardJob =
    activeJob && (
      // An app's host that is going: its record stays for the app, not for a card.
      hostIsGoing(activeJob)
      || (launchCardClosable(activeJob) && dismissedLaunches.includes(activeJob.id))
      || (closedBefore > 0 && isTerminal(activeJob) && activeJob.created_at <= closedBefore)
    ) ? null : activeJob
  // Closing a failed launch that left nothing also drops its record, unless an app
  // launched it: the app reads why it failed there. The card is closed either way; a
  // delete that fails is said in the panel's closable notice, and the next launch's own
  // cleanup removes the record. A 404 means another close or that cleanup removed it
  // first.
  const closeLaunchCard = useCallback((id: string) => {
    if (cardJob?.id !== id || cardJob.status !== 'failed') {
      dismissLaunch(id)
      return
    }
    const at = Math.max(closedBefore, cardJob.created_at)
    setClosedBefore(at)
    writeLaunchesClosedBefore(at)
    if (cardJob.left_nothing && !cardJob.launched_by) {
      api.cloudLaunchDelete(id)
        .catch((e: unknown) => {
          if (e instanceof ApiError && e.status === 404) return
          setActionErr(i18nT('pages.settings.remoteCrewPanel.launch_record_delete_failed', {
            error: errMsg(e, i18nT('pages.settings.remoteCrewPanel.launch_record_delete_unknown')),
          }))
        })
        .finally(reloadLaunches)
    }
  }, [cardJob, closedBefore, dismissLaunch, errMsg, reloadLaunches])
  const cardTimerId = cardJob && launchCardDismissable(cardJob) ? cardJob.id : null
  const cardDoneAt = cardJob?.updated_at ?? 0
  useEffect(() => {
    if (!cardTimerId) return
    const left = cardDoneAt * 1000 + LAUNCH_CARD_SHOWN_MS - Date.now()
    const t = setTimeout(() => dismissLaunch(cardTimerId), Math.max(0, left))
    return () => clearTimeout(t)
  }, [cardTimerId, cardDoneAt, dismissLaunch])

  const memory = useLaunchMemorySource(tab === 'setup' && !disabled && !notOwner && !noDrawableLane
    && (selectedProvisioner?.id ?? BUILTIN_PROVISIONER_ID) === BUILTIN_PROVISIONER_ID
    && !launcherNeedsPosix && signinOnLaunch)
  // What the built-in Launch sends. It names the lane that is on screen: the
  // built-in form draws EVERY `aws_ec2`-kind row, and an edition may register a
  // second one behind a different engine; omitting the id would let the server
  // default to the built-in and provision on the wrong lane. Only an UNKNOWN
  // list (loading or failed) sends the pre-seam body.
  const builtinLaunchBody = {
    ...(selectedProvisioner ? { provider_id: selectedProvisioner.id } : {}),
    profile,
    region: region.trim(),
    size_key: sizeKey,
    ...memory.launchFields,
    ...(subnetId.trim() ? { subnet_id: subnetId.trim() } : {}),
    ...(launchCustomType ? { instance_type: launchCustomType } : {}),
    ...(signinOnLaunch ? loginTargetBody : { skip_signin: true }),
  }
  const builtinLaunchKey = launchGuardKey(builtinLaunchBody)
  // The launch these settings went out with failed. Its line never reads as a
  // success, whatever step it stopped at.
  const launchFailed = launchedKey === builtinLaunchKey
    && !!activeJob && activeJob.id === activeLaunchId && activeJob.status === 'failed'
  // Only a launch known to have left no stack lifts the same-settings guard and
  // makes Launch itself the retry: one that failed before provisioning started,
  // or a failed provision whose rollback found no stack and confirmed its delete
  // (`never_created`). Otherwise a stack may still exist: a refused sign-in or a
  // later step leaves a registered crew, and a rollback may have found a stack or
  // not confirmed its delete. There the guard stays, so repeating the settings
  // takes the explicit "Launch another crew".
  const launchFailedNothingCreated = launchFailed && !activeJob.instance_id && !isRegistered(activeJob)
    && (!!activeJob.never_created
      || activeJob.steps.some(st => st.key === 'provision' && (st.state === 'pending' || st.state === 'skipped')))
  // The job is a snapshot: a crew it registered can be deleted afterwards, and
  // an instance that never registered has no row. So "listed in My Crews" is
  // said only while the live list holds that instance; otherwise the line stays
  // neutral and sends the reader to check. The job carries the EC2 id, which a
  // crew row holds as its SSM target; the row's own id is derived from its name.
  const launchFailedCrewListed = launchFailed && isRegistered(activeJob)
    && !!activeJob.instance_id && instances.some(i => i.ssm_target === activeJob.instance_id)
  const alreadyLaunched = launchedKey === builtinLaunchKey && !launchFailedNothingCreated
  // The launch these settings went out with was cancelled: its line says so, not "Launched".
  const launchCancelled = launchedKey === builtinLaunchKey
    && !!activeJob && activeJob.id === activeLaunchId && activeJob.status === 'cancelled'
  // The gateway refuses a launch while any crew setup is still running
  // (`launch_already_running`), so neither launch button is offered until it ends.
  const setupRunning = !!activeJob && !isTerminal(activeJob)
  const launchReady = blockingOk && regionOk && (identityOk || !signinOnLaunch) && !launchMutation.isPending && !setupRunning
  const launchBuiltin = () => {
    sentLaunchDraft.current = currentLaunchDraft
    // Held again: an earlier launch's success dropped it.
    dispatch(setCrewLaunchDraft(currentLaunchDraft))
    sentLaunchKey.current = builtinLaunchKey
    if (signinOnLaunch && identityMode === 'identity_center') rememberCompanySignIn(identityStartUrl, identityRegion)
    launchMutation.mutate(builtinLaunchBody)
  }

  // A launch that reaches `done` has just added a crew, but nothing else invalidates
  // the instances cache and switching tabs does not remount this component — so "Your
  // crews" would keep showing the pre-launch list until an unrelated refetch happened.
  // Keyed by job id so this fires once per launch instead of on every poll.
  const reconciledLaunch = useRef<string | null>(null)
  useEffect(() => {
    if (!activeJob || !isTerminal(activeJob)) return
    if (reconciledLaunch.current === activeJob.id) return
    reconciledLaunch.current = activeJob.id
    reloadInstances()
  }, [activeJob, reloadInstances])


  // Once a teardown finishes the gateway drops the instance, so its row (and its
  // "Deleting…" state) vanishes on the next poll. Prune the tag then, which also
  // stops the poll once nothing is deleting. Keyed off the instance list so it fires
  // exactly when a row disappears rather than on a timer.
  useEffect(() => {
    if (deletingTags.size === 0) return
    const liveTags = new Set(
      instances
        .map(i => (i.ssm_target ? cloudTagByInstanceId.get(i.ssm_target) : undefined))
        .filter((t): t is string => !!t),
    )
    const next = new Set([...deletingTags].filter(t => liveTags.has(t)))
    if (next.size !== deletingTags.size) {
      setDeletingTags(next)
      // What the teardown recorded before the row went, such as an archive left in S3.
      reloadLaunches()
    }
  }, [instances, cloudTagByInstanceId, deletingTags, reloadLaunches])

  useEffect(() => {
    if (!focusSwitch.current) return
    // Kept until the other state's switch is drawn: a first visit's turn-on passes the loading card.
    const target = (disabled ? offSettings : onSettings).current?.querySelector<HTMLElement>('[data-setting-key="instances.enabled"] [role="switch"]')
    if (!target) return
    focusSwitch.current = false
    // Only focus the switch took with it: a control the person moved to keeps theirs.
    if (document.activeElement && document.activeElement !== document.body) return
    target.focus()
  }, [disabled, instancesQuery.isLoading, instancesQuery.isSuccess])

  // ── Initial load: don't render the full UI until we know whether the
  //    feature is enabled. Without this the panel flashes the tabbed form
  //    and then jitters to the "off" card once the 403 arrives. ──
  if (instancesQuery.isLoading) {
    return (
      <Card>
        <div className="flex items-center gap-2 text-muted text-sm py-2">
          <RefreshCw className="lucide-inline animate-spin" /> {i18nT('pages.settings.instancesPanel.loading')}
        </div>
      </Card>
    )
  }

  // ── Disabled feature gate (mirrors InstancesPanel) ──
  // Shared Crews open over the relay, not an SSH/SSM tunnel, so their card does
  // not wait on this switch; it keeps its own hidden rule.
  if (disabled && notOwner) {
    return (
      <div className="space-y-4">
        <StatusNotice tone="info" testId="remote-crews-owner-only" message={i18nT('pages.settings.instancesPanel.owner_only')} />
        <SharedCrewsCards />
      </div>
    )
  }
  if (disabled) {
    return (
      <div className="space-y-4">
        <Card>
          <div className="flex items-center gap-2 text-text font-medium mb-1" data-setting-label={i18nT('pages.settings.remoteCrewPanel.use_remote_crew')}>
            <Server className="lucide-inline" /> {i18nT('pages.settings.instancesPanel.multi_instance_management_is_off')}
          </div>
          {restartPending && (
            <div role="status" className="flex items-start gap-2 px-3 py-2 mt-3 text-[13px] rounded-md bg-warn/10 text-warn-text border border-warn/30">
              <AlertTriangle size={14} className="lucide-inline mt-0.5 shrink-0" />
              <span><Trans i18nKey="pages.settings.instancesPanel.disabled_restart_to_tear_down_tunnels" components={{ cmd: <code className="text-text">{i18nT('pages.settings.instancesPanel.kirocrew_restart')}</code> }} /></span>
            </div>
          )}
        </Card>
        <SharedCrewsCards />
        <CrewSection label={i18nT('pages.settings.remoteCrewPanel.settings_section')} testId="remote-crew-settings">
          <Card className="divide-y divide-border">
            <div ref={offSettings}>
              <UseRemoteCrewToggle checked={false} busy={enableMutation.isPending || (enableMutation.isSuccess && instancesQuery.fetchStatus === 'paused')} onChange={next => { if (next) enableMutation.mutate() }} />
              <ErrorNotice message={actionErr} askAgent className="mb-2" />
            </div>
          </Card>
        </CrewSection>
      </div>
    )
  }

  const Notices = (
    <>
      {/* askAgent ON on both notices: every unsaved input this panel holds
          outlives the navigation — the add-crew and edit-crew forms and the
          launch form's unlaunched subnet and sign-in choice live in the store
          (setCrewAddForm / setCrewEditForm / setCrewLaunchDraft), its size and
          account in localStorage — so the hand-off destroys nothing, and every
          message here (a refused connect, a failed diagnose, a rejected launch)
          is a gateway-side failure the agent can look into. */}
      {/* While Add Crew is open its setup form says it instead (`setupForm`). */}
      {actionErr && addMode === null && (
        <ErrorNotice
          message={actionErr}
          onDismiss={() => setActionErr(null)}
          className="mb-3"
          askAgent
          report={actionErrRaw?.for === actionErr ? actionErrRaw.report : undefined}
          footer={actionErrRaw?.for === actionErr ? <RawTunnelError text={actionErrRaw.text} /> : undefined}
        />
      )}
      {launches.filter(j => j.source_left && !seenSourceLeft.includes(j.id)).map(j => (
        <ErrorNotice
          key={j.id}
          message={j.source_left}
          onDismiss={() => closeSourceLeft(j.id)}
          className="mb-3"
          askAgent
        />
      ))}
      {chainRefusal && (
        // askAgent on: the reason names a limit of the arrangement (too deep, a
        // loop) rather than something to retype here, so the next step is a
        // conversation about the topology, not another press of Connect.
        <ErrorNotice
          message={chainRefusal}
          onDismiss={clearChainRefusal}
          className="mb-3"
          askAgent
          testId="remote-crew-chain-refused"
        />
      )}
      {/* A `warn` diagnosis names the broken link (`diagnosis.reason`, or the
          tunnel's own `status.error`), so it is an error surface. The structured
          `report` is passed when the journal produced one, so the hand-off carries
          the transport and stage rather than a message match. `ok` / `info`
          describe a state that has not gone wrong and stay a status note — a
          healthy "All checks passed" must not paint red or offer an agent hand-off. */}
      {diagNote?.kind === 'warn' && (
        <ErrorNotice
          message={diagNote.text}
          report={diagReport ?? undefined}
          askAgent
          onDismiss={() => { setDiagNote(null); setDiagReport(null) }}
          className="mb-3"
          testId="remote-crew-diagnosis"
        />
      )}
      {diagNote && diagNote.kind !== 'warn' && (
        <div
          role="status"
          data-testid="remote-crew-diagnosis-status"
          className={
            'mb-3 flex items-start gap-2 px-3 py-2 text-[13px] rounded-md border ' +
            (diagNote.kind === 'ok'
              ? 'bg-ok/10 text-ok-text border-ok/30'
              : 'bg-accent/10 text-accent border-accent/30')
          }
        >
          <Stethoscope size={14} className="lucide-inline mt-0.5 shrink-0" />
          <span className="flex-1 break-words">{diagNote.text}</span>
          <button
            type="button"
            aria-label={i18nT('pages.settings.instancesPanel.dismiss_diagnosis')}
            className="shrink-0 opacity-70 hover:opacity-100"
            onClick={() => { setDiagNote(null); setDiagReport(null) }}
          >
            <X size={12} />
          </button>
        </div>
      )}
    </>
  )

  // The old "Set up a new one" tab, unchanged, drawn inside the Add Crew modal.
  const setupForm = (
      <div className="space-y-4">
        {/* A rejected launch: said here too, since the modal covers the panel's notice. */}
        {actionErr && <ErrorNotice message={actionErr} onDismiss={() => setActionErr(null)} askAgent />}
        {/* The lane list could not be read. The built-in form below still
            renders (the list is presentation, not permission), but the
            failure is said rather than swallowed: a newer dashboard on an
            older gateway is exactly the version skew the agent can explain.
            askAgent ON: the launch form keeps every entry the reader has not
            launched with, so the navigation destroys nothing. */}
        {provisionersQuery.isError && (
          <ErrorNotice
            message={errMsg(provisionersQuery.error, i18nT('pages.settings.remoteCrewPanel.provisioners_unavailable'))}
            askAgent
          />
        )}

        {/* Which provisioner. Rendered only when the gateway offers more than
            one this frontend can draw, so the stock build shows nothing here
            and goes straight to the AWS cards below. */}
        {provisioners.length > 1 && (
          <Card>
            <div className="text-text font-medium mb-3">{i18nT('pages.settings.remoteCrewPanel.provisioner_choose')}</div>
            <div className="space-y-2.5">
              {provisioners.map(p => (
                <ProvisionerCard
                  key={p.id}
                  provisioner={p}
                  on={selectedProvisioner?.id === p.id}
                  onPick={setProvisionerId}
                />
              ))}
            </div>
          </Card>
        )}

        {/* The remembered lane is gone; say so before showing a different form. */}
        {staleChoice && selectedProvisioner && (
          <p role="status" className="text-[12px] text-muted flex items-start gap-1.5">
            <AlertTriangle size={13} className="mt-0.5 shrink-0 text-warn" />
            {i18nT('pages.settings.remoteCrewPanel.provisioner_stale_choice', { label: selectedProvisioner.label })}
          </p>
        )}

        {memory.picker}
        {noDrawableLane ? (
          <Card>
            <div className="text-[13px] text-muted">{i18nT('pages.settings.remoteCrewPanel.provisioner_none_drawable')}</div>
          </Card>
        ) : builtinProvisioner && launcherNeedsPosix ? (
          <RemoteCrewWindowsNotice error={windowsGateway ? undefined : preflightQuery.error} />
        ) : builtinProvisioner ? (
        <>
        <PrereqCard
          profile={profile} setProfile={setProfile} region={region} setRegion={setRegion} regionOk={regionOk}
          runCheck={runCheck} checkedProfile={checkedProfile} checkedRegion={checkedRegion} checkStale={checkStale}
          preflightQuery={preflightQuery} errMsg={errMsg} copyPolicy={policy => copyPolicy('policy', policy)} copyCommand={copyCommand}
          copies={copies}
        />

        <LaunchFormCard
          profile={profile} region={region} customType={launchCustomType} customTypeOffered={customTypeOffered} setCustomType={setCustomType} sizeKey={sizeKey} setSizeKey={setSizeKey} showMoreSizes={showMoreSizes} setShowMoreSizes={setShowMoreSizes}
          subnetId={subnetId} setSubnetId={v => { setSubnetId(v); setSubnetErr(null) }} subnetErr={subnetErr} identityQuery={identityQuery} identityChosen={identityChosen}
          identityUnknownCause={identityUnknownCause} identityRadioShown={identityRadioShown} identityMode={identityMode}
          identityStartUrl={identityStartUrl} identityStartUrlProblem={identityStartUrlProblem} identityRegion={identityRegion}
          identityRegionOk={identityRegionOk} onIdentity={chooseIdentity} launchBuiltin={launchBuiltin}
          launchReady={launchReady} alreadyLaunched={alreadyLaunched} launching={launchMutation.isPending}
          setupRunning={setupRunning} launchFailed={launchFailed} launchFailedNothingCreated={launchFailedNothingCreated}
          launchFailedCrewListed={launchFailedCrewListed} launchCancelled={launchCancelled}
          identityResolving={identityResolving} identityUnknown={identityUnknown}
          identityOk={identityOk} regionOk={regionOk} blockingOk={blockingOk} blockingCheck={blockingCheck}
          signinOnLaunch={signinOnLaunch} setSigninOnLaunch={setSigninOnLaunch}
        />
        </>
        ) : registeredProvisioner && selectedProvisioner ? (
          // The edition owns this form entirely — its own inputs, its own copy,
          // its own prerequisites. Isolated in an ErrorBoundary so a throwing
          // renderer costs the user this form and not the whole Settings page;
          // the progress card and the status notice below still render, which is
          // what keeps a launch already in flight visible.
          <ErrorBoundary scope={`remote-provisioner:${selectedProvisioner.kind}`}>
            <registeredProvisioner.component
              provisioner={selectedProvisioner}
              launch={input => launchMutation.mutate({
                provider_id: selectedProvisioner.id,
                profile: input.profile ?? '',
                // `||`, not `??`: a provisioner form with no region field sends
                // an EMPTY STRING, not undefined, and every provisioner's
                // preflight refuses an empty region -- reported as
                // `region='' is not a region`, which reads as a malformed value
                // rather than an absent one. Falling back to the panel's own
                // region means a form that does not ask for one inherits the
                // account the reader already chose here. The gateway defaults
                // it too, from the operator's config; this is what keeps the
                // two from disagreeing about which region the reader picked.
                region: input.region || region,
                size_key: input.size_key,
              })}
              launching={launchMutation.isPending}
              disabled={disabled}
              activeJob={activeJob}
            />
          </ErrorBoundary>
        ) : null}

        {/* The progress poll itself failed. Gated on the query having a job to
            poll (`effectiveLaunchId`), NOT on `activeJob`: when the polled
            detail never arrived and the list carries no copy either, the card
            below is absent and this notice is the only thing that says why.
            When a card IS showing, it shows the last state received, not a
            live one, and would otherwise just stop moving. askAgent ON: the
            launch form keeps every entry the reader has not launched with,
            so the navigation loses
            nothing. */}
        {effectiveLaunchId && launchStatusQuery.isError && (
          <ErrorNotice
            className="mt-4"
            message={errMsg(launchStatusQuery.error, i18nT('pages.settings.remoteCrewPanel.launch_status_unavailable'))}
            askAgent
          />
        )}
        {cardJob && (
          <LaunchProgressCard
            job={cardJob}
            onDismiss={closeLaunchCard}
            cancelling={cancelMutation.isPending && cancelMutation.variables === cardJob.id}
            onCancel={id => cancelMutation.mutate(id)}
            onRestartSignin={id => signinRestartMutation.mutate(id)}
            restartingSignin={signinRestartMutation.isPending}
            onFetchSignin={id => signinMutation.mutate(id)}
            fetchingSignin={signinMutation.isPending}
            signinNotice={signinNotice && signinNotice.jobId === cardJob.id ? signinNotice : null}
            onSkipSignin={id => signinSkipMutation.mutate(id)}
            skippingSignin={signinSkipMutation.isPending}
            // A gateway that cannot launch refuses the policy read as well.
            policyHelp={launcherNeedsPosix ? undefined : (
              <div className="mt-3">
                <p className="m-0 text-[13px] text-text">{i18nT('pages.settings.remoteCrewPanel.launch_denied_policy', { profile: cardJob.profile || i18nT('pages.settings.instancesPanel.default_credential_chain') })}</p>
                <div className="mt-2 flex flex-wrap items-center gap-2">
                  <CopyPolicyAction answer={copies[`launch:${cardJob.id}`]} onCopy={policy => copyPolicy(`launch:${cardJob.id}`, policy)} />
                </div>
                {/* No hand-off: like the card's own error, it sits beside the live
                    launch form (profile, size, subnet), which navigating away discards. */}
                <ErrorNotice variant="inline" className="mt-1.5" message={copies[`launch:${cardJob.id}`]?.error} />
              </div>
            )}
          />
        )}
      </div>
  )

  // A launch still creating its machine is a row of My Crews too, and so is a
  // cancelled one while its machine is deleted and for a while after.
  const launchRows = launches.filter(job =>
    !isRegistered(job) && (isInProgress(job) || cancelledRowShown(job, rowClock)))

  return (
    <div className="space-y-6">
      {Notices}

      <CrewSection
        label={i18nT('pages.settings.remoteCrewPanel.my_crews')}
        count={instances.length + launchRows.length + personalRelayCrews.length}
        testId="remote-crew-my-crews"
        trailing={(
          <span className="flex items-center gap-2">
            <Btn onClick={() => { reloadInstances(); refreshRelayCrews() }} aria-label={i18nT('pages.settings.instancesPanel.refresh')}><RefreshCw className="lucide-inline" /></Btn>
            <Btn primary onClick={() => setAddMode('choose')}>
              <Plus className="lucide-inline" /> {i18nT('pages.settings.remoteCrewPanel.add_crew')}
            </Btn>
          </span>
        )}
      >
        <p id={CREW_SWITCH_HINT_ID} className="text-[12px] text-muted">
          {i18nT('pages.settings.remoteCrewPanel.crew_switch_hint')}{' '}
          {i18nT('pages.settings.remoteCrewPanel.up_to_warm', { n: warmCap })}
        </p>
        <Card>
          {needsRestart && <RemoteCrewRestartBanner />}
          {listLoading ? (
            <div className="flex items-center gap-2 text-muted text-sm py-2">
              <RefreshCw className="lucide-inline animate-spin" /> {i18nT('pages.settings.instancesPanel.loading')}
            </div>
          ) : loadError ? (
            // Never fall through to the empty state on a failed load — that
            // reads as "your crews are gone" when the list simply did not load.
            <div className="py-1">
              {/* No hand-off: the Add Crew forms belong to this page — a failed
                  list refresh must not offer a navigation that discards them. */}
              <ErrorNotice message={loadErrorMessage} />
              {/* Refresh replays the same rejected credential, so it can only
                  reproduce the error until the user re-authenticates through
                  the banner the notice points at. */}
              {!authExpired && (
                <HiddenWhileWaiting message={loadErrorMessage}>
                  <Btn className="mt-2" onClick={() => { reloadInstances(); reloadLaunches() }}>
                    <RefreshCw className="lucide-inline" /> {i18nT('pages.settings.instancesPanel.refresh')}
                  </Btn>
                </HiddenWhileWaiting>
              )}
            </div>
          ) : (
            <div>
              <CrewVersionsReadError anyConnected={instances.some(i => !i.disabled && i.status.state === 'connected')} />
              {instances.map(inst => (
                <CrewRow
                  key={inst.id}
                  inst={inst}
                  cloudTag={inst.connection_method === 'ssm' && inst.ssm_target ? cloudTagByInstanceId.get(inst.ssm_target) ?? null : null}
                  signinJob={shownSigninJob(inst)}
                  signinCheckError={signinCheckError(inst)}
                  onRestartSignin={id => signinRestartMutation.mutate(id)}
                  // Keyed to THIS row's job: the mutation is one object shared by
                  // every row, so its bare `isPending` would disable the sign-in
                  // buttons on every other unsigned instance the moment one is
                  // clicked -- reading as if the whole panel were busy.
                  restartingSignin={signinRestartMutation.isPending && signinRestartMutation.variables === signinJobIdFor(inst)}
                  onFetchSignin={id => signinMutation.mutate(id)}
                  fetchingSignin={signinMutation.isPending && signinMutation.variables === signinJobIdFor(inst)}
                  signinNotice={signinNotice && signinNotice.jobId === signinJobIdFor(inst) ? signinNotice : null}
                  busy={busy}
                  connectBlocked={needsRestart}
                  deleting={inst.ssm_target ? deletingTags.has(cloudTagByInstanceId.get(inst.ssm_target) ?? '') || removingInstanceIds.has(inst.ssm_target) : false}
                  confirmDelete={confirmDeleteTag !== null && confirmDeleteTag === (inst.ssm_target ? cloudTagByInstanceId.get(inst.ssm_target) : null)}
                  confirmRemove={confirmRemoveId === inst.id}
                  onConnect={id => connectMutation.mutate(id)}
                  onOpen={id => { selectInstance(id) }}
                  onDisconnect={id => disconnectMutation.mutate(id)}
                  onSetEnabled={(id, enabled) => crewToggleMutation.mutate({ id, enabled })}
                  onDiagnose={id => diagnoseMutation.mutate(id)}
                  onRemove={id => removeMutation.mutate(id)}
                  onStop={(tag, coords) => stopMutation.mutate({ tag, coords })}
                  onStart={(tag, coords) => startMutation.mutate({ tag, coords })}
                  onDelete={(tag, coords) => deleteMutation.mutate({ tag, coords, id: inst.id })}
                  onRequestDelete={tag => { deleteMemory.reset(); setConfirmDeleteTag(tag) }}
                  onRequestRemove={id => { removeMemory.reset(); setConfirmRemoveId(id) }}
                  memoryFirst={confirmRemoveId === inst.id ? removeMemory.erasesFirst : deleteMemory.erasesFirst}
                  removeMemory={
                    confirmRemoveId === inst.id
                      ? <RemoveMemoryChoiceField crewId={inst.id} {...removeMemory.field} />
                      : confirmDeleteTag !== null
                        // Passed to every row; a row shows it only while its own Delete asks.
                        ? <RemoveMemoryChoiceField crewId={inst.id} crewDeleted {...deleteMemory.field} />
                        : null
                  }
                  editing={editingId === inst.id}
                  blocked={editBlockedId === inst.id}
                  onEdit={id => {
                    // Switching rows would unmount another crew's draft.
                    if (
                      id !== null
                      && editDraft !== null
                      && id !== editDraft.id
                    ) {
                      setEditBlockedId(id)
                      return
                    }
                    setEditBlockedId(null)
                    // Cancel (id === null) is the user CHOOSING to discard; the draft
                    // goes with it. Every other way the form disappears keeps it.
                    if (id === null) dispatch(setCrewEditForm(null))
                    setEditingId(id)
                  }}
                  editDraft={editDraft?.id === inst.id ? editDraft.draft : null}
                  editExternallyChanged={editDraft?.id === inst.id ? editExternallyChanged : []}
                  // A three-way merge, with the old baseline as the merge base: the
                  // user's TYPED fields are kept, and every field they did not touch
                  // is taken from the record that actually exists. Keeping all the old
                  // values instead would turn untouched-but-stale fields into
                  // deliberate writes — the exact clobber the baseline exists to stop.
                  editDraftSeq={editDraft?.id === inst.id ? editDraft.seq : 0}
                  onEditRebase={() => {
                    if (editDraft === null || editDraft.id !== inst.id) return
                    const base = instanceFormFromView(editDraft.draft.baseline)
                    const live = instanceFormFromView(inst)
                    const merged = { ...live }
                    for (const k of Object.keys(base) as (keyof typeof base)[]) {
                      if (editDraft.draft.values[k] === base[k]) continue
                      // Field-wise assign: the value's type is the field's own, and
                      // a generic index write cannot see that.
                      Object.assign(merged, { [k]: editDraft.draft.values[k] })
                    }
                    dispatch(setCrewEditForm({
                      id: inst.id,
                      draft: { values: merged, baseline: inst },
                      seq: editDraft.seq + 1,
                    }))
                  }}
                  onEditDraftChange={draft => {
                    const next =
                      draft === null
                        ? null
                        : {
                            id: inst.id, draft,
                            seq: editDraft?.id === inst.id ? editDraft.seq : 0,
                          }
                    // Same values, same action: the report fires on every keystroke,
                    // and dispatching an equal-but-new object re-renders for nothing.
                    if (JSON.stringify(editDraft) === JSON.stringify(next)) return
                    if (next === null) setEditBlockedId(null)
                    dispatch(setCrewEditForm(next))
                  }}
                  // Clearing editingId without clearing the refusal left the UI
                  // instructing the user about a form that no longer exists.
                  onEditSaved={updated => {
                    setEditingId(null)
                    dispatch(setCrewEditForm(null))
                    setEditBlockedId(null)
                    // A warm pane is an iframe pointed at the OLD local port with the
                    // OLD token. If the save tore the tunnel down (any transport
                    // field changed), that pane cannot be revived by reconnecting —
                    // it would reuse a credential the new tunnel never issued and sit
                    // on 403. Drop it so the next Connect builds a fresh one. A
                    // name-or-ttl-only edit leaves the tunnel up, and its pane keeps
                    // working, so it is deliberately NOT dropped.
                    if (updated.status?.state !== 'connected') dispatch(removeWarm(inst.id))
                    reloadInstances()
                  }}
                />
              ))}
              {/* A sign-in retry is also in progress, but its crew is already a
                  row below (the connect step ran); a second "Setting up" row
                  would read as a second instance being created — and billed. */}
              {launchRows.map(listed => {
                // The polled copy outranks the list's snapshot, as for a crew
                // row: the sign-in code must show the moment the gateway has it.
                const job = launchDetail?.id === listed.id ? launchDetail : listed
                return (
                  <SettingUpRow
                    key={job.id}
                    job={job}
                    cancelling={cancelMutation.isPending && cancelMutation.variables === job.id}
                    onCancel={id => cancelMutation.mutate(id)}
                    onRestartSignin={id => signinRestartMutation.mutate(id)}
                    restartingSignin={signinRestartMutation.isPending && signinRestartMutation.variables === job.id}
                    onFetchSignin={id => signinMutation.mutate(id)}
                    fetchingSignin={signinMutation.isPending && signinMutation.variables === job.id}
                    signinNotice={signinNotice && signinNotice.jobId === job.id ? signinNotice : null}
                  />
                )
              })}
              {inProgress.length === 0 && launchRows.length === 0 && instances.length === 0 && personalRelayCrews.length === 0 && relayCrewsSettled && (
                <div className="text-[13px] text-muted py-1">{i18nT('pages.settings.remoteCrewPanel.no_crews')}</div>
              )}
            </div>
          )}
          <PersonalRelayCrewRows crews={personalRelayCrews} />
          {confirmDeleteTag !== null && <p className="mt-2 text-[12px] text-warn">{i18nT('pages.settings.remoteCrewPanel.delete_warning')}</p>}
          {confirmRemoveId !== null && <p className="mt-2 text-[12px] text-warn">{i18nT('pages.settings.remoteCrewPanel.remove_warning')}</p>}
        </Card>
      </CrewSection>

      <SharedCrewsCards pageListsPersonalCrews />

      <div ref={onSettings} className="contents"><RemoteCrewSettingsSection
        instances={instances}
        defaultDestination={instancesQuery.data?.default_destination ?? ''}
        listRead={instancesQuery.isSuccess}
        readPaused={instancesQuery.fetchStatus === 'paused'}
        // Empty the rows first: a refused re-read keeps the last list, whose rows would stay
        // selectable. The query stays settled, so the page never falls back to its loading card.
        onTurnedOff={() => {
          setActionErr(null)
          setRestartPending(true)
          focusSwitch.current = true
          // A crew pane left in front would have no tab or host bar to leave it by: the local Crew comes
          // forward. Warm entries are left to the warm keeper, which keeps relayed panes and their drafts.
          const activeId = appStore.getState().instances.activeId
          if (activeId && instances.some(i => i.id === activeId)) dispatch(setActiveId(null))
          queryClient.setQueryData<typeof instancesQuery.data>(['instances'], d => d && { ...d, instances: [] })
          // The focus request belongs to this turn-off only: dropped unless its re-read says off.
          return queryClient.invalidateQueries({ queryKey: ['instances'] }).finally(() => {
            if (!isInstancesDisabledError(queryClient.getQueryState(['instances'])?.error)) focusSwitch.current = false
          })
        }}
      /></div>

      {addMode !== null && (
        <AddCrewModal
          mode={addMode}
          onMode={setAddMode}
          onClose={() => { setAddMode(null); onAddClosed?.(launchAccepted.current || launchMutation.isPending) }}
          setup={setupForm}
          // A crew added is a row of My Crews, so the modal's job is done.
          connect={<AddInstanceForm onAdded={() => { reloadInstances(); setAddMode(null); onAddClosed?.(true) }} />}
        />
      )}
    </div>
  )
}
