import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { FileCode2, MessageSquare, UserPlus, Copy, Trash2, Lock, Plus, X, MoreHorizontal, ToggleLeft, ToggleRight, Star } from 'lucide-react'
import { useAppDispatch } from '../../store'
import { createSlot } from '../../store/chatSlice'
import { api, ApiError } from '../../api/client'
import { defaultAgentQuery, type DefaultAgentReadout } from '../../api/defaultAgentQuery'
import { Btn, Badge, SearchInput, EmptyState, PanelSectionHeader } from '../../components/ui'
import Modal from '../../components/Modal'
import { DropdownMenu, DropdownMenuTrigger, DropdownMenuContent, DropdownMenuItem } from '../../components/ui/dropdown-menu'
import ErrorNotice from '../../components/ErrorNotice'
import ListDetailBack from '../../components/ListDetailBack'
import SimpleSelect from '../../components/SimpleSelect'
import AgentSkillsEditor from '../../components/AgentSkillsEditor'
import { useSidePanelLeaveGuard } from '../../components/SidePanelLayout'
import { useConfirm } from '../../components/ConfirmDialog'
import { useGuardedLeave } from '../../components/NavigationLeaveGuard'
import { useListDetailView } from '../../hooks/useListDetailView'
import { useMenuOpensDialog } from '../../hooks/useMenuOpensDialog'
import { useAvailableModels } from '../../hooks/useAvailableModels'
import { useScrollEdgesY } from '../../hooks/useScrollEdges'
import { MORE_BELOW_MASK } from '../../components/ModelEffortDropdown'
import { parseErrorCode, parseErrorField } from '../../utils/errorReport'
import { errMessage } from '../../utils/thunkError'
import { templateSourceKind } from '../../lib/templateSource'
import { queryReadFailed } from '../../utils/queryReadFailed'
import { i18nT } from '../../i18n/t'
import UnlistedSpecFiles, { type UnlistedSpec } from './UnlistedSpecFiles'
import EnrollAsBotDialog from './EnrollAsBotDialog'
import { TEMPLATE_PARAM } from './agentTemplateLink'

/** One row of `GET /api/agents/templates`: the discovery record plus the two
 *  facts a management page needs — whether it may be edited here, and what
 *  still points at it. */
export interface TemplateRow {
  name: string
  filename: string
  description: string
  model: string
  skills: string[]
  mcp_servers: string[]
  source: string
  package: string
  scope: string
  kirocrew_owned: boolean
  forked_from: string
  private_to: string
  read_only: 'package' | 'runtime' | 'markdown' | 'private_copy' | null
  /** Whether the default-template picker may offer this row: not a crewmate's
   *  private copy, not a background-only runtime spec, not an app's agent.
   *  Independent of `read_only` -- a package template cannot be edited here
   *  but every session start can reach it. */
  default_eligible: boolean
  used_by: TemplateReference[]
}

export interface TemplateReference {
  kind: 'crew' | 'default' | 'schedule' | 'folder' | 'webhook' | 'private_copy'
  id: string
  label: string
}

/** `GET /api/agents/detail/{name}`: the spec passed through, computed skill
 *  views over `resources`, and whether the saved spec's KAS projection lists tools. */
interface TemplateDetail {
  name?: string
  description?: string
  model?: string
  prompt?: string
  tools?: unknown
  allowedTools?: unknown
  resources?: unknown
  mcpServers?: unknown
  skills?: string[]
  unmanaged_skills?: string[]
  session_lists_tools?: boolean
}

/** The editable definition. `allowed` mirrors `allowedTools`: the tools the
 *  agent may call without asking. */
interface Draft {
  description: string
  model: string
  prompt: string
  tools: string[]
  allowed: string[]
}

// The pane sits flat under the search row (no card, no title row, no glossary),
// so the height budget is the shell's header + tab strip + that one toolbar row.
const PANE_SHELL_CLASS = 'flex gap-3 -mx-2 md:mx-0 h-[calc(100vh-212px)] supports-[height:100svh]:h-[calc(100svh-212px)] min-h-[420px]'

const strList = (v: unknown): string[] => Array.isArray(v) ? v.filter((x): x is string => typeof x === 'string') : []

/** `tools` as an editable list. `"*"` as the whole value means every tool, the
 *  same as `["*"]` (agent-spec-fields.md), so it is read as that list: the editor
 *  shows it, and an edit to the list keeps it instead of dropping it. */
const toolList = (v: unknown): string[] => v === '*' ? ['*'] : strList(v)

/** Whether a tool list names any tool, read as the backend's `spec_lists_tools`
 *  reads it, so this page and the chat's no-tools notice agree. */
const listsTools = (tools: readonly string[]) => tools.some(t => t !== '')

const draftFrom = (d: TemplateDetail): Draft => ({
  description: typeof d.description === 'string' ? d.description : '',
  model: typeof d.model === 'string' ? d.model : '',
  prompt: typeof d.prompt === 'string' ? d.prompt : '',
  tools: toolList(d.tools),
  allowed: strList(d.allowedTools),
})

const sameList = (a: string[], b: string[]) => a.length === b.length && a.every((x, i) => x === b[i])
const sameDraft = (a: Draft, b: Draft) =>
  a.description === b.description && a.model === b.model && a.prompt === b.prompt
  && sameList(a.tools, b.tools) && sameList(a.allowed, b.allowed)

/** The PATCH body for a save: only the keys the draft changed against its
 *  baseline. Every key the server receives is a statement -- a non-empty
 *  `model` is read as an explicit pin and flips a managed template's
 *  `model_managed` off -- so resending an unchanged value is not a no-op.
 *  Tools and their auto-approval marks travel together, since one is validated
 *  against the other. */
const changedKeys = (d: Draft, base: Draft): Record<string, unknown> => {
  const body: Record<string, unknown> = {}
  if (d.description !== base.description) body.description = d.description
  if (d.prompt !== base.prompt) body.prompt = d.prompt
  if (d.model !== base.model) body.model = d.model
  if (!sameList(d.tools, base.tools) || !sameList(d.allowed, base.allowed)) {
    body.tools = d.tools
    body.allowedTools = d.allowed
  }
  return body
}

/** A template group in the list. `custom` is what the user owns and can edit
 *  here; the other three each say why a row is read-only. */
type GroupKey = 'custom' | 'private' | 'package' | 'builtin'
const GROUP_ORDER: GroupKey[] = ['custom', 'private', 'package', 'builtin']
// Long enough to be read after the select closes, short enough that a stale
// "Saved" never sits beside a later, unrelated state of the bar.
const DEFAULT_TEMPLATE_SAVED_MS = 2500

const readOnlyHint = (reason: TemplateRow['read_only']): string => {
  switch (reason) {
    case 'package': return i18nT('pages.overview.agentTemplatesTab.read_only_package')
    case 'runtime': return i18nT('pages.overview.agentTemplatesTab.read_only_runtime')
    case 'markdown': return i18nT('pages.overview.agentTemplatesTab.read_only_markdown')
    case 'private_copy': return i18nT('pages.overview.agentTemplatesTab.read_only_private_copy')
    default: return ''
  }
}

const referenceKindLabel = (kind: TemplateReference['kind']): string => {
  switch (kind) {
    case 'crew': return i18nT('pages.overview.agentTemplatesTab.ref_crewmate')
    case 'default': return i18nT('pages.overview.agentTemplatesTab.ref_default')
    case 'schedule': return i18nT('pages.overview.agentTemplatesTab.ref_schedule')
    case 'folder': return i18nT('pages.overview.agentTemplatesTab.ref_folder')
    case 'webhook': return i18nT('pages.overview.agentTemplatesTab.ref_webhook')
    case 'private_copy': return i18nT('pages.overview.agentTemplatesTab.ref_private_copy')
  }
}

/** The `references` list of a `409 template_referenced` body. `ApiError.body`
 *  is the raw response text, so the structured field is read out of it here. */
const referencesIn = (body: string): TemplateReference[] => {
  try {
    const parsed = JSON.parse(body) as { references?: unknown }
    return Array.isArray(parsed.references)
      ? parsed.references.filter((r): r is TemplateReference => !!r && typeof r === 'object' && typeof (r as TemplateReference).kind === 'string')
      : []
  } catch {
    return []
  }
}

/** What a `409 name_taken` names when no row is labelled with the refused
 *  name: a file the list does not show (its `unlisted` entry), or a listed
 *  file whose row carries the name the file declares (`listed`). */
const nameHolderIn = (body: string): { file: string; row: string } => {
  try {
    const parsed = JSON.parse(body) as { unlisted?: { filename?: unknown }; listed?: { filename?: unknown; name?: unknown } }
    if (typeof parsed.unlisted?.filename === 'string') return { file: parsed.unlisted.filename, row: '' }
    if (typeof parsed.listed?.filename === 'string' && typeof parsed.listed.name === 'string') {
      return { file: parsed.listed.filename, row: parsed.listed.name }
    }
  } catch {
    // Not JSON: the plain refusal.
  }
  return { file: '', row: '' }
}

/** Full literal keys, so extractors and the dead-key gate can see every one. */
const READ_ONLY_LEAD_KEY = {
  package: 'pages.overview.agentTemplatesTab.read_only_lead_package',
  runtime: 'pages.overview.agentTemplatesTab.read_only_lead_runtime',
  markdown: 'pages.overview.agentTemplatesTab.read_only_lead_markdown',
  private_copy: 'pages.overview.agentTemplatesTab.read_only_lead_private_copy',
} as const

/** kiro-cli's built-in tool names, offered as completions in the Add tool input. */
const NATIVE_TOOL_NAMES = ['fs_read', 'fs_write', 'execute_bash', 'use_aws', 'grep', 'glob', 'web_fetch', 'web_search', 'knowledge', 'thinking'] as const

/**
 * Kiro Crew's background-subagent tools, offered as completions too. Adding one
 * grants it and the save declares the server, so a custom agent gets the same
 * session-attached spawn (task box, Stop, explicit `agent` / `crew`) as the
 * built-in agent without a hand-edited spec.
 */
