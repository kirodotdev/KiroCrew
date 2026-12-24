/**
 * The settings sections' building blocks, on the dashboard's own Settings
 * primitives (`SettingsSection`, `SettingsCard`, `SettingsInput`,
 * `SettingsToggle`, `SecretField`): the frame with its source badge and save
 * bar, and the fields that edit a section's JSON document.
 */
import { createContext, useContext, useEffect, useId, useState, type ReactNode } from 'react'
import { AnimatePresence, motion } from 'framer-motion'
import { RotateCcw } from 'lucide-react'
import { CopyCommand } from '../../components/agentHarness/CopyCommand'
import ErrorNotice from '../../components/ErrorNotice'
import InfoTip from '../../components/InfoTip'
import StatusNotice from '../../components/StatusNotice'
import { SecretField } from '../../components/SecretField'
import { useConfirm } from '../../components/ConfirmDialog'
import { useSidePanelLeaveGuard } from '../../components/SidePanelLayout'
import { SETTINGS_CONTENT_MAX_W, SettingsField, SettingsGroupHeader, SettingsInput } from '../../components/settings'
import { Btn, FormSkeleton } from '../../components/ui'
import { Badge } from '../Badge'
import { i18nT } from '../../i18n/t'
import { notify } from '../notify'
import { errorText } from '../queries'
import { ago, when } from '../time'
import { ART, ArtMark, type Art } from '../art'
import { ICON_ACTION_ROW_CLS } from '../../utils/touchActions'
import type { StoredSecret } from '../types'
import { type Doc, type SectionEditor, isStored, list, secretValue, setOrDelete, str } from './useSectionEditor'

/** The page's ghost and icon for the settings tab on screen; `SettingsPage` provides it. */
export const SectionArtContext = createContext<Art>(ART.settings)

/**
 * One settings tab's body, under its own header: the tab's ghost, its title,
 * the line saying what it is for, and where its values come from. The layout
 * keeps only a hidden heading (`ownHeader`), so the title is said once.
 */
export function PortalSettingsSection({ title, description, badge, children }: {
  title: string
  description: string
  badge?: ReactNode
  children: ReactNode
}) {
  const art = useContext(SectionArtContext)
  return (
    <>
      <div className={`mb-5 flex items-start gap-3 px-4 pt-2 ${SETTINGS_CONTENT_MAX_W}`} data-testid="settings-hero">
        <ArtMark art={art} size={48} />
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            {/* The layout's hidden h2 names the tab for a screen reader. */}
            <div aria-hidden="true" className="text-2xl font-bold tracking-tight text-text-strong">{title}</div>
            {badge}
          </div>
          <p className="m-0 mt-1 text-sm text-muted">{description}</p>
        </div>
      </div>
      <div className={`${SETTINGS_CONTENT_MAX_W} [&>:not([data-settings-card]):not(:has([data-settings-box]))]:px-4`}>{children}</div>
    </>
  )
}

function SourceBadge({ editor }: { editor: SectionEditor }) {
  const view = editor.view
  if (!view) return null
  const label = view.source === 'saved'
    ? i18nT('kiroCrewServer.settings.source_saved')
    : view.source === 'file' ? i18nT('kiroCrewServer.settings.source_file') : i18nT('kiroCrewServer.settings.source_default')
  // What the label means for the admin about to edit: whether saving here
  // overrides server.json, or already has.
  const meaning = view.source === 'saved'
    ? (view.file_sets ? i18nT('kiroCrewServer.settings.source_saved_file_hint') : i18nT('kiroCrewServer.settings.source_saved_hint'))
    : view.source === 'file' ? i18nT('kiroCrewServer.settings.source_file_hint') : i18nT('kiroCrewServer.settings.source_default_hint')
  return (
    <span className="inline-flex items-center gap-1">
      <Badge variant={view.source === 'saved' ? 'ok' : view.source === 'file' ? 'aim' : 'muted'} title={view.updated_at ? when(view.updated_at) : undefined} data-testid="settings-source">
        {label}
      </Badge>
      <InfoTip text={meaning} />
    </span>
  )
}

/**
 * A group heading with its add button. The button sits at the heading's end
 * where the section has room and under it, on the heading's edge, where it does
 * not: beside it on a phone it squeezed the title and hint into a column two
 * words wide and pushed a long label ("Add service account") past the gutter.
 * Gated on the section's width, not the screen's.
 */
export function GroupHeaderRow({ title, description, action }: { title: string; description?: string; action: ReactNode }) {
  return (
    <div className="@container/group">
      <div className="flex flex-col @[26rem]/group:flex-row @[26rem]/group:items-end @[26rem]/group:gap-3" data-testid="settings-group-header-row">
        <div className="min-w-0 @[26rem]/group:flex-1"><SettingsGroupHeader title={title} description={description} /></div>
        <div className="mb-2 shrink-0 px-4 @[26rem]/group:pl-0 [&_button]:whitespace-nowrap">{action}</div>
      </div>
    </div>
  )
}

