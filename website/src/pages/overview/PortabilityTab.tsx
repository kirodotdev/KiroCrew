import { useEffect, useState, useRef, type Ref } from 'react'
import { Link } from 'react-router-dom'
import { Download, Upload, FileArchive, AlertCircle, CheckCircle, Loader2 } from 'lucide-react'
import { Card, CardTitle } from '../../components/ui'
import SimpleSelect from '../../components/SimpleSelect'
import ErrorNotice from '../../components/ErrorNotice'
import { OwnerOnlyNotice } from '../../components/OwnerOnly'
import { useConfirm } from '../../components/ConfirmDialog'
import InfoTip from '../../components/InfoTip'
import { escapeInvisibleChars } from '../../components/redactionPrimitives'

import { i18nT } from '../../i18n/t'
import { fmtBytes, fmtDateTime, fmtList, fmtNumber } from '../../i18n/format'
import { noteStaleOwnerResponse } from '../../api/staleOwnerSignal'
import { uiLocation } from '../../uiLocations/uiLocation'
import { adoptHostUiPrefsOnNextLoad, pauseUiPrefsSync, resumeUiPrefsSync } from '../../lib/uiPrefs'
import { downloadBlob } from '../../utils/download'
import { apiTransport } from '../../api/apiTransport'
import { MCP_SERVERS_HREF } from '../connections/connectionsLinks'
import { splitOnPlaceholder } from '../../lib/splitOnPlaceholder'

/**
 * Where a settings restore leaves its result for the load it triggers.
 *
 * A restore of browser settings reloads the page at once (the sync stays paused
 * until a load adopts the host copy), which would wipe the success line and the
 * warnings before anyone reads them; the tab re-shows them from here once, then
 * drops the key.
 */
export const IMPORT_RESULT_KEY = 'kc-portability-import-result'

/** The pages a switched-off line links to, by route. */
const SWITCH_PAGES = { schedule: '/schedule', hooks: '/hooks', mcp: MCP_SERVERS_HREF } as const

/** The name a linked page goes by in the dashboard. */
function switchPageName(page: keyof typeof SWITCH_PAGES): string {
  switch (page) {
    case 'schedule': return i18nT('nav.schedule')
    case 'hooks': return i18nT('pages.hooksPage.hooks')
    case 'mcp': return i18nT('nav.mcp_servers')
  }
}

/** A warning whose sentence holds a link to the page that turns the named items back on. */
interface SwitchedOffLine { before: string; after: string; page: keyof typeof SWITCH_PAGES }
type ImportWarning = string | SwitchedOffLine

interface ImportResult {
  msg: string
  warnings: ImportWarning[]
  /** Failures inside an import that otherwise succeeded: items it refused and left unchanged. */
  errors: string[]
  /** What the import did with the archive's chats (`chatImportLines`); absent when it carried none. */
  chats?: string[]
}

/** Non-empty strings only; anything else a stored record holds is dropped. */
function storedStrings(raw: unknown): string[] {
  return Array.isArray(raw) ? raw.filter((w): w is string => typeof w === 'string' && w !== '') : []
}

/** A carried warning list: non-empty strings, and switched-off lines whose page is a known one. */
function storedWarnings(raw: unknown): ImportWarning[] {
  if (!Array.isArray(raw)) return []
  return raw.filter((w): w is ImportWarning => {
    if (typeof w === 'string') return w !== ''
    const line = (w ?? {}) as Partial<Record<keyof SwitchedOffLine, unknown>>
    return typeof line.before === 'string' && typeof line.after === 'string'
      && typeof line.page === 'string' && Object.hasOwn(SWITCH_PAGES, line.page)
  })
}

/** The result a restore carried across its reload, or null if none (or unreadable). */
export function readCarriedImportResult(): ImportResult | null {
  try {
    const raw: unknown = JSON.parse(sessionStorage.getItem(IMPORT_RESULT_KEY) ?? 'null')
    if (!raw || typeof raw !== 'object') return null
    const { msg, warnings, errors, chats } = raw as { msg?: unknown; warnings?: unknown; errors?: unknown; chats?: unknown }
    if (typeof msg !== 'string' || !msg) return null
    return { msg, warnings: storedWarnings(warnings), errors: storedStrings(errors), chats: storedStrings(chats) }
  } catch {
    return null
  }
}

function carryImportResult(result: ImportResult): void {
  try {
    sessionStorage.setItem(IMPORT_RESULT_KEY, JSON.stringify(result))
  } catch {
    /* storage blocked: the reload still has to happen, only the record is lost */
  }
}

function dropCarriedImportResult(): void {
  try {
    sessionStorage.removeItem(IMPORT_RESULT_KEY)
  } catch {
    /* storage blocked: nothing was carried */
  }
}

interface Manifest {
  version: number
  created_at: string
  hostname: string
  user: string
  contents: Record<string, number>
  /** `["memory"]` when the archive is a memory-only export; absent for a whole install. */
  components?: string[]
}

/** Whether a previewed archive declares it carries memory only. */
export function isMemoryOnlyManifest(manifest: Manifest | null): boolean {
  const c = manifest?.components
  return Array.isArray(c) && c.length === 1 && c[0] === 'memory'
}

/**
 * What a memory-only export carries, in the order the confirm step lists it.
 * Mirrors the snapshot `memory` component: memory.db (facts, lessons, episodic
 * memories, knowledge graph), workspace/memory, workspace/knowledge and every
 * named store. Nothing is redacted, so the list is the whole of it.
 */
export function memoryShareItems(): string[] {
  return [
    i18nT('pages.overview.portabilityTab.share_memory_item_semantic'),
    i18nT('pages.overview.portabilityTab.share_memory_item_episodic'),
    i18nT('pages.overview.portabilityTab.share_memory_item_knowledge'),
    i18nT('pages.overview.portabilityTab.share_memory_item_notes'),
    i18nT('pages.overview.portabilityTab.share_memory_item_stores'),
  ]
}

/**
 * The message to show for a refused portability call.
 *
 * A 5xx from these endpoints answers with deliberately opaque boilerplate
 * ("Export failed", "Import failed", "Preview failed") — English produced in
 * Python that never passes through the i18n catalog, and that says no more than
 * *fallback* already says in the reader's language. A 4xx carries the archive
 * validator's own detail ("missing manifest.json"), which is the whole value of
 * the message, so it is preserved.
 *
 * Gated on `code` as well as status: a refusal with no machine-readable
 * identity may be from something other than these handlers, and there the prose
 * can be the only detail available.
 */
export function refusalText(
  status: number,
  data: { error?: string; code?: string },
  fallback: string,
): string {
  if (data.code && status >= 500) return fallback
  return data.error || fallback
}

/**
 * An export warning header (`X-Kirocrew-Unbundled-Templates`, `X-Kirocrew-Unbundled-Apps`):
 * a JSON list of the names the bundle does not carry, ending in `"+N"` when the
 * server left N more out.
 */
export function unbundledTemplates(header: string | null): { names: string[]; more: number } {
  try {
    const raw: unknown = JSON.parse(header || '[]')
    const names = Array.isArray(raw) ? raw.filter((n): n is string => typeof n === 'string') : []
    const tail = /^\+(\d+)$/.exec(names[names.length - 1] ?? '')
    return tail ? { names: names.slice(0, -1), more: Number(tail[1]) } : { names, more: 0 }
  } catch {
    return { names: [], more: 0 }
  }
}