const CREW_CORE_SERVER = 'kirocrew-core'
const CREW_SPAWN_TOOL_NAMES = ['spawn_run', 'spawn_list', 'spawn_status', 'spawn_steer', 'spawn_continue', 'spawn_release'] as const
const CREW_CORE_REF = `@${CREW_CORE_SERVER}`
const CREW_SPAWN_TOOL_REFS: readonly string[] = CREW_SPAWN_TOOL_NAMES.map(name => `${CREW_CORE_REF}/${name}`)
/** The family as one label, the tooltip of the one-click button that adds it. */
const CREW_SPAWN_FAMILY_LABEL = `${CREW_CORE_REF}/spawn_*`

/**
 * The spawn refs a template's tools still lack, or none when it already gets
 * the whole family: `@kirocrew-core` grants it, and so does `*` once the spec
 * declares the server (`*` grants every DECLARED server and declares none).
 * `*` with the server undeclared mounts nothing, so the family is offered
 * there too; the save then declares the server for the explicit refs.
 */
const missingSpawnRefs = (tools: readonly string[], coreDeclared: boolean): string[] => {
  if (tools.includes(CREW_CORE_REF) || (tools.includes('*') && coreDeclared)) return []
  return CREW_SPAWN_TOOL_REFS.filter(ref => !tools.includes(ref))
}

const referenceHref = (ref: TemplateReference): string | null => {
  switch (ref.kind) {
    case 'crew': return `/members?member=${encodeURIComponent(ref.id)}`
    case 'schedule': return '/schedule'
    case 'folder': return '/chat'
    case 'webhook': return '/webhooks'
    // Changed in the bar above this very list, so there is nowhere to drill.
    case 'default': return null
    // `label` is the crew the copy belongs to; its Template pane is where a
    // private copy is edited, reset or published.
    case 'private_copy': return ref.label ? `/members?member=${encodeURIComponent(ref.label)}` : null
    default: return null
  }
}

function ChipList({ items, onRemove, onToggle, marked, addLabel, addPlaceholder, suggestions, onAdd, readOnly }: {
  items: string[]
  /** Tools marked ✓ — auto-approved. Only the tools section passes this. */
  marked?: Set<string>
  onToggle?: (item: string) => void
  onRemove?: (item: string) => void
  addLabel?: string
  /** An example value for the open input; the label alone says what, not how. */
  addPlaceholder?: string
  /** Names the open input offers as a datalist; free text stays allowed. */
  suggestions?: string[]
  onAdd?: (item: string) => void
  readOnly?: boolean
}) {
  const [adding, setAdding] = useState(false)
  const [value, setValue] = useState('')
  const commit = () => {
    const v = value.trim()
    if (v && onAdd) onAdd(v)
    setValue(''); setAdding(false)
  }
  return (
    <div className="flex flex-wrap gap-1.5">
      {items.map(item => {
        const isMarked = marked?.has(item)
        const stateLabel = isMarked ? i18nT('pages.overview.agentTemplatesTab.tool_state_auto')
          : item === '*' ? i18nT('pages.overview.agentTemplatesTab.tool_state_wildcard')
          : i18nT('pages.overview.agentTemplatesTab.tool_state_asks')
        // Two separate affordances, legible without the caption: the tool's name,
        // a worded state tag that IS the toggle, and a remove control set apart
        // by a divider so neither click can be mistaken for the other.
        return (
          <span key={item} className={`inline-flex items-center gap-1.5 pl-2 pr-1 py-1 rounded-md border text-[11.5px] font-mono bg-bg-elevated ${isMarked ? 'border-accent/40' : 'border-border-strong'}`}>
            <span className="text-text">{item}</span>
            {marked && (onToggle && !readOnly ? (
              <button
                type="button"
                className={`inline-flex items-center gap-1 px-1.5 py-0.5 rounded border font-body text-[10.5px] cursor-pointer shadow-sm transition-all active:scale-[0.97] active:duration-75 ${isMarked ? 'bg-accent-subtle text-accent border-accent/40 hover:border-accent hover:bg-bg-hover' : 'bg-bg text-text border-border-strong hover:border-accent/40 hover:bg-bg-hover'}`}
                title={isMarked ? i18nT('pages.overview.agentTemplatesTab.tool_auto_approved') : item === '*' ? stateLabel : i18nT('pages.overview.agentTemplatesTab.tool_asks_first')}
                aria-label={`${item}: ${stateLabel}`}
                aria-pressed={!!isMarked}
                onClick={() => onToggle(item)}
              >
                {/* A switch glyph makes the tag read as a control before hover. */}
                {isMarked ? <ToggleRight className="lucide-inline" aria-hidden /> : <ToggleLeft className="lucide-inline" aria-hidden />}
                {stateLabel}
              </button>
            ) : (
              <span className={`px-1.5 py-0.5 rounded font-body text-[10.5px] ${isMarked ? 'bg-accent-subtle text-accent' : 'bg-bg-hover text-muted'}`}>{stateLabel}</span>
            ))}
            {onRemove && !readOnly && (
              <button type="button" className="ml-0.5 pl-1.5 border-l border-border text-muted/70 hover:text-danger focus-visible:text-danger" aria-label={i18nT('pages.overview.agentTemplatesTab.remove_item', { item })} title={i18nT('pages.overview.agentTemplatesTab.remove_item_hint')} onClick={() => onRemove(item)}>
                <X className="lucide-inline" aria-hidden />
              </button>
            )}
          </span>
        )
      })}
      {onAdd && !readOnly && (adding ? (
        <label className="inline-flex items-center gap-1.5 text-[11.5px] text-muted">
          {/* The button's words stay visible while it is an input, so the two
              states read as one control rather than two. */}
          <Plus className="lucide-inline" aria-hidden />{addLabel}
          <input
            autoFocus
            className="px-2 py-1 rounded-md border border-border bg-bg text-[11.5px] font-mono text-text w-72"
            value={value}
            list={suggestions ? 'tpl-tool-suggestions' : undefined}
            placeholder={addPlaceholder ?? addLabel}
            aria-label={addLabel}
            onChange={e => setValue(e.target.value)}
            onBlur={commit}
            onKeyDown={e => { if (e.key === 'Enter') { e.preventDefault(); commit() } if (e.key === 'Escape') { setValue(''); setAdding(false) } }}
          />
        </label>
      ) : (
        <button type="button" className="inline-flex items-center gap-1 px-2 py-1 rounded-md border border-dashed border-border-strong text-[11.5px] text-muted hover:text-text hover:border-border-strong" onClick={() => setAdding(true)}>
          <Plus className="lucide-inline" aria-hidden />{addLabel}
        </button>
      ))}
      {suggestions && (
        <datalist id="tpl-tool-suggestions">
          {suggestions.map(name => <option key={name} value={name}>{name}</option>)}
        </datalist>
      )}
      {items.length === 0 && (readOnly || !onAdd) && (
        <span className="text-[12px] text-muted italic">{i18nT('pages.overview.agentTemplatesTab.none')}</span>
      )}
    </div>
  )
}

function Section({ title, hint, children }: { title: string; hint?: React.ReactNode; children: React.ReactNode }) {
  return (
    <section className="mt-5">
      <h3 className="flex items-center gap-2 mb-2 text-[11px] font-semibold tracking-wider uppercase text-muted">
        {title}
        {hint && <span className="font-normal tracking-normal normal-case text-muted-strong">{hint}</span>}
      </h3>
      {children}
    </section>
  )
}