/**
 * A section: heading, where its values come from, its form, and the save bar.
 * `outgoing` tidies the draft before it is sent; `extraDirty` counts edits the
 * draft does not hold yet.
 */
export function SectionFrame({ editor, title, description, children, outgoing, readOnly = false, fieldLabels }: {
  editor: SectionEditor
  title: string
  description: string
  children: ReactNode
  outgoing?: (doc: Doc) => Doc
  readOnly?: boolean
  /** The section's labels by setting key, to word a refusal from the server. */
  fieldLabels?: Record<string, string>
}) {
  const { confirm, confirmDialog } = useConfirm()
  const view = editor.view
  useUnsavedGuard(editor, confirm)
  const save = async () => {
    if (await editor.save(outgoing ? outgoing(editor.doc) : editor.doc)) notify(i18nT('kiroCrewServer.settings.saved'))
  }
  const revert = async () => {
    const ok = await confirm({
      title: i18nT('kiroCrewServer.settings.revert_title'),
      body: view?.file_sets ? i18nT('kiroCrewServer.settings.revert_body_file') : i18nT('kiroCrewServer.settings.revert_body_default'),
      confirmLabel: i18nT('kiroCrewServer.settings.revert_confirm'),
    })
    if (ok && await editor.revert()) notify(i18nT('kiroCrewServer.settings.reverted'))
  }
  return (
    <div data-testid="settings-section" className="pb-24">
      <PortalSettingsSection title={title} description={description} badge={<SourceBadge editor={editor} />}>
        {editor.isPending ? <FormSkeleton rows={['field', 'field', 'toggle', 'field']} /> : editor.loadError && !view ? (
          <ErrorNotice
            message={errorText(editor.loadError, i18nT('kiroCrewServer.settings.load_failed'))}
            noHandoffReason="the portal runs no agent"
            actions={<Btn onClick={editor.refetch}>{i18nT('kiroCrewServer.common.retry')}</Btn>}
          />
        ) : (
          // Keyed on the save: fields that hold local state (a secret's typed
          // value, a list's text) start over from what the server answered.
          <div className="flex flex-col gap-4" key={`${view?.updated_at ?? 0}:${view?.source ?? ''}:${editor.generation}`}>
            {view?.source === 'saved' && view.file_sets && <StatusNotice tone="info" message={i18nT('kiroCrewServer.settings.file_also_sets')} />}
            {children}
          </div>
        )}
      </PortalSettingsSection>
      {/* The bar comes up with something to act on (unsaved edits, a refused
          save, or saved values that can be reverted) and goes away with it: a
          greyed Save on every untouched section read as a broken button. */}
      <AnimatePresence initial={false}>
      {view && !readOnly && (editor.dirty || !!editor.saveError || view.source === 'saved') && (
        // On the cards' own edges (they span the content width; only headings
        // take the 16px inset). The status takes its own line on a phone and the
        // buttons one more, right-aligned, never a line each: the section's
        // pb-24 keeps the last field clear of the bar at the end of the scroll.
        <motion.div
          key="save-bar"
          initial={{ opacity: 0, y: 12 }}
          animate={{ opacity: 1, y: 0 }}
          exit={{ opacity: 0, y: 12 }}
          transition={{ duration: 0.18 }}
          className={`sticky bottom-3 z-10 mt-4 ${SETTINGS_CONTENT_MAX_W}`}
          data-testid="settings-save-bar"
        >
          <div className="flex flex-wrap items-center gap-2 rounded-xl border border-border bg-card/95 px-4 py-2.5 shadow-lg backdrop-blur-xs">
            <span className="min-w-0 basis-full text-[12px] text-muted sm:basis-auto sm:flex-1">
              {editor.dirty
                ? i18nT('kiroCrewServer.settings.unsaved')
                : view.updated_at ? i18nT('kiroCrewServer.settings.saved_when', { when: ago(view.updated_at) }) : i18nT('kiroCrewServer.settings.applies_now')}
            </span>
            {/* No hand-off: the form above holds unsaved settings. */}
            <ErrorNotice variant="inline" message={editor.saveError ? readableSettingsError(errorText(editor.saveError, i18nT('kiroCrewServer.settings.save_failed')), fieldLabels) : null} noHandoffReason="unsaved settings draft" />
            <div className="ml-auto flex items-center gap-2 [&_button]:whitespace-nowrap">
              {view.source === 'saved' && !editor.dirty && (
                <Btn onClick={() => { void revert() }} busy={editor.reverting} className="!border-transparent">
                  <RotateCcw className="lucide-inline" aria-hidden="true" />
                  {view.file_sets ? i18nT('kiroCrewServer.settings.revert_file') : i18nT('kiroCrewServer.settings.revert_default')}
                </Btn>
              )}
              {editor.dirty && <Btn onClick={editor.reset}>{i18nT('kiroCrewServer.settings.discard')}</Btn>}
              {(editor.dirty || !!editor.saveError) && (
                <Btn primary disabled={!editor.dirty || editor.saving} busy={editor.saving} onClick={() => { void save() }} data-testid="settings-save">
                  {i18nT('kiroCrewServer.common.save')}
                </Btn>
              )}
            </div>
          </div>
        </motion.div>
      )}
      </AnimatePresence>
      {confirmDialog}
    </div>
  )
}

