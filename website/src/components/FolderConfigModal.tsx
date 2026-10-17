import { useState, useEffect, useMemo, useRef, useCallback } from 'react'
import { Zap, FolderOpen, ChevronRight, Check, Plus, Send, X, Loader2, MessageSquareText, Timer, Server } from 'lucide-react'
import Modal from './Modal'
import ErrorNotice from './ErrorNotice'
import { Input, Btn } from './ui'
import FolderGlyph from './FolderGlyph'
import ProjectPicker from './ProjectPicker'
import TruncatedText from './TruncatedText'
import SearchableSelect, { SearchableSelectOption } from './SearchableSelect'
import { FOLDER_COLOR_PALETTE } from './folderColorCatalog'
import { useImeGuard } from '../hooks/useImeGuard'
import { useDebouncedValue } from '../hooks/useDebouncedValue'
import { ApiError } from '../api/apiError'
import { parseErrorCode } from '../utils/errorReport'
import { resolveFolderAgent, resolveFolderChatExpiryHours, resolveFolderProjectDir, resolveFolderSteeringDirs } from '../utils/folderAgent'
import { ChatFolder, ChatTag } from '../types'
import { folderAgentOptions, type FolderAgentRow } from './folderAgentOptions'
import { i18nT } from '../i18n/t'
import { RadioChipGroup, radioChip } from './RadioChipGroup'

/** The folder fields this modal owns. */
export type FolderConfigField = 'name' | 'color' | 'icon' | 'projectDir' | 'defaultAgent' | 'defaultDestinationCrew' | 'defaultCrew' | 'defaultPrompt' | 'chatExpiryHours' | 'tags' | 'steeringDirs'

export interface FolderConfigDraft {
  name: string
  /** Palette hex for the folder glyph tint; '' = default gray. */
  color: string
  /** Emoji icon replacing the default glyph; '' = default glyph. */
  icon: string
  /** True when the user asked for a fresh auto-generated icon ("reset to
   *  auto"). Mutually exclusive with a manual `icon` edit — the backend
   *  rejects the two in one request, so the modal never sends both: typing an
   *  emoji clears this flag, and pressing Auto-generate restores the seeded
   *  icon value. */
  regenerateIcon: boolean
  projectDir: string
  defaultAgent: string
  /** Instance id of the crew *Send a copy to* lists first for this folder's
   *  sessions; '' = use the global default destination crew. */
  defaultDestinationCrew: string
  /** Text put in the composer of each new chat created in this folder, unsent;
   *  '' = an empty composer. */
  defaultPrompt: string
  /** The Chat expiry time field as typed, in whole hours; '' = not set (the
   *  nearest ancestor's value, else the global idle setting). */
  chatExpiryHours: string
  /** Instance id of the registered crew new chats start on; '' = Local. */
  defaultCrew: string
  /** Tag ids the folder carries; copied onto new chats filed into it. */
  tags: string[]
  /** Extra steering directories loaded for every chat in this folder's subtree
   *  (accumulative with ancestors, resolved server-side from folder_id). */
  steeringDirs: string[]
  /** Fields the USER actually edited, measured against what the modal opened
   *  with. The caller must build its PATCH from this rather than diffing the
   *  draft against live cache: a field another client changed while the modal
   *  was open differs from the draft without the user having touched it, and
   *  re-sending the stale value silently reverts it. */
  touched: FolderConfigField[]
}

interface Props {
  open: boolean
  onClose: () => void
  /** 'create' collects a new folder; 'edit' amends `folder`. */
  mode: 'create' | 'edit'
  /** create: parent folder id ('' = top level). Ignored when mode='edit'. */
  parentId?: string
  /** edit: the folder being amended. Required when mode='edit'. */
  folder?: ChatFolder
  /** Every folder — powers the read-only destination breadcrumb. */
  folders: ChatFolder[]
  /** The folded agent roster. A member row's `name` is its config key, the
   *  value a folder must store; its `display_name` is only what the row reads. */
  installedAgents: FolderAgentRow[]
  /** Reads the roster a chat in `projectDir` could run, its own project agents
   *  included. Absent, the picker lists `installedAgents` whatever the
   *  directory. */
  loadProjectAgents?: (projectDir: string) => Promise<FolderAgentRow[]>
  /** Global default agent, shown as what an empty agent choice falls back to. */
  globalDefaultAgent?: string
  /** The registered crews and whether each is connected. Passed ONLY while the
   *  Remote crew sessions preview is on: absent hides the Default crew picker,
   *  and a folder's stored crew then rides every save untouched. */
  crewChoices?: { id: string; name: string; online: boolean }[]
  /** False while the crew list is pending or failed to load. `crewChoices` is
   *  then empty without meaning anything, so a pinned crew is shown by its id
   *  and never called "not registered" (as `routeFolderCrew` treats an
   *  unloaded list as unknown). Defaults to true. */
  crewChoicesLoaded?: boolean
  /** The tag vocabulary, powering the folder-tag picker. Empty/absent hides the
   *  picker entirely — a folder can only carry tags that already exist. */
  availableTags?: ChatTag[]
  /** True when the chat-tags query FAILED (vs still loading) — renders an
   *  error line instead of asserting an in-progress state indefinitely. */
  availableTagsFailed?: boolean
  /** Retries the failed tag-vocabulary query in place — rendered as an inline
   *  Retry action on the error line so recovery never requires dismissing the
   *  modal (closing would discard a mid-draft form). */
  onRetryTags: () => void
  /** Registered crews for the Default destination crew picker. Empty/absent
   *  hides the picker, the same way *Send a copy to* hides with no crews. */
  destinationCrews?: readonly { id: string; name: string }[]
  /** `instances.default_destination`, so the empty option can name the crew it
   *  falls back to. */
  globalDestinationCrew?: string
  /** True when the crew list FAILED to load (not Instances being off): the
   *  field stays, with an error line and Retry, instead of hiding as if no crew
   *  were registered. */
  destinationCrewsFailed?: boolean
  /** Retries the failed crew-list query in place, like {@link onRetryTags}. */
  onRetryDestinationCrews?: () => void
  /** Resolves on a persisted save; REJECTS on failure so the modal can stay
   *  open with the draft intact and surface the reason. */
  onSubmit: (draft: FolderConfigDraft) => Promise<void>
  /** edit: picks an emoji for the folder WITHOUT saving it. When given,
   *  Auto-generate puts the result straight into the Icon field, so the person
   *  sees it before Save; Save then stores it as an ordinary icon. `avoid` is
   *  every icon shown so far, so another click picks a different one. Absent,
   *  Auto-generate arms `regenerateIcon` and the icon is picked after Save. */
  onPreviewIcon?: (name: string, avoid: string[]) => Promise<string>
}

/** Ancestor chain for `id`, outermost first. Cycle-guarded like the sidebar's
 *  own folder walks — a corrupt parent_id must not spin. */