export default function AgentTemplatesTab() {
  const queryClient = useQueryClient()
  const dispatch = useAppDispatch()
  const navigate = useNavigate()
  const { isMobile, showList, showDetail, openDetail, closeDetail } = useListDetailView()
  const availableModels = useAvailableModels()
  const models = useMemo(() => (availableModels || []).map(m => m.name).filter(Boolean), [availableModels])

  const [filter, setFilter] = useState('')
  const [selectedName, setSelectedName] = useState<string | null>(null)
  // The live selection, for the delete's completion: it lands after an await,
  // by which point the user may have opened another template.
  const selectedNameRef = useRef(selectedName)
  useEffect(() => { selectedNameRef.current = selectedName }, [selectedName])
  const [draft, setDraft] = useState<Draft | null>(null)
  const [baseline, setBaseline] = useState<Draft | null>(null)
  const [notice, setNotice] = useState<{ kind: 'ok' | 'err'; text: string } | null>(null)
  const [creating, setCreating] = useState(false)
  const [createForm, setCreateForm] = useState<{ name: string; description: string; from: string }>({ name: '', description: '', from: '' })
  // Opened from a Duplicate affordance the dialog IS the duplicate flow; the
  // blank/duplicate choice is shown only when it was opened as New template.
  const [createViaDuplicate, setCreateViaDuplicate] = useState(false)
  const [blocked, setBlocked] = useState<{ name: string; references: TemplateReference[] } | null>(null)

  const { data, isLoading, error, refetch } = useQuery<{ templates: TemplateRow[]; unlisted?: UnlistedSpec[]; agents_folder?: string }>({
    queryKey: ['agent-templates'],
    queryFn: () => api.agentTemplates(),
    // Templates are files another window, a package install or an editor can
    // change underneath us; nothing pushes an invalidation for those.
    staleTime: 0,
  })
  const rows = useMemo(() => data?.templates ?? [], [data])
  // Files the list cannot show that still take their names: without them a
  // refused create has nothing on the tab to open, rename or delete.
  const unlisted = useMemo(() => data?.unlisted ?? [], [data])
  // Named by the server: KIRO_HOME and a pod gateway move it from ~/.kiro/agents.
  const agentsFolder = data?.agents_folder ?? ''
  const selected = useMemo(() => rows.find(r => r.name === selectedName) ?? null, [rows, selectedName])

  const detailQuery = useQuery<TemplateDetail>({
    queryKey: ['agent-templates', 'detail', selectedName],
    queryFn: () => api.agentDetail(selectedName!),
    enabled: !!selectedName,
    staleTime: 0,
  })
  const dirty = !!draft && !!baseline && !sameDraft(draft, baseline)
  // Seed the editor from THIS template's own detail response, never from the
  // previous one: the header already names the new template while the fetch
  // is in flight, and a draft seeded from the old body would save A's prompt
  // under B's name. Never over a dirty draft either: the skills editor saves
  // on its own and invalidates the detail query, and a refetch that reseeded
  // would silently drop the prompt the user is still typing. A row switch
  // clears the draft first, so a clean editor is the only one reseeded.
  useEffect(() => {
    if (dirty || !detailQuery.data || detailQuery.isFetching) return
    const d = draftFrom(detailQuery.data)
    setDraft(d); setBaseline(d)
  }, [detailQuery.data, detailQuery.isFetching, dirty])
  const editable = !!selected && selected.read_only === null
  // Every discard and delete asks in this in-app dialog, never the browser's
  // native one: on the Windows desktop app a native dialog can leave the window
  // ignoring the keyboard after it closes.
  const { confirm, confirmDialog } = useConfirm()
  // A More-actions item that opens a dialog opens it after the menu has
  // closed, so the closing menu does not pull focus back out of it. Focus goes
  // to the menu's trigger first: a dialog hands focus back on close to what
  // held it when it opened, so the person lands on the trigger again.
  const menuLayer = useMenuOpensDialog()
  const openFromMenu = (open: () => void) => menuLayer.openLayer(() => { menuLayer.returnFocus(); open() })
  const askDiscard = useCallback(() => confirm({
    title: i18nT('pages.overview.agentTemplatesTab.discard_unsaved_changes'),
    confirmLabel: i18nT('pages.overview.agentTemplatesTab.discard'),
  }), [confirm])
  /** Run `discard` at once when the draft is clean; otherwise only after the
   *  person confirms. */
  const discardIfDirty = (discard: () => void) => {
    if (!dirty) { discard(); return }
    void askDiscard().then(ok => { if (ok) discard() })
  }
  // The rail click belongs to the shell; it consults this guard before
  // unmounting the pane and taking an unsaved draft with it. The shell needs a
  // synchronous answer, so a dirty draft refuses the leave and asks. Discard
  // puts the saved draft back and finishes the leave when the layout can
  // replay it; otherwise the person repeats it.
  useSidePanelLeaveGuard(useCallback((proceed?: () => void) => {
    if (!dirty) return true
    void askDiscard().then(ok => {
      if (!ok) return
      if (baseline) setDraft(baseline)
      setSaveError(null)
      proceed?.()
    })
    return false
  }, [dirty, askDiscard, baseline]), dirty)
  // The layout's guard covers the exits the SHELL owns (rail, sidebar, Back).
  // This tab's own links -- a holder in the usage line, Open crewmate, the
  // refused-delete dialog's Open -- are in-app `navigate()` calls that unmount
  // the pane just the same, so each asks first through `useGuardedLeave`.
  const leave = useGuardedLeave()
  // A reload, a tab close or leaving the dashboard entirely never passes
  // through the shell; `beforeunload` is the platform's only hook there. Keyed
  // on dirtiness so a clean page never nags (same idiom as MembersPage).
  useEffect(() => {
    if (!dirty) return
    const warn = (e: BeforeUnloadEvent) => { e.preventDefault(); e.returnValue = '' }
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [dirty])

  const invalidate = () => queryClient.invalidateQueries({ queryKey: ['agent-templates'] })
  const writeErrorText = (e: unknown, name = ''): string => {
    const code = e instanceof ApiError ? parseErrorCode(e.body) : undefined
    // A name no row is labelled with is said with the file that holds it:
    // the "Files not shown" entry that frees it, or the row whose file it is.
    const holder = code === 'name_taken' && e instanceof ApiError ? nameHolderIn(e.body) : { file: '', row: '' }
    if (holder.row) return i18nT('pages.overview.agentTemplatesTab.err_name_taken_listed', { file: holder.file, name: holder.row })
    if (holder.file) return i18nT('pages.overview.agentTemplatesTab.err_name_taken_unlisted', { file: holder.file })
    return code === 'template_read_only'
      ? i18nT('pages.overview.agentTemplatesTab.err_read_only')
      : code === 'name_taken' || code === 'name_bound'
        ? i18nT('pages.overview.agentTemplatesTab.err_name_taken')
        : code === 'template_name_reserved_by_engine'
          // The agent engine keeps a few ids for itself; the server refuses
          // them so a template under one never silently runs as something
          // else. Its own code, so the runtime-owned stems' plain
          // `template_name_reserved` keeps its server text and is not blamed
          // on the engine. Named with the typed name so the user knows which
          // word to change.
          ? i18nT('pages.overview.agentTemplatesTab.err_name_reserved', { name })
          : code === 'invalid_template_name'
            ? i18nT('pages.overview.agentTemplatesTab.name_rule')
            : errMessage(e) || i18nT('pages.overview.agentTemplatesTab.err_generic')
  }
  const writeError = (e: unknown) => setNotice({ kind: 'err', text: writeErrorText(e) })
  // A refused save is reported IN the save bar, beside the button that was
  // pressed: the pane above scrolls, the bar does not, so a notice at the top
  // of the pane is off-screen for anyone who was editing the prompt or tools.
  const [saveError, setSaveError] = useState<string | null>(null)
  // A successful save is confirmed in the SAME place the bar stood: the bar
  // unmounts on success, and a notice at the top of the scrolling pane is
  // off-screen for whoever was editing the prompt or tools. Cleared on the
  // next edit, a row switch, or after a few seconds.
  const [saveOk, setSaveOk] = useState<string | null>(null)
  useEffect(() => {
    if (!saveOk) return
    const t = setTimeout(() => setSaveOk(null), 4000)
    return () => clearTimeout(t)
  }, [saveOk])

  const save = useMutation({
    mutationFn: ({ name, d, base }: { name: string; d: Draft; base: Draft }) => api.agentPatch(name, changedKeys(d, base)),
    onSuccess: (_r, vars) => {
      // Adopt only if this template is still the one on screen.
      if (vars.name === selectedName) setBaseline(vars.d)
      setSaveError(null)
      setSaveOk(i18nT('pages.overview.agentTemplatesTab.saved'))
      invalidate()
    },
    onError: (e) => setSaveError(writeErrorText(e)),
  })
  const create = useMutation({
    mutationFn: (f: { name: string; description: string; from: string }) =>
      api.agentTemplateCreate({ name: f.name.trim(), description: f.description.trim(), ...(f.from ? { from: f.from } : {}) }),
    onSuccess: async (r: { name: string }) => {
      setCreating(false)
      setCreateForm({ name: '', description: '', from: '' })
      setNotice(null)
      // Refetch BEFORE selecting: the auto-select effect below replaces a
      // selection the roster does not list, and the new row is not in the
      // stale roster yet.
      await invalidate()
      // Drop the previous template's draft BEFORE selecting the new row: a
      // dirty draft blocks the reseed, and Save would then write template A's
      // edits under template B's name.
      setDraft(null); setBaseline(null); setSaveError(null)
      setSelectedName(r.name)
      openDetail()
    },
    onError: (e: unknown, f) => setNotice({ kind: 'err', text: writeErrorText(e, f.name.trim()) }),
  })
  const remove = useMutation({
    mutationFn: (name: string) => api.agentTemplateDelete(name),
    onSuccess: (_r, name) => {
      // The deleted template may have been dirty: drop its draft so the
      // auto-select guard lets the list pick a row again, and leave the detail
      // pane -- on a narrow viewport it would otherwise stay open over a
      // hidden list with nothing selected and no Back control. A template
      // opened while the delete was in flight is the user's now: its draft
      // and detail pane stay.
      if (selectedNameRef.current === name) {
        setDraft(null); setBaseline(null); setSaveError(null)
        setSelectedName(null); setNotice(null); closeDetail()
      }
      invalidate()
      // One line of closure, in the slot the save bar uses; the list picks the
      // next row and this rides over its (clean) detail for a few seconds, so
      // it names what went, not the row now on screen.
      setSaveOk(i18nT('pages.overview.agentTemplatesTab.deleted', { name }))
    },
    onError: (e: unknown, name) => {
      if (e instanceof ApiError && parseErrorCode(e.body) === 'template_referenced') {
        setBlocked({ name, references: referencesIn(e.body) })
        return
      }
      writeError(e)
    },
  })
  // A delete from "Files not shown" refused as referenced opens the same
  // reference list a row's refused delete opens.
  const onUnlistedReferenced = (name: string, body: string) => setBlocked({ name, references: referencesIn(body) })
  // The custom agent "Enroll as bot" is open for. A bot can never take the
  // agent's own name, so the dialog asks for one (EnrollAsBotDialog).
  const [enrolling, setEnrolling] = useState<string | null>(null)
  const onBotCreated = () => {
    invalidate()
    // Enrolling is a crew registry write, so it has to reach the registry's
    // readers too -- the Crews tab beside this one on the same rail
    // (CapabilitiesPage), and the Crew Members roster under the same prefix
    // (api/membersQuery.ts). Nothing else will while that cache entry is
    // live: the QueryClient sets `staleTime: Infinity`, so a remount serves
    // the cached roster without refetching, and `POST /api/agents` pushes no
    // `refresh` frame (the only `push_refresh("agents")` is the MCP
    // capability install). A user who opens Capabilities on Crews, comes
    // here, enrolls and goes back is inside that entry's `gcTime`, and the
    // crewmate this tab just reported as enrolled is missing from the list.
    void queryClient.invalidateQueries({ queryKey: ['kirocrew-agents'] })
    // The same write lands in config.json, whose masked read ships the agent
    // records -- the pairing #12740 established for a member write.
    void queryClient.invalidateQueries({ queryKey: ['kirocrewConfig'] })
  }

  // The template a session runs when NOTHING names one: a plain chat, a CLI
  // chat, a warm-pool process, an agent-less schedule. A crewmate's DM thread
  // never reads it (the crewmate carries its own template). Distinct from the
  // Crewmates tab's "Default crewmate", although both are written through
  // `/api/config/default-agent`: `agent_kind: 'template'` says which one.
  // Read through the shared default-agent query (the ONE cache for that
  // route), whose `default_template` is the effective name; this consumer
  // also needs `overridden` / `override_path`, so it takes the whole readout.
  const defaultReadout = useQuery(defaultAgentQuery)
  const pickDefaultTemplate = useMutation({
    // Every row is sent by its own name, the runtime's built-in template
    // included. Never "": on this route an empty name writes the default
    // crewmate, not "follow the runtime default".
    mutationFn: (name: string) => api.setDefaultAgent(name, 'template'),
    onSuccess: (_res, name) => {
      setDefaultPickError('')
      setDefaultPickSaved(n => n + 1)
      // The write answers `{ok, default_agent}` with no `default_template`, so seed the
      // picked name before re-reading: until the refetch lands the select would
      // otherwise show the previous pick beside "Saved".
      queryClient.setQueryData<DefaultAgentReadout>(defaultAgentQuery.queryKey, prev => prev && { ...prev, default_template: name })
      void queryClient.invalidateQueries({ queryKey: defaultAgentQuery.queryKey })
      // The roster's `used_by` carries the "Default template" marker.
      invalidate()
    },
    onError: (e: unknown, pickedName: string) => {
      const code = e instanceof ApiError ? parseErrorCode(e.body) : undefined
      // A refusal means the list the pick came from is stale (the agent became
      // a private copy, or was deleted, since the roster loaded): re-read it so
      // the refused name drops out of the picker instead of being offered again.
      invalidate()
      // One sentence per refusal code, naming the agent that was picked and the
      // one new sessions still run: the select snaps back to the latter, so a
      // bare "this agent" would point at the wrong name.
      // The file to edit, named by the server when it knows it; the bare file
      // name otherwise, so the sentence still says where the pin lives.
      const path = (e instanceof ApiError ? parseErrorField(e.body, 'override_path') : undefined) || defaultReadout.data?.override_path || 'config.local.json'
      const vars = { name: pickedName, effective: effectiveDefaultTemplate, path }
      // Unmapped codes (lineage_unverifiable, config_unreadable, an invalid
      // agent type/kind, anything newer) get the generic sentence.
      setDefaultPickError(
        code === 'foreign_private_copy' ? i18nT('pages.overview.agentTemplatesTab.default_template_refused_private_copy', vars)
          : code === 'default_template_background_only' ? i18nT('pages.overview.agentTemplatesTab.default_template_refused_background_only', vars)
            : code === 'app_registered_template' ? i18nT('pages.overview.agentTemplatesTab.default_template_refused_app', vars)
              : code === 'default_template_overlaid' ? i18nT('pages.overview.agentTemplatesTab.default_template_refused_overridden', vars)
                : code === 'default_template_not_installed' || code === 'stale_binding' ? i18nT('pages.overview.agentTemplatesTab.default_template_refused_deleted', vars)
                  : i18nT('pages.overview.agentTemplatesTab.default_template_failed', vars),
      )
    },
  })
  // Reported IN the bar, beside the control that was used: the page's shared
  // notice renders inside the detail pane, which may hold no template yet.
  const [defaultPickError, setDefaultPickError] = useState('')
  // A pick writes the moment the select closes, with nothing else on screen
  // changing when it lands: a brief "Saved" beside the select says the write
  // went through. A counter, not a flag, so a second pick inside the window
  // restarts the timer instead of being cut short by the first one's.
  const [defaultPickSaved, setDefaultPickSaved] = useState(0)
  useEffect(() => {
    if (!defaultPickSaved) return
    const t = setTimeout(() => setDefaultPickSaved(0), DEFAULT_TEMPLATE_SAVED_MS)
    return () => clearTimeout(t)
  }, [defaultPickSaved])
  const defaultTemplateOptions = useMemo(() => rows.filter(r => r.default_eligible).map(r => r.name), [rows])
  // What actually starts: the route answers the effective name, unset and a
  // deleted template's fallback already resolved.
  const effectiveDefaultTemplate = defaultReadout.data?.default_template ?? ''
  // config.local.json pins the value: every pick would be refused, so the
  // picker is disabled and says why up front instead of after a failed pick.
  const defaultTemplatePinned = defaultReadout.data?.overridden === true

  const chatWith = async (row: TemplateRow) => {
    // Leaving for the chat unmounts the editor: the same dirty confirm a row
    // switch uses, instead of a disabled button whose reason hides in a title.
    if (dirty && !(await askDiscard())) return
    try {
      // The template namespace, so a same-name crewmate is not what answers.
      await dispatch(createSlot({ agent: row.name, agent_kind: 'template', startModeDefault: true })).unwrap()
      navigate('/chat')
    } catch (e) {
      setNotice({ kind: 'err', text: errMessage(e) || i18nT('pages.overview.agentTemplatesTab.err_generic') })
    }
  }

  const select = (row: TemplateRow) => {
    if (row.name === selectedName) { openDetail(); return }
    discardIfDirty(() => {
      setNotice(null); setSaveError(null); setSaveOk(null)
      setDraft(null); setBaseline(null)
      setSelectedName(row.name)
      openDetail()
    })
  }

  // The MCP server names are searched too, so typing a server's name finds
  // every agent whose spec lists it.
  const matches = useCallback((r: TemplateRow) =>
    !filter || `${r.name} ${r.description} ${r.package} ${r.source} ${r.mcp_servers.join(' ')}`.toLowerCase().includes(filter.toLowerCase()), [filter])
  const grouped = useMemo(() => {
    const g: Record<GroupKey, TemplateRow[]> = { custom: [], private: [], package: [], builtin: [] }
    for (const r of rows) if (matches(r)) g[templateSourceKind(r)].push(r)
    return g
  }, [rows, matches])
  const allFiltered = useMemo(() => GROUP_ORDER.flatMap(k => grouped[k]), [grouped])

  // A long list is cut at the pane's height, and with the scrollbar hidden
  // until scroll a mouse user saw a list that just ended. The bottom fade says
  // more rows sit below (see MORE_BELOW_MASK). A filter changes the rows, not
  // the scroller's own box, so no observer on the scroller sees it.
  const [attachList, listEdges, remeasureList] = useScrollEdgesY<HTMLDivElement>()
  useEffect(() => { remeasureList() }, [allFiltered, remeasureList])

  // Keep a desktop detail pane populated; never yank a dirty editor.
  useEffect(() => {
    if (dirty) return
    if (allFiltered.length === 0) return
    if (!selectedName || !rows.some(r => r.name === selectedName)) setSelectedName(allFiltered[0].name)
  }, [allFiltered, rows, selectedName, dirty])

  // A link that names one agent (`agentTemplateHref`, e.g. a chat's no-tools
  // notice) opens that agent's page, once per link. Declared after the default
  // selection above so it wins on the render both run in; never over a dirty
  // editor, like every other selection change here.
  const [searchParams] = useSearchParams()
  const linkedName = searchParams.get(TEMPLATE_PARAM)
  const openedLink = useRef<string | null>(null)
  useEffect(() => {
    if (!linkedName || openedLink.current === linkedName || dirty) return
    if (!rows.some(r => r.name === linkedName)) return
    openedLink.current = linkedName
    setDraft(null); setBaseline(null)
    setSelectedName(linkedName)
    openDetail()
  }, [linkedName, rows, dirty, openDetail])

  const groupLabel = (k: GroupKey) => {
    switch (k) {
      case 'custom': return i18nT('pages.overview.agentTemplatesTab.group_mine')
      case 'private': return i18nT('pages.overview.agentTemplatesTab.group_private_copies')
      case 'package': return i18nT('pages.overview.agentTemplatesTab.group_packages')
      case 'builtin': return i18nT('pages.overview.agentTemplatesTab.group_builtin')
    }
  }

  const renderRow = (r: TemplateRow) => {
    const isSel = r.name === selectedName
    const crews = r.used_by.filter(u => u.kind === 'crew').length
    const copies = r.used_by.filter(u => u.kind === 'private_copy').length
    return (
      <div
        key={r.filename}
        role="option"
        aria-selected={isSel}
        tabIndex={0}
        onClick={() => select(r)}
        onKeyDown={e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); select(r) } }}
        className={`flex flex-col gap-0.5 px-3 py-2 rounded-md cursor-pointer mb-1 transition-colors ${isSel ? 'list-selected bg-accent-subtle' : 'hover:bg-bg-hover'}`}
      >
        <div className="flex items-center gap-1.5 min-w-0">
          <span className={`text-[13px] font-semibold font-mono truncate flex-1 ${isSel ? 'text-accent' : 'text-text'}`}>{r.name}</span>
          {r.read_only && <span className="inline-flex shrink-0" title={readOnlyHint(r.read_only)}><Lock className="lucide-inline text-muted" aria-label={readOnlyHint(r.read_only)} /></span>}
        </div>
        {/* An override row is described in this tab's own word, not the
            fork-written "private copy" sentence, so one object has one name. */}
        {r.private_to
          ? <span className="text-[11px] text-muted truncate">{i18nT('pages.overview.agentTemplatesTab.override_line', { crew: r.private_to, template: r.forked_from })}</span>
          : r.description && <span className="text-[11px] text-muted truncate">{r.description}</span>}
        <div className="flex flex-wrap gap-1 mt-0.5">
          <Badge variant="muted" title={r.model ? i18nT('pages.overview.agentTemplatesTab.model') : i18nT('pages.overview.agentTemplatesTab.model_auto_title')}><span className="font-mono">{i18nT('pages.overview.agentTemplatesTab.model_badge', { model: r.model || 'auto' })}</span></Badge>
          {/* Muted like its siblings: a colored pill worded like the usage line's
              link reads as a second control. */}
          {crews > 0 && <Badge variant="muted">{i18nT('pages.overview.agentTemplatesTab.crewmates_count', { count: crews })}</Badge>}
          {/* A normal state, not a caution: same muted pill as the model. */}
          {copies > 0 && <Badge variant="muted">{i18nT('pages.overview.agentTemplatesTab.private_copies_count', { count: copies })}</Badge>}
          {/* Inert provenance, so plain text rather than a pill that reads as clickable. */}
          {r.package && <span className="text-[11px] text-muted" title={i18nT('pages.overview.agentTemplatesTab.installed_by_package', { name: r.package })}>{i18nT('pages.overview.agentTemplatesTab.from_package', { name: r.package })}</span>}
        </div>
      </div>
    )
  }

  // Every holder kind the delete guard counts, so nothing is first heard of
  // when a delete is refused.
  const usedByLine = (r: TemplateRow) => {
    const crewRefs = r.used_by.filter(u => u.kind === 'crew')
    const crews = crewRefs.map(u => u.label)
    const count = (kind: TemplateReference['kind']) => r.used_by.filter(u => u.kind === kind).length
    const isDefault = r.used_by.some(u => u.kind === 'default')
    // A crewmate override IS one crewmate's version of a template: it is said
    // as that, and it cannot itself have overrides, so neither the "not
    // enrolled" line nor an overrides count belongs on it.
    const override = !!r.private_to
    // Every holder is a drill-in, the way the blocked-delete dialog's rows are:
    // a count links to the page that lists that kind, a crewmate to its pane.
    const drill = (ref: TemplateReference, text: string) => {
      const href = referenceHref(ref)
      return href
        ? <button type="button" className="text-muted underline decoration-dotted underline-offset-2 hover:text-text" onClick={() => leave(() => navigate(href), href)}>{text}</button>
        : <span>{text}</span>
    }
    const firstOf = (kind: TemplateReference['kind']) => r.used_by.find(u => u.kind === kind)!
    return (
      <p className="text-[12px] text-muted mt-3 flex flex-wrap gap-x-3 gap-y-1">
        <span>
          {override
            ? drill({ kind: 'private_copy', id: r.name, label: r.private_to }, i18nT('pages.overview.agentTemplatesTab.override_line', { crew: r.private_to, template: r.forked_from }))
            : crews.length
              ? <>
                {i18nT('pages.overview.agentTemplatesTab.crewmates_count', { count: crews.length })}{' · '}
                {crewRefs.map((u, i) => <span key={u.id}>{i > 0 && ', '}{drill(u, u.label)}</span>)}
              </>
              : i18nT('pages.overview.agentTemplatesTab.runs_as_no_crewmate')}
        </span>
        {/* Hidden while the bar reports a failed read: two readouts of one fact
            must not disagree on screen. */}
        {isDefault && !defaultReadout.error && drill(firstOf('default'), i18nT('pages.overview.agentTemplatesTab.is_default_agent'))}
        {count('schedule') > 0
          ? drill(firstOf('schedule'), i18nT('pages.overview.agentTemplatesTab.schedules_count', { count: count('schedule') }))
          : !override && <span>{i18nT('pages.overview.agentTemplatesTab.schedules_count', { count: 0 })}</span>}
        {count('folder') > 0 && drill(firstOf('folder'), i18nT('pages.overview.agentTemplatesTab.folders_count', { count: count('folder') }))}
        {count('webhook') > 0 && drill(firstOf('webhook'), i18nT('pages.overview.agentTemplatesTab.webhooks_count', { count: count('webhook') }))}
        {!override && <span>{i18nT('pages.overview.agentTemplatesTab.private_copies_count', { count: count('private_copy') })}</span>}
      </p>
    )
  }

  // Creating lands on the new template, which is a row switch: the dirty
  // guard applies here exactly as it does to a click in the list.
  const openCreate = (from = '') => {
    discardIfDirty(() => {
      setNotice(null); setCreateForm({ name: '', description: '', from }); setCreateViaDuplicate(!!from); setCreating(true)
    })
  }
  const nameProblem = (n: string) => n.trim() && !/^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$/.test(n.trim())
  const setD = (patch: Partial<Draft>) => { setSaveOk(null); setDraft(d => d ? { ...d, ...patch } : d) }

  const detailDraft = draft
  const detailReadOnly = !editable
  // A spec is a user-editable file: any of these may be missing, an object or a
  // number, and only a string is a renderable React child.
  const str = (v: unknown): string => typeof v === 'string' ? v : ''
  const mcpServers = detailQuery.data && typeof detailQuery.data.mcpServers === 'object' && detailQuery.data.mcpServers && !Array.isArray(detailQuery.data.mcpServers)
    ? Object.entries(detailQuery.data.mcpServers as Record<string, unknown>).map(([name, cfg]) => {
      const c = cfg && typeof cfg === 'object' ? cfg as Record<string, unknown> : {}
      return [name, str(c.url) || str(c.command) || str(c.type)] as const
    })
    : []
  const resources = strList(detailQuery.data?.resources).filter(u => !u.startsWith('skill://'))
  const spawnRefsToAdd = draft ? missingSpawnRefs(draft.tools, mcpServers.some(([n]) => n === CREW_CORE_SERVER)) : []
  // Offered, not enforced: kiro-cli's native tool names plus whatever this
  // template already grants (an MCP tool is `@server/tool`), so the reader
  // has valid spellings to pick from without the input refusing anything.
  const toolSuggestions = useMemo(() => Array.from(new Set([
    ...NATIVE_TOOL_NAMES,
    ...CREW_SPAWN_TOOL_REFS,
    ...(draft?.tools ?? []),
    ...(draft?.allowed ?? []),
  ])).sort(), [draft?.tools, draft?.allowed])

  return (<>
    <div className="min-w-0">
      {/* Flat in the pane like the Crewmates tab: the rail tab and the page title
          already say "Custom agents", so there is no title row to repeat it. The
          toolbar is the Skills tab's rhythm -- search left, the one primary
          action right on the same row -- and only exists once there is a list
          to search; the empty state below carries its own New button. A failed
          load renders no empty state, so the toolbar stays for it too --
          otherwise New custom agent would exist nowhere on the tab. */}
      {/* Option A of #18411: one bar above the list is both the readout and
          the control, worded as the one fact it governs ("New sessions use").
          A per-row star as the control was rejected once already -- the same
          glyph then has to mean "this is the default" and "make this the
          default"; the row badge below is a readout only. */}
      {rows.length > 0 && (
        <div className="mb-3 flex flex-wrap items-center gap-2.5 rounded-lg border border-border bg-bg-accent px-3 py-2" data-testid="default-template-bar">
          <Star className="lucide-inline text-accent" aria-hidden="true" />
          <span className="text-[13px]">{i18nT('pages.overview.agentTemplatesTab.default_template_label')}</span>
          <SimpleSelect
            options={defaultTemplateOptions}
            value={effectiveDefaultTemplate}
            /* A stored name that is no longer installed (or no longer eligible)
               would otherwise render as the first option -- a stale config
               reading as a choice. Show the name it actually holds. */
            triggerFallback={effectiveDefaultTemplate && !defaultTemplateOptions.includes(effectiveDefaultTemplate) ? effectiveDefaultTemplate : undefined}
            disabled={defaultReadout.isPending || !!defaultReadout.error || defaultTemplatePinned || pickDefaultTemplate.isPending}
            onChange={next => pickDefaultTemplate.mutate(next)}
            aria-label={i18nT('pages.overview.agentTemplatesTab.default_template_label')}
            style={{ width: 220 }}
          />
          {/* Text, not a control: the row keeps its two controls. Announced
              politely so a screen reader hears the write land too. */}
          {defaultPickSaved > 0 && !defaultPickError && (
            <span className="text-[12px] text-muted" role="status" data-testid="default-template-saved">
              {i18nT('pages.overview.agentTemplatesTab.default_template_saved')}
            </span>
          )}
          {/* No hand-off: it navigates to the chat and unmounts this tab, and the
              template editor's unsaved draft (`draft`, `dirty`) lives in local
              state -- a hand-off here would throw it away. */}
          {/* Why a row the list shows is missing from the picker. Only when it
              is true of this roster, so a plain roster carries no footnote. */}
          {defaultTemplateOptions.length < rows.length && (
            <span className="w-full text-[12px] text-muted">{i18nT('pages.overview.agentTemplatesTab.default_template_hidden_rows')}</span>
          )}
          {defaultTemplatePinned && (
            /* The fact first (why the picker is disabled, what still runs),
               the file second and smaller: the path is where to go, not what
               the reader needs to know. */
            <span className="flex w-full flex-col gap-0.5" data-testid="default-template-overridden">
              <span className="flex items-center gap-1.5 text-[12px] text-text">
                {/* The same padlock the read-only cards carry: one glyph for
                    "can't be changed here", wherever it is said. */}
                <Lock className="lucide-inline shrink-0" aria-hidden="true" />
                {i18nT('pages.overview.agentTemplatesTab.default_template_overridden_notice', { effective: effectiveDefaultTemplate })}
              </span>
              <span className="break-all text-[11px] text-muted" data-testid="default-template-overridden-file">
                {i18nT('pages.overview.agentTemplatesTab.default_template_overridden_file', {
                  path: defaultReadout.data?.override_path || 'config.local.json',
                })}
              </span>
            </span>
          )}
          <ErrorNotice
            /* A failed READ is an error too: without it the picker would sit
               enabled on an empty value, and a pick made against unknown state
               is one the user could not have judged. */
            message={defaultPickError || (defaultReadout.error ? i18nT('pages.overview.agentTemplatesTab.default_template_read_failed') : '')}
            variant="inline"
            testId="default-template-error"
            /* A refusal is a one-time report, so the reader can put it away;
               the read failure has no dismiss because the picker stays
               disabled until the read lands, and Retry is the way out. */
            onDismiss={defaultPickError ? () => setDefaultPickError('') : undefined}
          />
          {/* ErrorNotice has no action slot, so the read's retry sits beside it
              in the same row; the picker stays disabled until the read lands.
              queryReadFailed, not `.error`: a retry with nothing cached clears
              `error` and returns to pending, which would unmount this Retry --
              and the keyboard focus on it -- for the whole retry. aria-disabled,
              not native `disabled`, keeps it in the tab order while busy. */}
          {queryReadFailed(defaultReadout) && !defaultPickError && (
            <Btn busy={defaultReadout.isFetching} onClick={() => void queryClient.invalidateQueries({ queryKey: defaultAgentQuery.queryKey })}>
              {i18nT('pages.overview.agentTemplatesTab.default_template_retry')}
            </Btn>
          )}
        </div>
      )}
      {(rows.length > 0 || error) && (
        // Narrow-first: below `sm` the search and the primary action stack (a
        // 288px pane cannot hold both on one row without clipping one); from
        // `sm` up they share the row, the Skills tab's rhythm.
        <div className="mb-3 flex flex-col gap-2 sm:flex-row sm:items-center">
          <div className="relative min-w-0 max-w-[480px] flex-1">
            <SearchInput placeholder={i18nT('pages.overview.agentTemplatesTab.filter')} value={filter} onChange={e => setFilter(e.target.value)} />
          </div>
          <div className="flex items-center gap-2 sm:ml-auto">
            <Btn primary onClick={() => openCreate()}><Plus className="lucide-inline" aria-hidden /> {i18nT('pages.overview.agentTemplatesTab.new_template')}</Btn>
          </div>
        </div>
      )}
      {isLoading && <p className="text-muted italic text-sm px-3 py-4">{i18nT('pages.overview.agentTemplatesTab.loading')}</p>}
      {error && <ErrorNotice message={i18nT('pages.overview.agentTemplatesTab.load_failed')} askAgent className="mb-2" />}
      {error && <Btn className="mb-3" onClick={() => void refetch()}>{i18nT('pages.overview.agentTemplatesTab.retry')}</Btn>}
      {!isLoading && !error && rows.length === 0 ? (
        <>
          <EmptyState
            icon={<FileCode2 className="lucide-inline" />}
            title={i18nT('pages.overview.agentTemplatesTab.empty_title')}
            subtitle={i18nT('pages.overview.agentTemplatesTab.empty_subtitle')}
            action={<Btn primary onClick={() => openCreate()}>{i18nT('pages.overview.agentTemplatesTab.new_template')}</Btn>}
          />
          {/* An empty list can still hold names: a file that does not read is
              no row, yet a create of its name is refused. */}
          <UnlistedSpecFiles entries={unlisted} folder={agentsFolder} onReferenced={onUnlistedReferenced} className="mt-3 pb-2 border border-border rounded-md" />
        </>
      ) : rows.length > 0 && (
        <div className={PANE_SHELL_CLASS}>
          {showList && (
            // The rows scroll in an inner box: a mask clips everything outside
            // the masked element, so on the pane it would also fade the border.
            <div className={`${isMobile ? 'w-full' : 'w-[300px]'} shrink-0 flex flex-col border border-border rounded-md`}>
              <div ref={attachList} className={`flex-1 min-h-0 overflow-y-auto p-2 ${listEdges.bottom ? MORE_BELOW_MASK : ''}`} role="listbox" aria-label={i18nT('pages.overview.agentTemplatesTab.title')}>
                {GROUP_ORDER.map(k => grouped[k].length > 0 && (
                  <div key={k} role="group" aria-label={groupLabel(k)}>
                    <PanelSectionHeader label={groupLabel(k)} count={grouped[k].length} className="px-2 pt-2 pb-1" />
                    {k === 'private' && <p className="px-3 pb-1 text-[11px] text-muted">{i18nT('pages.overview.agentTemplatesTab.group_private_copies_hint')}</p>}
                    {grouped[k].map(renderRow)}
                  </div>
                ))}
                {allFiltered.length === 0 && <div className="text-muted/70 text-[12px] italic px-2 py-2">{i18nT('pages.overview.agentTemplatesTab.no_match', { query: filter })}</div>}
              </div>
              {/* Outside the listbox: its entries are files, not options to
                  select, and each carries its own action. Unfiltered, since
                  each is a name the user cannot create until it is freed. */}
              <UnlistedSpecFiles entries={unlisted} folder={agentsFolder} onReferenced={onUnlistedReferenced} className="shrink-0 max-h-[45%] overflow-y-auto border-t border-border p-1 pb-2" />
            </div>
          )}

          {showDetail && (
            <div className="flex-1 min-w-0 flex flex-col border border-border rounded-md bg-card overflow-hidden relative">
              {!selected ? (
                <div className="flex items-center justify-center h-full text-muted text-[13px]">{i18nT('pages.overview.agentTemplatesTab.select_one')}</div>
              ) : (
                <div className="flex flex-col h-full min-h-0">
                  {isMobile && <div className="px-4 pt-2.5 shrink-0"><ListDetailBack label={i18nT('pages.overview.agentTemplatesTab.title')} onBack={closeDetail} /></div>}
                  <div className="flex items-start justify-between gap-3 flex-wrap px-4 py-3 border-b border-border shrink-0">
                    <div className="min-w-0">
                      <div className="text-[17px] font-mono font-semibold text-text-strong truncate">{selected.name}</div>
                      <div className="text-[12px] text-muted mt-0.5">
                        {selected.read_only ? i18nT('pages.overview.agentTemplatesTab.read_only_short') : i18nT('pages.overview.agentTemplatesTab.your_template')}
                        {' · '}<code className="text-[11.5px]">{agentsFolder}/{selected.filename}</code>
                      </div>
                    </div>
                    {/* Two controls in the row: the primary action and one overflow
                        menu holding the rest. The read-only remedy (Duplicate to
                        edit) sits in the read-only banner below, next to its reason. */}
                    <div className="flex flex-col items-end gap-1 shrink-0">
                    <div className="flex flex-wrap gap-2 justify-end">
                      <Btn onClick={() => void chatWith(selected)} title={i18nT('pages.overview.agentTemplatesTab.chat_with_hint')}><MessageSquare className="lucide-inline" aria-hidden /> {i18nT('pages.overview.agentTemplatesTab.chat_with')}</Btn>
                      <DropdownMenu>
                        <DropdownMenuTrigger asChild onPointerDown={menuLayer.rememberOpener} onKeyDown={menuLayer.rememberOpener} onClick={menuLayer.rememberOpener}>
                          <Btn className="!px-1.5" aria-label={i18nT('pages.overview.agentTemplatesTab.more_actions')} title={i18nT('pages.overview.agentTemplatesTab.more_actions')}>
                            <MoreHorizontal className="lucide-inline" aria-hidden />
                          </Btn>
                        </DropdownMenuTrigger>
                        <DropdownMenuContent align="end" className="min-w-[260px] max-w-[min(360px,calc(100vw-2rem))]" onCloseAutoFocus={menuLayer.onCloseAutoFocus}>
                          {!selected.private_to && (
                            <DropdownMenuItem onSelect={() => setEnrolling(selected.name)} className="items-start">
                              <UserPlus className="lucide-inline mt-0.5 shrink-0 text-muted" aria-hidden />
                              <span className="flex flex-col gap-0.5">
                                <span>{i18nT('pages.overview.agentTemplatesTab.enroll')}</span>
                                {/* What enrolling starts, so the click is not a leap: a
                                    crewmate with its own memory, and nothing running. */}
                                <span className="text-[11.5px] text-muted whitespace-normal">
                                  {i18nT('pages.overview.agentTemplatesTab.enroll_hint')}
                                </span>
                              </span>
                            </DropdownMenuItem>
                          )}
                          <DropdownMenuItem onSelect={() => { const from = selected.name; openFromMenu(() => openCreate(from)) }}>
                            <Copy className="lucide-inline shrink-0 text-muted" aria-hidden />
                            <span>{editable ? i18nT('pages.overview.agentTemplatesTab.duplicate') : i18nT('pages.overview.agentTemplatesTab.duplicate_to_edit')}</span>
                          </DropdownMenuItem>
                          {editable && (
                            <DropdownMenuItem disabled={remove.isPending} className="text-danger focus:text-danger" onSelect={() => {
                              // The confirm says "nothing points at it any more"; when the row
                              // already shows holders that claim is false and the server would
                              // refuse anyway, so open the reference list straight away (the
                              // server's own refusal still wins if a holder landed since).
                              if (selected.used_by.length) { setBlocked({ name: selected.name, references: selected.used_by }); return }
                              // Captured before the wait: the answer can arrive after the selection moved.
                              const name = selected.name
                              openFromMenu(() => void confirm({
                                title: i18nT('pages.overview.agentTemplatesTab.delete'),
                                body: i18nT('pages.overview.agentTemplatesTab.delete_confirm', { name, folder: agentsFolder }),
                                confirmLabel: i18nT('pages.overview.agentTemplatesTab.delete'),
                              }).then(ok => { if (ok) remove.mutate(name) }))
                            }}>
                              <Trash2 className="lucide-inline shrink-0" aria-hidden />
                              <span>{i18nT('pages.overview.agentTemplatesTab.delete')}</span>
                            </DropdownMenuItem>
                          )}
                        </DropdownMenuContent>
                      </DropdownMenu>
                    </div>
                    {/* Visible, not hover-only: the one behavioural difference from a
                        crewmate's Chat button is which memory the chat runs on. */}
                    <span className="text-[11px] text-muted text-right">{i18nT('pages.overview.agentTemplatesTab.chat_with_caption')}</span>
                    </div>
                  </div>

                  <div className="flex-1 min-h-0 overflow-y-auto px-4 pb-24">
                    {usedByLine(selected)}
                    {selected.read_only ? (
                      <div className="mt-3 flex items-start gap-2 px-3 py-2 rounded-md border border-aim/35 bg-aim-subtle text-[12.5px] text-text">
                        <Lock className="lucide-inline mt-0.5 shrink-0" aria-hidden />
                        <span className="flex-1"><strong className="font-semibold">{i18nT(READ_ONLY_LEAD_KEY[selected.read_only])}</strong>{' · '}{readOnlyHint(selected.read_only)} {selected.read_only !== 'private_copy' && selected.read_only !== 'markdown' && i18nT('pages.overview.agentTemplatesTab.duplicate_hint')}</span>
                        {selected.read_only === 'private_copy' ? (
                          <Btn primary className="shrink-0" onClick={() => { const to = `/members?member=${encodeURIComponent(selected.private_to)}`; leave(() => navigate(to), to) }}><UserPlus className="lucide-inline" aria-hidden /> {i18nT('pages.overview.agentTemplatesTab.open_crewmate')}</Btn>
                        ) : (
                          <Btn primary className="shrink-0" onClick={() => openCreate(selected.name)}><Copy className="lucide-inline" aria-hidden /> {i18nT('pages.overview.agentTemplatesTab.duplicate_to_edit')}</Btn>
                        )}
                      </div>
                    ) : (
                      <div className="mt-3 px-3 py-2 rounded-md border border-border bg-bg-elevated text-[12.5px] text-text">
                        {i18nT('pages.overview.agentTemplatesTab.editing_shared_hint')}
                      </div>
                    )}
                    {/* No hand-off: the notice sits over the template draft below, which
                        a refused save leaves unsaved; leaving with the agent would drop it. */}
                    {notice && (
                      notice.kind === 'err'
                        ? <ErrorNotice message={notice.text} className="mt-3" />
                        : <p className="mt-3 text-[12.5px] text-ok" role="status">{notice.text}</p>
                    )}

                    {/* The error branch comes first: a rejected detail read leaves the
                        draft null, and a draft-gated loading branch would mask it forever. */}
                    {detailQuery.error ? (
                      <ErrorNotice message={i18nT('pages.overview.agentTemplatesTab.detail_failed')} askAgent className="mt-4" />
                    ) : detailQuery.isLoading || !detailDraft ? (
                      <p className="text-muted text-[12px] italic mt-4">{i18nT('pages.overview.agentTemplatesTab.loading')}</p>
                    ) : (<>
                      <Section title={i18nT('pages.overview.agentTemplatesTab.definition')}>
                        <div className="grid grid-cols-[140px_1fr] gap-x-3 gap-y-2 items-start">
                          <label className="text-[12.5px] text-muted pt-1.5" htmlFor="tpl-description">{i18nT('pages.overview.agentTemplatesTab.description')}</label>
                          <input id="tpl-description" aria-label={i18nT('pages.overview.agentTemplatesTab.description')} className="w-full px-2.5 py-1.5 rounded-md border border-border bg-bg-elevated text-[12.5px] text-text disabled:opacity-70" value={detailDraft.description} disabled={detailReadOnly} onChange={e => setD({ description: e.target.value })} />
                          <span className="text-[12.5px] text-muted pt-1.5">{i18nT('pages.overview.agentTemplatesTab.model')}</span>
                          <div className="max-w-[320px]">
                            <SimpleSelect
                              aria-label={i18nT('pages.overview.agentTemplatesTab.model')}
                              options={detailDraft.model && !models.includes(detailDraft.model) ? ['', detailDraft.model, ...models] : ['', ...models]}
                              clearLabel={i18nT('pages.overview.agentTemplatesTab.model_auto')}
                              value={detailDraft.model}
                              onChange={v => setD({ model: v })}
                              disabled={detailReadOnly}
                            />
                          </div>
                        </div>
                      </Section>
                      {/* No "0 characters" beside a note saying the prompt exists but is
                          supplied at run time -- the two would contradict each other. */}
                      <Section title={i18nT('pages.overview.agentTemplatesTab.prompt')} hint={detailReadOnly && !detailDraft.prompt ? undefined : i18nT('pages.overview.agentTemplatesTab.chars_count', { count: detailDraft.prompt.length })}>
                        {detailReadOnly && !detailDraft.prompt ? (
                          // An empty disabled editor reads as a failed load; say what it is.
                          <p className="text-[12px] text-muted italic px-3 py-2.5 rounded-md border border-dashed border-border">{i18nT('pages.overview.agentTemplatesTab.prompt_empty_readonly')}</p>
                        ) : detailReadOnly ? (
                          // Visibly locked, in the same dashed read-only shape as the
                          // empty case: a disabled textarea looks like a normal box.
                          <div className="relative">
                            <pre aria-label={i18nT('pages.overview.agentTemplatesTab.prompt')} className="w-full min-h-[120px] px-3 py-2.5 pr-8 rounded-md border border-dashed border-border bg-bg-elevated text-[12px] leading-relaxed font-mono text-text whitespace-pre-wrap break-words">{detailDraft.prompt}</pre>
                            <Lock className="lucide-inline absolute top-2.5 right-2.5 text-muted" aria-hidden />
                          </div>
                        ) : (
                          <textarea
                            aria-label={i18nT('pages.overview.agentTemplatesTab.prompt')}
                            className="w-full min-h-[200px] px-3 py-2.5 rounded-md border border-border bg-bg text-[12px] leading-relaxed font-mono text-text disabled:opacity-70"
                            value={detailDraft.prompt}
                            disabled={detailReadOnly}
                            spellCheck={false}
                            onChange={e => setD({ prompt: e.target.value })}
                          />
                        )}
                      </Section>
                      {/* Read-only tags are inert spans: the caption must not
                          instruct a click that does nothing. */}
                      <Section title={i18nT('pages.overview.agentTemplatesTab.tools')} hint={detailReadOnly
                        ? <><Lock className="lucide-inline" aria-hidden /> {i18nT('pages.overview.agentTemplatesTab.read_only_here')}</>
                        : i18nT('pages.overview.agentTemplatesTab.tools_hint')}>
                        <ChipList
                          items={detailDraft.tools}
                          marked={new Set(detailDraft.allowed)}
                          readOnly={detailReadOnly}
                          onToggle={t => setD({ allowed: detailDraft.allowed.includes(t) ? detailDraft.allowed.filter(x => x !== t) : [...detailDraft.allowed, t] })}
                          onRemove={t => setD({ tools: detailDraft.tools.filter(x => x !== t), allowed: detailDraft.allowed.filter(x => x !== t) })}
                          onAdd={t => { if (!detailDraft.tools.includes(t)) setD({ tools: [...detailDraft.tools, t] }) }}
                          addLabel={i18nT('pages.overview.agentTemplatesTab.add_tool')}
                          addPlaceholder={i18nT('pages.overview.agentTemplatesTab.add_tool_placeholder')}
                          suggestions={toolSuggestions}
                        />
                        {/* An agent that lists no tools cannot run commands or work with
                            files. One click allows all of them, so nobody has to know a
                            tool's name to get started. Existing auto-approvals stay unchanged.
                            Saved with the Save bar, like any edit. */}
                        {!detailReadOnly && !listsTools(detailDraft.tools) && (
                          <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5 mt-2 text-[12px]">
                            <span className="text-muted">{i18nT(detailQuery.data?.session_lists_tools && !listsTools(toolList(detailQuery.data.tools))
                              ? 'pages.overview.agentTemplatesTab.no_tools_added_servers_hint'
                              : 'pages.overview.agentTemplatesTab.no_tools_hint')}</span>
                            <Btn
                              type="button"
                              data-testid="tpl-allow-every-tool"
                              className="inline-flex items-center gap-1.5 border-dashed"
                              onClick={() => setD({ tools: ['*'] })}
                            >
                              <Plus className="lucide-inline" aria-hidden />
                              {i18nT('pages.overview.agentTemplatesTab.all_tools_add')}
                            </Btn>
                          </div>
                        )}
                        {!detailReadOnly && spawnRefsToAdd.length > 0 && (
                          <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5 mt-2 text-[12px]">
                            <span className="text-muted">{i18nT('pages.overview.agentTemplatesTab.spawn_tool_hint')}</span>
                            {/* The refs it adds are optional context, so they sit in the
                                tooltip: code-like text inside a label gives a newcomer a
                                reason not to click it. */}
                            <Btn
                              type="button"
                              className="inline-flex items-center gap-1.5 border-dashed"
                              title={CREW_SPAWN_FAMILY_LABEL}
                              onClick={() => setD({ tools: [...detailDraft.tools, ...spawnRefsToAdd] })}
                            >
                              <Plus className="lucide-inline" aria-hidden />
                              {i18nT('pages.overview.agentTemplatesTab.spawn_tool_add')}
                            </Btn>
                          </div>
                        )}
                      </Section>
                      {editable ? (
                        // The editor renders its own "Skills" heading; wrapping it in a
                        // Section would stack two.
                        <div className="mt-5">
                          <AgentSkillsEditor
                            agentName={selected.name}
                            skills={detailQuery.data?.skills ?? []}
                            unmanaged={detailQuery.data?.unmanaged_skills ?? []}
                            // Write the saved list through to the detail cache BEFORE the
                            // refetch: the editor reads `skills` from that cache, so a second
                            // toggle landing in the invalidate-to-refetch window would
                            // otherwise start from the stale list and PATCH the first edit
                            // away. Keyed by the name the save was for, not the selection.
                            onChange={(name, skills) => {
                              queryClient.setQueryData<TemplateDetail>(['agent-templates', 'detail', name], old => old ? { ...old, skills } : old)
                              void queryClient.invalidateQueries({ queryKey: ['agent-templates'] })
                            }}
                          />
                        </div>
                      ) : (
                        <Section title={i18nT('pages.overview.agentTemplatesTab.skills')}>
                          <ChipList items={detailQuery.data?.skills ?? []} readOnly />
                        </Section>
                      )}
                      <Section title={i18nT('pages.overview.agentTemplatesTab.resources')} hint={<><Lock className="lucide-inline" aria-hidden /> {i18nT('pages.overview.agentTemplatesTab.read_only_here')}</>}>
                        {/* Plain rows, like the MCP table: a chip reads as something to
                            click, and nothing here is. */}
                        {resources.length === 0
                          ? <span className="text-[12px] text-muted italic">{i18nT('pages.overview.agentTemplatesTab.none')}</span>
                          : <ul className="text-[12px] font-mono text-text space-y-0.5">{resources.map(u => <li key={u} className="truncate">{u}</li>)}</ul>}
                      </Section>
                      {/* Servers added on the MCP Servers page are merged into the built-in
                          default agent and the specs mirroring it, so a built-in row keeps
                          pointing there; any other agent gets them only through Kiro's global
                          mcp.json, and only when it loads that file. */}
                      <Section title={i18nT('pages.overview.agentTemplatesTab.mcp_servers')} hint={<><Lock className="lucide-inline" aria-hidden /> {templateSourceKind(selected) === 'builtin' ? i18nT('pages.overview.agentTemplatesTab.mcp_read_only_hint') : i18nT('pages.overview.agentTemplatesTab.mcp_reach_via_kiro_global_hint')}</>}>
                        {mcpServers.length === 0 ? (
                          <span className="text-[12px] text-muted italic">{i18nT('pages.overview.agentTemplatesTab.none')}</span>
                        ) : (
                          <table className="w-full text-[12px]">
                            <tbody>
                              {mcpServers.map(([name, where]) => (
                                <tr key={name} className="border-t border-border">
                                  <td className="py-1.5 pr-3 font-mono text-text">{name}</td>
                                  <td className="py-1.5 text-muted font-mono truncate">{where}</td>
                                </tr>
                              ))}
                            </tbody>
                          </table>
                        )}
                      </Section>
                    </>)}
                  </div>

                  {!dirty && saveOk && (
                    <p role="status" className="absolute left-4 right-4 bottom-4 px-4 py-2 rounded-lg border border-border bg-bg-elevated shadow text-[12.5px] text-ok">{saveOk}</p>
                  )}
                  {dirty && editable && (
                    <div className="absolute left-4 right-4 bottom-4 flex flex-wrap items-center gap-3 px-4 py-2.5 rounded-lg border border-border-strong bg-bg-elevated shadow-lg">
                      {/* The text column keeps a readable minimum; below that the
                          buttons wrap onto their own row rather than crushing it. */}
                      <span className="flex flex-col gap-0.5 min-w-[12rem] flex-1">
                        <span className="text-[12.5px] text-text">
                          {i18nT('pages.overview.agentTemplatesTab.unsaved_changes')}
                          {' · '}
                          {i18nT('pages.overview.agentTemplatesTab.affects_crewmates', { count: selected.used_by.filter(u => u.kind === 'crew').length })}
                        </span>
                        {/* One line says what a save reaches and what it does not:
                            new chats use it at once; running chats keep what they
                            started with. No restart control on this page to point at
                            (Apply & Restart lives on Connections, with the MCP changes). */}
                        {/* No hand-off: the refused save leaves the template draft
                            above unsaved, and leaving with the agent would drop it. */}
                        {saveError
                          ? <ErrorNotice variant="inline" message={saveError} className="text-[11.5px]" />
                          : <span className="text-[11.5px] text-muted">{i18nT('pages.overview.agentTemplatesTab.save_hint')}</span>}
                      </span>
                      {/* The bar's text can wrap; its buttons must not. */}
                      {/* Same ask as a row switch over this draft: one click must not
                          erase a long prompt edit irreversibly. */}
                      <Btn className="shrink-0 whitespace-nowrap" disabled={save.isPending} onClick={() => { void askDiscard().then(ok => { if (!ok) return; if (baseline) setDraft(baseline); setSaveError(null) }) }}>{i18nT('pages.overview.agentTemplatesTab.discard')}</Btn>
                      <Btn primary className="shrink-0 whitespace-nowrap" disabled={save.isPending} onClick={() => { if (draft && baseline) save.mutate({ name: selected.name, d: draft, base: baseline }) }}>{i18nT('pages.overview.agentTemplatesTab.save')}</Btn>
                    </div>
                  )}
                </div>
              )}
            </div>
          )}
        </div>
      )}
    </div>

    {/* Titled by entry point: the three Duplicate affordances and New custom agent
        are one flow, and the title is where that is said. */}
    <Modal open={creating} onClose={() => { if (!create.isPending) { setCreating(false); setNotice(null) } }} title={createForm.from ? i18nT('pages.overview.agentTemplatesTab.duplicate_title', { name: createForm.from }) : i18nT('pages.overview.agentTemplatesTab.new_template')} maxWidth={560} guardAccidentalDismiss footer={<>
      <Btn disabled={create.isPending} onClick={() => { setCreating(false); setNotice(null) }}>{i18nT('pages.overview.agentTemplatesTab.cancel')}</Btn>
      <Btn primary disabled={!createForm.name.trim() || !!nameProblem(createForm.name) || create.isPending} onClick={() => create.mutate(createForm)}>{i18nT('pages.overview.agentTemplatesTab.create_and_edit')}</Btn>
    </>}>
      {/* New stays offered after a failed roster read, which names no folder:
          the intro is left out then rather than naming one this install may not use. */}
      {agentsFolder && <p className="text-[12.5px] text-muted mb-3">{i18nT('pages.overview.agentTemplatesTab.new_template_intro', { folder: agentsFolder })}</p>}
      {!createViaDuplicate && <div className="grid grid-cols-2 gap-2 mb-3" role="radiogroup" aria-label={i18nT('pages.overview.agentTemplatesTab.start_from')}>
        {[{ key: '', title: i18nT('pages.overview.agentTemplatesTab.start_blank'), sub: i18nT('pages.overview.agentTemplatesTab.start_blank_sub') },
          { key: '__copy__', title: i18nT('pages.overview.agentTemplatesTab.start_copy'), sub: i18nT('pages.overview.agentTemplatesTab.start_copy_sub') }].map(opt => {
          const on = opt.key === '' ? !createForm.from : !!createForm.from
          return (
            <button key={opt.key} type="button" role="radio" aria-checked={on}
              className={`text-left p-3 rounded-md border bg-bg ${on ? 'border-accent ring-1 ring-accent' : 'border-border-strong'}`}
              onClick={() => setCreateForm(f => ({ ...f, from: opt.key === '' ? '' : (f.from || selected?.name || rows[0]?.name || '') }))}>
              <span className="block text-text-strong font-semibold text-[13px]">{opt.title}</span>
              <span className="text-muted text-[12px]">{opt.sub}</span>
            </button>
          )
        })}
      </div>}
      {createForm.from && (
        <div className="mb-3">
          <label className="block text-[12px] text-muted mb-1">{i18nT('pages.overview.agentTemplatesTab.copy_of')}</label>
          <SimpleSelect aria-label={i18nT('pages.overview.agentTemplatesTab.copy_of')} options={rows.filter(r => !r.private_to).map(r => r.name)} value={createForm.from} onChange={v => setCreateForm(f => ({ ...f, from: v }))} />
        </div>
      )}
      <label className="block text-[12px] text-muted mb-1" htmlFor="tpl-new-name">{i18nT('pages.overview.agentTemplatesTab.name')}</label>
      <input id="tpl-new-name" aria-label={i18nT('pages.overview.agentTemplatesTab.name')} className="w-full px-2.5 py-1.5 rounded-md border border-border bg-bg-elevated text-[12.5px] font-mono text-text" value={createForm.name} onChange={e => { setCreateForm(f => ({ ...f, name: e.target.value })); if (notice?.kind === 'err') setNotice(null) }} autoFocus />
      <p className={`text-[11.5px] mt-1 ${nameProblem(createForm.name) ? 'text-danger' : 'text-muted'}`}>{i18nT('pages.overview.agentTemplatesTab.name_rule')}</p>
      <label className="block text-[12px] text-muted mb-1 mt-3" htmlFor="tpl-new-desc">{i18nT('pages.overview.agentTemplatesTab.description')}</label>
      <input id="tpl-new-desc" aria-label={i18nT('pages.overview.agentTemplatesTab.description')} className="w-full px-2.5 py-1.5 rounded-md border border-border bg-bg-elevated text-[12.5px] text-text" value={createForm.description} onChange={e => setCreateForm(f => ({ ...f, description: e.target.value }))} placeholder={i18nT('pages.overview.agentTemplatesTab.description_placeholder')} />
      {/* No hand-off: the name and description typed into this dialog are unsaved
          until the create succeeds. */}
      {notice?.kind === 'err' && <ErrorNotice message={notice.text} className="mt-3" />}
    </Modal>

    <EnrollAsBotDialog
      agent={enrolling}
      agentNames={rows.map(r => r.name)}
      onCreated={onBotCreated}
      onEnrolled={bot => setNotice({ kind: 'ok', text: i18nT('pages.overview.agentTemplatesTab.enroll_added', { bot, agent: enrolling ?? '' }) })}
      onClose={() => setEnrolling(null)}
    />

    <Modal open={!!blocked} onClose={() => setBlocked(null)} title={i18nT('pages.overview.agentTemplatesTab.cannot_delete_title', { name: blocked?.name ?? '' })} maxWidth={520} footer={<Btn onClick={() => setBlocked(null)}>{i18nT('pages.overview.agentTemplatesTab.close')}</Btn>}>
      <p className="text-[12.5px] text-muted mb-3">{i18nT('pages.overview.agentTemplatesTab.cannot_delete_body', { count: blocked?.references.length ?? 0 })}</p>
      <div className="border border-border rounded-md overflow-hidden">
        {(blocked?.references ?? []).map(ref => {
          const href = referenceHref(ref)
          return (
            <div key={`${ref.kind}:${ref.id}`} className="flex items-center gap-3 px-3 py-2 border-t border-border first:border-t-0 text-[12.5px]">
              <span className="text-muted w-32 shrink-0 text-[11.5px]">{referenceKindLabel(ref.kind)}</span>
              {/* A private copy is named by the COPY, with its crew as the gloss, so
                  the crew does not read as a second, double-counted holder. */}
              {ref.kind === 'private_copy'
                ? <span className="truncate"><span className="font-mono text-text">{ref.id}</span> <span className="text-muted text-[11.5px]">{i18nT('pages.overview.agentTemplatesTab.private_copy_of', { name: ref.label })}</span></span>
                : <span className="font-mono text-text truncate">{ref.label || ref.id}</span>}
              {href && <button type="button" className="ml-auto text-accent text-[12px]" onClick={() => { setBlocked(null); leave(() => navigate(href), href) }}>{i18nT('pages.overview.agentTemplatesTab.open')} →</button>}
            </div>
          )
        })}
      </div>
    </Modal>
    {confirmDialog}
  </>)
}
