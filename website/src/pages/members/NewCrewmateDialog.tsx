/**
 * "New crewmate" — the create dialog the Crewmates page opens from its header
 * "+" and its empty-state hero.
 *
 * A crewmate IS a crew record, so this posts to the same `POST /api/agents`
 * the crew manager's create form uses; the two stay one write path with two
 * front doors.
 *
 * One card, top to bottom: the look as its hero (a centred tile whose pencil
 * opens the avatar editor), the name under its label, Create, and a centred
 * "Advanced settings" toggle under it, so the primary action follows the name
 * directly. The way out is the modal's header X. Every crewmate starts as Kiro Crew's
 * own source-defined worker; abilities are added afterwards in its editor
 * (Add abilities), so there is no template to pick here. The "Advanced
 * settings" toggle unfolds the rest of the form inline, in the same card,
 * directly under that line, and the unfolded region ends with a second
 * Create: its goal in plain words,
 * and everything the crew manager's form also asks (workspace, model, routing
 * triggers, session colour), rendered by the SAME `Field` frame and field
 * components the editor mounts, so the two forms cannot drift. The disclosure
 * starts folded (`startExpanded` opens it, for the doors that ask for every
 * setting up front: the "+" menu's Advanced row and the crew manager), and
 * folding it hides those fields without clearing them: what was typed or
 * picked there is still sent.
 *
 * "Goal" is stored as the crew record's `description`: the
 * one free-text field the record already carries for a human-readable
 * account of the crew, and the line the crewmate's first greeting is seeded
 * from (see MembersPage). Memory is provisioned by the server on create
 * (a private store per crewmate). The one choice is in Advanced settings and
 * only when there is something to offer: start from the memory a deleted
 * crewmate left behind, which the server binds to this crewmate as it is
 * (nothing is copied). The look follows the
 * name until the user picks an icon and colour in the avatar editor (icon
 * tier only); a pick is pinned on the record and survives a renamed draft,
 * and anything richer (a picture, a pack) is edited on the detail page
 * afterwards.
 *
 * `firstGreeting` asks the server to open the new crewmate's first chat with
 * the crewmate asking what it should do (`first_greeting` on the create; the
 * page's greeting request then starts that turn), and the card's hint says so.
 * The crew manager's door does not ask, opens no chat, and shows no hint.
 *
 * `initialDraft` pre-fills an opening with a proposed name and goal (a
 * crewmate's create link, a guide): the name lands in Name, the goal in "Goal",
 * and Advanced settings opens with it so the goal is in view.
 * The draft is a starting point, not a change: an opening left as it was
 * proposed leaves without asking, like a blank one. `guided` marks the door
 * the `crewmate.create` guide walks: its Create carries the guide's anchor,
 * and the create request carries the guide's headers so the gateway can
 * confirm the step from what it actually created.
 *
 * Kept mounted and driven by `open` (Modal's own contract): `Modal` renders
 * nothing while closed, and the form state below is reset on every open so a
 * dismissed draft does not reappear.
 */
import { sliceCodePoints } from '../../utils/codePoints'
import { useCallback, useEffect, useLayoutEffect, useRef, useState, useMemo } from 'react'
import { useTranslation } from 'react-i18next'
import { ChevronDown, Pencil } from 'lucide-react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { AnimatePresence, motion, useReducedMotion } from 'framer-motion'

import Modal from '../../components/Modal'
import CrewAvatar, { type CrewAvatarOverride } from '../../components/CrewAvatar'
import { lookSeed, defaultLookFor } from '../../lib/avatarPoses'
import CrewAvatarBuilder from '../../components/CrewAvatarBuilder'
import ErrorNotice from '../../components/ErrorNotice'
import { DataHomeOwnerHelp, dataHomeOwnerMessage, dataHomeReadOnlyMessage } from '../../components/DataHomeOwnerNotice'
import SimpleSelect from '../../components/SimpleSelect'
import { InstantTip, useInstantTip } from '../../components/InstantTip'
import { Btn, Input } from '../../components/ui'
import { api } from '../../api/client'
import { MEMBERS_ROSTER_QUERY_KEY } from '../../api/membersQuery'
import { useSidePanelLeaveGuard } from '../../components/SidePanelLayout'
// From the side-effect-free module, not `api/client`: test doubles of the
// client mock only `api`, and an `instanceof` against an undefined import
// throws instead of falling through to the generic message.
import { ApiError, isPermissionRefusal } from '../../api/apiError'
import { parseErrorCode } from '../../utils/errorReport'
import { useAvailableModelsQuery } from '../../hooks/useAvailableModels'
import { useGuideRequestHeaders, useGuideSaveLifecycle } from '../../guide/GuideContext'
import { GUIDE_ANCHORS } from '../../guide/guideActions'
import { guideAnchor, maybe } from '../../uiLocations/targetRegistry'
import {
  Field,
  INHERIT_MODEL,
  ModelField,
  OWN_WORKSPACE,
  SessionColorField,
  TriggersField,
  WorkspaceField,
  WorkspaceModal,
} from '../../components/crew/crewFields'

/** The binding a new crewmate starts on: the built-in kiro agent every install
 *  ships. The server repoints it to the crewmate's own file at create and reads
 *  nothing from it (`mate_config.adopt_own_file`). */
export const DEFAULT_CREWMATE_TEMPLATE = 'kirocrew'
/** The id the Advanced settings row's `aria-controls` points at. */
const ADVANCED_ID = 'crewmate-create-advanced'

/**
 * How the Advanced fields unfold and fold. Opening is sequenced: the region
 * grows first and the fields fade in once there is room for them, so the
 * content below (the hint, the footer) never rides up over fields that are
 * still half visible. Folding overlaps the two: the fields start fading and
 * the height starts closing a moment later, eased out so the gap closes
 * fastest first. Waiting for the fade to finish would leave the card sitting
 * blank before it shrinks. The overlap is safe because the region clips
 * while it moves (`overflow` is `hidden` from the start of either animation
 * and `visible` once open), so a fading field is cut at the region's edge
 * rather than drawn over what follows, and a focus ring is not cut at rest.
 */
const ADVANCED_INITIAL = { height: 0, opacity: 0, overflow: 'hidden' } as const
const ADVANCED_OPEN = {
  height: 'auto',
  opacity: 1,
  transitionEnd: { overflow: 'visible' },
  transition: {
    height: { duration: 0.2, ease: 'easeOut' },
    opacity: { duration: 0.14, delay: 0.12, ease: 'easeOut' },
  },
} as const
const ADVANCED_FOLD = {
  height: 0,
  opacity: 0,
  overflow: 'hidden',
  transition: {
    opacity: { duration: 0.08, ease: 'easeIn' },
    height: { duration: 0.18, delay: 0.03, ease: 'easeOut' },
  },
} as const
/** Reduced motion: a cut both ways. */
const ADVANCED_CUT = { duration: 0 } as const

/**
 * The Advanced settings toggle: a quiet centred text button under the name,
 * the chevron before the label. The fields it unfolds open directly below
 * it, so the chevron turns from pointing down to pointing up while they are
 * open. Under reduced motion the chevron turns without animating.
 */