/**
 * Unsaved edits are not lost by leaving: a settings tab switch, a rail link
 * or an in-app route change asks first (Discard drops the edits and goes on),
 * and a reload or tab close gets the browser's own question.
 */
function useUnsavedGuard(editor: SectionEditor, confirm: ReturnType<typeof useConfirm>['confirm']) {
  const { dirty, reset } = editor
  useSidePanelLeaveGuard(proceed => {
    if (!dirty) return true
    void confirm({
      title: i18nT('kiroCrewServer.settings.leave_title'),
      body: i18nT('kiroCrewServer.settings.leave_body'),
      confirmLabel: i18nT('kiroCrewServer.settings.discard'),
    }).then(ok => {
      if (!ok) return
      reset()
      proceed?.()
    })
    return false
  }, dirty, true)
  useEffect(() => {
    if (!dirty) return
    const warn = (e: BeforeUnloadEvent) => { e.preventDefault(); e.returnValue = '' }
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [dirty])
}

/**
 * A server refusal made readable: the setting's dotted path
 * (`profiles[1].runner.image is required`) becomes the field's own label
 * (`Image is required`) when the form knows it.
 */
export function readableSettingsError(message: string, labels: Record<string, string> = {}): string {
  const m = /^([A-Za-z_][\w-]*(?:\[\d+\])?(?:\.[A-Za-z_][\w-]*(?:\[\d+\])?)*)\s+(.+)$/.exec(message)
  if (!m || !m[1].includes('.')) return message
  const last = m[1].split('.').pop()!.replace(/\[\d+\]$/, '')
  const label = labels[last] ?? last.replace(/_/g, ' ').replace(/^./, c => c.toUpperCase())
  return `${label} ${m[2]}`
}

/** A field's label, marked when the form cannot be saved without it. */
export function requiredLabel(label: string): string {
  return i18nT('kiroCrewServer.common.required_label', { label })
}

/** A text value of the document, removed when emptied. */
export function TextField({ doc, field, onEdit, label, description, multiline, disabled, required, error, placeholder }: {
  doc: Doc
  field: string
  onEdit: (fn: (d: Doc) => void) => void
  label: string
  description?: string
  /** The value in force while the field is empty. */
  placeholder?: string
  multiline?: boolean
  disabled?: boolean
  /** Marked in the label; the form refuses to apply without it. */
  required?: boolean
  /** Why the value was refused, shown under the field and tied to it. */
  error?: string
}) {
  const errorId = useId()
  return (
    <SettingsInput
      label={required ? requiredLabel(label) : label}
      description={description}
      invalidMessageId={error ? errorId : undefined}
      // No hand-off: the field holds the unsaved draft being fixed.
      after={error ? <ErrorNotice id={errorId} variant="inline" message={error} testId="field-error" noHandoffReason="unsaved form field" /> : undefined}
      value={str(doc[field])}
      placeholder={placeholder}
      multiline={multiline}
      disabled={disabled}
      onChange={v => onEdit(d => setOrDelete(d, field, v))}
    />
  )
}

/** A whole number of the document, kept within `min`..`max`. */
export function NumberField({ doc, field, onEdit, label, description, min, max, fallback }: {
  doc: Doc
  field: string
  onEdit: (fn: (d: Doc) => void) => void
  label: string
  description?: string
  min: number
  max: number
  /** The value in force while the field is empty, shown in its place. */
  fallback?: number
}) {
  const value = typeof doc[field] === 'number' ? String(doc[field]) : ''
  return (
    <SettingsInput
      label={label}
      description={description}
      placeholder={fallback === undefined ? undefined : String(fallback)}
      type="number"
      min={min}
      max={max}
      value={value}
      onChange={v => onEdit(d => {
        const n = Number.parseInt(v, 10)
        setOrDelete(d, field, Number.isFinite(n) ? Math.max(min, Math.min(max, n)) : undefined)
      })}
    />
  )
}

/**
 * A list of strings typed comma-separated. The text is kept while typing (a
 * trailing comma must survive a keystroke) and parsed into the document.
 */
export function ListField({ doc, field, onEdit, label, description, lower = false }: {
  doc: Doc
  field: string
  onEdit: (fn: (d: Doc) => void) => void
  label: string
  description?: string
  lower?: boolean
}) {
  const joined = list(doc[field]).join(', ')
  const [text, setText] = useState(joined)
  useEffect(() => {
    // Adopt an outside change (load, discard), never re-format what is being typed.
    setText(current => (parse(current, lower).join(', ') === joined ? current : joined))
  }, [joined, lower])
  return (
    <SettingsInput
      label={label}
      description={description}
      value={text}
      onChange={v => {
        setText(v)
        onEdit(d => setOrDelete(d, field, parse(v, lower)))
      }}
    />
  )
}

function parse(text: string, lower: boolean): string[] {
  return text.split(',').map(s => (lower ? s.trim().toLowerCase() : s.trim())).filter(Boolean)
}

/**
 * A write-only secret of the document. A stored one (`vault:<name>`) shows
 * masked with its hint; typing replaces it (`{set}`), removing deletes it.
 */
export function SecretDocField({ doc, field, onEdit, label, description, secrets }: {
  doc: Doc
  field: string
  onEdit: (fn: (d: Doc) => void) => void
  label: string
  description?: string
  secrets: Record<string, StoredSecret>
}) {
  const current = doc[field]
  const [original] = useState(current)
  const [typed, setTyped] = useState(() => (typeof current === 'string' && !isStored(current) ? current : ''))
  const [cleared, setCleared] = useState(false)
  const stored = isStored(original) ? secrets[original.slice(6)] : undefined
  return (
    <SecretField
      label={label}
      description={description ?? i18nT('kiroCrewServer.settings.secret_hint')}
      isSet={isStored(original)}
      preview={stored?.hint ? `••••${stored.hint}` : '••••••••'}
      value={typed}
      onChange={v => {
        setTyped(v)
        onEdit(d => setOrDelete(d, field, secretValue(v) ?? (isStored(original) ? original : undefined)))
      }}
      cleared={cleared}
      onClearedChange={c => {
        setCleared(c)
        onEdit(d => setOrDelete(d, field, c ? undefined : original))
      }}
    />
  )
}

/** An address to register somewhere else, click to copy. */
export function CopyUrl({ label, url }: { label: string; url: string }) {
  if (!url) return null
  return (
    <SettingsField /* no-config-key: a Kiro Crew Server setting, not a gateway config path */ label={label}>
      <CopyCommand><code>{url}</code></CopyCommand>
    </SettingsField>
  )
}

/** A card's heading row: the name with its badges, a line under it, and its
 *  icon actions. The badges wrap under the name rather than being clipped by
 *  the actions, and on touch the actions are 36px-wide cells
 *  (`ICON_ACTION_ROW_CLS`) instead of 22px glyphs side by side. */
export function CardHead({ title, subtitle, children }: { title: ReactNode; subtitle?: ReactNode; children?: ReactNode }) {
  return (
    <div className="flex items-start gap-3">
      <div className="min-w-0 flex-1">
        <div className="break-words text-[14px] font-semibold text-text-strong" data-testid="card-head-title">{title}</div>
        {subtitle && <div className="mt-0.5 truncate text-[12px] text-muted">{subtitle}</div>}
      </div>
      {children && <div className={`flex shrink-0 items-center ${ICON_ACTION_ROW_CLS}`} data-testid="card-head-actions">{children}</div>}
    </div>
  )
}

/** The title row of a card that carries badges: the name, then the badges,
 *  wrapping onto a second line when they do not fit. */
export const CARD_TITLE_ROW = 'flex flex-wrap items-center gap-x-2 gap-y-1'

/** Disclosure for the rarely changed fields of a card. */
export function Advanced({ children }: { children: ReactNode }) {
  const [open, setOpen] = useState(false)
  return (
    <div>
      <Btn className="!border-transparent !bg-transparent !px-0 text-muted hover:!text-text" aria-expanded={open} onClick={() => setOpen(o => !o)}>
        {open ? i18nT('kiroCrewServer.settings.advanced_hide') : i18nT('kiroCrewServer.settings.advanced_show')}
      </Btn>
      <AnimatePresence initial={false}>
        {open && (
          <motion.div initial={{ height: 0, opacity: 0 }} animate={{ height: 'auto', opacity: 1 }} exit={{ height: 0, opacity: 0 }} className="overflow-hidden">
            <div className="flex flex-col gap-1 pt-1">{children}</div>
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  )
}