/**
 * The export's `X-Kirocrew-Agents-Folder` header, sent beside the template header:
 * a JSON string naming the folder those templates are copied from.
 */
export function agentsFolderHeader(header: string | null): string {
  try {
    const raw: unknown = JSON.parse(header || '""')
    return typeof raw === 'string' ? raw : ''
  } catch {
    return ''
  }
}

/** One agent template an archive carries, from the preview's `agent_templates`. */
export interface BundledTemplate {
  name: string
  /** A template by that name is already installed here, so an import skips it. */
  exists: boolean
  /** The MCP servers, hooks and pre-approvals it sets, each spec key whole; absent when none. */
  declares?: Record<string, unknown>
  /** True when the preview did not send its settings because they are too large or not plain JSON; the row stays tickable. */
  declares_omitted?: boolean
}

/** The preview's `agent_templates` list; anything malformed is dropped. */
export function bundledTemplateRows(raw: unknown): BundledTemplate[] {
  if (!Array.isArray(raw)) return []
  return raw.flatMap(row => {
    if (!row || typeof row !== 'object') return []
    const { name, exists, declares, declares_omitted: omitted } = row as {
      name?: unknown; exists?: unknown; declares?: unknown; declares_omitted?: unknown
    }
    if (typeof name !== 'string' || !name) return []
    const kept = declares && typeof declares === 'object' && !Array.isArray(declares)
      && Object.keys(declares).length ? declares as Record<string, unknown> : undefined
    const shown = kept ? { declares: kept } : omitted === true ? { declares_omitted: true } : {}
    return [{ name, exists: exists === true, ...shown }]
  })
}

/** Why the import left a picked template out, as `agent_templates_skipped` names it. */
export type TemplateSkipReason = 'exists' | 'invalid' | 'not_in_archive' | 'over_limit' | 'unwritable'

/** The catalog key that says each skip reason in words. */
export const SKIP_REASON_KEYS: Record<TemplateSkipReason, string> = {
  exists: 'pages.overview.portabilityTab.agent_template_skip_exists',
  invalid: 'pages.overview.portabilityTab.agent_template_skip_invalid',
  not_in_archive: 'pages.overview.portabilityTab.agent_template_skip_not_in_archive',
  over_limit: 'pages.overview.portabilityTab.agent_template_skip_over_limit',
  unwritable: 'pages.overview.portabilityTab.agent_template_skip_unwritable',
}

/**
 * The import summary's skipped templates. An unknown reason reads as `invalid`,
 * the one that promises least.
 */
export function skippedTemplateRows(raw: unknown): { name: string; reason: TemplateSkipReason }[] {
  if (!Array.isArray(raw)) return []
  return raw.flatMap(row => {
    if (!row || typeof row !== 'object') return []
    const { name, reason } = row as { name?: unknown; reason?: unknown }
    if (typeof name !== 'string' || !name) return []
    const known = typeof reason === 'string' && reason in SKIP_REASON_KEYS
    return [{ name, reason: known ? (reason as TemplateSkipReason) : 'invalid' }]
  })
}

/**
 * The export's `X-Kirocrew-Sessions-Skipped-Size` header: how many chats the server
 * left out so the archive stays within what import accepts. A bare non-negative
 * integer; anything else reads as 0.
 */
export function skippedChats(header: string | null): number {
  return header && /^\d{1,9}$/.test(header) ? Number(header) : 0
}

/**
 * The export's `X-Kirocrew-Import-Max-Bytes` header: the largest archive Import
 * accepts. The archive's size is known only once it has downloaded, so the tab
 * compares the two then. A relayed pane gets the header from the remote, so only
 * a bare count of at most 15 digits above zero is read; anything else reads as 0,
 * which warns about nothing.
 */
function importLimitBytes(header: string | null): number {
  const limit = header && /^[0-9]{1,15}$/.test(header) ? Number(header) : 0
  return Number.isSafeInteger(limit) && limit > 0 ? limit : 0
}

/** A bounded list of names, with the left-out count as "N more". */
function joinWithMore(names: string[], more: number): string {
  return fmtList([...names, ...(more ? [i18nT('app.n_more', { count: more })] : [])])
}

/**
 * One of the summary's name lists (`disabled_hooks`, `paused_crons`, `unrunnable_crons`,
 * `disabled_mcp_servers`, `mcp_servers_left_on`) as "a, b, and N more"; empty when
 * the server sent no such list or it names nothing.
 */
function switchedOffNames(raw: unknown): string {
  const { names } = refusedItems(raw)
  // Items can share a name, so "N more" counts every item not named, as the dropped-jobs line does.
  const total = Array.isArray(raw) ? raw.filter(n => typeof n === 'string' && n !== '').length : 0
  return names.length ? joinWithMore(names, total - names.length) : ''
}

/**
 * A switched-off sentence (`text`, with `{{link}}` and `{{names}}` still in it) as a line that
 * links to `page`. Split on the link first and filled after, so a name holding "{{link}}" stays text.
 */
function switchedOffLine(text: string, page: SwitchedOffLine['page'], names = ''): SwitchedOffLine {
  const fill = (part: string | null | undefined) => splitOnPlaceholder(part ?? '', 'names').map(p => p ?? names).join('')
  const parts = splitOnPlaceholder(text, 'link')
  const at = parts.indexOf(null)
  return { before: fill(parts[0]), after: fill(at === -1 ? '' : parts[at + 1]), page }
}

/** Strings only, empty ones and repeats dropped, in first-seen order. */
function distinctNames(raw: unknown): string[] {
  if (!Array.isArray(raw)) return []
  return [...new Set(raw.filter((n): n is string => typeof n === 'string' && n !== ''))]
}

/** The kept files that only the Replace settings box brings over (`SETTINGS_PICK_FILES`). */
const SETTINGS_BOX_FILES = ['config.json', 'config.local.json', 'hooks.json']

/**
 * The summary's `settings_kept`: the archive's settings documents a Merge left
 * alone because this install keeps its own. The server only ever names its five
 * fixed settings files, so five is the bound by construction; the cap here keeps
 * a malformed response from growing the line.
 */
export function keptSettingsFiles(raw: unknown): string[] {
  return distinctNames(raw).slice(0, 5)
}

/**
 * What a kept settings file is called in the warning: the thing it holds, in the
 * reader's words, not its file name. A name the server does not send today falls
 * back to itself, so a new file still shows up rather than vanishing.
 */
export function settingsFileLabel(file: string): string {
  switch (file) {
    case 'config.json': return i18nT('pages.overview.portabilityTab.settings_kept_name_config')
    case 'config.local.json': return i18nT('pages.overview.portabilityTab.settings_kept_name_config_local')
    case 'hooks.json': return i18nT('pages.overview.portabilityTab.settings_kept_name_hooks')
    case 'ui-prefs.json': return i18nT('pages.overview.portabilityTab.settings_kept_name_ui_prefs')
    case 'notification_settings.json': return i18nT('pages.overview.portabilityTab.settings_kept_name_notifications')
    default: return file
  }
}

/** How many refused items are named before the rest become "N more". */
const REFUSED_SHOWN = 6

/**
 * The summary's `refused_merges`: the items an import refused and left unchanged
 * (fixed labels such as `config` or `crons`), bounded with an "N more" overflow.
 */