function AdvancedSettingsToggle({ open, onToggle, label, disabled }: {
  open: boolean
  onToggle: () => void
  label: string
  /** Locked while the create is out, like the fields it unfolds. */
  disabled?: boolean
}) {
  const reduceMotion = useReducedMotion()
  return (
    <Btn
      type="button"
      onClick={onToggle}
      disabled={disabled}
      aria-expanded={open}
      aria-controls={ADVANCED_ID}
      className={SUBTLE_TEXT_BUTTON}
      data-testid="crewmate-create-advanced-toggle"
    >
      <motion.span
        className="flex shrink-0"
        aria-hidden="true"
        initial={false}
        animate={{ rotate: open ? 180 : 0 }}
        transition={reduceMotion ? { duration: 0 } : { duration: 0.18, ease: 'easeOut' }}
        data-testid="crewmate-create-advanced-chevron"
      >
        <ChevronDown size={15} />
      </motion.span>
      <span className="min-w-0">{label}</span>
    </Btn>
  )
}

/** The quiet text-button look of the Advanced settings toggle: 44px tall
 *  on a phone (the touch-target floor), compact from sm up. */
const SUBTLE_TEXT_BUTTON =
  'flex min-h-11 items-center gap-1 rounded-md border-none bg-transparent px-2 text-[13px] text-muted cursor-pointer hover:bg-bg-hover hover:text-text focus-ring disabled:cursor-default disabled:opacity-60 sm:min-h-8'

/**
 * The look, as the card's hero: the crewmate's face on a 96px tile, with a
 * round pencil badge on its corner. The tile and the badge are one button,
 * one tab stop and one name; a press opens the avatar editor (icon tier
 * only). Until the user picks one, the face follows the name, exactly as the
 * roster draws a crewmate with no pinned look; once picked, it stays put
 * while the name changes.
 *
 * The badge carries the shared `InstantTip` hint: pointer hover on the badge
 * shows it, and so does keyboard focus on the tile (only `:focus-visible`).
 * The hint repeats the button's `aria-label`, so it is not wired as its
 * description as well.
 */
function LookTile({ seed, avatar, onEdit, label, disabled }: {
  seed: string
  avatar: CrewAvatarOverride | null
  onEdit: () => void
  label: string
  disabled: boolean
}) {
  const { tip, tipHandlers, tipId } = useInstantTip()
  const { onPointerEnter, onPointerDown, onPointerUp, onMouseEnter, onMouseLeave, onFocus, onBlur } = tipHandlers
  return (
    <>
      <Btn
        type="button"
        onClick={onEdit}
        disabled={disabled}
        aria-label={label}
        onPointerEnter={onPointerEnter}
        onPointerDown={onPointerDown}
        onPointerUp={onPointerUp}
        onFocus={(e) => { if (e.currentTarget.matches(':focus-visible')) onFocus(e) }}
        onBlur={onBlur}
        className="group relative shrink-0 rounded-full border-none bg-transparent p-0 cursor-pointer focus-ring disabled:cursor-default disabled:opacity-60"
        data-testid="crewmate-create-look"
      >
        <CrewAvatar seed={seed} avatar={avatar ?? undefined} size={96} />
        <span
          aria-hidden="true"
          onMouseEnter={onMouseEnter}
          onMouseLeave={onMouseLeave}
          className="absolute -bottom-1.5 -right-1.5 flex size-7 items-center justify-center rounded-full border border-border-strong bg-bg text-text shadow-md transition-colors group-hover:bg-bg-hover group-focus-visible:ring-2 group-focus-visible:ring-[var(--ring)] group-focus-visible:ring-offset-1 group-focus-visible:ring-offset-[var(--bg)]"
          data-testid="crewmate-create-look-edit"
        >
          <Pencil size={14} />
        </span>
      </Btn>
      <InstantTip tip={tip} tipId={tipId} className="w-max max-w-[calc(100vw-1rem)] whitespace-nowrap text-text">
        {label}
      </InstantTip>
    </>
  )
}

/**
 * The form's DOM id. Every control, the one Create included, lives
 * inside the form, so Create is a submit button by nesting, and a form
 * with a submit button is what gives Enter in the Name field its implicit
 * submission (with two text fields and no submit button, Enter does nothing).
 */
const FORM_ID = 'crewmate-create-form'

/** Longest the create waits for the registry/config caches to re-read before
 *  handing over anyway (see `createMut.onSuccess`). */
export const CACHE_WARM_BOUND_MS = 2500
/** Longest a create with no server answer waits for the roster read that
 *  reconciles it (see `createMut.onError`). Past it the roster counts as
 *  unreadable — the same `null` an errored read yields — so the dialog says
 *  "unconfirmed" and unlocks instead of sitting on "Creating…". */
export const RECONCILE_BOUND_MS = 2500

/** Create refusals whose cause is this computer's storage: the Bot's memory
 *  database or its own folder could not be made (`POST /api/agents`, 409). */
const CREATE_STORAGE_CODES = new Set([
  'member_memory_unavailable',
  'workspace_dir_uncreatable',
  'workspace_dir_not_a_directory',
])
/** The create refusal for a data home another account owns (409). */
const DATA_HOME_NOT_OWNED = 'data_home_not_owned'
/** The disk those files are on is read-only, so nothing can be saved. */
const DATA_HOME_READ_ONLY = 'data_home_read_only'

/** A string field of a JSON refusal body, or `''`. */
function errorBodyField(body: string, field: string): string {
  try {
    const value = (JSON.parse(body) as Record<string, unknown>)?.[field]
    return typeof value === 'string' ? value : ''
  } catch {
    return ''
  }
}
/** Longest server reason shown after a create failure, in characters. */
const CREATE_REASON_MAX = 200

/** The server's reason as one short line, or `''` when it gave none. */
function createFailureReason(reason: string | undefined): string {
  const line = (reason ?? '').replace(/\s+/g, ' ').trim()
  return line.length > CREATE_REASON_MAX ? `${sliceCodePoints(line, 0, CREATE_REASON_MAX - 1)}…` : line
}

/** What the page needs to open the new crewmate's chat and seed its greeting. */
export interface CreatedCrewmate {
  /** Exact crew name — MembersPage's `?member=` resolves by name. */
  name: string
  /** The goal line as typed; '' when left blank. */
  job: string
}

/** The `POST /api/agents` body — the crew manager's create payload plus the
 *  record's `description`, which carries the goal. `model` is
 *  sent only when pinned: the inherit spelling is the server's default. */
interface CreateBody {
  name: string
  kiro_agent: string
  workspace: string
  memory_store: string
  description: string
  triggers: string
  session_color: string
  model?: string
  avatar?: CrewAvatarOverride
  first_greeting?: true
  /** A kept memory store to start from instead of a fresh one. */
  adopt_memory_store?: string
}

/** A proposed name and goal an opening starts from. */
export interface CrewmateDraft {
  name: string
  goal: string
}

