import { useState, useMemo, useRef, useEffect, useId } from 'react'
import { ChevronDown, ChevronUp } from 'lucide-react'
import { useTheme, type CustomThemeData, CUSTOM_THEMES_CHANGED_EVENT } from '../hooks/useTheme'
import { Input, Btn } from './ui'
import { api } from '../api/client'
import { applyThemeCss, exampleThemeCss, parseThemeCss, refusedLabel, themeVarsToCss } from '../lib/themeCssImport'
import { themeDesignPrompt } from '../lib/themeDesign.prompt'
import { copyToClipboard } from '../utils/clipboard'
import { askAppConfirm } from '../lib/appConfirm'

import { fmtList } from '../i18n/format'
import { i18nT } from '../i18n/t'
import { reportForError, type ErrorReport } from '../utils/errorReport'
import ErrorNotice from './ErrorNotice'
import TruncatedText from './TruncatedText'
/* ── CSS variable groups for the color picker ── */

/**
 * Catalog KEY for each group heading and each CSS-variable row label.
 *
 * Keys, not strings: `VAR_GROUPS` below is evaluated at module load, so an
 * `i18nT()` call there would freeze whatever language was active at boot and
 * never re-resolve on a language switch. Both lookups happen in
 * `ColorModeEditor`, which runs during render.
 *
 * Shaped as flat `Record`s of full literal keys and indexed inline at the
 * `i18nT()` call, because that is the form `scripts/check-i18n-keys.mjs` can
 * resolve statically — a key it cannot resolve is a key it cannot verify exists.
 *
 * The CSS custom-property names themselves (`--bg`, `--accent-hover`) are NOT in
 * here: they are the identifiers the theme JSON, the stylesheet and
 * `ALLOWED_CSS_VARS` in `hooks/themeCss.ts` agree on, so they are data. Only
 * the human labels beside them are copy.
 */
const VAR_GROUP_LABEL_KEY: Record<string, string> = {
  backgrounds: 'components.themeEditor.group_backgrounds',
  text: 'components.themeEditor.group_text_muted',
  borders: 'components.themeEditor.group_borders',
  accent: 'components.themeEditor.group_accent',
  status: 'components.themeEditor.group_status',
}

const VAR_LABEL_KEY: Record<string, string> = {
  '--bg': 'components.themeEditor.var_bg',
  '--bg-accent': 'components.themeEditor.var_bg_accent',
  '--bg-elevated': 'components.themeEditor.var_bg_elevated',
  '--bg-hover': 'components.themeEditor.var_bg_hover',
  '--card': 'components.themeEditor.var_card',
  '--card-fg': 'components.themeEditor.var_card_text',
  '--panel': 'components.themeEditor.var_panel',
  '--panel-strong': 'components.themeEditor.var_panel_strong',
  '--text': 'components.themeEditor.var_text',
  '--text-strong': 'components.themeEditor.var_text_strong',
  '--muted': 'components.themeEditor.var_muted',
  '--muted-strong': 'components.themeEditor.var_muted_strong',
  '--border': 'components.themeEditor.var_border',
  '--border-strong': 'components.themeEditor.var_border_strong',
  '--border-hover': 'components.themeEditor.var_border_hover',
  '--accent': 'components.themeEditor.var_accent',
  '--accent-hover': 'components.themeEditor.var_accent_hover',
  '--ring': 'components.themeEditor.var_ring',
  '--ok': 'components.themeEditor.var_ok',
  '--warn': 'components.themeEditor.var_warning',
  '--danger': 'components.themeEditor.var_danger',
  '--info': 'components.themeEditor.var_info',
  '--aim': 'components.themeEditor.var_aim',
}

/**
 * Picker layout: group id plus the CSS variables that group edits, in display
 * order.
 *
 * `id` is a stable slug rather than the English heading because the heading is
 * also the accordion's expanded-state identity and its React key — keying either
 * on display copy would silently change both under a language switch.
 */