function ancestorChain(folders: ChatFolder[], id: string | undefined): ChatFolder[] {
  const out: ChatFolder[] = []
  const seen = new Set<string>()
  let cur = id ? folders.find(f => f.id === id) : undefined
  while (cur && !seen.has(cur.id)) {
    seen.add(cur.id)
    out.unshift(cur)
    cur = cur.parent_id ? folders.find(f => f.id === cur!.parent_id) : undefined
  }
  return out
}

const EMPTY: FolderConfigDraft = { name: '', color: '', icon: '', regenerateIcon: false, projectDir: '', defaultAgent: '', defaultDestinationCrew: '', defaultCrew: '', defaultPrompt: '', chatExpiryHours: '', tags: [], steeringDirs: [], touched: [] }

/** The most hours a folder's Chat expiry time takes (the server's
 *  `MAX_FOLDER_CHAT_EXPIRY_HOURS`: 3650 days). */
const MAX_CHAT_EXPIRY_HOURS = 87600

/** Whether the typed Chat expiry time is one the server stores: empty (not
 *  set), or whole hours from 1 to {@link MAX_CHAT_EXPIRY_HOURS}. */
function validExpiryHours(text: string): boolean {
  const t = text.trim()
  if (!t) return true
  const n = Number(t)
  return Number.isInteger(n) && n >= 1 && n <= MAX_CHAT_EXPIRY_HOURS
}

/** Set-equality on two tag-id lists (order-insensitive): the picker toggles
 *  membership, so "changed?" is about which ids are present, not their order. */
function sameTags(a: string[], b: string[]): boolean {
  if (a.length !== b.length) return false
  const s = new Set(a)
  return b.every(id => s.has(id))
}

/** Order-SENSITIVE equality on two directory lists: steering dirs are an
 *  ordered list the user builds row by row (order can matter to a steering
 *  loader), so a reorder IS a change — unlike the order-insensitive tag set. */
function sameDirs(a: string[], b: string[]): boolean {
  return a.length === b.length && a.every((d, i) => d === b[i])
}

/**
 * One modal for both "New folder" and "Folder settings".
 *
 * Consolidates what used to be four surfaces: the inline name-only create input,
 * the ⋯-menu default-agent select, the ⋯-menu emoji grid, and the ⋯-menu
 * "Link project directory" ProjectPicker launch.
 *
 * The parent folder is deliberately NOT an input. Every entry point already
 * fixes it (root lane, column lane, or a specific folder's "New subfolder"), so
 * offering a picker would let the user contradict where they clicked. It is
 * restated as a read-only breadcrumb instead, because a centred modal loses the
 * spatial cue the inline input got for free from its own indentation.
 */