export default function NewCrewmateDialog({
  open, onClose, onCreated, existingNames, startExpanded = false, firstGreeting = false,
  initialDraft, returnFocusTo, guided = false, onDraftStateChange, onFailed,
}: {
  open: boolean
  returnFocusTo?: React.RefObject<HTMLElement | null>
  /** Pre-fills the opening (see the header comment). A new object re-fills an
   *  opening already on screen; the host replaces it only once leaving the
   *  current draft was agreed. */
  initialDraft?: CrewmateDraft
  /** This is the door the `crewmate.create` guide walks (see the header comment). */
  guided?: boolean
  /** Whether the user changed the opening (`edited`) and whether a create is
   *  in flight (`busy`), for a host that steps a pristine card aside. */
  onDraftStateChange?: (state: { edited: boolean; busy: boolean }) => void
  /** A create that failed, in the words the card shows: lets a page that
   *  hid the card mid-create still tell the user nothing was made. */
  onFailed?: (message: string) => void
  /** Every open starts with Advanced settings unfolded: the doors that ask
   *  for every setting up front. Folded otherwise. */
  startExpanded?: boolean
  /** Ask the server to open the new crewmate's first chat with its goal
   *  question (see the header comment). */
  firstGreeting?: boolean
  onClose: () => void
  /** Fired once the server has the record; the page takes it from there. */
  onCreated: (created: CreatedCrewmate) => void
  /**
   * The roster's names as the page last read them. A name already here is
   * refused before any request (the server would answer `agent_exists`), and
   * it is what makes the post-failure reconcile below sound: a row found
   * AFTER a dropped request proves this request committed only if the name
   * was absent BEFORE it.
   */
  existingNames: readonly string[]
}) {
  const { t } = useTranslation()
  const reduceMotion = useReducedMotion()

  const [name, setName] = useState('')
  // The look the user picked in the avatar editor; null = fall back to the
  // name-seeded DEFAULT ICON (see defaultLookFor), never the trait ghost.
  const [look, setLook] = useState<CrewAvatarOverride | null>(null)
  const [lookOpen, setLookOpen] = useState(false)
  const [job, setJob] = useState('')
  const [advanced, setAdvanced] = useState(startExpanded)
  // A workspace of its own unless Advanced names one to share.
  const [workspace, setWorkspace] = useState(OWN_WORKSPACE)
  const [pendingWorkspace, setPendingWorkspace] = useState<string | null>(null)
  const [model, setModel] = useState(INHERIT_MODEL)
  const [triggers, setTriggers] = useState('')
  const [sessionColor, setSessionColor] = useState('')
  // '' = a fresh, empty memory; a store name = the kept memory of a deleted
  // crewmate, which this one starts from (`adopt_memory_store`).
  const [memory, setMemory] = useState('')
  // The nested New workspace dialog: whether it is open, and the GENERATION
  // of that opening. `WorkspaceForm`'s create is an awaited POST whose
  // continuation calls `onCreated` when the answer lands — after Radix has
  // already unmounted the form if the user pressed Cancel / X / Escape in the
  // meantime, or after this dialog was reset for a new crewmate. Without a
  // guard that late answer would still write the workspaces cache, park the
  // name in `pendingWorkspace` and switch a draft the user never asked to
  // change (a NEW draft, even, if the parent had been reopened). So every
  // opening gets a generation; the `onCreated` handed to that opening carries
  // it; and every close path — nested Cancel / X / Escape / backdrop, the
  // parent's reset-on-open, the parent closing, unmount — bumps the live
  // counter synchronously. A completion whose generation is no longer the
  // live one makes no cache write, no pending pick, no draft change and no
  // fetch; it only marks the list stale, since the workspace exists either
  // way. A completion from the still-open generation behaves as before.
  const [wsModal, setWsModal] = useState<{ open: boolean; gen: number }>({ open: false, gen: 0 })
  const wsModalOpen = wsModal.open
  const wsGen = useRef(0)
  const openWsModal = () => {
    wsGen.current += 1
    setWsModal({ open: true, gen: wsGen.current })
  }
  // Invalidates first, then closes: the bump is synchronous so a POST that
  // resolves in the same tick as the close still misses.
  const closeWsModal = useCallback(() => {
    wsGen.current += 1
    setWsModal((prev) => (prev.open ? { open: false, gen: prev.gen } : prev))
  }, [])
  // The nested New workspace form's unsaved input. Counted into this dialog's
  // navigation stake: a route change unmounts both, and the workspace draft is
  // as lost as the crewmate's. `WorkspaceModal` stays mounted across closes
  // (see its note on Radix layers), so this is read live, not on open.
  const [wsDirty, setWsDirty] = useState(false)
  const queryClient = useQueryClient()
  // Client-side validation ("name is required") is kept apart from a request
  // that FAILED: a blank name never left the browser, so it is not an error.
  const [hint, setHint] = useState('')
  // The server's own "already exists" (a 409 the roster did not predict):
  // said through the request-error notice like every server answer, AND
  // marked on the Name field, since the field is what the answer is about.
  const [nameRefused, setNameRefused] = useState(false)
  const [error, setError] = useState('')
  // The docs link the server sent with `data_home_not_owned`, shown under the
  // notice with the likely cause. Every other failure clears it (see `fail`).
  const [dataHomeHelpUrl, setDataHomeHelpUrl] = useState('')
  // The one failure that is NOT "nothing was created": the request got no
  // answer and the roster could not be read to reconcile it. It is rendered
  // through the same notice as every other failure, but under its own lead
  // and test id, because its next step differs — check the list, do not
  // simply resubmit — and a notice that reads like the retry-safe ones
  // invites the second POST that creates a namesake.
  const [unconfirmed, setUnconfirmed] = useState(false)

  // Every open starts blank, or from the proposal it was opened with: a
  // dismissed draft must not come back.
  useEffect(() => {
    if (!open) return
    const draftName = initialDraft?.name ?? ''
    const draftGoal = initialDraft?.goal ?? ''
    setLook(null); setLookOpen(false)
    setName(draftName); setJob(draftGoal); setAdvanced(startExpanded || draftGoal.trim() !== '')
    setWorkspace(OWN_WORKSPACE); setModel(INHERIT_MODEL); setTriggers(''); setSessionColor(''); setMemory('')
    setHint(''); setError(''); setNameRefused(false); setUnconfirmed(false); setPendingWorkspace(null)
    // The nested workspace form too: a draft left in it belongs to the
    // dismissed open, and `atStake` must not count it against the next one.
    // Its generation was already retired when `open` dropped (the layout
    // effect below); this close is for the state, which the retire left alone.
    closeWsModal(); setWsDirty(false)
    // The draft is read by identity: a new proposal object re-fills an
    // opening already on screen, even one carrying the same text.
  }, [open, closeWsModal, startExpanded, initialDraft])
  // Closing the parent retires the nested generation too. The parent cannot
  // be dismissed while the nested dialog is open (see `dismissDisabled`), but
  // `open` can still drop with a create in flight — the page flips it from
  // outside, or unmounts the dialog on a route change the user confirmed —
  // and the reset above only runs on the NEXT open, which may never come.
  // A LAYOUT effect, not a passive one: a passive effect runs after paint,
  // and a POST that settles in the gap between the commit that closed the
  // dialog and that effect would still find the live generation and land on
  // a closed draft. The layout body runs synchronously inside the commit, so
  // by the time any continuation can run the generation is already retired.
  // Not a render-time ref write either: a render may be discarded or replayed
  // under concurrent rendering, and a bump that never committed would retire
  // a generation that is still open. The cleanup does the same on unmount,
  // and on every `open` transition (the retire is idempotent: `openWsModal`
  // is the only path that mints a generation, and it runs from a click).
  useLayoutEffect(() => {
    if (!open) closeWsModal()
    return () => { wsGen.current += 1 }
  }, [open, closeWsModal])

  // Option lists come from the same reads the crew editor uses, fetched only
  // while the dialog is open. Each falls back to its built-in default when
  // the read fails, and the failure is SAID: one notice, first failure wins,
  // so a shortened list never passes for the whole set of choices.
  const { data: workspacesData, refetch: refetchWorkspaces, error: workspacesError } = useQuery({
    queryKey: ['workspaces'],
    queryFn: () => api.workspaces(),
    enabled: open,
  })
  const { data: availableModels, error: modelsError } = useAvailableModelsQuery({ enabled: open })
  // Kept memory a deleted crewmate left behind. Re-read on every open, like the
  // catalog. The field only shows when there is something to offer; a failed
  // read is said in the same notice as the other lists, so it never passes for
  // "nothing kept". The default (a fresh memory) is unaffected. The list is the
  // owner's: a non-owner's refusal means nothing is kept for them, not a failure.
  const { data: keptMemory, refetch: refetchKeptMemory, error: keptMemoryError } = useQuery({
    queryKey: ['memory-ownerless-stores'],
    queryFn: () => api.memoryOwnerlessStores(),
    enabled: open,
    staleTime: 0,
  })
  const keptStores = Array.isArray(keptMemory?.stores) ? keptMemory.stores : []
  const optionsError = workspacesError ?? modelsError ?? (isPermissionRefusal(keptMemoryError) ? null : keptMemoryError)

  // The look shown and stored when the user has not picked one: a name-seeded
  // icon (pose + colour both follow the name). Never null, so the create flow
  // never shows or stores the trait ghost a missing avatar falls back to.
  const effectiveLook = look ?? defaultLookFor(name)
  const workspaceOptions = useMemo(
    () => workspacesData?.workspaces?.map((w: { name: string }) => w.name) || ['default'],
    [workspacesData],
  )
  // A workspace created from Advanced is picked only once its option is on
  // the list: Radix's hidden form <select> gathers its options a commit after
  // the items mount, so writing the value in the same commit as the new option
  // reads back as '' and clears the field. Reset-on-open clears the pending
  // pick, so a dismissed-and-reopened dialog never receives it.
  useEffect(() => {
    if (pendingWorkspace && workspaceOptions.includes(pendingWorkspace)) {
      setWorkspace(pendingWorkspace)
      setPendingWorkspace(null)
    }
  }, [pendingWorkspace, workspaceOptions])
  const modelOptions = [
    INHERIT_MODEL,
    ...(availableModels || []).map((m) => m.name).filter((n) => n && n !== INHERIT_MODEL),
  ]

  // Every editable value counts as a draft, not only the two text fields: a
  // template or an Advanced pick is as lost on an accidental dismissal as a
  // typed name, and the reset-on-open above means there is no way back.
  // Measured against what the opening started from: a proposed name and goal
  // left as proposed are still the proposal (it lives on where it came from),
  // not the user's work.
  const dirty = Boolean(
    name !== (initialDraft?.name ?? '') || job !== (initialDraft?.goal ?? '')
    || workspace !== OWN_WORKSPACE || model !== INHERIT_MODEL || triggers || sessionColor || memory
    || look !== null || lookOpen,
  )

  // The mutation callbacks below outlive the dialog. A route change the user
  // confirmed through `create_leave_busy` unmounts the page, but React Query
  // still runs `onSuccess` when the POST resolves, and `onCreated` →
  // `openMember` → `setSearchParams` would then `navigate` the page they
  // chose back to `/members?member=<new name>` — the opposite of what the
  // confirm's own text promised. `useMutation` cancels nothing on unmount,
  // so every post-await continuation checks this ref before touching the
  // page. (The ref, not `open`: the dialog stays mounted while closed.)
  const mounted = useRef(true)
  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
    }
  }, [])
  /**
   * Re-read the roster behind EVERY door this dialog is opened from.
   *
   * Two readers, because the two doors do not share a query: the Crewmates page
   * renders `MEMBERS_ROSTER_QUERY_KEY` (`['kirocrew-agents', 'members-roster']`)
   * and the crew manager renders `['kirocrew-agents']` itself. An invalidation
   * matches when the FILTER key is a PREFIX of a query's key, and the roster leaf
   * is one segment LONGER than the registry key — so invalidating the leaf alone
   * never reaches the crew manager's list. Under the app's `staleTime: Infinity`
   * (queryClient.ts) that left the Crews-tab door holding its pre-request
   * snapshot: `existingNames` would keep refusing a name whose create never
   * landed, or miss one that did and let a resubmit leave as a second POST, which
   * is exactly the prediction the reconcile below is built on.
   *
   * `exact` on the registry key, so this stays the two queries that are stale
   * rather than every per-member projection nested under the prefix.
   *
   * `['kirocrewConfig']` goes with the registry key because the SAME write
   * (`POST /api/agents`) lands in both, and the crew manager's list is
   * config-derived (`KiroCrewAgentsPage`'s `['kirocrewConfig']` query). The
   * success path already invalidates both; this reconcile path — reached when a
   * create committed server-side but its response was lost (socket drop /
   * gateway restart mid-POST) or came back 409 `agent_exists` — must refresh the
   * same pair, or the committed crewmate is absent from the config-derived view
   * until a manual reload.
   */
  const refreshRosterReaders = useCallback(() => {
    void queryClient.invalidateQueries({ queryKey: MEMBERS_ROSTER_QUERY_KEY })
    void queryClient.invalidateQueries({ queryKey: ['kirocrew-agents'], exact: true })
    void queryClient.invalidateQueries({ queryKey: ['kirocrewConfig'] })
  }, [queryClient])
  const guideHeaders = useGuideRequestHeaders('crewmate.create')
  const guideSave = useGuideSaveLifecycle('crewmate.create')
  const onFailedRef = useRef(onFailed)
  onFailedRef.current = onFailed
  // Every failed create is said on the card AND reported up, so a card the
  // user left while it was busy cannot swallow the failure out of sight.
  const fail = useCallback((message: string) => {
    setDataHomeHelpUrl('')
    setError(message)
    onFailedRef.current?.(message)
  }, [])
  // A refusal the dialog has no plain-words copy for still says the server's
  // short reason after the product's sentence, so a create that keeps failing
  // carries something a person can report.
  const failWithReason = useCallback((message: string, reason: string | undefined) => {
    const short = createFailureReason(reason)
    fail(short ? `${message} ${t('pages.membersPage.create_failed_details', { reason: short })}` : message)
  }, [fail, t])
  const createMut = useMutation({
    mutationFn: async (body: CreateBody) => {
      // A guided create (the human pressed Start on a crewmate's guide and is now
      // pressing Create) carries the guide headers on THIS request, so the
      // gateway confirms the step from what it actually created. A progress
      // report still in flight (the guide catching up with a fast click)
      // would leave the headers unread and the save uncredited.
      if (!guided) return { r: await api.createKirocrewAgent(body) as { error?: string; name?: string }, credited: true }
      await guideSave.sync()
      const headers = guideHeaders()
      const r = await (headers ? api.createKirocrewAgent(body, headers) : api.createKirocrewAgent(body)) as { error?: string; name?: string }
      return { r, credited: !!headers }
    },
    onSuccess: async ({ r, credited }, body) => {
      // A 2xx whose body still carries `error` is a refusal in the server's
      // words; it is said in the product's, with the server's short reason.
      if (r?.error) { if (guided) guideSave.refused(); failWithReason(t('pages.membersPage.create_failed'), r.error); return }
      // Saved, but without the guide's headers (the guide had not reached its
      // Create step): the guide is closed honestly rather than left asking for
      // the press the user already made.
      if (!credited) guideSave.savedUncredited()
      // What the crew manager's own create form does (`refetchAgents`): the
      // page re-reads the roster leaf itself, but the registry and config
      // caches are held at `staleTime: Infinity`, and `POST /api/agents`
      // pushes no refresh frame. Left as a pre-write snapshot, the header
      // pencil's deep link (`?crew=<name>`) finds no such agent in the crew
      // manager and silently drops the editor. `exact`: the roster leaf under
      // this prefix is re-read by the page in its own order (openCreated), and
      // a second concurrent read here would race that one. Awaited, with the
      // inactive queries refetched too (`refetchType: 'all'`): an invalidated
      // query still serves its old data until the refetch lands, and the crew
      // manager mounting in that window would read the pre-write list. But
      // BOUNDED: the crewmate exists server-side the moment the POST resolved,
      // and every dismissal path is refused while the mutation is pending, so
      // a cache warm-up that stalls (a 429 ladder, a half-open socket) must
      // not hold the dialog on "Creating…" with no exit. Past the bound the
      // refetches keep going in the background and the create proceeds.
      const warm = Promise.all([
        queryClient.invalidateQueries({ queryKey: ['kirocrew-agents'], exact: true, refetchType: 'all' }),
        queryClient.invalidateQueries({ queryKey: ['kirocrewConfig'], refetchType: 'all' }),
        // The shared sessionless catalog key this dialog also reads at
        // `staleTime: 0` on open. Every OTHER reader of it holds it longer: the
        // command bar's crewmates view serves from it at `MATES_STALE_MS`, and
        // no server event invalidates it, so a crewmate created here would be
        // absent from that view for the stale window and from any later reader
        // until a reload. Marking it stale on create is the one freshness rule
        // every reader of this key inherits, in place of each inventing its own.
        // `refetchType: 'none'`: no reader is mounted on it at create time (the
        // dialog's own read is gated on `open`), so an eager refetch here would
        // be a catalog GET for a cache nobody is watching -- the next reader's
        // first fetch after this invalidation refetches because the key is
        // stale, which is the once-per-entry cost each view already pays.
        queryClient.invalidateQueries({ queryKey: ['agents-catalog', 'global'], refetchType: 'none' }),
      ])
      await Promise.race([warm, new Promise<void>((resolve) => setTimeout(resolve, CACHE_WARM_BOUND_MS))])
      if (!mounted.current) return
      // The server keys a free-form name by a derived id (the typed name
      // becomes its display_name), so the crewmate is opened by the id it
      // answered with, not the text the user typed.
      onCreated({ name: r?.name || body.name, job: body.description })
    },
    onError: async (e: Error, body) => {
      // A 4xx made nothing: the guide stops waiting on this save.
      if (guided && e instanceof ApiError && e.status >= 400 && e.status < 500) guideSave.refused()
      if (e instanceof ApiError) {
        const code = parseErrorCode(e.body)
        if (e.status === 409 && code === 'agent_exists') {
          // The server has just proved the roster behind this dialog is
          // stale (the name got past `existingNames`): refresh it, so the row
          // shows and the next attempt is refused here, without a request.
          refreshRosterReaders()
          fail(t('pages.membersPage.create_name_taken', { name: body.name }))
          setNameRefused(true)
          return
        }
        // A name the server refuses on sight (it looks like a credential, or a
        // URL carrying one) is a request the server answered, so — like the 409
        // above — it is said in the ErrorNotice (the repo's one error surface),
        // with its cause, and the Name field is marked as the thing to change.
        // Collapsing it to "Nothing was created — try again" would invite the
        // same name forever with the cause hidden. The server deliberately does
        // not echo such a name, and neither does the notice.
        if (e.status === 400 && code === 'credential_shaped_name') {
          fail(t('pages.membersPage.create_name_credential_shaped'))
          setNameRefused(true)
          return
        }
        // A display name the server cannot store as text (`members.
        // validate_member_name`): hidden or non-canonical characters, a line
        // break or tab, over the length cap, or nothing but periods. Not a
        // grammar this dialog could pre-check — the same-looking name can be
        // fine or not depending on invisible bytes — so the server's verdict
        // is said as the Name field's, with the fix the user can make, and
        // the draft is kept. The server's sentence names the rule in its own
        // terms and may echo part of the name; neither is shown. The copy is
        // a MENU of alternatives ("try another version: … ; … ; or …"), one
        // per rule the server applies, not a checklist: a name that trips
        // one rule is fine on the others, and a checklist would read as
        // "periods are forbidden" to someone whose name merely has one. The
        // first item leads with "retype pasted text": a pasted name can look
        // perfectly ordinary and still carry a non-canonical spelling, and
        // retyping needs no knowledge of which byte was wrong.
        if (e.status === 400 && code === 'invalid_member_name') {
          fail(t('pages.membersPage.create_name_unusable'))
          setNameRefused(true)
          return
        }
        // A name an agent template already holds: the name is what to change.
        if (e.status === 409 && code === 'template_name_in_use') {
          fail(t('pages.membersPage.create_name_reserved'))
          setNameRefused(true)
          return
        }
        // The kept memory picked here could not be used (another crewmate took
        // it meanwhile, or it no longer matches its record): nothing was
        // created, the pick goes back to an empty memory where the user can see
        // it, and the list is re-read so the stale row goes. A pick is always
        // sent as picked, so a stale one is refused by the server rather than
        // quietly becoming a fresh memory.
        if (e.status === 409 && code === 'adopt_memory_unavailable' && body.adopt_memory_store) {
          setMemory('')
          void refetchKeptMemory()
          fail(t('pages.membersPage.create_memory_unavailable'))
          return
        }
        // Every other answer is said in the product's words with its next
        // step, followed by the server's short reason. The server answered,
        // so nothing was created.
        // Files another account owns: which folder and owner, the likely cause
        // and the docs link, since no retry from here can get past it.
        if (code === DATA_HOME_NOT_OWNED) {
          fail(dataHomeOwnerMessage(errorBodyField(e.body, 'home'), errorBodyField(e.body, 'owner')))
          setDataHomeHelpUrl(errorBodyField(e.body, 'help_url'))
          return
        }
        if (code === DATA_HOME_READ_ONLY) {
          fail(dataHomeReadOnlyMessage(errorBodyField(e.body, 'home')))
          return
        }
        if (code === 'invalid_model') {
          failWithReason(t('pages.membersPage.create_failed_model'), e.message)
          return
        }
        if (code && CREATE_STORAGE_CODES.has(code)) {
          failWithReason(t('pages.membersPage.create_failed_storage'), e.message)
          return
        }
        failWithReason(t('pages.membersPage.create_failed'), e.message)
        return
      }
      // No server answer at all (a dropped connection, a parse error): the
      // request may still have reached the server and been committed. The
      // dialog reads the roster to say something TRUE, but never claims the
      // create as its own: a row of this name proves only that the name now
      // exists — another tab could have created it in the same window — so
      // there is no request-correlated confirmation to open a chat and seed a
      // greeting on. The row is reported as what a retry would meet (taken),
      // the roster behind the dialog is refreshed so the row shows, and the
      // user picks it from the list; nothing is sent to it. The mutation
      // stays pending until this settles, so the form stays locked meanwhile
      // — which is why the read is BOUNDED like the cache warm-up above: while
      // pending every exit (X, Escape, backdrop, Cancel) is refused, and a
      // roster read that stalls must not hold the dialog on "Creating…" with
      // no way out. Past the bound the roster counts as unreadable.
      const present = await Promise.race([
        api.members()
          .then((r) => r.members.some((m) => m.name === body.name))
          // A rejected read and a body without a roster (the handler above
          // throwing) are both "unreadable": `.then(ok, fail)` would let the
          // handler's own throw escape past `fail` and leave nothing said.
          .catch((): null => null),
        new Promise<null>((resolve) => setTimeout(() => resolve(null), RECONCILE_BOUND_MS)),
      ])
      if (!mounted.current) return
      if (present) {
        refreshRosterReaders()
        fail(t('pages.membersPage.create_name_taken', { name: body.name }))
        setNameRefused(true)
        return
      }
      // `null`: the roster could not be read either, so whether the create
      // landed is unknown — "nothing was created" would be a guess.
      if (present === null) {
        // The roster behind the dialog is asked to re-read now, not on the
        // next attempt: if the create DID land, the row arrives in
        // `existingNames` and a resubmit of the same name is refused up front
        // as taken (no request), instead of reaching the server as a second
        // create that a stale roster could not predict.
        refreshRosterReaders()
        setUnconfirmed(true)
        // The attempted name leads the sentence: "whether the crewmate was
        // created" reads as the retry-safe "couldn't create the crewmate", and
        // the one thing that tells the two states apart on a glance is WHICH
        // crewmate is in doubt — the one just typed, which the list is then
        // checked for.
        fail(t('pages.membersPage.create_unconfirmed', { name: body.name }))
        return
      }
      // No server answered, so there is no server reason to add; the
      // browser's exception text ("Failed to fetch") tells a person nothing.
      fail(t('pages.membersPage.create_failed'))
    },
  })
  const busy = createMut.isPending
  // Typed New workspace fields are part of the draft too: a card whose own
  // fields are untouched but whose workspace form holds input is not pristine.
  useLayoutEffect(() => {
    onDraftStateChange?.({ edited: open && (dirty || (wsModalOpen && wsDirty)), busy })
  }, [onDraftStateChange, open, dirty, wsModalOpen, wsDirty, busy])

  // The modal's own guards (`guardAccidentalDismiss`, `dismissDisabled`) cover
  // Escape, the backdrop and the X. A client-side route change — the sidebar,
  // the command palette, the browser's Back — unmounts the whole page and this
  // dialog with it, and none of those see the modal. So the same stake is
  // published to the app shell: a typed draft asks before leaving, and a POST
  // in flight asks too, since leaving loses the answer (the crewmate may be
  // created, but its chat will not open here).
  //
  // ONE registration for both of this dialog's doors, through the side-panel
  // channel. Opened from a pane inside a SidePanelLayout (the crew manager's
  // Crews tab) it fills the pane slot the layout gates its tab switches on, and
  // rides the layout's own forward out to the app shell. Opened standalone (the
  // Crewmates page) there is no pane context, so `alsoGuardAppShell` makes the
  // hook register with the app shell itself. The hook publishes the stake and
  // registers the guard once through this one call — registering with the shell
  // HERE as well would put two entries resolving to this one predicate in the
  // shell's set inside a layout, and `ask()` would raise this confirm twice for
  // a single navigation — the second Cancel vetoing a leave already approved.
  // The shell keeps a SET of guards and stakes, so this form and the page's
  // other guards (an open Profile's drafts) each register their own.
  const atStake = open && (dirty || busy || (wsModalOpen && wsDirty))
  const mayLeave = () => {
    if (!atStake) return true
    return window.confirm(busy ? t('pages.membersPage.create_leave_busy') : t('pages.membersPage.create_leave_draft'))
  }
  useSidePanelLeaveGuard(mayLeave, atStake, true)
  // A reload or tab close loses the draft too.
  useEffect(() => {
    if (!atStake) return
    const warn = (e: BeforeUnloadEvent) => {
      e.preventDefault()
      // Legacy browsers only show the prompt when returnValue is set.
      e.returnValue = ''
    }
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [atStake])
  const title = t('pages.membersPage.add_member')

  const submit = () => {
    setError(''); setHint(''); setUnconfirmed(false)
    const n = name.trim()
    if (!n) { setHint(t('pages.membersPage.create_name_required')); return }
    // No grammar check on the name beyond the trim: a crewmate's name is
    // free-form display text (`members.validate_member_name` — spaces,
    // punctuation, any script, emoji), separate from the stable member id,
    // slug and slot key the server derives for it. What the server refuses
    // (a credential-shaped name, hidden characters, an over-long name) it
    // says in its own answer, which `onError` renders; the roster lists
    // every name the server accepts, so nothing created here reads as gone.
    // The roster already has this name: the server would answer 409
    // `agent_exists`, so say that without a request — as a HINT under the
    // field like the other validation refusals (nothing failed; `error` and
    // its ErrorNotice are for requests that did). This is also the premise
    // of the reconcile in `onError`: every request that leaves here carries a
    // name the roster did NOT have.
    if (existingNames.includes(n)) { setHint(t('pages.membersPage.create_name_taken', { name: n })); return }
    // Every value is sent whether Advanced settings is unfolded or not:
    // folding hides those fields, it does not discard what was set in them,
    // and untouched they hold the defaults (the default workspace, the
    // inherited model).
    createMut.mutate({
      name: n,
      kiro_agent: DEFAULT_CREWMATE_TEMPLATE,
      workspace,
      memory_store: 'default',
      description: job.trim(),
      triggers,
      session_color: sessionColor,
      ...(model !== INHERIT_MODEL ? { model } : {}),
      avatar: effectiveLook,
      ...(firstGreeting ? { first_greeting: true as const } : {}),
      ...(memory ? { adopt_memory_store: memory } : {}),
    })
  }

  const formEl = (
    <form
      id={FORM_ID}
      className="flex flex-col"
      data-testid="crewmate-create-form"
      onSubmit={(e) => { e.preventDefault(); if (!busy) submit() }}
    >
      {/* The whole-panel lock while the nested New workspace dialog is open:
          focus is in that layer, not here, so disabling every control under
          this fieldset is safe (the panel is already `inert` then, see the
          Modal's `interactionDisabled`). The POST-in-flight lock is NOT here:
          a `disabled` fieldset natively disables the control the reader just
          pressed and blurs it to <body>. While busy the look tile and the
          editor's own fields -- which take no `disabled` prop -- are held by
          the nested fieldset below, and Name and Create, the two controls a
          create can start from, are held focusable with `aria-disabled`. */}
      <fieldset
        disabled={wsModalOpen}
        aria-busy={busy || undefined}
        className="contents min-w-0 m-0 p-0 border-0"
        data-testid="crewmate-create-fieldset"
      >
      {/* One column, top to bottom: the look, the name, the secondary
          line, then the Advanced fields; Create follows in the footer. Spacing is each
          element's own margin, so the space above the unfolding region is
          its own padding and moves with it. */}
      <div className="flex flex-col">
        {/* The look is the hero: the tile centred; its pencil opens the
            avatar editor. */}
        <div className="flex flex-col items-center gap-2" data-testid="crewmate-create-identity">
          <LookTile
            seed={lookSeed(name)}
            avatar={effectiveLook}
            onEdit={() => setLookOpen(true)}
            label={t('components.avatarBuilder.edit_avatar')}
            disabled={busy}
          />
        </div>
        {/* Full width under the look, under a visible Name label; the
            placeholder shows an example. The row wrapper is what `Input`'s
            own `flex-1` grows along. */}
        <label htmlFor="crewmate-create-name" className="mt-4 mb-1.5 text-[11px] font-medium uppercase tracking-wider text-muted" data-testid="crewmate-create-name-label">
          {t('pages.membersPage.create_name')}
        </label>
        <div className="flex">
          <Input
            id="crewmate-create-name"
            value={name}
            onChange={(e) => { setName(e.target.value); setHint(''); setError(''); setNameRefused(false); setUnconfirmed(false) }}
            aria-invalid={hint || nameRefused ? true : undefined}
            aria-describedby={hint ? 'crewmate-create-name-hint' : nameRefused && error ? 'crewmate-create-error' : undefined}
            placeholder={t('pages.membersPage.create_name_placeholder')}
            // The variant carries an attribute selector, so it outranks the
            // base `border-border` whatever order the stylesheet emits them in.
            className="aria-invalid:border-danger"
            autoFocus
            // While the POST is out the field is held, not disabled: a native
            // `disabled` on the control a reader pressed Enter in blurs it to
            // <body>, outside the dialog, so they lose their place until the
            // create answers. `readOnly` refuses every edit while keeping the
            // field focusable, and `aria-disabled` announces it unavailable.
            // The `wsModalOpen` inert lock stays with the fieldset below.
            readOnly={busy}
            aria-disabled={busy || undefined}
          />
        </div>
        {/* A refusal, not a field hint: it reads in the error tone and the
            field's border goes with it, so a blank submit never looks like
            "the form before I typed anything". */}
        {hint && (
          <span id="crewmate-create-name-hint" role="alert" className="mt-1.5 text-[11.5px] leading-relaxed text-danger" data-testid="crewmate-create-name-hint">
            {hint}
          </span>
        )}
        {/* No hand-off on either notice: both sit over this unsaved form --
            the name, job and every Advanced pick live only in local state --
            and the hand-off navigates to the chat, unmounting the dialog
            and the draft with it. Both sit under the name, above the
            Advanced settings toggle. */}
        {/* A load that did not happen is a failure (errors-use-error-notice):
            the shared notice, inline, naming WHICH list fell back so the
            user knows what they are not being offered. The create still
            works with the defaults. */}
        {optionsError && !error && (
          <div className="mt-4">
            <ErrorNotice
              message={t('pages.membersPage.create_options_failed', {
                list: workspacesError
                    ? t('pages.kiroCrewAgentsPage.workspace_2')
                    : modelsError
                      ? t('pages.kiroCrewAgentsPage.model')
                      : t('pages.membersPage.create_memory'),
              })}
              variant="inline"
              testId="crewmate-create-options-error"
            />
          </div>
        )}
        {/* An UNCONFIRMED create is not a failure like the others: its lead
            says so in bold and it carries its own test id, so it can never
            be read -- by a user or a test -- as one of the "nothing was
            created, try again" notices. */}
        {error && (
          <div className="mt-4">
            <ErrorNotice
              message={error}
              title={unconfirmed ? t('pages.membersPage.create_unconfirmed_title') : undefined}
              // With a title, the block notice would leave the message as a
              // bare text node beside the <strong> lead, so the exact message
              // is no longer addressable on its own (an exact text lookup sees
              // "Not confirmed Couldn't confirm..." as one element). `inline` is
              // a span's default display, so the wrap it buys changes nothing
              // on screen; it only gives the sentence its own element.
              messageClassName={unconfirmed ? 'inline' : undefined}
              id="crewmate-create-error"
              testId={unconfirmed ? 'crewmate-create-unconfirmed' : 'crewmate-create-error'}
            />
            {dataHomeHelpUrl && (
              <div data-testid="crewmate-create-data-home-help">
                <DataHomeOwnerHelp helpUrl={dataHomeHelpUrl} />
              </div>
            )}
          </div>
        )}
        {/* The secondary line, centred under the name: the Advanced settings
            toggle alone. The way out is the modal's header X. */}
        <div className="mt-3 flex items-center justify-center" data-testid="crewmate-create-secondary">
          <AdvancedSettingsToggle
            open={advanced}
            onToggle={() => setAdvanced((v) => !v)}
            label={t('pages.membersPage.create_advanced_settings')}
            disabled={busy}
          />
        </div>
        {/* The fields grow out of the card directly under the toggle
            instead of appearing whole, so the reader sees where they came
            from (sequenced as `ADVANCED_OPEN` / `ADVANCED_FOLD` describe).
            Cut, not animated, under reduced motion. Folding unmounts the
            fields, never their values: those live in this dialog's state. */}
        <AnimatePresence initial={false}>
          {advanced && (
            <motion.div
              key="advanced"
              id={ADVANCED_ID}
              initial={reduceMotion ? false : ADVANCED_INITIAL}
              animate={reduceMotion ? { ...ADVANCED_OPEN, transition: ADVANCED_CUT } : ADVANCED_OPEN}
              exit={reduceMotion ? { ...ADVANCED_FOLD, transition: ADVANCED_CUT } : ADVANCED_FOLD}
              data-testid="crewmate-create-advanced"
            >
              {/* Each Advanced field is locked individually while the create
                  is out, because a create can start from more than Name and
                  Create: Enter in any text field here (Job, Triggers, the hex
                  colour) implicitly submits the form, so a native `disabled`
                  on one of them would blur it to <body>. The text fields are
                  held focusable with `readOnly` + `aria-disabled`; the
                  non-text controls (the workspace and model selects, the
                  colour swatches and picker) cannot submit, so they keep a
                  native lock. A single disabled fieldset here would re-disable
                  the text fields, so there is none. */}
              <div className="flex flex-col gap-4 pt-4">
                <Field
                  label={`${t('pages.membersPage.create_job')} · ${t('pages.membersPage.create_optional')}`}
                  hint={t('pages.membersPage.create_job_hint')}
                >
                  <Input
                    value={job}
                    onChange={(e) => setJob(e.target.value)}
                    aria-label={t('pages.membersPage.create_job')}
                    placeholder={t('pages.membersPage.create_job_placeholder')}
                    readOnly={busy}
                    aria-disabled={busy || undefined}
                  />
                </Field>
                <WorkspaceField
                  subject="member"
                  ownOption
                  hint={t('pages.membersPage.create_workspace_hint')}
                  options={workspaceOptions}
                  value={workspace}
                  onChange={setWorkspace}
                  onNewWorkspace={openWsModal}
                  disabled={busy}
                />
                <ModelField
                  options={modelOptions}
                  value={model}
                  onChange={setModel}
                  hint={t('pages.kiroCrewAgentsPage.model_inherited_from_default')}
                  disabled={busy}
                />
                <TriggersField value={triggers} onChange={setTriggers} subject="member" busy={busy} />
                <SessionColorField value={sessionColor} onChange={setSessionColor} subject="member" busy={busy} />
                {keptStores.length > 0 && (
                  <Field label={t('pages.membersPage.create_memory')} hint={t('pages.membersPage.create_memory_hint')}>
                    <SimpleSelect
                      options={['', ...keptStores.map((s) => s.name)]}
                      optionLabels={[
                        t('pages.membersPage.create_memory_fresh'),
                        ...keptStores.map((s) => t('pages.membersPage.create_memory_kept', { name: s.former_owner || s.name })),
                      ]}
                      value={memory}
                      onChange={setMemory}
                      disabled={busy}
                      aria-label={t('pages.membersPage.create_memory')}
                    />
                  </Field>
                )}
              </div>
            </motion.div>
          )}
        </AnimatePresence>
      </div>
      {/* The one primary action, in a footer that sticks to the bottom of
          the modal's scrolling body: however far the Advanced fields run,
          Create stays in view without a second copy of it. The band reaches
          over the body's padding (`-mx-5 -mb-4`, and `-bottom-4` because a
          sticky box stops at the scroller's padding edge) so the fields
          scroll under it, never past it. It stays inside the form, so it is the form's
          submit button (Enter in the Name field submits through it) and the
          fieldset's lock covers it. 44px tall on a phone. */}
      <div className="sticky -bottom-4 z-10 -mx-5 -mb-4 mt-4 border-t border-border bg-card px-5 py-3" data-testid="crewmate-create-footer">
        {/* While the POST is out Create is HELD, not `disabled`: a native
            `disabled` on the button a reader just pressed blurs it to <body>,
            outside the dialog. `aria-disabled` announces it unavailable and
            `aria-busy` that a request is running, while the button stays
            focusable; the form's `onSubmit` guard (`if (!busy)`) is what
            refuses a second submit. The `aria-disabled:` classes mirror the
            `disabled:` look so the held button is pixel-for-pixel the same.
            `wsModalOpen` keeps its native lock: the panel is inert then and
            focus is in the nested dialog, so nothing here is focused. An
            empty name holds it the same way: pressing it still says why
            (`create_name_required`) instead of doing nothing. */}
        <Btn primary type="submit" disabled={wsModalOpen} aria-disabled={busy || !name.trim() || undefined} aria-busy={busy || undefined} className="min-h-11 w-full justify-center sm:min-h-9 aria-disabled:bg-bg-hover aria-disabled:text-muted aria-disabled:border-transparent aria-disabled:shadow-none aria-disabled:opacity-60 aria-disabled:cursor-not-allowed aria-disabled:hover:bg-bg-hover aria-disabled:hover:shadow-none aria-disabled:active:scale-100" data-testid="crewmate-create-submit" {...maybe(guided && GUIDE_ANCHORS.crewmateCreate, guideAnchor)}>
          {busy ? t('pages.membersPage.create_submitting') : t('pages.membersPage.create_submit')}
        </Btn>
      </div>
      </fieldset>
    </form>
  )

  return (
    <>
      <Modal
        open={open}
        onClose={onClose}
        returnFocusTo={returnFocusTo}
        title={title}
        maxWidth={480}
        guardAccidentalDismiss={dirty}
        dismissDisabled={busy || wsModalOpen || lookOpen}
        // The nested New workspace dialog is a Radix layer portaled to
        // document.body, outside this panel: while it is open, this panel is
        // inert and its Tab trap stands down with it, or every Tab in that
        // form is pulled back here (the shared trap's stacked-dialog contract).
        interactionDisabled={wsModalOpen || lookOpen}
      >
        {formEl}
      </Modal>
      {/* The avatar editor, icon tier only: a crewmate that does not exist
          yet has no record for a picture or a pack. Saving pins the pick;
          resetting goes back to the name's own face. */}
      <CrewAvatarBuilder
        open={lookOpen}
        name={lookSeed(name)}
        value={look}
        iconOnly
        onCancel={() => setLookOpen(false)}
        onSave={(next) => { setLook(next); setLookOpen(false) }}
      />
      <WorkspaceModal
        open={wsModalOpen}
        onDirtyChange={setWsDirty}
        workspaceOptions={workspaceOptions}
        // No network-deferred state write: the new name goes into the cached
        // list at once and `pendingWorkspace` picks it on the very next commit
        // (see the effect above), so nothing can land on a dialog that was
        // dismissed and reopened while a slow REFRESH was in flight. The
        // refetch only reconciles the list with the server. The CREATE itself
        // is the deferred step, and this handler is bound to the generation
        // of the opening it was rendered for: `WorkspaceForm` keeps the
        // handler from the render its submit started in, so a form that was
        // closed — or a parent that was reset or closed — before the POST
        // answered arrives here with a retired generation and is dropped,
        // save for marking the list stale: with `staleTime: Infinity` nothing
        // else would re-read it when the dialog next opens.
        onCreated={(newName) => {
          if (wsModal.gen !== wsGen.current) {
            void queryClient.invalidateQueries({ queryKey: ['workspaces'], refetchType: 'none' })
            return
          }
          closeWsModal()
          queryClient.setQueryData(['workspaces'], (prev: { workspaces?: { name: string }[] } | undefined) => {
            const list = prev?.workspaces ?? [{ name: 'default' }]
            return list.some((w) => w.name === newName) ? prev : { ...prev, workspaces: [...list, { name: newName }] }
          })
          setPendingWorkspace(newName)
          void refetchWorkspaces()
        }}
        // Every nested close lands here — the form's Cancel, the X, Escape and
        // the backdrop (Radix `onOpenChange(false)`) — and retires the generation.
        onClose={closeWsModal}
      />
    </>
  )
}