export const VAR_GROUPS: { id: string; vars: string[] }[] = [
  {
    id: 'backgrounds',
    vars: [
      '--bg', '--bg-accent', '--bg-elevated', '--bg-hover',
      '--card', '--card-fg', '--panel', '--panel-strong',
    ],
  },
  { id: 'text', vars: ['--text', '--text-strong', '--muted', '--muted-strong'] },
  { id: 'borders', vars: ['--border', '--border-strong', '--border-hover'] },
  { id: 'accent', vars: ['--accent', '--accent-hover', '--ring'] },
  { id: 'status', vars: ['--ok', '--warn', '--danger', '--info', '--aim'] },
]

/** Extract current CSS variable values from the active theme */
export function getCurrentThemeVars(): Record<string, string> {
  const computed = getComputedStyle(document.documentElement)
  const result: Record<string, string> = {}
  for (const group of VAR_GROUPS) {
    for (const key of group.vars) result[key] = computed.getPropertyValue(key).trim()
  }
  // Extra vars not in groups
  const extras = [
    '--card-hl', '--chrome', '--accent-subtle', '--accent-glow',
    '--ok-subtle', '--warn-subtle', '--danger-subtle', '--aim-subtle',
    '--clarify', '--clarify-subtle',
    '--diff-add', '--diff-add-text', '--diff-del', '--diff-del-text',
    '--diff-hunk', '--diff-hunk-text', '--diff-meta-text',
    '--shadow-sm', '--shadow-md', '--shadow-lg',
    '--term-magenta', '--term-cyan',
  ]
  for (const k of extras) result[k] = computed.getPropertyValue(k).trim()
  return result
}