export function refusedItems(raw: unknown): { names: string[]; more: number } {
  const all = distinctNames(raw)
  return { names: all.slice(0, REFUSED_SHOWN), more: Math.max(0, all.length - REFUSED_SHOWN) }
}

/**
 * The parenthetical an item carries when the import did NOT apply it. These are
 * the openers `portability.py` really emits, nothing broader: a refused document
 * or store ("<label> (skipped: why)", "(SKIPPED: why)", "hooks (skipped, already
 * exists)"), a settings file a Merge left as this install's ("(kept this
 * install's; ...)", "memory_stores/<x> (kept the existing store; ...)"), the
 * overlay a Merge never installs ("config.local (not installed: ...)"), and an
 * archive copy with no storable entry ("ui-prefs (nothing to restore...)"), and
 * the skills a Merge held back ("skills (skipped: held back, not installed: ...)").
 * Anchored to the opening paren so an item that WAS applied but mentions a skip
 * inside its note still counts.
 */
const NOT_APPLIED_ITEM = /\((?:skipped\b|kept\b|not installed\b|nothing to restore\b)/i

/**
 * How many summary items the import actually applied. An item it refused, kept,
 * did not install or found nothing to restore from rides the list with one of the
 * `NOT_APPLIED_ITEM` openers and is reported on its own warning line instead --
 * counting it here too would tell the user N items were imported while the very
 * next line says some of those N were left untouched.
 */
export function importedItemCount(items: unknown): number {
  if (!Array.isArray(items)) return 0
  return items.filter(i => !(typeof i === 'string' && NOT_APPLIED_ITEM.test(i))).length
}

/** A non-negative integer from the import summary, or null when the field is absent or malformed. */
function summaryCount(raw: unknown): number | null {
  return typeof raw === 'number' && Number.isInteger(raw) && raw >= 0 ? raw : null
}

/**
 * The lines an import reports about chats: how many it added and left as they
 * were, then, only when there were any, how many it would not install. Empty
 * when the archive carried no chats (the summary then has no `sessions_added`).
 */
export function chatImportLines(summary: Record<string, unknown>): string[] {
  const added = summaryCount(summary.sessions_added)
  if (added === null) return []
  const existing = summaryCount(summary.sessions_skipped_existing) ?? 0
  const withheld = summaryCount(summary.sessions_withheld) ?? 0
  const lines = [i18nT('pages.overview.portabilityTab.import_chats_result', { added, existing })]
  if (withheld) lines.push(i18nT('pages.overview.portabilityTab.import_chats_withheld', { withheld }))
  // A chat whose folder could not be moved to this computer's home lost its folder.
  const cleared = summaryCount(summary.sessions_project_cleared) ?? 0
  if (cleared) lines.push(i18nT('pages.overview.portabilityTab.import_chats_folder_missing', { cleared }))
  return lines
}

/** A status line for a warning the call still succeeded through. */
function WarnLine({ msg, testId, lineRef }: { msg: ImportWarning; testId: string; lineRef?: Ref<HTMLDivElement> }) {
  if (!msg) return null
  return (
    <div ref={lineRef} role="status" data-testid={testId} className="mt-3 text-[12px] inline-flex items-start gap-1 text-warn [overflow-wrap:anywhere]">
      <AlertCircle size={12} className="mt-0.5 shrink-0" />
      {typeof msg === 'string' ? msg : (
        <span>
          {msg.before}
          <Link to={SWITCH_PAGES[msg.page]} className="underline">{switchPageName(msg.page)}</Link>
          {msg.after}
        </span>
      )}
    </div>
  )
}

/** *held*: this tab is a teammate's. The archive leaves with the Crew's raw settings and an
 *  import replaces them, so both are off; opening an archive to see what it holds is not. */
export default function PortabilityTab({ held = false }: { held?: boolean }) {
  const [exportStatus, setExportStatus] = useState<{ type: 'idle' | 'loading' | 'ok' | 'error'; msg: string }>({ type: 'idle', msg: '' })
  // Read during render without side effects; the key is dropped by the effect
  // below, so a later mount does not show the same result again.
  const [carried] = useState(readCarriedImportResult)
  const [importStatus, setImportStatus] = useState<{ type: 'idle' | 'loading' | 'ok' | 'error'; msg: string }>(
    carried ? { type: 'ok', msg: carried.msg } : { type: 'idle', msg: '' },
  )
  const [exportWarning, setExportWarning] = useState('')
  const [exportAppsWarning, setExportAppsWarning] = useState('')
  const [exportChatsSkipped, setExportChatsSkipped] = useState('')
  const [exportTooLarge, setExportTooLarge] = useState('')
  const [importWarnings, setImportWarnings] = useState<ImportWarning[]>(carried?.warnings ?? [])
  const [importErrors, setImportErrors] = useState<string[]>(carried?.errors ?? [])
  const [preview, setPreview] = useState<Manifest | null>(null)
  const [previewError, setPreviewError] = useState('')
  // True while the server checks the chosen archive; a large one takes minutes.
  const [checking, setChecking] = useState(false)
  const [mode, setMode] = useState<'merge' | 'replace'>('merge')
  const [includeChats, setIncludeChats] = useState(false)
  const [includeTemplates, setIncludeTemplates] = useState(false)
  const [bundledTemplates, setBundledTemplates] = useState<BundledTemplate[]>([])
  const [pickedTemplates, setPickedTemplates] = useState<string[]>([])
  const [bundledTemplatesMore, setBundledTemplatesMore] = useState(0)
  const [memoryOnly, setMemoryOnly] = useState(false)
  const [importMemoryOnly, setImportMemoryOnly] = useState(false)
  // The explicit pick for config.json, config.local.json and hooks.json under Replace.
  const [includeSettings, setIncludeSettings] = useState(false)
  const [chatLines, setChatLines] = useState<string[]>(carried?.chats ?? [])
  const fileRef = useRef<HTMLInputElement>(null)
  const { confirm, confirmDialog } = useConfirm()
  // A memory bundle carries nothing else, so it only ever imports with Merge.
  const previewMemoryOnly = isMemoryOnlyManifest(preview)
  const memoryImport = importMemoryOnly || previewMemoryOnly
  const effectiveMode = previewMemoryOnly ? 'merge' : mode

  useEffect(() => {
    dropCarriedImportResult()
  }, [])

  const sizeLine = useRef<HTMLDivElement>(null)
  useEffect(() => {
    // The line renders under the export button, which can sit at the bottom edge of
    // the window. Optional call: jsdom has no scrollIntoView.
    if (exportTooLarge) sizeLine.current?.scrollIntoView?.({ block: 'nearest' })
  }, [exportTooLarge])

  const handleExport = async () => {
    // A memory-only export exists to be handed to someone else, and nothing in it
    // is redacted: the user sees what it holds and says yes before it is built.
    if (memoryOnly) {
      const ok = await confirm({
        title: i18nT('pages.overview.portabilityTab.share_memory_title'),
        body: (
          <span data-testid="portability-share-memory-body">
            <span className="block mb-2">{i18nT('pages.overview.portabilityTab.share_memory_intro')}</span>
            {memoryShareItems().map(item => (
              <span key={item} className="block pl-3" data-testid="portability-share-memory-item">• {item}</span>
            ))}
            <span className="block mt-2">{i18nT('pages.overview.portabilityTab.share_memory_warning')}</span>
          </span>
        ),
        confirmLabel: i18nT('pages.overview.portabilityTab.share_memory_confirm'),
        primary: true,
      })
      if (!ok) return
    }
    setExportStatus({ type: 'loading', msg: i18nT('pages.overview.portabilityTab.generating_export') })
    setExportWarning('')
    setExportAppsWarning('')
    setExportChatsSkipped('')
    setExportTooLarge('')
    const withChats = includeChats && !memoryOnly
    const withTemplates = includeTemplates && !memoryOnly
    try {
      const exportParams = new URLSearchParams()
      if (memoryOnly) exportParams.set('components', 'memory')
      if (withChats) exportParams.set('include_sessions', 'true')
      if (withTemplates) exportParams.set('include_agent_templates', 'true')
      const query = exportParams.toString()
      const exportUrl = query ? `/api/portability/export?${query}` : '/api/portability/export'
      const resp = await fetch(exportUrl)
      if (!resp.ok) {
        const err = await resp.json().catch(() => ({ error: resp.statusText }))
        noteStaleOwnerResponse(resp.status, err)
        setExportStatus({ type: 'error', msg: err.error || resp.statusText })
        return
      }
      const blob = await resp.blob()
      const cd = resp.headers.get('Content-Disposition') || ''
      const m = cd.match(/filename="?([^"]+)"?/)
      downloadBlob(blob, m ? m[1] : 'kirocrew-export.zip')
      setExportStatus({ type: 'ok', msg: i18nT('pages.overview.portabilityTab.download_started') })
      const limit = importLimitBytes(resp.headers.get('X-Kirocrew-Import-Max-Bytes'))
      if (limit && blob.size > limit) {
        // A memory export is made to be shared, and a snapshot is unredacted and carries
        // files that export leaves out, so its line names no terminal route.
        const sizes = { size: fmtBytes(blob.size), limit: fmtBytes(limit) }
        setExportTooLarge(memoryOnly
          ? i18nT('pages.overview.portabilityTab.export_over_import_limit_memory', sizes)
          : i18nT('pages.overview.portabilityTab.export_over_import_limit', sizes))
      }
      const { names, more } = unbundledTemplates(resp.headers.get('X-Kirocrew-Unbundled-Templates'))
      if (names.length || more) {
        const leftBehind = { names: joinWithMore(names, more), folder: agentsFolderHeader(resp.headers.get('X-Kirocrew-Agents-Folder')) }
        // Without the box, every template the crews use stays behind and ticking it
        // carries them; with it, only the ones the bundle could not carry are named.
        setExportWarning(withTemplates
          ? i18nT('pages.overview.portabilityTab.export_templates_not_included', leftBehind)
          : i18nT('pages.overview.portabilityTab.export_templates_not_asked_for', leftBehind))
      }
      const apps = unbundledTemplates(resp.headers.get('X-Kirocrew-Unbundled-Apps'))
      if (apps.names.length || apps.more) setExportAppsWarning(i18nT('pages.overview.portabilityTab.export_apps_not_included', { names: joinWithMore(apps.names, apps.more) }))
      const skipped = withChats ? skippedChats(resp.headers.get('X-Kirocrew-Sessions-Skipped-Size')) : 0
      if (skipped > 0) setExportChatsSkipped(i18nT('pages.overview.portabilityTab.export_chats_skipped_size', { chats: skipped }))
    } catch (e: unknown) {
      setExportStatus({ type: 'error', msg: e instanceof Error ? e.message : i18nT('pages.overview.portabilityTab.network_error') })
    }
  }

  const handleFileChange = async () => {
    const file = fileRef.current?.files?.[0]
    setPreview(null)
    setPreviewError('')
    setBundledTemplates([])
    setBundledTemplatesMore(0)
    setPickedTemplates([])
    setImportStatus({ type: 'idle', msg: '' })
    setImportWarnings([])
    setImportErrors([])
    setChatLines([])
    if (!file) return

    const fd = new FormData()
    fd.append('file', file)
    setChecking(true)
    try {
      const resp = await apiTransport.request('/api/portability/preview', { method: 'POST', body: fd })
      const data = await resp.json()
      if (data.ok) {
        setPreview(data.manifest)
        setBundledTemplates(bundledTemplateRows(data.agent_templates))
        const more = data.agent_templates_more
        setBundledTemplatesMore(Number.isInteger(more) && more > 0 ? more : 0)
      } else {
        setPreviewError(refusalText(resp.status, data, i18nT('pages.overview.portabilityTab.invalid_archive')))
      }
    } catch {
      setPreviewError(i18nT('pages.overview.portabilityTab.network_error_during_preview'))
    } finally {
      setChecking(false)
    }
  }

  const handleImport = async () => {
    // The box as it was when Import was pressed; the result below is read after awaits.
    const pickedSettings = effectiveMode === 'replace' && includeSettings
    const file = fileRef.current?.files?.[0]
    if (!file) return
    if (effectiveMode === 'replace') {
      const ok = await confirm({
        title: i18nT('pages.overview.portabilityTab.import'),
        body: (
          <>
            <p className="m-0" style={{ overflowWrap: 'anywhere' }}>{i18nT('pages.overview.portabilityTab.replace_confirm_lead')}</p>
            <p className="m-0 mt-2" style={{ overflowWrap: 'anywhere' }}>
              {includeSettings
                ? i18nT('pages.overview.portabilityTab.replace_overwrites_settings_dialog')
                : i18nT('pages.overview.portabilityTab.replace_keeps_settings')}
            </p>
            {includeSettings && (
              <p className="m-0 mt-2" style={{ overflowWrap: 'anywhere' }}>{i18nT('pages.overview.portabilityTab.replace_settings_foreign_archive')}</p>
            )}
            {/* Both paths: Replace never pauses the archive's message schedules. */}
            <p className="m-0 mt-2" style={{ overflowWrap: 'anywhere' }}>{i18nT('pages.overview.portabilityTab.replace_import_only_backup')}</p>
          </>
        ),
        confirmLabel: i18nT('pages.overview.portabilityTab.import'),
      })
      if (!ok) return
    }

    setImportStatus({ type: 'loading', msg: i18nT('pages.overview.portabilityTab.importing') })
    setImportWarnings([])
    setImportErrors([])
    setChatLines([])
    const fd = new FormData()
    fd.append('file', file)
    // The import may rewrite the host's copy of this browser's preferences, so
    // no flush may race it (see pauseUiPrefsSync). Resumed below unless the
    // copy really changed, in which case the page reloads to adopt it.
    await pauseUiPrefsSync()
    let adopting = false
    try {
      const params = new URLSearchParams({ mode: effectiveMode })
      if (memoryImport && effectiveMode === 'merge') params.set('components', 'memory')
      if (!memoryImport && pickedTemplates.length) params.set('agent_templates', pickedTemplates.join(','))
      if (effectiveMode === 'replace' && includeSettings) params.set('include_settings', '1')
      const resp = await apiTransport.request(`/api/portability/import?${params}`, { method: 'POST', body: fd })
      const data = await resp.json()
      if (data.ok) {
        const summary = data.summary || {}
        const warnings: ImportWarning[] = []
        // An installed template is a result, so it renders with the neutral
        // status lines; a skipped one is a caveat and names its own reason.
        const installedTemplates: string[] = Array.isArray(summary.agent_templates_installed)
          ? summary.agent_templates_installed.filter((n: unknown): n is string => typeof n === 'string')
          : []
        const templateLines = installedTemplates.length
          ? [i18nT('pages.overview.portabilityTab.import_agent_templates_installed', { names: fmtList(installedTemplates) })]
          : []
        const skippedTemplates = skippedTemplateRows(summary.agent_templates_skipped)
        const describeSkipped = (rows: { name: string; reason: TemplateSkipReason }[]) => fmtList(rows
          .map(row => `${row.name} (${i18nT(SKIP_REASON_KEYS[row.reason])})`))
        // A template this install could not write is a failure, so it joins the
        // errors below; every other skip is a caveat.
        const failedTemplates = skippedTemplates.filter(row => row.reason === 'unwritable')
        const caveatTemplates = skippedTemplates.filter(row => row.reason !== 'unwritable')
        if (caveatTemplates.length) {
          warnings.push(i18nT('pages.overview.portabilityTab.import_agent_templates_skipped', { names: describeSkipped(caveatTemplates) }))
        }
        const missing: { crew: string; kiro_agent: string }[] = summary.missing_agent_templates || []
        if (missing.length) {
          const more: number = summary.missing_agent_templates_more || 0
          const crews = joinWithMore(missing.map(m => `${m.crew} → ${m.kiro_agent}`), more)
          const folder = typeof data.agents_folder === 'string' ? data.agents_folder : ''
          warnings.push(i18nT('pages.overview.portabilityTab.import_templates_missing', { crews, folder }))
        }
        // No archive carries an app: the apps the other machine had that this one
        // has not set up. Two apps may share a name, so a repeat is kept.
        const missingApps: string[] = Array.isArray(summary.missing_apps)
          ? summary.missing_apps.filter((n: unknown): n is string => typeof n === 'string')
          : []
        if (missingApps.length) {
          const names = joinWithMore(missingApps, summary.missing_apps_more || 0)
          warnings.push(i18nT('pages.overview.portabilityTab.import_apps_missing', { names }))
        }
        // The apps past the archive's list: nothing here checked them, so only counted.
        const unlistedApps: unknown = summary.missing_apps_unlisted
        if (typeof unlistedApps === 'number' && Number.isSafeInteger(unlistedApps) && unlistedApps > 0) {
          warnings.push(i18nT('pages.overview.portabilityTab.import_apps_unlisted', { number: fmtNumber(unlistedApps) }))
        }
        // A refused item is a failure, not a caveat: it renders as an error even
        // though the import as a whole succeeded.
        const errors: string[] = []
        const refused = refusedItems(summary.refused_merges)
        if (refused.names.length) {
          errors.push(i18nT('pages.overview.portabilityTab.import_items_refused', { names: joinWithMore(refused.names, refused.more) }))
        }
        // The jobs the import's cron check dropped, by name. Jobs can share a name, so
        // "N more" counts every dropped job not named, not only the distinct names.
        const { names: droppedJobs } = refusedItems(summary.rejected_crons)
        if (droppedJobs.length) {
          errors.push(i18nT('pages.overview.portabilityTab.import_crons_not_imported', { names: joinWithMore(droppedJobs, summary.rejected_crons.length - droppedJobs.length) }))
        }
        if (failedTemplates.length) {
          errors.push(i18nT('pages.overview.portabilityTab.import_agent_templates_skipped', { names: describeSkipped(failedTemplates) }))
        }
        // What the import switched off, with the page that turns it back on. The two
        // cron lists name every command or script job of the archive, and a Merge skips
        // a job whose name this install already has, so only a Replace, which installs
        // the archive's jobs whole, names them. A refused cron merge installed none.
        const pausedCrons = switchedOffNames(summary.paused_crons)
        const unrunnableCrons = switchedOffNames(summary.unrunnable_crons)
        if (summary.mode === 'replace') {
          if (pausedCrons) warnings.push(switchedOffLine(i18nT('pages.overview.portabilityTab.import_crons_paused'), 'schedule', pausedCrons))
          if (unrunnableCrons) warnings.push(i18nT('pages.overview.portabilityTab.import_crons_unrunnable', { names: unrunnableCrons }))
        } else if (!distinctNames(summary.refused_merges).includes('crons')) {
          // The second line is the exception to the first, so the first shows with either list.
          if (pausedCrons || unrunnableCrons) warnings.push(switchedOffLine(i18nT('pages.overview.portabilityTab.import_crons_paused_merge'), 'schedule'))
          if (unrunnableCrons) warnings.push(i18nT('pages.overview.portabilityTab.import_crons_unrunnable_merge'))
        }
        // The server sends these two lists only when it installed the file they came from.
        const disabledHooks = switchedOffNames(summary.disabled_hooks)
        if (disabledHooks) warnings.push(switchedOffLine(i18nT('pages.overview.portabilityTab.import_hooks_disabled'), 'hooks', disabledHooks))
        const disabledServers = switchedOffNames(summary.disabled_mcp_servers)
        if (disabledServers) warnings.push(switchedOffLine(i18nT('pages.overview.portabilityTab.import_mcp_servers_disabled'), 'mcp', disabledServers))
        const serversLeftOn = switchedOffNames(summary.mcp_servers_left_on)
        if (serversLeftOn) warnings.push(switchedOffLine(i18nT('pages.overview.portabilityTab.import_mcp_servers_left_on'), 'mcp', serversLeftOn))
        const installedFiles = keptSettingsFiles(summary.settings_installed)
        if (installedFiles.length) {
          // Picked in Replace: the archive's files replaced this install's. Otherwise they
          // only filled files this install did not have, which must not read as the box
          // having been ignored.
          const files = fmtList(installedFiles.map(settingsFileLabel))
          warnings.push(
            pickedSettings
              ? i18nT('pages.overview.portabilityTab.import_settings_installed', { files })
              : i18nT('pages.overview.portabilityTab.import_settings_added', { files }),
          )
        }
        // Files this install lacks that a Replace left uninstalled, so none is "kept".
        const notInstalled = keptSettingsFiles(summary.settings_not_installed)
        if (notInstalled.length) {
          warnings.push(i18nT('pages.overview.portabilityTab.import_settings_not_installed', { files: fmtList(notInstalled.map(settingsFileLabel)) }))
        }
        const keptFiles = keptSettingsFiles(summary.settings_kept)
        if (keptFiles.length) {
          // The settings box only controls the files a Replace holds back; the other kept
          // files come back with a plain Replace, so naming the box for them would
          // overwrite the live config as well.
          const files = fmtList(keptFiles.map(settingsFileLabel))
          // A Replace is already in Replace: the only step left is the box.
          warnings.push(
            summary.mode === 'replace'
              ? i18nT('pages.overview.portabilityTab.import_settings_kept_in_replace', { files })
              : keptFiles.some(file => SETTINGS_BOX_FILES.includes(file))
                ? i18nT('pages.overview.portabilityTab.import_settings_kept', { files })
                : i18nT('pages.overview.portabilityTab.import_settings_kept_replace', { files }),
          )
        }
        // An install whose home is unknown (Windows) moves no saved folder.
        const unmoved = summaryCount(summary.home_paths_unmoved)
        if (unmoved) {
          warnings.push(i18nT('pages.overview.portabilityTab.import_home_paths_unmoved', { unmoved: fmtNumber(unmoved) }))
        }
        // A Merge installs none of the archive's skills; say which it held back.
        const heldSkills = distinctNames(summary.skills_held)
        if (heldSkills.length) {
          const heldMore = summaryCount(summary.skills_held_more) ?? 0
          warnings.push(i18nT('pages.overview.portabilityTab.import_skills_held', { names: joinWithMore(heldSkills, heldMore) }))
        }
        const msg = i18nT('pages.overview.portabilityTab.import_complete_restart_gateway', { count: importedItemCount(summary.items) })
        const chats = [...templateLines, ...chatImportLines(summary)]
        setImportWarnings(warnings)
        setImportErrors(errors)
        setChatLines(chats)
        setImportStatus({ type: 'ok', msg })
        if (summary.ui_prefs_restored) {
          // The restored browser settings live in localStorage, which only a
          // fresh load re-reads from the host; config-owned ones (theme,
          // language) are re-read by the same load. Adopting leaves the sync
          // paused so nothing overwrites the restored copy, which is only safe
          // if this page goes away now: a preference changed on it would be
          // replaced by the host copy on the next load. So it reloads only
          // after adoption is armed, and carries the result across for the next
          // mount. A failed adoption leaves the result and warnings here.
          if (!await adoptHostUiPrefsOnNextLoad()) return
          adopting = true
          // Said before the reload, so the page does not just blink: the full
          // result is re-shown from sessionStorage once the next load mounts.
          setImportStatus({ type: 'ok', msg: i18nT('pages.overview.portabilityTab.import_reloading_display_settings') })
          carryImportResult({ msg, warnings, errors, ...(chats.length ? { chats } : {}) })
          window.location.reload()
        }
      } else {
        noteStaleOwnerResponse(resp.status, data)
        setImportStatus({
          type: 'error',
          msg: refusalText(resp.status, data, i18nT('pages.overview.portabilityTab.import_failed')),
        })
      }
    } catch (e: unknown) {
      setImportStatus({ type: 'error', msg: e instanceof Error ? e.message : i18nT('pages.overview.portabilityTab.network_error') })
    } finally {
      if (!adopting) resumeUiPrefsSync()
    }
  }

  return (
    <div className="space-y-4">
      {held && <OwnerOnlyNotice />}
      <fieldset role="presentation" disabled={held} className="contents">
      <Card>
        <CardTitle>
          {memoryOnly
            ? i18nT('pages.overview.portabilityTab.export_memory_title')
            : i18nT('pages.overview.portabilityTab.export_configuration')}
        </CardTitle>
        <p className="text-muted text-[13px] mb-3">
          {memoryOnly
            ? i18nT('pages.overview.portabilityTab.download_memory_only_description')
            : i18nT('pages.overview.portabilityTab.download_all_settings_memory_skills_crons_and_le')}
        </p>
        <div className="flex items-center gap-1.5">
          <label className="flex min-h-11 cursor-pointer items-center gap-2 text-[13px] has-[:disabled]:cursor-not-allowed has-[:disabled]:text-muted">
            <input
              type="checkbox"
              aria-label={i18nT('pages.overview.portabilityTab.export_memory_only')}
              className="h-4 w-4 shrink-0 accent-accent disabled:opacity-40"
              checked={memoryOnly}
              disabled={exportStatus.type === 'loading'}
              onChange={event => {
                setMemoryOnly(event.target.checked)
                if (event.target.checked) setIncludeChats(false)
              }}
            />
            {i18nT('pages.overview.portabilityTab.export_memory_only')}
          </label>
          <InfoTip text={i18nT('pages.overview.portabilityTab.export_memory_only_hint')} />
        </div>
        {/* A memory export never carries chats: the box stays visible but off,
            and says why, so it does not vanish or come back ticked on its own. */}
        <div className="flex items-center gap-1.5">
          <label className="flex min-h-11 cursor-pointer items-center gap-2 text-[13px] has-[:disabled]:cursor-not-allowed has-[:disabled]:text-muted">
            <input
              type="checkbox"
              aria-label={i18nT('pages.overview.portabilityTab.include_chat_history')}
              className="h-4 w-4 shrink-0 accent-accent disabled:opacity-40"
              checked={includeChats && !memoryOnly}
              disabled={memoryOnly || exportStatus.type === 'loading'}
              aria-describedby={memoryOnly ? undefined : 'portability-include-chats-hint'}
              onChange={event => setIncludeChats(event.target.checked)}
            />
            {i18nT('pages.overview.portabilityTab.include_chat_history')}
          </label>
          <InfoTip text={memoryOnly
            ? i18nT('pages.overview.portabilityTab.include_chat_history_memory_hint')
            : i18nT('pages.overview.portabilityTab.include_chat_history_tip')} />
        </div>
        {/* What leaves the machine with the chats stays on screen. */}
        {!memoryOnly && (
          <p id="portability-include-chats-hint" className="text-text text-[12px] mb-3">
            {i18nT('pages.overview.portabilityTab.include_chat_history_hint')}
          </p>
        )}
        {/* Off by default, and never part of a memory export. */}
        <div className="flex items-center gap-1.5">
          <label className="flex min-h-11 cursor-pointer items-center gap-2 text-[13px] has-[:disabled]:cursor-not-allowed has-[:disabled]:text-muted">
            <input
              type="checkbox"
              data-testid="portability-include-agent-templates"
              aria-label={i18nT('pages.overview.portabilityTab.include_agent_templates')}
              className="h-4 w-4 shrink-0 accent-accent disabled:opacity-40"
              checked={includeTemplates && !memoryOnly}
              disabled={memoryOnly || exportStatus.type === 'loading'}
              aria-describedby={memoryOnly ? undefined : 'portability-include-templates-hint'}
              onChange={event => setIncludeTemplates(event.target.checked)}
            />
            {i18nT('pages.overview.portabilityTab.include_agent_templates')}
          </label>
          <InfoTip text={memoryOnly
            ? i18nT('pages.overview.portabilityTab.include_agent_templates_memory_hint')
            : i18nT('pages.overview.portabilityTab.include_agent_templates_tip')} />
        </div>
        {/* Which secrets are blanked and which are copied stays on screen. */}
        {!memoryOnly && (
          <p id="portability-include-templates-hint" className="text-text text-[12px] mb-3">
            {i18nT('pages.overview.portabilityTab.include_agent_templates_hint')}
          </p>
        )}
        <div className="flex items-center gap-3">
          <button
            {...uiLocation('backup.export')}
            onClick={handleExport}
            disabled={exportStatus.type === 'loading'}
            className="inline-flex items-center gap-2 px-4 py-2 rounded-lg text-[13px] font-semibold font-body cursor-pointer bg-accent text-accent-fg border-none hover:bg-accent-hover transition-colors disabled:opacity-60"
          >
            <Download size={14} />
            {exportStatus.type === 'loading'
              ? i18nT('pages.overview.portabilityTab.generating')
              : memoryOnly
                ? i18nT('pages.overview.portabilityTab.download_memory_export_zip')
                : i18nT('pages.overview.portabilityTab.download_export_zip')}
          </button>
          {exportStatus.msg && exportStatus.type !== 'error' && (
            <span className={`text-[12px] inline-flex items-center gap-1 ${exportStatus.type === 'ok' ? 'text-ok' : 'text-muted'}`}>
              {exportStatus.type === 'ok' && <CheckCircle size={12} />}
              {exportStatus.msg}
            </span>
          )}
        </div>
        {/* No hand-off: the import card below may hold a chosen archive and its
            `preview`, neither saved anywhere durable. The hand-off unmounts this
            tab, and a `File` cannot be restored programmatically. */}
        {exportStatus.type === 'error' && (
          <ErrorNotice variant="inline" message={exportStatus.msg} className="mt-3" testId="portability-export-error" />
        )}
        <WarnLine msg={exportTooLarge} testId="portability-export-too-large" lineRef={sizeLine} />
        <WarnLine msg={exportWarning} testId="portability-export-warning" />
        <WarnLine msg={exportAppsWarning} testId="portability-export-apps-warning" />
        <WarnLine msg={exportChatsSkipped} testId="portability-export-chats-skipped" />
      </Card>
      </fieldset>

      <Card>
        <CardTitle>
          {memoryImport
            ? i18nT('pages.overview.portabilityTab.import_memory_title')
            : i18nT('pages.overview.portabilityTab.import_configuration')}
        </CardTitle>
        <p className="text-muted text-[13px] mb-3">
          {memoryImport
            ? i18nT('pages.overview.portabilityTab.import_memory_description')
            : i18nT('pages.overview.portabilityTab.upload_a_kirocrew_export_zip_to_restore_settings')}
        </p>
        {/* Above the Import button, so the option is read before the commit.
            Under Replace the box is off and looks it, like the export's chat box. */}
        <div className="flex items-center gap-1.5 mb-3">
          <label className={`flex min-h-11 items-center gap-2 text-[13px] ${
            previewMemoryOnly || mode === 'replace' ? 'cursor-not-allowed' : 'cursor-pointer'
          } ${mode === 'replace' && !previewMemoryOnly ? 'text-muted' : ''}`}>
            <input
              type="checkbox"
              aria-label={i18nT('pages.overview.portabilityTab.import_memory_only')}
              className="h-4 w-4 shrink-0 accent-accent disabled:opacity-40"
              checked={memoryImport && effectiveMode === 'merge'}
              disabled={previewMemoryOnly || mode === 'replace' || importStatus.type === 'loading'}
              onChange={event => setImportMemoryOnly(event.target.checked)}
            />
            {i18nT('pages.overview.portabilityTab.import_memory_only')}
          </label>
          <InfoTip text={previewMemoryOnly
            ? i18nT('pages.overview.portabilityTab.archive_memory_only')
            : i18nT('pages.overview.portabilityTab.import_memory_only_hint')} />
        </div>
        {effectiveMode === 'replace' && (
          <>
            {/* Off by default: a Replace keeps this install's config.json, config.local.json
                and hooks.json unless this is ticked. */}
            <div className="flex items-center gap-1.5 mb-3">
              <label className="flex min-h-11 cursor-pointer items-center gap-2 text-[13px] has-[:disabled]:cursor-not-allowed has-[:disabled]:text-muted">
                <input
                  type="checkbox"
                  aria-label={i18nT('pages.overview.portabilityTab.import_include_settings')}
                  className="h-4 w-4 shrink-0 accent-accent disabled:opacity-40"
                  checked={includeSettings}
                  disabled={importStatus.type === 'loading'}
                  onChange={event => setIncludeSettings(event.target.checked)}
                />
                {i18nT('pages.overview.portabilityTab.import_include_settings')}
              </label>
              <InfoTip text={i18nT('pages.overview.portabilityTab.import_include_settings_tip')} />
            </div>
            {includeSettings && preview && (
              <p className="text-text text-[12px] mb-3">{i18nT('pages.overview.portabilityTab.replace_settings_foreign_archive')}</p>
            )}
          </>
        )}
        <div className="flex items-center gap-3 flex-wrap">
          <label {...uiLocation('backup.import-file')} htmlFor="portability-import-file" className={`inline-flex items-center gap-2 px-4 py-2 rounded-lg text-[13px] font-semibold font-body bg-bg-elevated border border-border transition-colors ${checking ? 'cursor-not-allowed opacity-60' : 'cursor-pointer hover:border-accent'}`}>
            <Upload size={14} />
            {i18nT('pages.overview.portabilityTab.choose_file')}
            <input
              id="portability-import-file"
              ref={fileRef}
              type="file"
              accept=".zip"
              aria-label={i18nT('pages.overview.portabilityTab.choose_import_file')}
              // One check at a time, so an older answer cannot replace a newer file's.
              disabled={checking}
              onChange={handleFileChange}
              className="hidden"
            />
          </label>
          <SimpleSelect
            aria-label={i18nT('pages.overview.portabilityTab.mode')}
            options={['merge', 'replace']}
            optionLabels={[i18nT('pages.overview.portabilityTab.merge'), i18nT('pages.overview.portabilityTab.replace')]}
            optionSublines={[i18nT('pages.overview.portabilityTab.merge_line'), i18nT('pages.overview.portabilityTab.replace_line')]}
            wrapSublines
            contentClassName="min-w-[min(20rem,calc(100vw-2rem))]"
            triggerContent={effectiveMode === 'merge' ? i18nT('pages.overview.portabilityTab.merge') : i18nT('pages.overview.portabilityTab.replace')}
            value={effectiveMode}
            disabled={previewMemoryOnly}
            onChange={v => {
              setMode(v as 'merge' | 'replace')
              if (v === 'replace') setImportMemoryOnly(false)
              else setIncludeSettings(false)
            }}
          />
          <button
            onClick={handleImport}
            disabled={held || !preview || importStatus.type === 'loading'}
            className="inline-flex items-center gap-2 px-4 py-2 rounded-lg text-[13px] font-semibold font-body cursor-pointer bg-accent text-accent-fg border-none hover:bg-accent-hover transition-colors disabled:opacity-40 disabled:cursor-not-allowed"
          >
            <FileArchive size={14} />
            {importStatus.type === 'loading' ? i18nT('pages.overview.portabilityTab.importing') : i18nT('pages.overview.portabilityTab.import')}
          </button>
        </div>
        {checking && (
          <div role="status" data-testid="portability-preview-checking" className="mt-3 text-[12px] text-muted inline-flex items-center gap-1">
            <Loader2 size={12} className="animate-spin" aria-hidden="true" />
            {i18nT('pages.overview.portabilityTab.checking_archive')}
          </div>
        )}

        {preview && (() => {
          // In a memory import, rows outside memory are named but marked skipped,
          // so the preview says what will load rather than what the file holds.
          const skipped = memoryImport
            ? <span data-testid="portability-preview-skipped" className="text-muted"> {i18nT('pages.overview.portabilityTab.archive_item_skipped')}</span>
            : null
          const outside = memoryImport ? 'text-muted' : undefined
          return (
          <div className="mt-3 p-3 rounded-lg bg-bg-elevated border border-border text-[12px] font-mono space-y-1">
            <div className="font-semibold text-text mb-1">{i18nT('pages.overview.portabilityTab.archive_contents')}</div>
            {preview.contents['config.json'] != null && <div className={outside}>{i18nT('pages.overview.portabilityTab.config')} {fmtBytes(preview.contents['config.json'])}{skipped}</div>}
            {preview.contents['memory.db'] != null && <div>{i18nT('pages.overview.portabilityTab.memory_db')} {fmtBytes(preview.contents['memory.db'])}</div>}
            {preview.contents['crons.json'] != null && <div className={outside}>{i18nT('pages.overview.portabilityTab.crons')} {fmtBytes(preview.contents['crons.json'])}{skipped}</div>}
            {preview.contents.workspace_files != null && (
              <div>
                {previewMemoryOnly
                  ? i18nT('pages.overview.portabilityTab.archive_memory_files', { count: preview.contents.workspace_files })
                  : memoryImport
                    // A whole archive imported memory only loads just its memory and knowledge folders.
                    ? i18nT('pages.overview.portabilityTab.archive_workspace_memory_only', { count: preview.contents.workspace_files })
                    : `${i18nT('pages.overview.portabilityTab.workspace_files')} ${preview.contents.workspace_files}`}
              </div>
            )}
            {preview.contents.skill_count != null && (
              // A Merge never installs an archive's skills, so the row is marked
              // not imported there, as memory-only marks every row outside memory.
              <div className={memoryImport || effectiveMode === 'merge' ? 'text-muted' : undefined}>
                {i18nT('pages.overview.portabilityTab.skills')} {preview.contents.skill_count}
                {skipped ?? (effectiveMode === 'merge'
                  ? <span data-testid="portability-preview-skills-held" className="text-muted"> {i18nT('pages.overview.portabilityTab.archive_item_skipped')}</span>
                  : null)}
              </div>
            )}
            {preview.contents.plan_memory_files != null && <div className={outside}>{i18nT('pages.overview.portabilityTab.plan_memory_files')} {preview.contents.plan_memory_files}{skipped}</div>}
            {preview.contents.session_count != null
              ? <div className={outside}>{i18nT('pages.overview.portabilityTab.chats_count', { chats: preview.contents.session_count })}{skipped}</div>
              : !memoryImport && <div data-testid="portability-preview-no-chats" className="text-muted">{i18nT('pages.overview.portabilityTab.archive_has_no_chats')}</div>}
            {/* Each template installs only when ticked; one already installed
                here is shown but cannot be ticked, because an import never
                writes over it. */}
            {!memoryImport && (bundledTemplates.length > 0 || bundledTemplatesMore > 0) && (
              <fieldset data-testid="portability-preview-templates" className="pt-1">
                <legend className="text-text">{i18nT('pages.overview.portabilityTab.archive_agent_templates')}</legend>
                {bundledTemplates.map(row => (
                  <div key={row.name}>
                  <label className={`flex min-h-11 items-center gap-2 ${row.exists ? 'cursor-not-allowed text-muted' : 'cursor-pointer'}`}>
                    <input
                      type="checkbox"
                      aria-label={row.name}
                      aria-describedby={row.declares || row.declares_omitted || !row.exists ? `portability-template-declares-${row.name}` : undefined}
                      className="h-4 w-4 shrink-0 accent-accent disabled:opacity-40"
                      checked={!row.exists && pickedTemplates.includes(row.name)}
                      disabled={row.exists || importStatus.type === 'loading'}
                      onChange={event => setPickedTemplates(current => event.target.checked
                        ? [...current.filter(n => n !== row.name), row.name]
                        : current.filter(n => n !== row.name))}
                    />
                    {row.name}
                    {row.exists && <span className="text-muted">({i18nT('pages.overview.portabilityTab.archive_agent_template_exists')})</span>}
                  </label>
                  {/* Whole and unboxed: what the tick lets run is read before it is ticked. */}
                  {row.declares && (
                    <div data-testid={`portability-preview-template-declares-${row.name}`} className="pl-6 pb-2">
                      <div id={`portability-template-declares-${row.name}`} className="text-muted">
                        {i18nT('pages.overview.portabilityTab.archive_agent_template_declares')}
                      </div>
                      {/* Per line: JSON.stringify already escaped C0 inside strings, so each newline is layout.
                          It leaves U+2028 and U+2029 raw, which the browser draws blank or not at all, so those get the same %XX escape. */}
                      <pre className="whitespace-pre-wrap break-all text-text">{JSON.stringify(row.declares, null, 2).split('\n').map(line => escapeInvisibleChars(line).replace(/[\p{Zl}\p{Zp}]/gu, encodeURIComponent)).join('\n')}</pre>
                    </div>
                  )}
                  {row.declares_omitted && (
                    <div data-testid={`portability-preview-template-declares-omitted-${row.name}`} className="pl-6 pb-2">
                      <div id={`portability-template-declares-${row.name}`} className="text-muted">
                        {i18nT('pages.overview.portabilityTab.archive_agent_template_declares_omitted', { name: row.name })}
                      </div>
                    </div>
                  )}
                  {!row.exists && !row.declares && !row.declares_omitted && (
                    <div data-testid={`portability-preview-template-declares-none-${row.name}`} className="pl-6 pb-2">
                      <div id={`portability-template-declares-${row.name}`} className="text-muted">
                        {i18nT('pages.overview.portabilityTab.archive_agent_template_declares_none')}
                      </div>
                    </div>
                  )}
                  </div>
                ))}
                {bundledTemplatesMore > 0 && (
                  <div data-testid="portability-preview-templates-more" className="text-muted">
                    {i18nT('pages.overview.portabilityTab.archive_agent_templates_more', { templates: bundledTemplatesMore })}
                  </div>
                )}
              </fieldset>
            )}
            <div className="pt-1 border-t border-border mt-1 text-muted">
              {i18nT('pages.overview.portabilityTab.created_from', { date: fmtDateTime(preview.created_at), origin: `${preview.user}@${preview.hostname}` })}
            </div>
          </div>
          )
        })()}

        {/* No hand-off: the chosen archive lives in the file input above and in
            `preview`, neither of which is saved anywhere durable. The hand-off
            unmounts this tab, and a `File` cannot be restored programmatically,
            so the user would have to pick the archive again. */}
        <ErrorNotice variant="inline" message={previewError} className="mt-3" testId="portability-preview-error" />

        {/* No hand-off: same unsaved archive selection as the preview error
            above. Only the failure branch moves to `ErrorNotice`; the success
            and progress lines are not errors and must not be dressed as one. */}
        {importStatus.type === 'error'
          ? <ErrorNotice variant="inline" message={importStatus.msg} className="mt-3" testId="portability-import-error" />
          : importStatus.msg && (
            <div className={`mt-3 text-[12px] inline-flex items-center gap-1 ${importStatus.type === 'ok' ? 'text-ok' : 'text-muted'}`}>
              {importStatus.type === 'ok' && <CheckCircle size={12} />}
              {importStatus.msg}
            </div>
          )}
        {/* No hand-off: the same unsaved archive selection as the import error
            above -- the chosen file cannot be restored after this tab unmounts. */}
        {importErrors.map((e, i) => (
          <ErrorNotice key={i} variant="inline" message={e} className="mt-3" testId="portability-import-refused" />
        ))}
        {chatLines.length > 0 && (
          <div className="flex flex-col items-start">
            {chatLines.map((line, i) => (
              <div key={i} role="status" data-testid="portability-import-chats" className="mt-3 text-[12px] text-muted">
                {line}
              </div>
            ))}
          </div>
        )}
        {importWarnings.length > 0 && (
          <div className="flex flex-col items-start">
            {importWarnings.map((w, i) => <WarnLine key={i} msg={w} testId="portability-import-warning" />)}
          </div>
        )}
      </Card>
      {confirmDialog}
    </div>
  )
}
