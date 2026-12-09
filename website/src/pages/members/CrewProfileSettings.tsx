import { useContext, useEffect, useRef, useState, type KeyboardEvent, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { useMutation, useQueries, useQuery, useQueryClient } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { fmtList, fmtPercent, joinSentences } from '../../i18n/format'
import { Check, Cpu, Gauge, Layers, Loader2, Network, Puzzle, SendHorizontal, Server, Shield, SlidersHorizontal, Sparkles, Users } from 'lucide-react'
import { api, type MemberRosterRow } from '../../api/client'
import { ApiError } from '../../api/apiError'
import { MEMBERS_ROSTER_QUERY_KEY } from '../../api/membersQuery'
import { Btn, Toggle } from '../../components/ui'
import ErrorNotice from '../../components/ErrorNotice'
import { SLOT_ENVIRONMENT_RETRY, isOwnerOnlyRefusal, slotEnvironmentQueryKey } from '../../components/sessionEnvironmentHooks'
import { INHERIT_MODEL } from '../../components/crew/useCrewEditor'
import { useAvailableModelsQuery } from '../../hooks/useAvailableModels'
import { acpBackendName } from '../../api/acpBackend'
import { EFFORT_LEVELS, effortLabel, modelSupportsEffort } from '../../lib/effort'
import { crewDisplayName } from '../../components/AgentSelector'
import { uiLocation } from '../../uiLocations/uiLocation'
import { GuideTrustRootRegion } from '../../guide/trustRoot'
import { useGuideRevealScope } from '../../guide/GuideRevealScope'
import { cn } from '../../lib/utils'
import { ProfilePagePushContext } from './CrewProfilePanel'
import { harnessManagedNoteBackend } from '../../components/chat-input/autoCompact'
import { Row, RowGroup, RowStatic, type TONE } from './profileRow'
import CrewStartersGroup from './CrewStartersGroup'

/** The approval modes a crewmate's record may pin, in label order; YOLO is process-global. */
const MODES = ['normal', 'trust_reads', 'trust'] as const
type Setting = 'approval_mode' | 'acp_backend' | 'model' | 'reasoning_effort' | 'worker_model' | 'worker_reasoning_effort' | 'max_workers' | 'worker_environment' | 'autocompact_pct'
/** The record's "workers run the crewmate's own" spelling for both worker fields. */
const SAME_AS_CREWMATE = ''
/** The record's "this machine" spelling for `worker_environment`. */
const THIS_MACHINE = ''
/** A REAL worker-model pin, unlike the crewmate's own `model` where it means
 *  inherit: dispatched sessions run on the backend's default. */
const WORKER_AUTO = 'auto'
/** The worker limit the record spells as "no limit" (`max_workers: 0`). The
 *  picker offers it first, then a few steps up to the server's ceiling of 32. */
const NO_WORKER_LIMIT = '0'
const MAX_WORKERS_OPTIONS = [NO_WORKER_LIMIT, '1', '2', '3', '4', '6', '8', '12', '16', '24', '32']

/** The record's "inherit the install's harness" spelling for `acp_backend`. */
const INHERIT_HARNESS = ''

/** The "Auto-compact at" picks, in percent; '' inherits `session.autocompact_pct`
 *  (the record stores 0). Inside the 5-90 range the server holds the field to. */
const AUTOCOMPACT_PCTS = ['', '20', '30', '40', '50', '60', '70', '80', '90']

/** One choice on a picker page. */
interface Option { value: string; label: string; desc?: string }
/** One setting as the group lists it and the pushed page offers it. */
interface Picker {
  key: Setting
  label: string
  icon: ReactNode
  tone: keyof typeof TONE
  /** The current value, as the row reads it and the page checks it. */
  value: string
  valueLabel: string
  /** A short line under the row's label, for a label that alone does not say
   *  what it controls. */
  sub?: string
  options: Option[]
  /** The line under the page's list: what the current pick resolves to or trades. */
  caption?: string
  /** A control under the caption for something the list itself cannot change. */
  pageAction?: ReactNode
}

type TFn = ReturnType<typeof useTranslation>['t']

/**
 * The Inherited option's hint: what it resolves to, then where that comes from
 * (`inherited_source` on the crew readout). A fallback names the Settings harness
 * Crew bots cannot run on, so the person sees why Inherited is not that harness.
 */
function inheritedHarnessHint(
  t: TFn,
  inherited: string,
  source: string | undefined,
  settings: string | undefined,
): string {
  const harness = acpBackendName({ id: inherited })
  const hint = t('pages.membersPage.profile_harness_inherited_hint', { harness })
  const from =
    source === 'legacy'
      ? t('pages.membersPage.profile_harness_source_legacy')
      : source === 'fallback' && settings !== undefined
        ? t('pages.membersPage.profile_harness_source_fallback', { settings: acpBackendName({ id: settings }), harness })
        : source === 'worker_spec' && settings !== undefined
          ? t('pages.membersPage.profile_harness_source_worker_spec', { settings: acpBackendName({ id: settings }), harness })
          : source === 'settings'
            ? t('pages.membersPage.profile_harness_source_settings')
            : ''
  return from ? `${hint} ${from}` : hint
}

/** The stored permission a refused compare-and-set PUT reports, or undefined
 *  when the error is anything else. */
function conflictValue(e: unknown): string | undefined {
  if (!(e instanceof ApiError) || e.status !== 409) return undefined
  try {
    const body = JSON.parse(e.body || '{}')
    return body?.code === 'approval_mode_conflict' && typeof body.approval_mode === 'string' ? body.approval_mode : undefined
  } catch { return undefined }
}

/** A stored pin the list does not carry still has to be offered, or the page
 *  would show nothing checked and the row a value no option names. */
function withCurrent(options: string[], value: string): string[] {
  return options.includes(value) ? options : [...options, value]
}

/**
 * The crewmate's own settings on its Profile card: permission, model, effort,
 * the worker pair, and the switches. One iOS-style group — each picker is
 * a row reading its current value, and tapping it pushes a single-choice page
 * over the card (the card's own push, through `ProfilePagePushContext`); each
 * boolean is a switch in its own group with its one line of help as the group's
 * caption. The page stays open after a pick, check mark moved and any
 * notice shown, until the person goes back: a save can be refused (a stale
 * permission) and a page that popped would have carried that away.
 */
export default function CrewProfileSettings({ member, slotKey, waiting = false, onStartersDraftChange }: {
  member: MemberRosterRow
  slotKey?: string | null
  /** The starters box's unsaved draft and in-flight save, for the host's leave guards. */
  onStartersDraftChange?: (dirty: boolean, busy: boolean) => void
  /** The crewmate has a thread the page has not confirmed yet (opening, or
   *  refused). A pick now would save the record but could not reach that
   *  thread, so the pickers wait. */
  waiting?: boolean
}) {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const push = useContext(ProfilePagePushContext)
  const [draft, setDraft] = useState<Partial<Record<Setting, string>>>({})
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  // A save that worked and has something to say (a harness pick takes effect
  // later): a plain status line, never an alert.
  const [saved, setSaved] = useState('')
  // One save at a time. Each pick writes the record, then the live slot; two
  // picks in flight could land out of order and leave the slot on an older mode.
  const [saving, setSaving] = useState(false)
  const inFlight = useRef(false)
  // The picker page that is open, and the one last shown: the latter outlives
  // the former for the card's exit slide, so the page does not blank mid-slide.
  const [page, setPage] = useState<Setting | null>(null)
  const [shown, setShown] = useState<Setting | null>(null)
  // The Settings page (the group) is open over the card.
  const [open, setOpen] = useState(false)
  const models = useAvailableModelsQuery({ enabled: true })
  const { data: served, error: resolvedError } = useQuery({
    queryKey: ['agent-resolved-model', member.name],
    queryFn: () => api.agentResolvedModel(member.name),
  })
  // The crewmate's own harness can be another harness's member route: its model is
  // `harness_model`, not the configured backend's `model`.
  const resolved = served?.harness_model === undefined ? served : { ...served, model: served.harness_model }
  const stored = {
    approval_mode: String(member.approval_mode || 'trust'),
    acp_backend: String(resolved?.acp_backend || INHERIT_HARNESS),
    model: member.model || INHERIT_MODEL,
    reasoning_effort: String(member.reasoning_effort || ''),
    worker_model: String(member.worker_model || SAME_AS_CREWMATE),
    worker_reasoning_effort: String(member.worker_reasoning_effort || SAME_AS_CREWMATE),
    max_workers: String(member.max_workers ?? NO_WORKER_LIMIT),
    worker_environment: String(member.worker_environment || THIS_MACHINE),
    autocompact_pct: member.autocompact_pct ? String(member.autocompact_pct) : '',
  }
  const value = (k: Setting) => draft[k] ?? stored[k]
  const mode = value('approval_mode')
  // Scoped to the crewmate, not one chat: the profile pick covers every thread.
  const name = crewDisplayName(member)
  const model = value('model')
  // The model the crewmate itself runs on, named: its pin, else what Inherited resolves to.
  const ownModel = model === INHERIT_MODEL ? resolved?.model : model
  const effortCapable = modelSupportsEffort(ownModel)
  // The Bot's thread's own threshold: the global the Inherited pick follows, and
  // an override of the thread's own, which outranks this record.
  // Re-read on every mount: the global it reports changes in Settings -> Chat,
  // and nothing else invalidates this key.
  const { data: threadCompact, error: threadCompactError, refetch: refetchThreadCompact } = useQuery({
    queryKey: ['chat-slot-autocompact', slotKey],
    queryFn: () => api.chatSlotAutocompact(slotKey as string),
    enabled: !!slotKey,
    refetchOnMount: 'always',
  })
  // A crewmate pinned to a harness picks from THAT harness's models, never the
  // install's: a model only another harness serves is refused at save.
  const harness = value('acp_backend')
  // A pin to a harness Bots cannot run on runs where the server says it lands
  // (KAS, or the floor when a policy denies KAS), so that harness's models are offered.
  const modelHarness = resolved?.kas_pin_harnesses?.includes(harness)
    ? (resolved.kas_pin_landing || 'kas')
    : harness
  const harnessModels = useQuery({
    queryKey: ['available-models', 'harness', modelHarness],
    queryFn: () => api.harnessModels(modelHarness),
    enabled: !!modelHarness,
  })
  // The model names *target* serves, read raw from that harness's own list. A
  // list that cannot be read throws, so the save stops and no pin is cleared on
  // a guess. Inherited serves nothing here: the server judges an unpinned Bot's
  // models on a route this card cannot see, so both pins go back to Inherited,
  // which the server always accepts.
  // Model ids compare as the server's pin check does (`model_is_unusable`):
  // trimmed and lower-cased, so a stored case variant of a served id is kept.
  const modelKey = (m: string) => m.trim().toLowerCase()
  const harnessServes = async (target: string): Promise<Set<string> | null> => {
    if (!target) return new Set()
    const names = (await queryClient.fetchQuery({
      queryKey: ['available-models', 'harness', target],
      queryFn: () => api.harnessModels(target),
    })).map((m) => m.model_name).filter(Boolean)
    // An `auto`-only list is a cold catalog (no session has advertised yet), not
    // proof the pins are gone: return null so the pins stay and the server judges.
    if (!names.some((n) => n !== 'auto')) return null
    return new Set(names.map(modelKey))
  }
  const listedModels = (harness
    ? (harnessModels.data || []).map((m) => m.model_name)
    : (models.data || []).map((m) => m.name)
  ).filter((n) => n && n !== INHERIT_MODEL)
  const modelOptions = withCurrent([INHERIT_MODEL, ...listedModels], model)
  // What the crewmate's dispatched workers run on. "Same as <name>" is the
  // record's '' and follows the crewmate's own pick; Auto is a real pin here.
  const workerModel = value('worker_model')
  const workerModelOptions = withCurrent([SAME_AS_CREWMATE, WORKER_AUTO, ...listedModels.filter((n) => n !== WORKER_AUTO)], workerModel)
  const workerRunsOn = workerModel === SAME_AS_CREWMATE ? ownModel : workerModel
  const workerEffort = value('worker_reasoning_effort')
  // Offered when the workers' model reasons; a stored level stays visible so it
  // can be cleared. Otherwise the row folds and the model caption says so.
  const workerEffortRowShown = modelSupportsEffort(workerRunsOn) || !!workerEffort
  // Distinct from the model picker's "Same as <name>": one names a model, the
  // other a level, and a reader must be able to tell which is which.
  const workerEffortInheritLabel = workerModel === SAME_AS_CREWMATE
    ? t('pages.membersPage.profile_worker_effort_same_as', { name })
    : t('pages.membersPage.profile_worker_effort_model_default')
  const ownEffort = value('reasoning_effort') || resolved?.reasoning_effort || ''
  // The crewmate's own model, named, for the captions; before the resolve answers,
  // or when it cannot, the phrase "<name>'s own model" stands in.
  const ownModelNoun = ownModel || t('pages.membersPage.profile_worker_own_model_fallback', { name })

  // Whether a button on the crewmate's Dashboard tab may send its reply in one click.
  // Stored on the crewmate's record and enforced by the gateway; off, a button only
  // fills the chat box. This is a preview, off by default: absent (an older gateway,
  // or a crewmate that never opted in) reads as off.
  const cardSendFlip = useMutation({
    mutationFn: (want: boolean) => api.updateKirocrewAgent(member.name, { dashboard_card_send: want }),
    onSuccess: (_data, want) => {
      queryClient.setQueryData<MemberRosterRow[]>(MEMBERS_ROSTER_QUERY_KEY, (rows) =>
        rows?.map((r) => (r.name === member.name ? { ...r, dashboard_card_send: want } : r)))
    },
  })
  const cardSendOn = member.dashboard_card_send === true
  // Show the state being requested while the write is in flight, so the switch does
  // not snap back before the roster row is updated.
  const displayCardSend = cardSendFlip.isPending ? (cardSendFlip.variables ?? cardSendOn) : cardSendOn

  // Dynamic capabilities: a per-crewmate preview, off by default, stored on the
  // crewmate's own record (`kiro_crew/crewmate_dynamic_capabilities.py`). On, the
  // crewmate may find skills or tools for its worker and ask for them on a card.
  const dynFlip = useMutation({
    mutationFn: (want: boolean) => api.updateKirocrewAgent(member.name, { dynamic_capabilities: want }),
    // The saved value lands in the roster cache, so `member` carries it; a later
    // change from elsewhere (an applied card) reaches the switch the same way.
    onSuccess: (_r, want) => {
      queryClient.setQueryData<MemberRosterRow[]>(MEMBERS_ROSTER_QUERY_KEY, (rows) =>
        rows?.map((r) => (r.name === member.name ? { ...r, dynamic_capabilities: want } : r)))
    },
    onSettled: () => queryClient.invalidateQueries({ queryKey: MEMBERS_ROSTER_QUERY_KEY }),
  })
  const dynOn = dynFlip.isPending
    ? (dynFlip.variables ?? false)
    : member.dynamic_capabilities === true

  // Workers can conduct: the owner's switch on the Bot's own record, off by
  // default (`agents.<name>.worker_conducts`). On, each worker the Bot's thread
  // opens may split its task and open further workers of the same Bot. No Bot
  // tool writes it, so the Bot cannot turn it on. The server reloads the Bot's
  // workers after a change, so the record is the whole write.
  const conductsFlip = useMutation({
    mutationFn: (want: boolean) => api.updateKirocrewAgent(member.name, { worker_conducts: want }),
    onSuccess: (_r, want) => {
      queryClient.setQueryData<MemberRosterRow[]>(MEMBERS_ROSTER_QUERY_KEY, (rows) =>
        rows?.map((r) => (r.name === member.name ? { ...r, worker_conducts: want } : r)))
    },
    onSettled: () => queryClient.invalidateQueries({ queryKey: MEMBERS_ROSTER_QUERY_KEY }),
  })
  // Absent (an older gateway, or a Bot never switched on) reads as off.
  const conductsOn = conductsFlip.isPending
    ? (conductsFlip.variables ?? false)
    : member.worker_conducts === true

  const save = async (key: Setting, next: string) => {
    if (inFlight.current || waiting) return
    inFlight.current = true
    setSaving(true)
    setDraft((d) => ({ ...d, [key]: next }))
    setError('')
    setNotice('')
    setSaved('')
    // The record spells "inherit" as ''; the picker spells it INHERIT_MODEL.
    const wire: string | number = key === 'model' && next === INHERIT_MODEL
      ? ''
      : key === 'autocompact_pct' ? Number(next || 0) : next
    try {
      // The permission is compare-and-set: the server applies it only if the
      // record still holds what this card read, so a stale card can never
      // undo a newer pick. Model and effort are plain last-write-wins.
      // A harness pick moves each model pin to the new harness's default
      // (Inherited), unless that harness serves the pinned model too: then the
      // pin stays. The server refuses a model the new harness does not serve.
      let resetModels: { model?: string; worker_model?: string } = {}
      if (key === 'acp_backend') {
        const served = await harnessServes(next)
        const pinnedModel = value('model')
        const pinnedWorker = value('worker_model')
        resetModels = served === null ? {} : {
          ...(pinnedModel !== INHERIT_MODEL && !served.has(modelKey(pinnedModel)) ? { model: '' } : {}),
          ...(pinnedWorker !== SAME_AS_CREWMATE && pinnedWorker !== WORKER_AUTO && !served.has(modelKey(pinnedWorker)) ? { worker_model: '' } : {}),
        }
      }
      const body = key === 'approval_mode'
        ? { approval_mode: wire, expected_approval_mode: String(member.approval_mode ?? '') }
        // The worker limit is a number on the record; every other field is a string.
        : { [key]: key === 'max_workers' ? Number(wire) : wire, ...resetModels }
      try {
        await api.updateKirocrewAgent(member.name, body)
      } catch (e) {
        const current = conflictValue(e)
        if (current === undefined) throw e
        // Someone else's pick won. Show what is stored now; touch no thread.
        queryClient.setQueryData<MemberRosterRow[]>(MEMBERS_ROSTER_QUERY_KEY, (rows) =>
          rows?.map((r) => (r.name === member.name ? { ...r, approval_mode: current } : r)))
        setDraft((d) => ({ ...d, [key]: current || 'trust' }))
        setNotice(t('pages.membersPage.profile_permission_changed'))
        return
      }
      if (key === 'acp_backend') {
        // The pin is not on the roster row (only the owner readout carries it);
        // the readout is refetched below. The server reloaded the live thread
        // onto the new harness and cleared its own model and effort picks.
        if (Object.keys(resetModels).length) {
          queryClient.setQueryData<MemberRosterRow[]>(MEMBERS_ROSTER_QUERY_KEY, (rows) =>
            rows?.map((r) => (r.name === member.name ? { ...r, ...resetModels } : r)))
          setDraft((d) => ({
            ...d,
            ...('model' in resetModels ? { model: INHERIT_MODEL } : {}),
            ...('worker_model' in resetModels ? { worker_model: SAME_AS_CREWMATE } : {}),
          }))
        }
        setSaved(t('pages.membersPage.profile_harness_saved', { name }))
        return
      }
      queryClient.setQueryData<MemberRosterRow[]>(MEMBERS_ROSTER_QUERY_KEY, (rows) =>
        rows?.map((r) => (r.name === member.name ? { ...r, [key]: key === 'max_workers' ? Number(wire) : wire } : r)))
      // The server applied the permission to the live thread in the same step
      // (PUT /api/agents/{name}). Model and effort still follow from here; if
      // that write fails the error says so, and the next thread uses the record.
      // The worker pair touches no thread: it is read when the crewmate next
      // opens a session, so the record is the whole write.
      if (slotKey && key === 'model') await api.chatSlotModel(slotKey, String(wire))
      else if (slotKey && key === 'reasoning_effort') await api.chatSlotReasoningEffort(slotKey, String(wire))
    } catch (e) {
      setDraft((d) => ({ ...d, [key]: undefined }))
      setError(e instanceof Error ? e.message : String((e as { message?: string })?.message ?? e))
    } finally {
      inFlight.current = false
      setSaving(false)
      void queryClient.invalidateQueries({ queryKey: MEMBERS_ROSTER_QUERY_KEY })
      void queryClient.invalidateQueries({ queryKey: ['agent-resolved-model', member.name] })
      void queryClient.invalidateQueries({ queryKey: ['kirocrew-agents'] })
      // The member's level is what its other sessions inherit, so every
      // session's effort answer is asked again, not only this thread's.
      if (key === 'model' || key === 'reasoning_effort') void queryClient.invalidateQueries({ queryKey: ['slot-selection-capabilities'] })
    }
  }

  const modeLabel = (m: string) => m === 'normal'
    ? t('components.approvalModePicker.normal_label')
    : m === 'trust_reads'
      ? t('components.approvalModePicker.reads_label')
      : t('components.approvalModePicker.trust_label')
  const modelLabel = (m: string) => (m === INHERIT_MODEL ? t('pages.kiroCrewAgentsPage.inherited') : m)
  const harnessLabel = (h: string) => (h === INHERIT_HARNESS ? t('pages.kiroCrewAgentsPage.inherited') : acpBackendName({ id: h }))
  const workerHarnesses = resolved?.worker_harnesses
  // The server's one list (`crewmate_harnesses`): the picker never adds its own.
  const offeredHarnesses = resolved?.harnesses || []
  // Only harnesses a Bot can run on: a stored pin outside the list is not a
  // choice. The notice below names it instead.
  const harnessOptions = [INHERIT_HARNESS, ...offeredHarnesses]
  // A stored pin the list does not offer (hand-edited, or since denied) stays
  // named, marked unavailable, rather than hidden. Only the server's list
  // decides this: `harnesses` arrives with the readout.
  const harnessUnavailable = (h: string) => h !== INHERIT_HARNESS && !!resolved && (
    (!!resolved.harness_error && h === resolved.acp_backend) || !offeredHarnesses.includes(h)
  )
  // Each offered harness's own model list, read while its page is open, so every
  // option can say what a pick does to this Bot's model pins before it is picked.
  const optionModels = useQueries({
    queries: offeredHarnesses.map((h) => ({
      queryKey: ['available-models', 'harness', h],
      queryFn: () => api.harnessModels(h),
      enabled: shown === 'acp_backend',
    })),
  })
  // What picking *h* does to the model pins, in the same words as the save:
  // a pin the harness serves is kept, any other goes back to its default.
  // Nothing is said while a list is loading, failed or cold (`auto` only).
  const harnessEffect = (h: string) => {
    if (h === harness) return undefined
    const pinnedModel = value('model')
    const pinnedWorker = value('worker_model')
    const modelPinned = pinnedModel !== INHERIT_MODEL
    const workerPinned = pinnedWorker !== SAME_AS_CREWMATE && pinnedWorker !== WORKER_AUTO
    if (!modelPinned && !workerPinned) return undefined
    let served: Set<string>
    if (h === INHERIT_HARNESS) served = new Set()
    else {
      const names = (optionModels[offeredHarnesses.indexOf(h)]?.data || []).map((m) => m.model_name).filter(Boolean)
      if (!names.some((n) => n !== 'auto')) return undefined
      served = new Set(names.map(modelKey))
    }
    return joinSentences([
      modelPinned ? (served.has(modelKey(pinnedModel))
        ? t('pages.membersPage.profile_harness_keeps_model', { model: pinnedModel })
        : t('pages.membersPage.profile_harness_model_resets')) : '',
      workerPinned ? (served.has(modelKey(pinnedWorker))
        ? t('pages.membersPage.profile_harness_keeps_worker', { model: pinnedWorker })
        : t('pages.membersPage.profile_harness_worker_resets', { name })) : '',
    ])
  }
  const joinDesc = (...parts: (string | undefined)[]) => joinSentences(parts) || undefined
  // The known limits of a harness, under its label, before it is picked.
  const harnessLimit = (h: string) => {
    if (harnessUnavailable(h)) return t('pages.membersPage.profile_harness_cannot_start')
    if (workerHarnesses && !workerHarnesses.includes(h)) return t('pages.membersPage.profile_harness_no_workers', { name })
    return undefined
  }
  const workerCapLabel = (n: string) => (n === NO_WORKER_LIMIT ? t('pages.membersPage.profile_worker_cap_none') : n)
  // Where the Bot's workers run: this machine or a session environment profile.
  // The server lists only the profiles they can use (Coder, Sprites or boxd, on
  // KAS), and none while session environments are off, which hides the row.
  // The Bot's own chat is never moved by this; nothing is added to its composer.
  const workerEnvs = resolved?.worker_environments ?? []
  const workerEnv = value('worker_environment')
  const workerEnvLabel = (id: string) => (id === THIS_MACHINE
    ? t('sessionEnvironments.picker.thisMachine')
    // Until the readout answers, a stored id is shown as it is, never as unavailable.
    : workerEnvs.find((p) => p.id === id)?.name ?? (resolved ? t('pages.membersPage.profile_worker_environment_unavailable', { profile: id }) : id))
  // Under each option, what it is: which machine "This machine" is, and each
  // profile's provider (a profile name alone may name nothing to the reader).
  const workerEnvDesc = (id: string) => {
    if (id === THIS_MACHINE) return t('pages.membersPage.profile_worker_environment_this_machine_desc')
    const provider = workerEnvs.find((p) => p.id === id)?.provider
    return provider === 'coder' ? t('pages.membersPage.profile_worker_environment_coder_desc')
      : provider === 'sprites' ? t('pages.membersPage.profile_worker_environment_sprites_desc')
        : provider === 'boxd' ? t('pages.membersPage.profile_worker_environment_boxd_desc')
          : undefined
  }
  const workerEnvGone = !!resolved && workerEnv !== THIS_MACHINE && !workerEnvs.some((p) => p.id === workerEnv)
  // Where the Bot's OWN chat runs, read-only. A chat bound to a profile before
  // the chip left the Bot's composer still runs there; "Move back" is offered
  // only while the gateway says that choice is not fixed yet (`locked: false`).
  const threadEnvKey = slotEnvironmentQueryKey(slotKey ?? '')
  const { data: threadEnv, error: threadEnvError } = useQuery({
    queryKey: threadEnvKey,
    queryFn: () => api.chatSlotEnvironment(slotKey as string),
    enabled: !!slotKey,
    staleTime: 30_000,
    ...SLOT_ENVIRONMENT_RETRY,
  })
  const moveThreadHome = useMutation({
    mutationFn: () => api.setChatSlotEnvironment(slotKey as string, null),
    onSettled: () => queryClient.invalidateQueries({ queryKey: threadEnvKey }),
  })
  const threadProfile = threadEnv?.profile || null
  const threadProfileName = threadProfile ? threadEnv?.profiles?.find((p) => p.id === threadProfile)?.name ?? threadProfile : ''
  const autocompact = value('autocompact_pct')
  // What Inherited leaves in force. On a harness that compacts on its own (KAS)
  // the global is not used, so the hint names the harness, as the chat
  // composer's meter does. Asked as if neither the record nor the thread held
  // a value, since this describes picking Inherited on the record alone.
  const inheritedCompactHint = (ac: NonNullable<typeof threadCompact>) => {
    const managed = harnessManagedNoteBackend({ ...ac, pct: null, agent_pct: null })
    return managed
      ? t('pages.membersPage.profile_autocompact_inherited_harness', { backend: acpBackendName({ id: managed }) })
      : t('pages.membersPage.profile_autocompact_inherited_hint', { pct: fmtPercent(ac.global_pct / 100) })
  }
  // The thread's own threshold outranks every pick here, and the Bot's thread
  // has no context meter to clear it from, so the page offers the clear itself.
  const clearThreadCompact = useMutation({
    mutationFn: () => api.setChatSlotAutocompact(slotKey as string, null),
    onSuccess: () => { void refetchThreadCompact() },
  })
  const threadOverride = typeof threadCompact?.pct === 'number' && !!slotKey
  const autocompactLabel = (p: string) => (p === '' ? t('pages.kiroCrewAgentsPage.inherited') : fmtPercent(Number(p) / 100))
  const workerModelLabel = (m: string) => (
    m === SAME_AS_CREWMATE ? t('pages.membersPage.profile_worker_same_as', { name }) : m === WORKER_AUTO ? t('pages.membersPage.profile_worker_auto') : m
  )

  // The group, top to bottom: the ceiling first, then what runs, then the workers.
  const pickers: Picker[] = [
    {
      key: 'approval_mode',
      label: t('pages.membersPage.profile_permissions'),
      icon: <Shield size={16} />, tone: 'ok',
      value: mode, valueLabel: modeLabel(mode),
      // What each mode lets the crewmate do, under its own label: the bare word
      // "Trust" alone does not say it.
      options: MODES.map((m) => ({
        value: m, label: modeLabel(m),
        desc: m === 'normal'
          ? t('pages.membersPage.profile_mode_normal_desc', { name })
          : m === 'trust_reads'
            ? t('pages.membersPage.profile_mode_reads_desc', { name })
            : t('pages.membersPage.profile_mode_trust_desc', { name }),
      })),
    },
    {
      key: 'acp_backend',
      label: t('pages.membersPage.profile_harness'),
      icon: <Cpu size={16} />, tone: 'accent',
      // "Agent harness" alone does not say what it is: the row says so under
      // its label, and an Inherited value names the harness it resolves to.
      sub: t('pages.membersPage.profile_harness_sub', { name }),
      value: harness,
      valueLabel: harness === INHERIT_HARNESS && resolved?.inherited_harness
        ? t('pages.membersPage.profile_harness_inherited_value', { harness: acpBackendName({ id: resolved.inherited_harness }) })
        : harnessUnavailable(harness)
          ? t('pages.membersPage.profile_harness_unavailable_value', { harness: harnessLabel(harness) })
          : harnessLabel(harness),
      // Inherited names what it resolves to; every other harness names its known
      // limits under its label, before it is picked. The saved pin that cannot
      // start on this gateway says only that: "can chat" under it would
      // contradict the notice that its chats don't start.
      options: harnessOptions.map((h) => ({
        value: h,
        label: harnessUnavailable(h) ? t('pages.membersPage.profile_harness_unavailable_value', { harness: harnessLabel(h) }) : harnessLabel(h),
        desc: h === INHERIT_HARNESS
          ? joinDesc(resolved?.inherited_harness ? inheritedHarnessHint(t, resolved.inherited_harness, resolved.inherited_source, resolved.settings_harness) : undefined, harnessEffect(h))
          : joinDesc(harnessLimit(h), harnessEffect(h)),
      })),
    },
    {
      key: 'model',
      label: t('pages.kiroCrewAgentsPage.model'),
      icon: <Sparkles size={16} />, tone: 'accent',
      value: model, valueLabel: modelLabel(model),
      // The inherit option must NOT read as "auto": here it means "pin nothing,
      // inherit the next tier", which can resolve to a concrete model.
      // "Inherited" alone does not say what runs: the option names the model it
      // resolves to, under its label, so the reader sees it before picking.
      options: modelOptions.map((m) => ({
        value: m, label: modelLabel(m),
        desc: m === INHERIT_MODEL && resolved?.model ? t('pages.membersPage.profile_model_inherited_hint', { model: resolved.model }) : undefined,
      })),
    },
    ...(effortCapable || !!value('reasoning_effort') ? [{
      key: 'reasoning_effort' as const,
      label: t('pages.kiroCrewAgentsPage.reasoning_effort'),
      icon: <Gauge size={16} />, tone: 'accent' as const,
      value: value('reasoning_effort'),
      valueLabel: value('reasoning_effort') === '' ? t('pages.kiroCrewAgentsPage.inherited') : effortLabel(value('reasoning_effort')),
      // The inherit option says what level it resolves to; the caption says
      // what a level trades.
      options: EFFORT_LEVELS.map((l) => ({
        value: l, label: l === '' ? t('pages.kiroCrewAgentsPage.inherited') : effortLabel(l),
        desc: l === '' && resolved?.reasoning_effort ? t('pages.kiroCrewAgentsPage.effort_resolves_to', { effort: effortLabel(resolved.reasoning_effort) }) : undefined,
      })),
      caption: t('pages.membersPage.profile_effort_hint'),
    }] : []),
    {
      // The helper chats this crewmate starts to split up a task (session_create):
      // by default they run what the crewmate runs; the Auto pin makes them cheap.
      // When the effort row below folds away (the chosen model does not reason),
      // the caption says so, so the row never just vanishes.
      key: 'worker_model',
      label: t('pages.membersPage.profile_worker_model'),
      icon: <Users size={16} />, tone: 'info',
      value: workerModel, valueLabel: workerModelLabel(workerModel),
      options: workerModelOptions.map((m) => ({ value: m, label: workerModelLabel(m) })),
      caption: joinSentences([
        workerModel === SAME_AS_CREWMATE
          ? t('pages.membersPage.profile_worker_same_hint', { name, model: ownModelNoun })
          : workerModel === WORKER_AUTO
            ? t('pages.membersPage.profile_worker_auto_hint', { name, model: ownModelNoun })
            : t('pages.membersPage.profile_worker_model_hint', { name, model: workerModel, own: ownModelNoun }),
        // Says what is true when the effort row folds: the setting does not apply
        // to that model. Never "no reasoning", which reads as a downgrade.
        workerEffortRowShown ? '' : t('pages.membersPage.profile_worker_no_effort_hint'),
      ]),
    },
    ...(workerEffortRowShown ? [{
      // '' means "the crewmate's own level" only while the workers run the
      // crewmate's own model; under another model it is the model's default,
      // and the label says which (worker_session_defaults draws the same line).
      key: 'worker_reasoning_effort' as const,
      label: t('pages.membersPage.profile_worker_effort'),
      icon: <Gauge size={16} />, tone: 'info' as const,
      value: workerEffort,
      valueLabel: workerEffort === '' ? workerEffortInheritLabel : effortLabel(workerEffort),
      options: EFFORT_LEVELS.map((l) => ({ value: l, label: l === '' ? workerEffortInheritLabel : effortLabel(l) })),
      // The empty option always gets a note: under the crewmate's model it
      // names the level that carries over; under another model it says no
      // level is pinned and the crewmate's is not copied (what the worker's
      // agent then defaults to is resolved at its first turn, not here).
      caption: workerEffort !== SAME_AS_CREWMATE
        ? undefined
        : workerModel === SAME_AS_CREWMATE
          ? (ownEffort ? t('pages.membersPage.profile_worker_effort_same_hint', { name, effort: effortLabel(ownEffort) }) : undefined)
          : t('pages.membersPage.profile_worker_effort_default_hint', { name, effort: ownEffort ? ` (${effortLabel(ownEffort)})` : '' }),
    }] : []),
    {
      // The owner's limit on how many workers, and sessions opened under them,
      // the Bot keeps open at once.
      // Only this card writes it: no Bot tool does, so the Bot cannot raise it.
      key: 'max_workers',
      label: t('pages.membersPage.profile_worker_cap'),
      icon: <Layers size={16} />, tone: 'info',
      value: value('max_workers'), valueLabel: workerCapLabel(value('max_workers')),
      options: withCurrent(MAX_WORKERS_OPTIONS, value('max_workers')).map((n) => ({ value: n, label: workerCapLabel(n) })),
      caption: t('pages.membersPage.profile_worker_cap_hint', { name }),
    },
    ...(workerEnvs.length || workerEnv !== THIS_MACHINE ? [{
      // Shown while the server names a profile the workers can use, and while
      // a choice is stored that it no longer offers (environments turned off,
      // the profile removed, the bot moved off KAS): that value stays visible
      // and This machine clears it.
      key: 'worker_environment' as const,
      label: t('pages.membersPage.profile_worker_environment'),
      icon: <Server size={16} />, tone: 'info' as const,
      value: workerEnv, valueLabel: workerEnvLabel(workerEnv),
      options: withCurrent([THIS_MACHINE, ...workerEnvs.map((p) => p.id)], workerEnv)
        .map((id) => ({ value: id, label: workerEnvLabel(id), desc: workerEnvDesc(id) })),
      // A stored choice no longer offered: say that new workers are refused meanwhile.
      caption: joinSentences([
        workerEnvGone ? t('pages.membersPage.profile_worker_environment_unavailable_hint') : '',
        t('pages.membersPage.profile_worker_environment_hint', { name }),
      ]),
    }] : []),
    {
      // How full the crewmate's chats may get before they compact. Its thread
      // has no context meter of its own (CrewComposer), so this is where the
      // person bounds what each wake re-sends.
      key: 'autocompact_pct',
      label: t('pages.membersPage.profile_autocompact'),
      icon: <SlidersHorizontal size={16} />, tone: 'accent',
      value: autocompact, valueLabel: autocompactLabel(autocompact),
      options: withCurrent(AUTOCOMPACT_PCTS, autocompact).map((p) => ({
        value: p, label: autocompactLabel(p),
        // Without a read the number is unknown, but where it comes from is not.
        desc: p === '' ? (threadCompact ? inheritedCompactHint(threadCompact) : t('pages.membersPage.profile_autocompact_inherited_default')) : undefined,
      })),
      caption: joinSentences([
        t('pages.membersPage.profile_autocompact_hint', { name }),
        typeof threadCompact?.pct === 'number'
          ? t('pages.membersPage.profile_autocompact_thread_override', { pct: fmtPercent(threadCompact.pct / 100) })
          : '',
      ]),
      pageAction: threadOverride ? (
        <div className="flex flex-col items-start gap-2 px-3.5">
          <Btn type="button" onClick={() => clearThreadCompact.mutate()} disabled={clearThreadCompact.isPending}
            data-testid="crew-profile-settings-autocompact-clear-thread">
            {t('pages.membersPage.profile_autocompact_clear_thread')}
          </Btn>
          {/* No hand-off: this page may sit beside an unsent draft to this Bot. */}
          <ErrorNotice variant="inline" message={clearThreadCompact.isError ? t('pages.membersPage.profile_autocompact_clear_failed') : null}
            testId="crew-profile-settings-autocompact-clear-error" />
        </div>
      ) : undefined,
    },
  ]
  // The page last shown keeps painting through the card's exit slide. When its
  // row folded (the pick made on it cleared a stale level, so the row left
  // `pickers`), the live lookup is empty and the last rendered snapshot stands
  // in, held, so the page slides out as it was rather than blank.
  const livePicker = pickers.find((p) => p.key === shown) ?? null
  const lastPicker = useRef<Picker | null>(null)
  useEffect(() => { if (livePicker) lastPicker.current = livePicker }, [livePicker])
  const shownPicker = livePicker ?? lastPicker.current
  const leaving = !livePicker
  const pagePicker = pickers.find((p) => p.key === page) ?? null
  // A row that folded while its page was open has no page left to show: pop
  // it. The card lands focus on itself when the opener (that row) is gone.
  const pageGone = !!page && !pagePicker

  // The card owns the slide, the back control and Escape; this component only
  // says which pages are open: the Settings group at depth 0, a picker over it
  // at depth 1. Each pop callback hands the state back before the slide, so the
  // level under it is already current when the slide ends. The group's pop
  // also drops any picker: both are gone with it.
  // Keyed on the stable `open` / `close`, never on `push` itself: that object
  // changes when a host mounts, and re-running `open` then would rebuild the
  // level with the wrong opener (the back control, where focus has just landed).
  const settingsTitle = t('pages.membersPage.profile_settings')
  const pushOpen = push?.open
  const pushClose = push?.close
  useEffect(() => {
    if (!open || !pushOpen) return
    pushOpen(settingsTitle, () => { setOpen(false); setPage(null) }, 0)
  }, [open, pushOpen, settingsTitle])
  const pageTitle = pagePicker?.label
  useEffect(() => {
    if (!open || !page || !pushOpen || !pageTitle) return
    pushOpen(pageTitle, () => setPage(null), 1)
  }, [open, page, pushOpen, pageTitle])
  useEffect(() => { if (pageGone) { setPage(null); pushClose?.(1) } }, [pageGone, pushClose])
  // The guide's reveal scope: `members.permissions` sits on the Settings page,
  // so a guide pointing at it opens this page first while it is closed.
  useGuideRevealScope('members.settings', open)

  const openSettings = () => setOpen(true)
  const openPage = (key: Setting) => {
    setPage(key)
    setShown(key)
    // The global the Inherited pick names may have moved since the card opened.
    if (key === 'autocompact_pct' && slotKey) void refetchThreadCompact()
  }
  const busy = saving || waiting || leaving
  // The Settings row's reading: the ceiling and what runs. Not the worker pick:
  // "Same as Kiro" beside Kiro's own name read as a riddle on the card.
  const summary = pickers.filter((p) => p.key === 'approval_mode' || p.key === 'model').map((p) => p.valueLabel).join(' · ')

  // The notices follow the person: on the open page while one is open, under the
  // group otherwise. No hand-off on any of them: the Crewmates page's composer may
  // hold an unsent draft to this crewmate, and "Ask the agent" navigates away.
  const notices = (
    <>
      <ErrorNotice
        message={resolvedError ? (resolvedError instanceof Error ? resolvedError.message : String(resolvedError)) : null}
        testId="crew-profile-settings-resolve-error"
      />
      <ErrorNotice
        message={page === 'autocompact_pct' && threadCompactError ? t('pages.membersPage.profile_autocompact_read_failed') : null}
        actions={(
          <button type="button" onClick={() => { void refetchThreadCompact() }} data-testid="crew-profile-settings-autocompact-retry">
            {t('pages.membersPage.profile_autocompact_retry')}
          </button>
        )}
        testId="crew-profile-settings-autocompact-error"
      />
      <ErrorNotice
        message={(harness ? harnessModels.isError : (models.error || models.isDegraded)) ? t('pages.chatSidebar.model_list_failed') : null}
        testId="crew-profile-settings-models-error"
      />
      {/* A harness option's own model list failed: its pick result is unknown,
          so the page says which harnesses, not only the current one. */}
      <ErrorNotice
        message={page === 'acp_backend' && optionModels.some((q) => q.isError)
          ? t('pages.membersPage.profile_harness_models_failed', {
              harnesses: fmtList(offeredHarnesses.filter((_h, i) => optionModels[i]?.isError).map((h) => harnessLabel(h))),
            })
          : null}
        testId="crew-profile-settings-option-models-error"
      />
      {/* Our own words, with the harness named, not the server's English sentence,
          and the way out inside it: the Agent harness picker. */}
      <ErrorNotice
        message={resolved?.harness_error && resolved.acp_backend
          ? t('pages.membersPage.profile_harness_unavailable', { name, harness: acpBackendName({ id: resolved.acp_backend }) })
          : resolved?.acp_backend && !offeredHarnesses.includes(resolved.acp_backend)
            // Stored by hand, outside the list a Bot can run on: not a choice above.
            ? t('pages.membersPage.profile_harness_not_supported', { name, harness: acpBackendName({ id: resolved.acp_backend }) })
            : null}
        testId="crew-profile-settings-harness-error"
        footer={page !== 'acp_backend' ? (
          <Btn type="button" onClick={() => openPage('acp_backend')} data-testid="crew-profile-settings-harness-fix">
            {t('pages.membersPage.profile_harness_choose')}
          </Btn>
        ) : undefined}
      />
      <ErrorNotice message={error || null} testId="crew-profile-settings-error" />
      <ErrorNotice message={notice || null} testId="crew-profile-settings-notice" />
      {saved && <p className="m-0 px-3.5 text-[12px] text-muted" role="status" data-testid="crew-profile-settings-saved">{saved}</p>}
    </>
  )
  const waitingLine = waiting && (
    <p className="text-[12px] text-muted" role="status" data-testid="crew-profile-settings-waiting">{t('pages.membersPage.profile_settings_waiting')}</p>
  )

  const rowProps = (p: Picker) => ({
    icon: p.icon, tone: p.tone, label: p.label, sub: p.sub, value: p.valueLabel,
    onClick: () => openPage(p.key), testId: `crew-profile-setting-${p.key}`,
  })
  const row = (p: Picker) => (p.key === 'approval_mode'
    // The crewmate's approval mode is its own ceiling: no guide points at it,
    // by location id or by name. Its accessible name is the label alone (the
    // find_ui location reads it); the value rides along as the description.
    ? <GuideTrustRootRegion key={p.key}><Row {...rowProps(p)} aria-label={t('pages.membersPage.profile_permissions')} {...uiLocation('members.permissions')} /></GuideTrustRootRegion>
    : <Row key={p.key} {...rowProps(p)} />)

  /** Roving focus over a page's options: Up/Down move (wrapping), Home/End jump.
   *  Moving only focuses; the pick is Enter / Space on the focused option, so
   *  browsing the list never saves. */
  const moveBetweenOptions = (e: KeyboardEvent<HTMLButtonElement>) => {
    const keys: Record<string, number | 'first' | 'last'> = { ArrowDown: 1, ArrowRight: 1, ArrowUp: -1, ArrowLeft: -1, Home: 'first', End: 'last' }
    const step = keys[e.key]
    if (step === undefined) return
    const radios = Array.from(e.currentTarget.closest('[role="radiogroup"]')?.querySelectorAll<HTMLButtonElement>('[role="radio"]') ?? [])
    if (!radios.length) return
    const at = radios.indexOf(e.currentTarget)
    const to = step === 'first' ? 0 : step === 'last' ? radios.length - 1 : (at + step + radios.length) % radios.length
    e.preventDefault()
    radios[to]?.focus()
  }

  /** The pushed page: one choice per row, the current one checked. The options
   *  are held with `aria-disabled`, never the `disabled` attribute: a pick is
   *  made from the focused option, and disabling it mid-save would drop focus
   *  onto the body, outside the card, where its Escape handler cannot see it.
   *  `save` already refuses a second pick while one is in flight. */
  const pageBody = (p: Picker) => {
    const list = (
      <div aria-busy={busy} className="flex flex-col gap-3 min-w-0" data-testid={`crew-profile-setting-page-${p.key}`}>
        {waitingLine}
        <RowGroup caption={p.caption}>
          {/* A radio group: one Tab stop (the checked option), arrows between the
              options, Enter/Space pick. */}
          <div role="radiogroup" aria-label={p.label} aria-disabled={busy || undefined}>
            {p.options.map((o, i) => {
              const on = o.value === p.value
              // No option checked (a stored pin the list leaves out): the first
              // one still takes Tab, so a keyboard user can reach the choices.
              const tabStop = on || (i === 0 && !p.options.some((x) => x.value === p.value))
              return (
                <button
                  key={o.value || 'inherit'}
                  type="button"
                  role="radio"
                  aria-checked={on}
                  aria-disabled={busy || undefined}
                  tabIndex={tabStop ? 0 : -1}
                  onKeyDown={moveBetweenOptions}
                  onClick={() => { if (!on && !busy) void save(p.key, o.value) }}
                  className={cn(
                    'flex items-center gap-3 w-full px-3.5 py-3 text-left border-t border-border first:border-t-0 transition-colors',
                    busy ? 'cursor-default' : 'hover:bg-bg-hover cursor-pointer',
                    on && 'text-accent',
                  )}
                  data-testid={`crew-profile-option-${p.key}-${o.value || 'inherit'}`}
                >
                  <span className="flex-1 min-w-0 leading-tight">
                    <span className="block text-[13px] font-semibold">{o.label}</span>
                    {o.desc && <span className="block text-[12px] text-muted leading-snug mt-0.5">{o.desc}</span>}
                  </span>
                  {/* The checked option's mark: a spinner while its save runs, so a
                      pick visibly lands rather than the check just jumping. */}
                  <span className="w-[15px] shrink-0 text-accent" aria-hidden="true">
                    {on && (saving ? <Loader2 size={15} className="animate-spin" /> : <Check size={15} />)}
                  </span>
                </button>
              )
            })}
          </div>
        </RowGroup>
        {p.pageAction}
        {notices}
      </div>
    )
    // The crewmate's approval mode is its own ceiling: no guide points at it,
    // by location id or by name, on its page any more than on its row.
    return p.key === 'approval_mode' ? <GuideTrustRootRegion>{list}</GuideTrustRootRegion> : list
  }

  /** The Settings page: the group of rows, pushed over the card. */
  const groupBody = (
    <section className="flex flex-col gap-3 min-w-0" data-testid="crew-profile-settings">
      {waitingLine}
      <RowGroup>
        {pickers.map(row)}
      </RowGroup>
      {/* Its own group, under the one holding Workers at once, so its caption
          (what a conducting worker may do, and the limit that then applies)
          sits under it. */}
      <RowGroup caption={t('pages.membersPage.profile_worker_conducts_hint', { name })}>
        <RowStatic
          icon={<Network size={16} />}
          tone="info"
          label={t('pages.membersPage.profile_worker_conducts')}
          sub={t('pages.membersPage.profile_worker_conducts_switch', { name })}
          testId="crew-profile-worker-conducts"
          wrap
        >
          <Toggle
            checked={conductsOn}
            onChange={(v) => conductsFlip.mutate(v)}
            // Its own write: `busy` keeps the tab stop while it runs.
            busy={conductsFlip.isPending}
            label={t('pages.membersPage.profile_worker_conducts_switch', { name })}
          />
        </RowStatic>
      </RowGroup>
      {/* No hand-off: the Crewmates page's composer may hold an unsent draft to
          this crewmate. The switch shows the stored value again. */}
      <ErrorNotice
        message={conductsFlip.isError ? t('pages.membersPage.profile_worker_conducts_failed') : null}
        testId="crew-profile-worker-conducts-error"
      />
      {threadProfile && (
        <RowGroup
          caption={threadEnv?.locked === false
            ? t('pages.membersPage.profile_thread_environment_movable_hint', { name })
            : t('pages.membersPage.profile_thread_environment_locked_hint', { name })}
          testId="crew-profile-thread-environment"
        >
          <RowStatic icon={<Server size={16} />} tone="info" label={t('pages.membersPage.profile_thread_environment', { name, profile: threadProfileName })} testId="crew-profile-thread-environment-row" />
        </RowGroup>
      )}
      {/* Under the group, so the line naming the profile keeps its full width. */}
      {threadProfile && threadEnv?.locked === false && (
        <div className="flex flex-col items-start px-3.5">
          <Btn type="button" onClick={() => moveThreadHome.mutate()} disabled={moveThreadHome.isPending} data-testid="crew-profile-thread-environment-move-home">
            {t('pages.membersPage.profile_thread_environment_move_home')}
          </Btn>
        </div>
      )}
      {/* No hand-off: the Crewmates page's composer may hold an unsent draft. A
          failed read is said, never shown as a chat on this machine; a caller
          that is not the owner cannot bind chats, so its refusal is not one. */}
      <ErrorNotice
        message={threadEnvError && !isOwnerOnlyRefusal(threadEnvError) ? t('pages.membersPage.profile_thread_environment_read_failed', { name }) : null}
        testId="crew-profile-thread-environment-read-error"
      />
      <ErrorNotice
        message={moveThreadHome.isError ? t('pages.membersPage.profile_thread_environment_move_failed', { name }) : null}
        testId="crew-profile-thread-environment-error"
      />
      {/* Its own group, so its caption (what a click on a card does) sits under it. */}
      <RowGroup caption={t('pages.membersPage.profile_dashboard_card_send_hint', { name })}>
        <RowStatic icon={<SendHorizontal size={16} />} tone="accent" label={t('pages.membersPage.profile_dashboard_card_send_switch')} testId="crew-profile-dashboard-card-send">
          <Toggle
            checked={displayCardSend}
            onChange={(v) => cardSendFlip.mutate(v)}
            disabled={cardSendFlip.isPending}
            label={t('pages.membersPage.profile_dashboard_card_send_switch')}
          />
        </RowStatic>
      </RowGroup>
      {/* No hand-off: the Crewmates page's composer may hold an unsent draft to
          this crewmate, and "Ask the agent" navigates away, which would discard
          it. This notice only reports that the switch write failed and the setting
          is unchanged, so it needs no hand-off. */}
      <ErrorNotice
        // Names the state it stayed in: the write that failed was the flip TO
        // `variables`, so the setting is still the other way.
        message={cardSendFlip.isError
          ? t(cardSendFlip.variables
            ? 'pages.membersPage.profile_dashboard_card_send_failed_on'
            : 'pages.membersPage.profile_dashboard_card_send_failed_off')
          : null}
        testId="crew-profile-dashboard-card-send-error"
      />
      <CrewStartersGroup member={member} name={name} onDraftChange={onStartersDraftChange} />
      {/* Its own group, so its caption (what the preview lets the crewmate do)
          sits under it. */}
      <RowGroup caption={t('pages.membersPage.profile_dynamic_capabilities_hint', { name })}>
        <RowStatic
          icon={<Puzzle size={16} />}
          tone="accent"
          label={t('pages.membersPage.profile_dynamic_capabilities')}
          sub={t('pages.membersPage.profile_dynamic_capabilities_switch', { name })}
          testId="crew-profile-dynamic-capabilities"
        >
          <span
            className="shrink-0 rounded-md bg-accent/15 px-1.5 py-0.5 text-[10px] font-medium uppercase tracking-wide text-accent"
            data-testid="crew-profile-dynamic-capabilities-preview"
          >
            {t('pages.membersPage.profile_preview_tag')}
          </span>
          <Toggle
            checked={dynOn}
            onChange={(v) => dynFlip.mutate(v)}
            disabled={dynFlip.isPending}
            label={t('pages.membersPage.profile_dynamic_capabilities_switch', { name })}
          />
        </RowStatic>
      </RowGroup>
      <ErrorNotice
        message={dynFlip.isError ? t('pages.membersPage.profile_dynamic_capabilities_failed') : null}
        testId="crew-profile-dynamic-capabilities-error"
      />
      {!page && notices}
    </section>
  )

  // Without a card to push onto (no provider) the group renders in place.
  if (!push) return groupBody
  return (
    <>
      {/* The one row the Profile tab shows: a door reading the current picks.
          It is the guide's reveal control for the Settings page. */}
      <Row
        icon={<SlidersHorizontal size={16} />}
        tone="accent"
        label={settingsTitle}
        sub={summary}
        onClick={openSettings}
        testId="crew-profile-settings-row"
        aria-label={t('pages.membersPage.profile_settings')}
        {...uiLocation('members.settings')}
      />
      {/* Painted while the host exists, not while `open`: the host outlives the
          pop for the exit slide, and the page must not go blank on its way out. */}
      {push.hosts[0] ? createPortal(groupBody, push.hosts[0]) : null}
      {push.hosts[1] && shownPicker ? createPortal(pageBody(shownPicker), push.hosts[1]) : null}
    </>
  )
}
