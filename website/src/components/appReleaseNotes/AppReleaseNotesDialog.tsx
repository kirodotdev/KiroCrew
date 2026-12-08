/**
 * "What's new in your apps": the host-drawn dialog that shows the release notes
 * of up to three installed apps (rfc-app-release-notes §4). It is never the host's
 * own What's new dialog, and it shows nothing that dialog uses to read as the
 * host's: no version line, no update button, no changelog link.
 *
 * The host draws every region but each app's notes: the title, each part's header
 * (glyph and `displayName`), the provenance line naming the app by its install
 * name (a `displayName` is free text and could read "Kiro Crew"; an install name
 * cannot be chosen to match the host or another app), the first-time line, the
 * actions and Close. The notes sit inside a bordered box under their own part's
 * provenance line, rendered with the `appNotes` markdown profile.
 */
import { useRef, type KeyboardEvent, type ReactElement } from 'react'
import { AppWindow, LayoutGrid, X } from 'lucide-react'
import { Trans } from 'react-i18next'
import { useDialogFocusTrap } from '../../hooks/useDialogFocusTrap'
import { appIcon, APP_ICON_NAMES } from '../../apps/appIcons'
import { i18nT } from '../../i18n/t'
import { fmtNumber } from '../../i18n/format'
import Clickable from '../Clickable'
import ErrorNotice from '../ErrorNotice'
import { AppNotesMarkdownRenderer } from '../MarkdownRenderer'
import { RELEASE_DIALOG_FRAME, ReleaseNotesBox } from '../ReleaseNotesDialog'
import { Btn } from '../ui'
import type { AppReleaseNotesPart } from './appReleaseNotesData'

/**
 * An app's glyph: the first page's `icon` when it names one of the host's app
 * glyphs, else the fixed app glyph. Never `Package`, the host's own What's new
 * glyph, and never `iconUrl`, an image the app controls.
 */
export function appNotesGlyph(icon: string): ReactElement {
  if (icon && icon !== 'Package' && APP_ICON_NAMES.includes(icon)) return appIcon(icon)
  return <AppWindow size={16} />
}

/** Keystrokes stay away from the page's global shortcuts, as in the host's own update dialogs. */
function isolateKeys(e: KeyboardEvent) {
  if (e.key !== 'Escape') e.stopPropagation()
}

function AppPart({ part, onOpen, onMute }: { part: AppReleaseNotesPart; onOpen: (name: string) => void; onMute: (name: string) => void }) {
  const omitted = part.omittedKeys.length
  const shortened = part.sections.some(s => s.truncated)
  return (
    <section className="flex flex-col gap-2" data-testid={`app-release-notes-part-${part.name}`} aria-labelledby={`app-release-notes-head-${part.name}`}>
      <h3 id={`app-release-notes-head-${part.name}`} className="flex items-center gap-2 text-sm font-semibold text-text-strong min-w-0">
        <span className="shrink-0 text-muted" aria-hidden="true">{appNotesGlyph(part.glyph)}</span>
        <span className="truncate">{part.displayName}</span>
      </h3>
      <p className="text-[12px] text-muted" data-testid="app-release-notes-provenance">
        <Trans
          i18nKey="components.appReleaseNotes.provenance"
          components={{ mono: <code className="font-mono text-text" translate="no">{part.name}</code> }}
        />
      </p>
      {!part.introduced && (
        <p className="text-[12px] text-text" data-testid="app-release-notes-first-time">
          {i18nT('components.appReleaseNotes.first_time', { name: part.displayName })}
        </p>
      )}
      <ReleaseNotesBox testId={`app-release-notes-body-${part.name}`} className="max-h-[45vh]">
        <div className="flex flex-col gap-4 text-[13px] text-text leading-relaxed">
          {part.sections.map(section => (
            <article key={section.key} data-testid="app-release-notes-section">
              <h4 className="text-lg font-semibold leading-[1.35] text-text-strong break-words">{section.title}</h4>
              <AppNotesMarkdownRenderer content={section.body} />
            </article>
          ))}
        </div>
      </ReleaseNotesBox>
      {omitted > 0 && (
        <p className="text-[12px] text-muted" data-testid="app-release-notes-omitted">
          {i18nT('components.appReleaseNotes.earlier_not_shown', { count: omitted, formatted: fmtNumber(omitted) })}
        </p>
      )}
      {shortened && (
        <p className="text-[12px] text-muted" data-testid="app-release-notes-shortened">
          {part.hasPage
            ? i18nT('components.appReleaseNotes.shortened_open_app', { name: part.displayName })
            : i18nT('components.appReleaseNotes.shortened')}
        </p>
      )}
      <div className="flex flex-wrap gap-2">
        {part.hasPage && (
          <Btn type="button" onClick={() => onOpen(part.name)}>
            {i18nT('components.appReleaseNotes.open_app', { name: part.displayName })}
          </Btn>
        )}
        <Btn type="button" onClick={() => onMute(part.name)}>
          {i18nT('components.appReleaseNotes.mute')}
        </Btn>
      </div>
    </section>
  )
}

/** The open dialog. Mounted only while open, so the focus trap's focus-in and restore follow it. */
export default function AppReleaseNotesDialog({ parts, onClose, onOpen, onMute, muteFailed }: {
  parts: AppReleaseNotesPart[]
  onClose: () => void
  /** Open the app's page; closing first records what was shown. */
  onOpen: (name: string) => void
  onMute: (name: string) => void
  /** The `displayName` of an app whose mute did not save, or ''. */
  muteFailed: string
}) {
  const dialogRef = useRef<HTMLDivElement>(null)
  useDialogFocusTrap(dialogRef, onClose)
  const title = i18nT('components.appReleaseNotes.title')
  return (
    <Clickable className="fixed inset-0 z-[100] flex items-center justify-center bg-bg/60 backdrop-blur-xs animate-rise p-safe" onClick={e => { if (e && e.target === e.currentTarget) onClose() }}>
      {/* eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions -- the handler only stops keystrokes reaching page shortcuts; it performs no action, so there is nothing for a keyboard user to reach */}
      <div ref={dialogRef} role="dialog" aria-modal="true" aria-labelledby="app-release-notes-title" data-testid="app-release-notes-dialog" onKeyDown={isolateKeys} className={`${RELEASE_DIALOG_FRAME} p-6 overflow-y-auto cursor-auto`}>
        <div className="flex justify-between items-center mb-4 shrink-0">
          <h2 id="app-release-notes-title" className="text-sm font-bold text-text-strong">
            <LayoutGrid className="lucide-inline" aria-hidden="true" /> {title}
          </h2>
          <button type="button" aria-label={i18nT('app.close')} className="text-muted text-[13px] cursor-pointer hover:text-text" onClick={onClose}><X className="lucide-inline" /></button>
        </div>
        <div className="flex flex-col gap-6">
          {parts.map(part => <AppPart key={part.name} part={part} onOpen={onOpen} onMute={onMute} />)}
        </div>
        {muteFailed && (
          <ErrorNotice
            variant="inline"
            className="mt-4"
            message={i18nT('components.appReleaseNotes.mute_failed', { name: muteFailed })}
            askAgent
            onHandoff={onClose}
            testId="app-release-notes-mute-failed"
          />
        )}
        <div className="flex justify-end mt-6 shrink-0">
          <Btn type="button" primary onClick={onClose}>{i18nT('app.close')}</Btn>
        </div>
      </div>
    </Clickable>
  )
}