export function toHex(val: string): string {
  if (!val) return '#000000'
  if (/^#[0-9a-fA-F]{6}$/.test(val)) return val
  if (/^#[0-9a-fA-F]{3}$/.test(val)) return '#' + val[1] + val[1] + val[2] + val[2] + val[3] + val[3]
  try {
    const el = document.createElement('div')
    el.style.color = val
    document.body.appendChild(el)
    try {
      const c = getComputedStyle(el).color
      const m = c.match(/rgba?\((\d+),\s*(\d+),\s*(\d+)/)
      if (m) return `#${[m[1], m[2], m[3]].map(n => parseInt(n).toString(16).padStart(2, '0')).join('')}`
    } finally { document.body.removeChild(el) }
  } catch { /* ignore */ }
  return '#000000'
}

export type CreatorMode = 'picker' | 'json' | 'css'

type PickerFields = { name: string; emoji: string; dark: Record<string, string>; light: Record<string, string> }

/**
 * The picker fields a JSON-tab text sets: only those it carries, and none when
 * it does not parse, so the picker keeps whatever the text leaves out.
 */
/** A plain object, the shape a theme's `dark` / `light` colour map must have. */
function isVarMap(v: unknown): v is Record<string, string> {
  return !!v && typeof v === 'object' && !Array.isArray(v)
}

function themeJsonFields(text: string): Partial<PickerFields> {
  try {
    const p = JSON.parse(text)
    const out: Partial<PickerFields> = {}
    // Pasted JSON is untyped: only a string reaches the name and emoji fields,
    // and only a plain object reaches a colour map, so the picker state keeps
    // the types `saveTheme` reads.
    if (typeof p?.name === 'string') out.name = p.name
    if (typeof p?.emoji === 'string') out.emoji = p.emoji
    if (isVarMap(p?.dark)) out.dark = p.dark
    if (isVarMap(p?.light)) out.light = p.light
    return out
  } catch { return {} }
}

/** The JSON-tab text for a picker state; empty when there is nothing to show. */
function themeJson(name: string, emoji: string, dark: Record<string, string>, light: Record<string, string>): string {
  if (!name && !Object.keys(dark).length) return ''
  return JSON.stringify({ name: name || i18nT('components.themeEditor.default_theme_name'), emoji: emoji || '✨', dark, light }, null, 2)
}

/** Shared theme editor state and actions */
export function useThemeEditor() {
  const { addCustomTheme, deleteCustomTheme, loadCustomThemes, customThemes } = useTheme()

  const [editorOpen, setEditorOpen] = useState(false)
  const [editingSlug, setEditingSlug] = useState<string | null>(null)
  const [creatorMode, setCreatorMode] = useState<CreatorMode>('picker')
  const [themeName, setThemeName] = useState('')
  const [themeEmoji, setThemeEmoji] = useState('✨')
  const [darkVars, setDarkVars] = useState<Record<string, string>>({})
  const [lightVars, setLightVars] = useState<Record<string, string>>({})
  const [jsonText, setJsonText] = useState('')
  const [cssText, setCssText] = useState('')
  const [saving, setSaving] = useState(false)
  const [error, setErrorText] = useState('')
  // The failed gateway call behind `error`, for the notice's report: its
  // translated fallback text matches no recorded gateway failure.
  const [errorReport, setErrorReport] = useState<ErrorReport | undefined>(undefined)
  const setError = (message: string, cause?: unknown) => { setErrorText(message); setErrorReport(cause ? reportForError(cause) : undefined) }
  // A save refused by the editor's own checks (bad JSON, no name). It is a
  // hint about the draft, not a failure, so it never reaches `error` or
  // `ErrorNotice`.
  const [hint, setHint] = useState('')
  // True while the delete confirmation is open. The confirmation is a second
  // Modal stacked on the editor's, and both listen for Escape on `window`, so
  // the editor's Modal folds this into its dismissal guard: an Escape that
  // cancels the delete must leave the editor open.
  const [confirmingDelete, setConfirmingDelete] = useState(false)

  const isEditing = editingSlug !== null

  /**
   * Fingerprint of everything the editor collects, key-order independent so a
   * re-keyed var map does not read as an edit.
   */
  const fingerprint = (
    name: string, emoji: string,
    dark: Record<string, string>, light: Record<string, string>, json: string, css = '',
  ) => {
    const stable = (o: Record<string, string>) =>
      Object.keys(o).sort().map(k => `${k}=${o[k]}`).join('\u0000')
    return [name, emoji, stable(dark), stable(light), json, css].join('\u0001')
  }

  /**
   * What the editor held when it opened. A dialog rendering this editor refuses
   * the ACCIDENTAL dismissals (Escape, backdrop click) once the fingerprint has
   * moved, so one habitual keystroke cannot discard a part-filled theme — the
   * explicit exits (the header close button, Cancel) still close. Held in a ref
   * because it is only ever compared against, never rendered.
   */
  const openedWith = useRef('')
  /** The name/emoji comments the Paste CSS tab last read; see `changeCss`. */
  const lastCssMeta = useRef<{ name?: string; emoji?: string }>({})
  const isDirty = useMemo(
    () => editorOpen && fingerprint(themeName, themeEmoji, darkVars, lightVars, jsonText, cssText) !== openedWith.current,
    [editorOpen, themeName, themeEmoji, darkVars, lightVars, jsonText, cssText],
  )

  const openNewTheme = () => {
    const current = getCurrentThemeVars()
    setDarkVars({ ...current }); setLightVars({ ...current })
    setThemeName(''); setThemeEmoji('✨'); setJsonText(''); setCssText(''); setError(''); setHint('')
    lastCssMeta.current = {}
    setEditingSlug(null); setEditorOpen(true); setCreatorMode('picker')
    openedWith.current = fingerprint('', '✨', current, current, '')
  }

  const openEditTheme = async (slug: string) => {
    setError(''); setHint('')
    try {
      const data = await api.themeDetail(slug)
      const json = JSON.stringify(data, null, 2)
      setThemeName(data.name || ''); setThemeEmoji(data.emoji || '🎨')
      setDarkVars(data.dark || {}); setLightVars(data.light || {})
      setJsonText(json); setCssText('')
      lastCssMeta.current = {}
      setEditingSlug(slug); setEditorOpen(true); setCreatorMode('picker')
      openedWith.current = fingerprint(data.name || '', data.emoji || '🎨', data.dark || {}, data.light || {}, json)
    } catch (e: unknown) {
      setError(i18nT('components.themeEditor.failed_to_load_theme_for_editing'), e)
      setEditorOpen(true)
      // Nothing was written before the throw (the fetch is awaited first), so
      // the values still on screen ARE what this failed open shows.
      openedWith.current = fingerprint(themeName, themeEmoji, darkVars, lightVars, jsonText, cssText)
    }
  }

  const closeEditor = () => { setEditorOpen(false); setEditingSlug(null); setError(''); setHint('') }

  /** Live parse of the Paste CSS tab, for its summary line and for Save. */
  const cssImport = useMemo(() => parseThemeCss(cssText), [cssText])

  /**
   * Paste CSS tab edits. A `name:` / `emoji:` comment fills the matching field
   * when the comment itself CHANGES, not on every keystroke, so a name the user
   * retypes after pasting survives later edits to the CSS.
   */
  const changeCss = (text: string) => {
    setCssText(text)
    const { name, emoji } = parseThemeCss(text)
    if (name && name !== lastCssMeta.current.name) setThemeName(name)
    if (emoji && emoji !== lastCssMeta.current.emoji) setThemeEmoji(emoji)
    lastCssMeta.current = { name, emoji }
  }

  const saveTheme = async () => {
    // A paste with no theme variable is a hint the Paste CSS summary already
    // shows inline, not a save failure; Save is disabled in that state too.
    if (creatorMode === 'css' && !cssImport.recognized) return
    setError(''); setHint('')
    // The editor's own checks run before any request and refuse as a hint.
    let parsed: CustomThemeData | null = null
    if (creatorMode === 'json') {
      let value: unknown
      try { value = JSON.parse(jsonText) } catch { setHint(i18nT('components.themeEditor.json_invalid')); return }
      // `null`, a number or an array parses fine but carries no fields, so it
      // gets the same hint as an object with no name.
      const obj = isVarMap(value) ? value as unknown as CustomThemeData : null
      if (typeof obj?.name !== 'string' || !obj.name.trim()) { setHint(i18nT('components.themeEditor.json_needs_name')); return }
      if (!isVarMap(obj.dark) || !isVarMap(obj.light)) { setHint(i18nT('components.themeEditor.json_needs_modes')); return }
      parsed = obj
    } else if (!themeName.trim()) {
      setHint(i18nT('components.themeEditor.theme_name_required')); return
    }
    setSaving(true)
    try {
      if (parsed) {
        if (isEditing) {
          await api.updateTheme(editingSlug!, { name: parsed.name, emoji: parsed.emoji || '🎨', dark: parsed.dark, light: parsed.light })
          await loadCustomThemes(); window.dispatchEvent(new Event(CUSTOM_THEMES_CHANGED_EVENT))
        } else {
          await addCustomTheme({ name: parsed.name, emoji: parsed.emoji || '✨', dark: parsed.dark, light: parsed.light })
        }
      } else {
        // The Paste CSS tab shares the picker's name/emoji fields and lays its
        // declarations over the picker's variables, so both save the same way.
        let dark = darkVars, light = lightVars
        if (creatorMode === 'css') ({ dark, light } = applyThemeCss(cssImport, darkVars, lightVars))
        const payload = { name: themeName.trim(), emoji: themeEmoji.trim() || '✨', dark, light }
        if (isEditing) {
          await api.updateTheme(editingSlug!, payload)
          await loadCustomThemes(); window.dispatchEvent(new Event(CUSTOM_THEMES_CHANGED_EVENT))
        } else {
          await addCustomTheme(payload)
        }
      }
      closeEditor()
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : i18nT('components.themeEditor.failed_to_save_theme'), e)
    } finally { setSaving(false) }
  }

  const handleDelete = async (slug?: string) => {
    const target = slug || editingSlug
    if (!target) return
    // The in-app dialog, not the browser's `confirm()`: see `lib/appConfirm`.
    // It names the theme the way the theme list shows it.
    const name = customThemes.find(t => t.value === `custom-${target}`)?.label ?? target
    setConfirmingDelete(true)
    let ok: boolean
    try {
      ok = await askAppConfirm({
        title: i18nT('components.themeEditor.delete_theme_title'),
        body: i18nT('components.themeEditor.delete_theme_confirm', { name }),
        confirmLabel: i18nT('components.themeEditor.delete_theme_title'),
      })
    } finally { setConfirmingDelete(false) }
    if (!ok) return
    try { await deleteCustomTheme(target); closeEditor() }
    catch (e: unknown) { setError(e instanceof Error ? e.message : i18nT('components.themeEditor.failed_to_delete_theme'), e) }
  }

  const syncJsonToPicker = (text: string) => {
    const p = themeJsonFields(text)
    if (p.name !== undefined) setThemeName(p.name)
    if (p.emoji !== undefined) setThemeEmoji(p.emoji)
    if (p.dark) setDarkVars(p.dark)
    if (p.light) setLightVars(p.light)
  }

  /**
   * Change tab, carrying the edits made on the tab being left. Computed here in
   * one pass rather than as "sync, then read state" because a state setter does
   * not apply until the next render: reading `darkVars` right after syncing the
   * CSS tab would hand the next tab the values from BEFORE the paste.
   */
  const switchMode = (next: CreatorMode) => {
    if (next === creatorMode) return
    let name = themeName, emoji = themeEmoji, dark = darkVars, light = lightVars
    if (creatorMode === 'json') {
      ({ name, emoji, dark, light } = { name, emoji, dark, light, ...themeJsonFields(jsonText) })
    } else if (creatorMode === 'css' && cssImport.recognized) {
      ({ dark, light } = applyThemeCss(cssImport, dark, light))
    }
    setThemeName(name); setThemeEmoji(emoji); setDarkVars(dark); setLightVars(light)
    if (next === 'json') setJsonText(themeJson(name, emoji, dark, light))
    if (next === 'css') setCssText(themeVarsToCss(dark, light))
    setCreatorMode(next)
  }

  const updateDarkVar = (key: string, val: string) => setDarkVars(prev => ({ ...prev, [key]: val }))
  const updateLightVar = (key: string, val: string) => setLightVars(prev => ({ ...prev, [key]: val }))

  return {
    editorOpen, isEditing, editingSlug, creatorMode, setCreatorMode, isDirty, confirmingDelete,
    themeName, setThemeName, themeEmoji, setThemeEmoji,
    darkVars, lightVars, updateDarkVar, updateLightVar,
    jsonText, setJsonText, cssText, changeCss, cssImport, saving, error, errorReport, hint,
    openNewTheme, openEditTheme, closeEditor, saveTheme, handleDelete,
    syncJsonToPicker, switchMode,
  }
}

/* ── Color row input ── */
export function ColorRow({ label, value, onChange }: { label: string; value: string; onChange: (v: string) => void }) {
  const isSimpleColor = /^#[0-9a-fA-F]{3,8}$/.test(value) || /^[a-z]+$/i.test(value)
  return (
    <div className="flex items-center gap-2 py-1">
      <TruncatedText full={label} className="text-[13px] text-muted w-28 shrink-0" />
      {isSimpleColor ? (
        <input type="color" aria-label={i18nT('components.themeEditor.color_picker_for_var', { label })} value={toHex(value)} onChange={e => onChange(e.target.value)}
          className="w-8 h-7 rounded border border-border cursor-pointer bg-transparent shrink-0" />
      ) : (
        <div className="w-8 h-7 rounded border border-border shrink-0" style={{ background: value }} />
      )}
      <input type="text" aria-label={label} value={value} onChange={e => onChange(e.target.value)}
        className="flex-1 min-w-0 bg-bg-elevated border border-border rounded px-2 py-1 text-[13px] text-text font-mono outline-hidden focus-ring"
        spellCheck={false} />
    </div>
  )
}

/* ── Collapsible color group editor ── */
export function ColorModeEditor({ label, vars, onChange }: {
  label: string; vars: Record<string, string>; onChange: (key: string, val: string) => void
}) {
  const [expanded, setExpanded] = useState<string | null>(null)
  // The dark and light editors render side by side, so each needs its own ids.
  const idBase = useId()
  return (
    <div>
      <div className="text-[13px] font-medium text-text-strong mb-2">{label}</div>
      <div className="space-y-1">
        {VAR_GROUPS.map(group => (
          <div key={group.id} className="border border-border rounded-md overflow-hidden">
            <button
              className="w-full flex items-center justify-between px-3 py-1.5 text-[13px] text-muted hover:text-text hover:bg-bg-hover transition-colors cursor-pointer bg-transparent border-none"
              aria-expanded={expanded === group.id}
              aria-controls={`${idBase}-${group.id}`}
              onClick={() => setExpanded(expanded === group.id ? null : group.id)}
            >
              <span>{i18nT(VAR_GROUP_LABEL_KEY[group.id])}</span>
              <span className="flex items-center gap-1">
                {group.vars.slice(0, 5).map(key => (
                  <span key={key} className="w-3 h-3 rounded-sm border border-border"
                    style={{ background: vars[key] || '#000' }} title={`${i18nT(VAR_LABEL_KEY[key])}: ${vars[key] || '?'}`} />
                ))}
                {expanded === group.id
                  ? <ChevronUp size={12} className="ml-1" aria-hidden="true" />
                  : <ChevronDown size={12} className="ml-1" aria-hidden="true" />}
              </span>
            </button>
            {expanded === group.id && (
              <div id={`${idBase}-${group.id}`} className="px-3 pb-2 border-t border-border bg-bg-elevated/50">
                {group.vars.map(key => (
                  <ColorRow key={key} label={i18nT(VAR_LABEL_KEY[key])} value={vars[key] || ''} onChange={val => onChange(key, val)} />
                ))}
              </div>
            )}
          </div>
        ))}
      </div>
    </div>
  )
}

/* ── "Design it with AI" prompt for the Paste CSS tab ── */

/**
 * Copies the theme-design prompt so a user can hand it to any AI chat with a
 * screenshot and paste the CSS reply straight back into this tab. The prompt is
 * also shown in full: a user should be able to read what they are about to send.
 */
export function ThemePromptCallout() {
  const [copied, setCopied] = useState<'idle' | 'ok' | 'failed'>('idle')
  /** Whether the full prompt is shown; a failed copy opens it so it can be selected. */
  const [promptOpen, setPromptOpen] = useState(false)
  const prompt = useMemo(() => themeDesignPrompt(), [])
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  useEffect(() => () => clearTimeout(timer.current), [])

  const copy = async () => {
    // Confirm only what actually landed: a tick over an unchanged clipboard
    // sends the user off to paste nothing.
    const ok = await copyToClipboard(prompt)
    setCopied(ok ? 'ok' : 'failed')
    if (!ok) setPromptOpen(true)
    clearTimeout(timer.current)
    if (ok) timer.current = setTimeout(() => setCopied('idle'), 2500)
  }

  return (
    <div className="mb-3 rounded-md border border-border bg-bg-accent px-3 py-2">
      <div className="flex items-start gap-3">
        <div className="flex-1 min-w-0">
          <div className="text-[13px] font-medium text-text-strong">{i18nT('components.themeEditor.ai_prompt_title')}</div>
          <p className="text-[12px] text-muted mt-0.5 mb-0">{i18nT('components.themeEditor.ai_prompt_help')}</p>
        </div>
        <Btn onClick={() => void copy()} className="shrink-0">
          {copied === 'ok'
            ? i18nT('components.themeEditor.ai_prompt_copied')
            : i18nT('components.themeEditor.ai_prompt_copy')}
        </Btn>
      </div>
      <span className="sr-only" aria-live="polite">
        {copied === 'ok' ? i18nT('components.themeEditor.ai_prompt_copied') : ''}
      </span>
      {/* No hand-off: navigating away would discard the unsaved theme draft. */}
      <ErrorNotice message={copied === 'failed' ? i18nT('components.themeEditor.ai_prompt_copy_failed') : ''} className="mt-2" />
      <details className="mt-1" open={promptOpen} onToggle={e => setPromptOpen(e.currentTarget.open)}>
        <summary className="text-[12px] text-muted cursor-pointer hover:text-text">
          {promptOpen ? i18nT('components.themeEditor.ai_prompt_hide') : i18nT('components.themeEditor.ai_prompt_show')}
        </summary>
        <pre className="mt-1 max-h-48 overflow-auto whitespace-pre-wrap break-words rounded bg-bg-elevated border border-border p-2 text-[11px] font-mono text-text">{prompt}</pre>
      </details>
    </div>
  )
}

/* ── Theme editor panel (used by both DisplayTab and DisplayPanel) ── */
export function ThemeEditorPanel({ editor }: { editor: ReturnType<typeof useThemeEditor> }) {
  const {
    creatorMode, switchMode, isEditing, editingSlug,
    themeName, setThemeName, themeEmoji, setThemeEmoji,
    darkVars, lightVars, updateDarkVar, updateLightVar,
    jsonText, setJsonText, syncJsonToPicker,
    cssText, changeCss, cssImport,
    error, errorReport, hint, saving, saveTheme, closeEditor, handleDelete,
  } = editor

  const tabClass = (mode: CreatorMode) =>
    `px-3 py-1 rounded-md text-[13px] transition-colors cursor-pointer border-none ${creatorMode === mode ? 'bg-accent-subtle text-accent' : 'text-muted hover:text-text bg-transparent'}`

  const nameAndEmoji = (
    <div className="flex gap-2 mb-3">
      <div className="flex-1">
        {/* Control is the custom <Input> (a forwardRef <input>) nested here
            and linked via htmlFor+id; the deprecated label-has-for rule can't
            see through the component wrapper, so scope-disable it. */}
        <label htmlFor="theme-editor-name">
          <span className="text-[12px] text-muted uppercase tracking-[.04em] mb-1 block">{i18nT('components.themeEditor.theme_name')}</span>
          <Input id="theme-editor-name" value={themeName} onChange={e => setThemeName(e.target.value)} placeholder={i18nT('components.themeEditor.my_custom_theme')} />
        </label>
      </div>
      <div className="w-16 shrink-0">
        <label htmlFor="theme-editor-emoji">
          <span className="text-[12px] text-muted uppercase tracking-[.04em] mb-1 block">{i18nT('components.themeEditor.emoji')}</span>
          <Input id="theme-editor-emoji" value={themeEmoji} onChange={e => setThemeEmoji(e.target.value)} placeholder="✨" className="text-center !flex-none w-full" />
        </label>
      </div>
    </div>
  )

  /** At most ten names, so a pasted framework stylesheet stays one readable line.
   *  "N more" is the last item of the same list, so each language places its one
   *  conjunction (de: "a, b und 5 weitere"). */
  const nameList = (names: string[]) => fmtList(
    names.length <= 10
      ? names
      : [...names.slice(0, 10), i18nT('components.themeEditor.css_more_count', { extra: names.length - 10 })],
    { style: 'narrow' },
  )

  const cssCounts = {
    dark: Object.keys(cssImport.dark).length,
    light: Object.keys(cssImport.light).length,
    shared: Object.keys(cssImport.shared).length,
  }

  return (
    <div className="animate-rise">
      <div className="flex items-center gap-2 mb-3">
        <button className={tabClass('picker')} aria-pressed={creatorMode === 'picker'} onClick={() => switchMode('picker')}>
          {i18nT('components.themeEditor.color_picker')}
        </button>
        <button className={tabClass('json')} aria-pressed={creatorMode === 'json'} onClick={() => switchMode('json')} title={i18nT('components.themeEditor.paste_json_title')}>
          {i18nT('components.themeEditor.paste_json')}
        </button>
        <button className={tabClass('css')} aria-pressed={creatorMode === 'css'} onClick={() => switchMode('css')} title={i18nT('components.themeEditor.paste_css_title')}>
          {i18nT('components.themeEditor.paste_css')}
        </button>
        {isEditing && <span className="ml-auto text-[12px] text-muted">{i18nT('components.themeEditor.editing')} {themeName || editingSlug}</span>}
      </div>

      {/* No hand-off: the notice sits beside unsaved form input, and the button
          navigates away — which would discard what the user typed. */}
      <ErrorNotice message={error} report={errorReport} className="mb-3 animate-rise" />
      {/* A refusal from the editor's own checks: guidance about the draft,
          announced politely, never styled as a failure. */}
      <div role="status" className="text-[13px] text-warn empty:hidden mb-3">{hint}</div>

      {creatorMode === 'picker' ? (
        <div>
          {nameAndEmoji}
          <ColorModeEditor label={i18nT('components.themeEditor.dark_mode_colors')} vars={darkVars} onChange={updateDarkVar} />
          <div className="mt-3">
            <ColorModeEditor label={i18nT('components.themeEditor.light_mode_colors')} vars={lightVars} onChange={updateLightVar} />
          </div>
        </div>
      ) : creatorMode === 'css' ? (
        <div>
          <ThemePromptCallout />
          {nameAndEmoji}
          <label htmlFor="theme-editor-css" className="text-[12px] text-muted uppercase tracking-[.04em] mb-1 block">
            {i18nT('components.themeEditor.theme_css')}
          </label>
          <p id="theme-editor-css-help" className="text-[12px] text-muted mb-2 mt-0">{i18nT('components.themeEditor.theme_css_help')}</p>
          <textarea
            id="theme-editor-css"
            aria-label={i18nT('components.themeEditor.theme_css')}
            aria-describedby="theme-editor-css-help theme-editor-css-summary"
            value={cssText} onChange={e => changeCss(e.target.value)}
            placeholder={exampleThemeCss()}
            className="w-full h-56 bg-bg-elevated border border-border rounded-md px-3 py-2 text-[13px] text-text font-mono outline-hidden resize-y focus-ring"
            spellCheck={false}
          />
          {/* Described by the textarea, deliberately not a live region: it is
              re-derived on every keystroke. */}
          <div id="theme-editor-css-summary" className="text-[12px] mt-1 space-y-0.5">
            <div className={cssImport.recognized || cssText.trim() === '' ? 'text-muted' : 'text-warn'}>
              {cssImport.recognized
                ? i18nT('components.themeEditor.css_found_counts', cssCounts)
                : i18nT('components.themeEditor.css_no_variables')}
            </div>
            {cssImport.unknown.length > 0 && (
              <div className="text-warn break-all">
                {i18nT('components.themeEditor.css_ignored_unknown', { names: nameList(cssImport.unknown) })}
              </div>
            )}
            {cssImport.caseMismatch && (
              <div className="text-warn break-all">
                {i18nT('components.themeEditor.css_case_hint', cssImport.caseMismatch)}
              </div>
            )}
            {cssImport.invalid.length > 0 && (
              <div className="text-warn break-all">
                {i18nT('components.themeEditor.css_ignored_invalid', { names: nameList(cssImport.invalid.map(refusedLabel)) })}
              </div>
            )}
            {cssImport.recognized > 0 && cssImport.unknown.length + cssImport.invalid.length > 0 && (
              <div className="text-muted">{i18nT('components.themeEditor.css_skipped_note')}</div>
            )}
          </div>
        </div>
      ) : (
        <div>
          <label htmlFor="theme-editor-json">
            <span className="text-[12px] text-muted uppercase tracking-[.04em] mb-1 block">{i18nT('components.themeEditor.theme_json')}</span>
            <textarea
              id="theme-editor-json"
              aria-label={i18nT('components.themeEditor.theme_json')}
              value={jsonText} onChange={e => setJsonText(e.target.value)}
              onBlur={() => syncJsonToPicker(jsonText)}
              placeholder={i18nT('components.themeEditor.name_my_theme_emoji_dark_bg_12141a_light_bg_fafa')}
              className="w-full h-56 bg-bg-elevated border border-border rounded-md px-3 py-2 text-[13px] text-text font-mono outline-hidden resize-y focus-ring"
              spellCheck={false}
            />
          </label>
        </div>
      )}

      <div className="flex items-center gap-2 mt-3">
        <Btn primary onClick={saveTheme} disabled={saving || (creatorMode === 'css' && !cssImport.recognized)}
          aria-describedby={creatorMode === 'css' && !cssImport.recognized ? 'theme-editor-css-summary' : undefined}>
          {saving ? i18nT('components.themeEditor.saving') : isEditing ? i18nT('components.themeEditor.update_theme') : i18nT('components.themeEditor.save_theme')}
        </Btn>
        <Btn onClick={closeEditor}>{i18nT('components.themeEditor.cancel')}</Btn>
        {isEditing && (
          <button onClick={() => handleDelete()}
            className="ml-auto px-3 py-1.5 rounded-md text-[13px] font-medium cursor-pointer bg-danger/15 border border-danger/40 text-danger-text hover:bg-danger/25 hover:border-danger/60 transition-all">
            {i18nT('components.themeEditor.delete_theme')}
          </button>
        )}
      </div>
    </div>
  )
}