export default function FolderConfigModal({
  open, onClose, mode, parentId, folder, folders, installedAgents, loadProjectAgents, globalDefaultAgent, crewChoices, crewChoicesLoaded = true, availableTags, availableTagsFailed, onRetryTags, onSubmit, destinationCrews, globalDestinationCrew,
  destinationCrewsFailed, onRetryDestinationCrews, onPreviewIcon,
}: Props) {
  const [draft, setDraft] = useState<FolderConfigDraft>(EMPTY)
  const [pickerOpen, setPickerOpen] = useState(false)
  // Which field the shared ProjectPicker is currently feeding: 'project'
  // REPLACES the scalar project_dir; 'steering' PUSHES the picked path into the
  // steering-dirs array. One picker instance serves both — routing by target
  // keeps folder-directory picking identical to every other project picker.
  const [pickerTarget, setPickerTarget] = useState<'project' | 'steering'>('project')
  // The backend rejects a free-typed project_dir (not absolute / not an existing
  // directory / sensitive path) with a 400. Submit used to be fire-and-forget,
  // so a rejection closed the modal and threw the whole draft away with no
  // feedback. Hold the modal open until the save actually lands.
  const [saving, setSaving] = useState(false)
  const [saveErr, setSaveErr] = useState('')
  // A rejected icon (`icon_invalid` / `regenerate_icon_invalid` from the
  // server) renders AT the Icon field, localized — not as the raw English
  // server message in the modal's top alert, which names no field. Only the
  // icon codes route here; every other failure keeps the top alert.
  const [iconErr, setIconErr] = useState(false)
  // Auto-generate preview: `generating` is a pick the person still wants
  // (spinner, hint, Save held), `genInflight` any request not yet settled
  // (button held: the server takes one preview per folder at a time), and
  // `genErr` the inline failure line. `genSeq` drops a result the person no
  // longer wants — they typed an icon, renamed the folder, or the modal
  // re-seeded — while it ran. `shownIcons` is every icon shown in this open,
  // sent as `avoid`.
  const [generating, setGenerating] = useState(false)
  const [genInflight, setGenInflight] = useState(false)
  const [genErr, setGenErr] = useState(false)
  const genSeq = useRef(0)
  const shownIcons = useRef<string[]>([])
  // What the draft looked like when the modal opened — the baseline for
  // "has the user actually typed something worth protecting?".
  const seedRef = useRef<FolderConfigDraft>(EMPTY)
  const browseRef = useRef<HTMLButtonElement>(null)
  const steeringBrowseRef = useRef<HTMLButtonElement>(null)
  const nameRef = useRef<HTMLInputElement>(null)
  // A folder name is prime IME territory (the sidebar's inline input it replaces
  // guarded this too). Without the guard, the Enter that COMMITS a Chinese /
  // Japanese / Korean composition also submits the form — creating a folder
  // named after a half-typed word.
  const ime = useImeGuard()

  // Re-seed whenever the modal opens (or retargets to a DIFFERENT folder) so a
  // previous session's draft never leaks into the next open.
  //
  // Keyed on the folder's ID, never the object identity: `folder` is a fresh
  // object every time the chat-folders cache changes, and a rejected edit
  // produces three such changes in a row (optimistic write -> rollback ->
  // invalidate). Depending on identity re-ran this effect mid-failure and
  // re-seeded from the persisted folder, erasing the very draft the
  // keep-open-on-error fix exists to preserve.
  const folderRef = useRef(folder)
  folderRef.current = folder
  // Read through a ref for the same reason as `folderRef`: the vocabulary must
  // not be an effect dependency, or a tag edit elsewhere would re-seed and
  // erase an open draft.
  const availableTagsRef = useRef(availableTags)
  availableTagsRef.current = availableTags
  const seedKey = mode === 'edit' ? folder?.id : ''
  useEffect(() => {
    if (!open) return
    const f = folderRef.current
    // Seed only ids that exist in the current vocabulary — but ONLY when the
    // vocabulary is actually known. `availableTags` is undefined while the
    // tags query is unresolved; filtering against that as if it were an empty
    // vocabulary would seed a partial list on a cold load, and the next save
    // would silently delete the folder's existing tags. Unknown vocabulary
    // keeps the raw ids; the submit-time prune below (which runs once the
    // vocabulary has resolved) still clears genuinely dangling ids, so a save
    // never 400s over a reference the picker cannot display.
    const known = Array.isArray(availableTagsRef.current)
    const vocab = new Set((availableTagsRef.current ?? []).map(t => t.id))
    const seeded: FolderConfigDraft = mode === 'edit' && f
      ? {
        name: f.name ?? '',
        color: f.color ?? '',
        icon: f.icon ?? '',
        regenerateIcon: false,
        projectDir: f.project_dir ?? '',
        defaultAgent: f.default_agent ?? '',
        defaultDestinationCrew: f.default_destination_crew ?? '',
        defaultPrompt: f.default_prompt ?? '',
        chatExpiryHours: f.chat_expiry_hours ? String(f.chat_expiry_hours) : '',
        defaultCrew: f.default_crew ?? '',
        tags: Array.isArray(f.tags) ? (known ? f.tags.filter(t => vocab.has(t)) : [...f.tags]) : [],
        steeringDirs: Array.isArray(f.steering_dirs) ? [...f.steering_dirs] : [],
        touched: [],
      }
      : EMPTY
    setDraft(seeded)
    seedRef.current = seeded
    setPickerOpen(false)
    setPickerTarget('project')
    setSaving(false); setSaveErr(''); setIconErr(false)
    genSeq.current += 1
    shownIcons.current = seeded.icon ? [seeded.icon] : []
    setGenerating(false); setGenErr(false)
  }, [open, mode, seedKey])

  /** Drop a running preview's result: the person changed what it was for. */
  const dropPreview = () => { genSeq.current += 1; setGenerating(false); setGenErr(false) }

  // Focus the name field on open. rAF + preventScroll for the same reason the
  // sidebar's inline inputs need it: these open from a Radix menu, whose teardown
  // otherwise wins the focus race and yanks the scroll container sideways.
  useEffect(() => {
    if (!open) return
    const raf = requestAnimationFrame(() => nameRef.current?.focus({ preventScroll: true }))
    return () => cancelAnimationFrame(raf)
  }, [open])

  // Destination: for create, the parent chain plus a "new folder" leaf. For edit,
  // the folder's own path with itself as the leaf.
  const chain = useMemo(
    () => ancestorChain(folders, mode === 'edit' ? folder?.parent_id : parentId),
    [folders, mode, folder?.parent_id, parentId]
  )

  // An empty project directory means "inherit", and inheritance is real:
  // resolveFolderProjectDir walks up ancestors. So show what WOULD be inherited
  // as placeholder text rather than pre-filling it — pre-filling would write a
  // duplicate explicit value and silently break the link to the ancestor.
  const inheritedDir = useMemo(() => {
    const from = mode === 'edit' ? folder?.parent_id : parentId
    return from ? resolveFolderProjectDir(folders, from) : undefined
  }, [folders, mode, folder?.parent_id, parentId])

  // The default agent inherits the same way, so the empty option has to name the
  // agent an empty selection would ACTUALLY run: the nearest ancestor that pins
  // one, and only then the global default. Naming the global default
  // unconditionally reads "Inherit (kirocrew)" on a subfolder of an
  // agent-pinned folder whose chats will in fact run that ancestor's agent.
  const inheritedAgent = useMemo(() => {
    const from = mode === 'edit' ? folder?.parent_id : parentId
    return from
      ? resolveFolderAgent(folders, from, globalDefaultAgent || '')
      : globalDefaultAgent || undefined
  }, [folders, mode, folder?.parent_id, parentId, globalDefaultAgent])

  // Steering dirs accumulate up the chain, so the ANCESTORS' dirs are in effect
  // for this folder in addition to its own — shown read-only below the editable
  // list so the user sees the full effective set. Resolved from the parent chain
  // only (this folder's own dirs are the editable rows), and filtered by this
  // folder's principal the way the backend delivery gate filters: an ancestor
  // owned by ANOTHER principal never reaches this folder's chats, so it is not
  // listed as inherited. A folder being created from this dashboard is the
  // person's (no owner_app), so its principal is the empty string.
  const inheritedSteeringDirs = useMemo(() => {
    const from = mode === 'edit' ? folder?.parent_id : parentId
    const principal = (mode === 'edit' ? folder?.owner_app : '') || ''
    return from ? resolveFolderSteeringDirs(folders, from, principal) : []
  }, [folders, mode, folder?.parent_id, folder?.owner_app, parentId])

  // A project's own agents run only in that project, so the picker lists the
  // roster of the directory this folder's chats will run in (typed, else
  // inherited), not the active chat's. Read once the path stops changing, and
  // `installedAgents` stands in until that directory's roster arrives.
  const liveDir = draft.projectDir.trim() || inheritedDir || ''
  const rosterDir = useDebouncedValue(liveDir, 300)
  const [projectRoster, setProjectRoster] = useState<{ dir: string; agents: FolderAgentRow[] } | null>(null)
  const [rosterFailedDir, setRosterFailedDir] = useState('')
  const [rosterTick, setRosterTick] = useState(0)
  useEffect(() => {
    if (!rosterDir || !loadProjectAgents) return
    let cancelled = false
    loadProjectAgents(rosterDir).then(
      agents => {
        if (cancelled) return
        setProjectRoster({ dir: rosterDir, agents })
        setRosterFailedDir(d => (d === rosterDir ? '' : d))
      },
      () => { if (!cancelled) setRosterFailedDir(rosterDir) },
    )
    return () => { cancelled = true }
  }, [rosterDir, loadProjectAgents, rosterTick])
  const agents = projectRoster?.dir === liveDir ? projectRoster.agents : installedAgents
  const rosterFailed = !!liveDir && rosterFailedDir === liveDir

  // A folder with no Chat expiry time of its own uses the nearest ancestor's,
  // so the empty field shows the hours it would inherit, like the directory.
  const inheritedExpiry = useMemo(() => {
    const from = mode === 'edit' ? folder?.parent_id : parentId
    return from ? resolveFolderChatExpiryHours(folders, from) : undefined
  }, [folders, mode, folder?.parent_id, parentId])
  const expiryInvalid = !validExpiryHours(draft.chatExpiryHours)

  const trimmedName = draft.name.trim()
  // Save waits for a live preview, so it never closes before the pick lands.
  const canSubmit = trimmedName.length > 0 && !generating && !expiryInvalid

  // A folder can reference an agent that is no longer installed (uninstalled or
  // renamed). Without an option for it the select falls back to showing the
  // first entry — "None" — and Save would then write default_agent:'' and
  // silently destroy the folder's configuration. Keep the orphan selectable so
  // it round-trips, flagged so the user knows why it isn't running.
  const orphanAgent = draft.defaultAgent && !agents.some(a => a.name === draft.defaultAgent)
    ? draft.defaultAgent
    : ''

  // The '' ("None" / "Inherit (x)") row first, then the orphan, then the
  // installed agents. '' is a real choice here: it restores inheritance.
  const agentOptions: SearchableSelectOption[] = [
    {
      value: '',
      label: inheritedAgent
        ? i18nT('components.folderConfigModal.inherit_named', { agent: inheritedAgent })
        : i18nT('components.folderConfigModal.none'),
    },
    ...(orphanAgent
      ? [{ value: orphanAgent, label: i18nT('components.folderConfigModal.agent_not_installed', { agent: orphanAgent }) }]
      : []),
    ...folderAgentOptions(agents),
  ]

  // Hidden with *Send a copy to*: no registered crew means nothing to send to.
  // A stored id naming no registered crew stays selectable so a save that does
  // not touch this field never drops it.
  const crews = destinationCrews ?? []
  // Names what "the global default" resolves to. Like the menu, a global value
  // naming no registered crew counts as unset, so it reads "(none)".
  const globalDestination = globalDestinationCrew ? crews.find(c => c.id === globalDestinationCrew) : undefined
  const globalDestinationLabel = globalDestination
    ? i18nT('components.folderConfigModal.default_destination_global', { crew: globalDestination.name || globalDestination.id })
    : i18nT('components.folderConfigModal.default_destination_global_unset')
  const destinationOptions: SearchableSelectOption[] | null = crews.length === 0
    ? null
    : [
      { value: '', label: globalDestinationLabel },
      ...(draft.defaultDestinationCrew && !crews.some(c => c.id === draft.defaultDestinationCrew)
        ? [{
          value: draft.defaultDestinationCrew,
          label: i18nT('components.folderConfigModal.default_destination_not_registered', { id: draft.defaultDestinationCrew }),
        }]
        : []),
      ...crews.map(c => ({ value: c.id, label: c.name })),
    ]
  // Default crew: Local first ('' is the real default, not an inherit row), then
  // a pinned crew that is no longer registered so it round-trips like the
  // orphan agent above, then every registered crew with its online state.
  // Only a LOADED list can say a pin is gone: while it is pending or failed the
  // pin is listed by its bare id, with no registered or online claim either way.
  const pinnedCrew = draft.defaultCrew && crewChoices && !crewChoices.some(c => c.id === draft.defaultCrew)
    ? draft.defaultCrew
    : ''
  const orphanCrew = crewChoicesLoaded ? pinnedCrew : ''
  const unverifiedCrew = crewChoicesLoaded ? '' : pinnedCrew
  const selectedCrew = crewChoices?.find(c => c.id === draft.defaultCrew)
  const crewOptions: SearchableSelectOption[] = [
    { value: '', label: i18nT('components.folderConfigModal.crew_local') },
    ...(orphanCrew
      ? [{ value: orphanCrew, label: i18nT('components.folderConfigModal.crew_not_registered', { id: orphanCrew }) }]
      : []),
    ...(unverifiedCrew ? [{ value: unverifiedCrew, label: unverifiedCrew }] : []),
    ...(crewChoices ?? []).map(c => ({
      value: c.id,
      label: i18nT(c.online ? 'components.folderConfigModal.crew_online' : 'components.folderConfigModal.crew_offline', { name: c.name }),
    })),
  ]
  // The state the person should know before saving: a pinned crew that is not
  // connected right now makes every New chat in this folder stop and ask.
  const crewNotReady = !!draft.defaultCrew && (orphanCrew !== '' || (selectedCrew !== undefined && !selectedCrew.online))

  const submit = useCallback(async () => {
    if (!canSubmit || saving) return
    const seeded = seedRef.current
    // THE tag-payload invariant: `tags` enters the PATCH only when the user
    // actually toggled a chip (draft differs from what this modal seeded).
    // A rename-only save must omit `tags` entirely — sending any list would
    // overwrite tags another client added to the folder while this modal sat
    // open. No client-side dangling-id prune is needed: the folder endpoint
    // silently filters unknown ids exactly like the slot-tags endpoint it
    // mirrors, so a stale reference is shed by the server on save and can
    // never 400 the folder.
    const tagsEdited = !sameTags(draft.tags, seeded.tags)
    const edited: FolderConfigField[] = []
    if (trimmedName !== seeded.name) edited.push('name')
    if (draft.color !== seeded.color) edited.push('color')
    // An armed regenerate is an icon edit too — the value looks unchanged
    // (Auto-generate restores the seeded emoji) but the user asked for a new
    // one, and the caller branches on regenerateIcon before touched('icon').
    if (draft.icon !== seeded.icon || draft.regenerateIcon) edited.push('icon')
    if (draft.projectDir !== seeded.projectDir) edited.push('projectDir')
    if (draft.defaultAgent !== seeded.defaultAgent) edited.push('defaultAgent')
    if (draft.defaultDestinationCrew !== seeded.defaultDestinationCrew) edited.push('defaultDestinationCrew')
    if (draft.defaultPrompt !== seeded.defaultPrompt) edited.push('defaultPrompt')
    if (draft.chatExpiryHours !== seeded.chatExpiryHours) edited.push('chatExpiryHours')
    if (draft.defaultCrew !== seeded.defaultCrew) edited.push('defaultCrew')
    if (tagsEdited) edited.push('tags')
    if (!sameDirs(draft.steeringDirs, seeded.steeringDirs)) edited.push('steeringDirs')
    setSaving(true); setSaveErr(''); setIconErr(false)
    try {
      await onSubmit({ ...draft, name: trimmedName, touched: edited })
    } catch (e) {
      // Stay open, keep every field, and say why. An icon rejection is the one
      // failure with a field to point at: anchor it there, localized, instead
      // of echoing the server's English text in the top alert. Only
      // `icon_invalid` routes here — `regenerate_icon_invalid` is a request-
      // SHAPE error (non-boolean `regenerate_icon`, which this modal can never
      // send), and the field hint would misdescribe it.
      const code = e instanceof ApiError ? parseErrorCode(e.body) : undefined
      if (code === 'icon_invalid') {
        setIconErr(true)
      } else {
        setSaveErr(e instanceof Error && e.message ? e.message : i18nT('components.folderConfigModal.save_failed'))
      }
    } finally {
      setSaving(false)
    }
  }, [canSubmit, saving, draft, trimmedName, onSubmit])

  const previewIcon = useCallback(async () => {
    if (!onPreviewIcon || genInflight) return
    const seq = ++genSeq.current
    setIconErr(false); setGenErr(false); setGenerating(true); setGenInflight(true)
    try {
      // The last 8, the most the server puts in the prompt.
      const icon = await onPreviewIcon(trimmedName, shownIcons.current.slice(-8))
      if (seq !== genSeq.current) return
      if (!icon) throw new Error('no icon')
      if (!shownIcons.current.includes(icon)) shownIcons.current.push(icon)
      setDraft(d => ({ ...d, icon, regenerateIcon: false }))
    } catch {
      if (seq === genSeq.current) setGenErr(true)
    } finally {
      setGenInflight(false)
      if (seq === genSeq.current) setGenerating(false)
    }
  }, [onPreviewIcon, genInflight, trimmedName])


  // The inline input this replaced held ONE field; the modal holds four, so an
  // accidental backdrop graze now costs real work. Guard the accidental paths
  // while the draft differs from what it opened with — Cancel and X still close.
  const seed = seedRef.current
  const touched: FolderConfigField[] = []
  if (draft.name !== seed.name) touched.push('name')
  if (draft.color !== seed.color) touched.push('color')
  if (draft.icon !== seed.icon || draft.regenerateIcon) touched.push('icon')
  if (draft.projectDir !== seed.projectDir) touched.push('projectDir')
  if (draft.defaultAgent !== seed.defaultAgent) touched.push('defaultAgent')
  if (draft.defaultDestinationCrew !== seed.defaultDestinationCrew) touched.push('defaultDestinationCrew')
  if (draft.defaultPrompt !== seed.defaultPrompt) touched.push('defaultPrompt')
  if (draft.chatExpiryHours !== seed.chatExpiryHours) touched.push('chatExpiryHours')
  if (draft.defaultCrew !== seed.defaultCrew) touched.push('defaultCrew')
  if (!sameTags(draft.tags, seed.tags)) touched.push('tags')
  if (!sameDirs(draft.steeringDirs, seed.steeringDirs)) touched.push('steeringDirs')
  const isDirty = touched.length > 0

  return (
    <>
      <Modal
        open={open}
        onClose={onClose}
        guardAccidentalDismiss={isDirty || saving}
        maxWidth={480}
        title={mode === 'create' ? i18nT('components.folderConfigModal.new_folder') : i18nT('components.folderConfigModal.folder_settings')}
        footer={
          <>
            <span className="mr-auto text-[11px] text-muted-strong">{i18nT('components.folderConfigModal.enter_to_submit')}</span>
            <Btn onClick={onClose} disabled={saving}>{i18nT('components.folderConfigModal.cancel')}</Btn>
            <Btn primary disabled={!canSubmit || saving} data-testid="folder-config-submit" onClick={submit}>
              {mode === 'create' ? i18nT('components.folderConfigModal.create_folder') : i18nT('components.folderConfigModal.save_changes')}
            </Btn>
          </>
        }
      >
        <div className="flex flex-col gap-4">
          {/* No hand-off: the folder name / color / project dir / default agent /
              tags form is unsaved — the save that failed is exactly what the
              draft was about, and the navigation would discard it. */}
          <ErrorNotice message={saveErr} testId="folder-config-error" />

          {/* Read-only destination. Not an input: the entry point already fixed it. */}
          <div data-testid="folder-config-destination" className="flex items-center gap-1.5 flex-wrap text-[11.5px] text-muted bg-bg-accent border border-border rounded-lg px-3 py-2">
            <span className="text-text font-medium">{i18nT('components.folderConfigModal.top_level')}</span>
            {chain.map(f => (
              <span key={f.id} className="flex items-center gap-1.5">
                <ChevronRight size={11} className="text-muted-strong shrink-0" />
                <span className="text-text font-medium truncate max-w-[140px]">{f.name}</span>
              </span>
            ))}
            <ChevronRight size={11} className="text-muted-strong shrink-0" />
            <span className="text-accent font-semibold truncate max-w-[160px]">
              {trimmedName || (mode === 'create'
                ? i18nT('components.folderConfigModal.new_folder_leaf')
                : folder?.name)}
            </span>
          </div>

          {/* Name. The folder's identity mark is a palette color, applied to
           *  the swatch row below — there is no per-folder icon to preview,
           *  so the name input owns the full width. */}
          <label htmlFor="folder-config-name-input" className="flex flex-col gap-1.5">
            <span className="text-[11.5px] font-semibold text-muted">{i18nT('components.folderConfigModal.name')}</span>
            <Input
              ref={nameRef}
              id="folder-config-name-input"
              className="w-full"
              data-testid="folder-config-name"
              placeholder={i18nT('components.folderConfigModal.name_placeholder')}
              value={draft.name}
              onChange={e => { if (generating) dropPreview(); setDraft(d => ({ ...d, name: e.target.value })) }}
              {...ime.bindComposition()}
              onKeyDown={e => { if (e.key === 'Enter' && ime.claimEnter(e)) submit() }}
            />
          </label>

          {/* Color — always visible, compact. Leading "no color" swatch
           *  doubles as the remove affordance, so there is no separate reset
           *  control. */}
          <div className="flex flex-col gap-1.5">
            <span className="text-[11.5px] font-semibold text-muted">{i18nT('components.folderConfigModal.color')}</span>
            <RadioChipGroup className="flex items-center gap-1 flex-wrap" ariaLabel={i18nT('components.folderConfigModal.color')}>
              <button
                type="button"
                data-testid="folder-config-color-reset"
                title={i18nT('components.folderConfigModal.no_color')}
                aria-label={i18nT('components.folderConfigModal.no_color')}
                {...radioChip(!draft.color)}
                onClick={() => setDraft(d => ({ ...d, color: '' }))}
                className={`relative w-5 h-5 rounded-full cursor-pointer border overflow-hidden bg-bg-elevated border-border-strong ${!draft.color ? 'ring-1 ring-accent ring-offset-1 ring-offset-bg' : ''}`}
              >
                {/* diagonal slash = the universal "none" cell */}
                <span aria-hidden className="absolute left-1/2 top-1/2 w-[26px] h-px bg-danger -translate-x-1/2 -translate-y-1/2 rotate-45" />
              </button>
              {FOLDER_COLOR_PALETTE.map(({ value, label }) => {
                const name = label()
                return (
                  <button
                    key={value}
                    type="button"
                    title={i18nT('components.folderConfigModal.set_color_to_name', { name })}
                    aria-label={i18nT('components.folderConfigModal.set_color_to_name', { name })}
                    {...radioChip(draft.color === value)}
                    onClick={() => setDraft(d => ({ ...d, color: value }))}
                    className={`w-5 h-5 rounded-full cursor-pointer border hover:brightness-125 swatch-cue ${draft.color === value ? 'ring-1 ring-accent ring-offset-1 ring-offset-bg' : ''}`}
                    style={{ background: `color-mix(in srgb, ${value} 30%, var(--bg-elevated))`, borderColor: value }}
                  />
                )
              })}
            </RadioChipGroup>
          </div>

          {/* Icon — an emoji replacing the default folder glyph. Left empty,
           *  the folder keeps the default glyph — generation never runs
           *  implicitly; in edit mode "Auto-generate" asks for a fresh pick
           *  while clearing the field falls back to the default glyph. With
           *  `onPreviewIcon` the pick lands in the field at once and Save
           *  stores it like a typed emoji; without it the pick is armed
           *  (regenerate_icon) and runs after Save. Typing
           *  clears a pending regenerate and vice versa: the backend rejects
           *  icon + regenerate_icon in one request, so the two stay exclusive
           *  here. No client-side emoji validation — the server 400s on
           *  anything but a single emoji and the error renders above. */}
          <label htmlFor="folder-config-icon-input" className="flex flex-col gap-1.5">
            <span className="text-[11.5px] font-semibold text-muted">{i18nT('components.folderConfigModal.icon')}</span>
            <div className="flex flex-wrap items-center gap-2">
              <FolderGlyph
                color={draft.color || undefined}
                icon={draft.regenerateIcon ? '' : draft.icon || undefined}
                size={20}
                className="shrink-0 text-muted"
                testId="folder-config-icon-preview"
              />
              <Input
                id="folder-config-icon-input"
                className="w-24"
                data-testid="folder-config-icon"
                placeholder={i18nT('components.folderConfigModal.icon_placeholder')}
                maxLength={16}
                value={draft.regenerateIcon ? '' : draft.icon}
                onChange={e => {
                  // A typed icon wins over a preview still running.
                  dropPreview(); setIconErr(false)
                  setDraft(d => ({ ...d, icon: e.target.value, regenerateIcon: false }))
                }}
              />
              {mode === 'edit' && (
                <Btn
                  data-testid="folder-config-icon-regenerate"
                  disabled={genInflight}
                  aria-busy={genInflight || undefined}
                  onClick={onPreviewIcon
                    ? () => { void previewIcon() }
                    : () => { setIconErr(false); setDraft(d => ({ ...d, icon: seedRef.current.icon, regenerateIcon: true })) }}
                >
                  {genInflight && <Loader2 size={13} aria-hidden className="animate-spin motion-reduce:animate-none" data-testid="folder-config-icon-generating" />}
                  {i18nT('components.folderConfigModal.icon_regenerate')}
                </Btn>
              )}
            </div>
            {genErr ? (
              /* No hand-off, for the same reason as the icon error below: the
                 fix is right here (click again, or type an emoji). */
              <ErrorNotice
                variant="inline"
                className="text-[11px]"
                message={i18nT('components.folderConfigModal.icon_generate_failed')}
                testId="folder-config-icon-generate-error"
              />
            ) : iconErr ? (
              /* No hand-off: the rejected icon sits inside the same unsaved
                 folder form — navigating away would discard the whole draft
                 the keep-open-on-error path exists to preserve. The fix is a
                 one-field edit right here (type a single emoji or clear it). */
              <ErrorNotice
                variant="inline"
                className="text-[11px]"
                message={i18nT('components.folderConfigModal.icon_invalid_hint')}
                testId="folder-config-icon-error"
              />
            ) : (
              <span className="text-[11px] text-muted-strong">
                {draft.regenerateIcon
                  ? i18nT('components.folderConfigModal.icon_regenerate_pending')
                  : generating
                    ? i18nT('components.folderConfigModal.icon_generating')
                  : mode === 'edit' && draft.icon && draft.icon !== seedRef.current.icon && shownIcons.current.includes(draft.icon)
                    ? i18nT('components.folderConfigModal.icon_preview_hint')
                  : mode === 'create'
                    ? draft.icon
                      ? ''
                      : i18nT('components.folderConfigModal.icon_default_hint')
                    : draft.icon
                      ? ''
                      : i18nT('components.folderConfigModal.icon_cleared_hint')}
              </span>
            )}
          </label>

          {/* Tags — chips from the tag vocabulary, copied onto every new chat
           *  filed into this folder. Three vocabulary states, three renders:
           *  UNKNOWN (undefined, query unresolved/failed) renders nothing —
           *  showing the "create tags" hint would falsely tell a user who HAS
           *  tags that none exist; KNOWN-EMPTY shows the onboarding hint
           *  rather than vanishing — a hidden section makes the feature
           *  undiscoverable from the one place it lives; KNOWN-NON-EMPTY
           *  renders the picker. UNRESOLVED (query still loading) keeps the
           *  section heading with a muted placeholder instead of nothing, so
           *  the feature never silently vanishes and the layout does not
           *  shift when the vocabulary resolves after open. FAILED renders an
           *  error line, not the loading hint — a dead query must not assert
           *  an in-progress state indefinitely. */}
          {availableTags === undefined ? (
            <div className="flex flex-col gap-1.5">
              <span className="text-[11.5px] font-semibold text-muted">{i18nT('components.folderConfigModal.tags')}</span>
              {availableTagsFailed ? (
                <span className="flex items-center gap-1.5 flex-wrap">
                  {/* No hand-off: the same unsaved folder form (see the save
                      notice above) — a read failure, but it sits inside it. */}
                  <ErrorNotice
                    variant="inline"
                    className="text-[11px]"
                    message={i18nT('components.folderConfigModal.tags_error_hint')}
                    testId="folder-config-tags-error"
                  />
                  <button
                    type="button"
                    data-testid="folder-config-tags-retry"
                    onClick={onRetryTags}
                    className="text-[11px] underline underline-offset-2 text-danger hover:opacity-80 bg-transparent border-none p-0 cursor-pointer"
                  >
                    {i18nT('components.folderConfigModal.tags_retry')}
                  </button>
                </span>
              ) : (
                <span data-testid="folder-config-tags-loading" className="text-[11px] text-muted-strong">
                  {i18nT('components.folderConfigModal.tags_loading_hint')}
                </span>
              )}
            </div>
          ) : availableTags.length > 0 ? (
            <div className="flex flex-col gap-1.5">
              <span className="text-[11.5px] font-semibold text-muted">{i18nT('components.folderConfigModal.tags')}</span>
              <div data-testid="folder-config-tags" className="flex items-center gap-1.5 flex-wrap">
                {availableTags.map(tag => {
                  const selected = draft.tags.includes(tag.id)
                  return (
                    <label
                      key={tag.id}
                      htmlFor={`folder-config-tag-input-${tag.id}`}
                      data-testid={`folder-config-tag-${tag.id}`}
                      className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11.5px] cursor-pointer hover:brightness-110 focus-within:ring-2 focus-within:ring-accent focus-within:ring-offset-1 focus-within:ring-offset-bg ${selected ? 'ring-1 ring-accent ring-offset-1 ring-offset-bg' : ''}`}
                      style={{
                        background: selected
                          ? `color-mix(in srgb, ${tag.color} 30%, var(--bg-elevated))`
                          : 'var(--bg-elevated)',
                        borderColor: tag.color,
                        color: 'var(--text)',
                      }}
                    >
                      {/* A hidden checkbox, not a <button>: the chips are a
                       *  multi-select choice control, and rendering them as
                       *  sibling buttons would read as an unbounded action row
                       *  (AUTOSDE max-two-buttons-per-row). The label supplies
                       *  the accessible name; checked state carries selection. */}
                      <input
                        type="checkbox"
                        id={`folder-config-tag-input-${tag.id}`}
                        aria-label={tag.name}
                        className="sr-only"
                        checked={selected}
                        onChange={() => setDraft(d => ({
                          ...d,
                          tags: selected ? d.tags.filter(t => t !== tag.id) : [...d.tags, tag.id],
                        }))}
                      />
                      <span aria-hidden className="w-2 h-2 rounded-full shrink-0" style={{ background: tag.color }} />
                      <span className="truncate max-w-[140px]">{tag.name}</span>
                      {/* Same "tag is on" glyph SlotTagPopover uses: selection
                       *  must not hinge on a 1px ring-width difference from the
                       *  keyboard-focus ring of the same accent color. */}
                      {selected && <span aria-hidden className="text-accent"><Check size={11} /></span>}
                    </label>
                  )
                })}
              </div>
              <span className="text-[11px] text-muted-strong">{i18nT('components.folderConfigModal.tags_hint')}</span>
            </div>
          ) : (
            <div className="flex flex-col gap-1.5">
              <span className="text-[11.5px] font-semibold text-muted">{i18nT('components.folderConfigModal.tags')}</span>
              <span data-testid="folder-config-tags-empty" className="text-[11px] text-muted-strong">
                {i18nT('components.folderConfigModal.tags_empty_hint')}
              </span>
            </div>
          )}

          {/* Project directory */}
          <div className="flex flex-col gap-1.5">
            <span className="text-[11.5px] font-semibold text-muted">{i18nT('components.folderConfigModal.project_directory')}</span>
            <div className="flex gap-2">
              <Input
                className="flex-1 min-w-0 font-mono text-[12px]"
                data-testid="folder-config-project-dir"
                aria-label={i18nT('components.folderConfigModal.project_directory')}
                placeholder={inheritedDir
                  ? i18nT('components.folderConfigModal.inherited_placeholder', { path: inheritedDir })
                  : i18nT('components.folderConfigModal.project_dir_placeholder')}
                value={draft.projectDir}
                onChange={e => setDraft(d => ({ ...d, projectDir: e.target.value }))}
                {...ime.bindComposition()}
                onKeyDown={e => { if (e.key === 'Enter' && ime.claimEnter(e)) submit() }}
              />
              <Btn ref={browseRef} data-testid="folder-config-browse" onClick={() => { setPickerTarget('project'); setPickerOpen(true) }}>
                <FolderOpen size={13} /> {i18nT('components.folderConfigModal.browse')}
              </Btn>
            </div>
            {!draft.projectDir && inheritedDir ? (
              <span className="text-[11px] text-muted-strong">{i18nT('components.folderConfigModal.inherited_dir')}</span>
            ) : (
              <span className="text-[11px] text-muted-strong">{i18nT('components.folderConfigModal.project_dir_hint')}</span>
            )}
          </div>

          {/* Extra steering directories — an ordered list of directory rows the
           *  user builds with the SAME ProjectPicker the project-dir field uses
           *  (routed through pickerTarget='steering'). Ancestor dirs accumulate
           *  and are shown read-only below, so the user sees the full effective
           *  set without being able to edit a parent's contribution here. */}
          <div className="flex flex-col gap-1.5">
            <span className="text-[11.5px] font-semibold text-muted">{i18nT('components.folderConfigModal.steering_dirs')}</span>
            {draft.steeringDirs.length > 0 && (
              <div data-testid="folder-config-steering-dirs" className="flex flex-col gap-1.5">
                {draft.steeringDirs.map((dir, i) => (
                  <div
                    key={`${dir}-${i}`}
                    data-testid={`folder-config-steering-dir-${i}`}
                    className="flex items-center gap-2 bg-bg-elevated border border-border rounded-lg px-2.5 py-1.5"
                  >
                    <FolderOpen size={12} className="text-accent shrink-0" />
                    <TruncatedText full={dir} className="flex-1 min-w-0 font-mono text-[12px] text-text" />
                    <button
                      type="button"
                      data-testid={`folder-config-steering-dir-remove-${i}`}
                      aria-label={i18nT('components.folderConfigModal.steering_dir_remove', { path: dir })}
                      onClick={() => setDraft(d => ({ ...d, steeringDirs: d.steeringDirs.filter((_, j) => j !== i) }))}
                      className="shrink-0 p-0.5 text-muted hover:text-danger rounded hover:bg-bg-hover cursor-pointer bg-transparent border-none"
                    >
                      <X size={13} />
                    </button>
                  </div>
                ))}
              </div>
            )}
            <div>
              <Btn ref={steeringBrowseRef} data-testid="folder-config-steering-add" onClick={() => { setPickerTarget('steering'); setPickerOpen(true) }}>
                <Plus size={13} /> {i18nT('components.folderConfigModal.steering_dir_add')}
              </Btn>
            </div>
            {inheritedSteeringDirs.length > 0 && (
              <div data-testid="folder-config-steering-inherited" className="flex flex-col gap-1">
                <span className="text-[11px] font-semibold text-muted-strong">{i18nT('components.folderConfigModal.steering_dirs_inherited')}</span>
                {inheritedSteeringDirs.map((dir, i) => (
                  <div key={`inh-${dir}-${i}`} className="flex items-center gap-2 opacity-60 px-2.5 py-1">
                    <FolderOpen size={12} className="text-muted shrink-0" />
                    <TruncatedText full={dir} className="flex-1 min-w-0 font-mono text-[12px] text-muted" />
                  </div>
                ))}
              </div>
            )}
            <span className="text-[11px] text-muted-strong">{i18nT('components.folderConfigModal.steering_dirs_hint')}</span>
          </div>

          {/* Default agent. SearchableSelect renders a <button>, not a <select>,
           *  so this block is a plain div like the project-directory one above
           *  and the heading's own key doubles as the control's aria-label — an
           *  external <label htmlFor> cannot associate with it. Its popup
           *  portals at z-[9999], above the modal's z-[101], the same way
           *  ProjectPicker's does below. A Radix Popover is safe here because
           *  Modal's focus trap only acts on Tab; a Radix Dialog's trap would
           *  pull focus back out of the portaled popup and dismiss it. */}
          <div className="flex flex-col gap-1.5">
            <span className="flex items-center gap-1.5 text-[11.5px] font-semibold text-muted">
              <Zap size={12} className="shrink-0" /> {i18nT('components.folderConfigModal.default_agent')}
            </span>
            <SearchableSelect
              aria-label={i18nT('components.folderConfigModal.default_agent')}
              // Bind the orphan notice to the control so a screen reader reaches
              // the reason WITH the field, not as text that merely sits near it:
              // a control whose state has a cause the user cannot hear is the
              // same defect as a disabled button that never says why. Only while
              // an orphan is selected — an ordinary selection has nothing to
              // describe, and a dangling id here would drop the description.
              aria-describedby={orphanAgent ? 'folder-config-agent-notice' : undefined}
              options={agentOptions}
              searchPlaceholder={i18nT('components.agentSelector.type_to_filter')}
              value={draft.defaultAgent}
              onChange={v => setDraft(d => ({ ...d, defaultAgent: v }))}
            />
            {orphanAgent ? (
              // The orphan is round-tripped, not blocked — Save stays enabled so
              // a rename of the folder never wipes a temporarily-uninstalled
              // agent (the round-trip guarantee this picker was built on). The
              // notice therefore explains why the SELECTED AGENT will not run and
              // names the fix. Its id is what `aria-describedby` above targets.
              <span
                id="folder-config-agent-notice"
                data-testid="folder-config-agent-notice"
                className="text-[11px] text-warn"
              >
                {i18nT('components.folderConfigModal.agent_not_installed_notice')}
              </span>
            ) : (
              // With a default crew set, the folder's agent applies only to
              // chats started on Local: a crew applies its own default agent,
              // because this machine's agent names its own roster.
              <span className="text-[11px] text-muted-strong" data-testid="folder-config-agent-hint">
                {i18nT(crewChoices && draft.defaultCrew ? 'components.folderConfigModal.default_agent_hint_with_crew' : 'components.folderConfigModal.default_agent_hint')}
              </span>
            )}
            {rosterFailed && (
              <span className="flex items-center gap-1.5 flex-wrap">
                {/* No hand-off: the same unsaved folder form (see the save
                    notice above) — a read failure, but it sits inside it. */}
                <ErrorNotice
                  variant="inline"
                  className="text-[11px]"
                  message={i18nT('components.agentSelector.roster_load_failed')}
                  testId="folder-config-agents-error"
                />
                <button
                  type="button"
                  data-testid="folder-config-agents-retry"
                  onClick={() => { setRosterFailedDir(''); setRosterTick(t => t + 1) }}
                  className="text-[11px] underline underline-offset-2 text-danger hover:opacity-80 bg-transparent border-none p-0 cursor-pointer"
                >
                  {i18nT('components.agentSelector.retry')}
                </button>
              </span>
            )}
          </div>
          <div className="flex flex-col gap-1.5">
            <span className="flex items-center gap-1.5 text-[11.5px] font-semibold text-muted">
              <MessageSquareText size={12} className="shrink-0" /> {i18nT('components.folderConfigModal.default_prompt')}
            </span>
            <textarea
              data-testid="folder-config-default-prompt"
              aria-label={i18nT('components.folderConfigModal.default_prompt')}
              aria-describedby="folder-config-default-prompt-hint"
              rows={3}
              value={draft.defaultPrompt}
              onChange={e => setDraft(d => ({ ...d, defaultPrompt: e.target.value }))}
              className="bg-bg-elevated border border-border rounded-md px-3 py-2 text-text text-sm font-body outline-hidden resize-y transition-colors focus-ring"
            />
            <span id="folder-config-default-prompt-hint" className="text-[11px] text-muted-strong">{i18nT('components.folderConfigModal.default_prompt_hint')}</span>
          </div>
          <div className="flex flex-col gap-1.5">
            <span className="flex items-center gap-1.5 text-[11.5px] font-semibold text-muted">
              <Timer size={12} className="shrink-0" /> {i18nT('components.folderConfigModal.chat_expiry')}
            </span>
            <Input
              type="number"
              inputMode="numeric"
              min={1}
              max={MAX_CHAT_EXPIRY_HOURS}
              step={1}
              className="w-32"
              data-testid="folder-config-chat-expiry"
              aria-label={i18nT('components.folderConfigModal.chat_expiry')}
              aria-describedby="folder-config-chat-expiry-hint"
              aria-invalid={expiryInvalid || undefined}
              placeholder={inheritedExpiry}
              value={draft.chatExpiryHours}
              onChange={e => setDraft(d => ({ ...d, chatExpiryHours: e.target.value }))}
            />
            <span id="folder-config-chat-expiry-hint" className={`text-[11px] ${expiryInvalid ? 'text-danger' : 'text-muted-strong'}`}>{i18nT('components.folderConfigModal.chat_expiry_hint')}</span>
          </div>

          {/* Default crew: only while the Remote crew sessions preview is on
           *  (`crewChoices` is withheld otherwise). Same SearchableSelect and
           *  aria-label-as-heading contract as the agent picker above. */}
          {crewChoices && (
            <div className="flex flex-col gap-1.5">
              <span className="flex items-center gap-1.5 text-[11.5px] font-semibold text-muted">
                <Server size={12} className="shrink-0" /> {i18nT('components.folderConfigModal.default_crew')}
              </span>
              <SearchableSelect
                aria-label={i18nT('components.folderConfigModal.default_crew')}
                aria-describedby={crewNotReady ? 'folder-config-crew-hint' : undefined}
                options={crewOptions}
                searchPlaceholder={i18nT('components.agentSelector.type_to_filter')}
                value={draft.defaultCrew}
                onChange={v => setDraft(d => ({ ...d, defaultCrew: v }))}
              />
              {/* The selected option already names the crew's state; the line
               *  only says what New chat will do about it, before saving. */}
              {crewNotReady && (
                <span id="folder-config-crew-hint" data-testid="folder-config-crew-hint" className="text-[11px] text-warn">
                  {i18nT(orphanCrew
                    ? 'components.folderConfigModal.default_crew_not_registered_notice'
                    : 'components.folderConfigModal.default_crew_offline_notice')}
                </span>
              )}
            </div>
          )}
          {(destinationOptions || destinationCrewsFailed) && (
            <div className="flex flex-col gap-1.5">
              <span className="flex items-center gap-1.5 text-[11.5px] font-semibold text-muted">
                <Send size={12} className="shrink-0" /> {i18nT('components.folderConfigModal.default_destination_crew')}
              </span>
              {/* A failed refresh keeps the cached list usable: the picker stays,
                  and the error line takes the hint's place so the person still
                  learns the list may be out of date. */}
              {destinationOptions && (
                <SearchableSelect
                  aria-label={i18nT('components.folderConfigModal.default_destination_crew')}
                  options={destinationOptions}
                  value={draft.defaultDestinationCrew}
                  onChange={v => setDraft(d => ({ ...d, defaultDestinationCrew: v }))}
                />
              )}
              {destinationCrewsFailed ? (
                <span className="flex items-center gap-1.5 flex-wrap">
                  {/* No hand-off: the same unsaved folder form (see the save
                      notice above) — a read failure, but it sits inside it. */}
                  <ErrorNotice
                    variant="inline"
                    className="text-[11px]"
                    message={i18nT('components.folderConfigModal.default_destination_load_failed')}
                    testId="folder-config-destination-error"
                  />
                  {onRetryDestinationCrews && (
                    <button
                      type="button"
                      data-testid="folder-config-destination-retry"
                      onClick={onRetryDestinationCrews}
                      className="text-[11px] underline underline-offset-2 text-danger hover:opacity-80 bg-transparent border-none p-0 cursor-pointer"
                    >
                      {i18nT('components.folderConfigModal.default_destination_retry')}
                    </button>
                  )}
                </span>
              ) : (
                <span className="text-[11px] text-muted-strong">{i18nT('components.folderConfigModal.default_destination_crew_hint')}</span>
              )}
            </div>
          )}
        </div>
      </Modal>

      {/* Portals at z-[9999], above the modal's z-[101], and anchors to the
       *  Browse button. Reused rather than reimplemented so folder-directory
       *  picking stays identical to every other project-directory picker. */}
      {pickerOpen && (
        <ProjectPicker
          open={true}
          onOpenChange={o => { if (!o) setPickerOpen(false) }}
          anchorRef={pickerTarget === 'steering' ? steeringBrowseRef : browseRef}
          startPath={draft.projectDir}
          onSelect={path => {
            setDraft(d => pickerTarget === 'steering'
              // Append to the ordered list, ignoring a path already present so a
              // double-pick cannot duplicate a row.
              ? (d.steeringDirs.includes(path) ? d : { ...d, steeringDirs: [...d.steeringDirs, path] })
              : { ...d, projectDir: path })
            setPickerOpen(false)
          }}
        />
      )}
    </>
  )
}

