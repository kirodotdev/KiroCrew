/**
 * What a host shows in place of the crew editor when the lazy `CrewEditorModal`
 * chunk failed to download (the gateway restarted, a tunnel dropped, the tab is
 * offline). Both hosts keep the editor mounted while it is closed, so its chunk
 * is fetched when the page mounts, before anyone opens the editor. Without its
 * own boundary that rejection reached the route boundary and replaced the whole
 * page. `CrewEditorChunkBoundary` keeps the failure invisible until an edit is
 * asked for, then shows this dialog over the page.
 *
 * Reload is the only recovery offered: Chromium keeps a failed dynamic import in
 * its module map, so importing the chunk again in this tab fails at once with no
 * new request. Like the loading dialog, this stays out of the editor's chunk.
 */
import { type ReactNode } from 'react'
import ErrorBoundary from '../ErrorBoundary'
import ErrorNotice from '../ErrorNotice'
import { Btn } from '../ui'
import { i18nT } from '../../i18n/t'
import { coversPaneProps } from '../../hooks/paneVisibility'

function CrewEditorChunkFailed({ error, onClose }: { error: Error; onClose: () => void }) {
  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-bg/60 p-safe"
      role="dialog"
      aria-modal="true"
      aria-label={i18nT('components.appHost.failed_to_load')}
      data-testid="crew-editor-chunk-failed"
      {...coversPaneProps}
    >
      <ErrorNotice
        className="max-w-md"
        title={i18nT('components.appHost.failed_to_load')}
        message={error.message}
        footer={(
          <div className="flex items-center gap-2">
            <Btn onClick={() => window.location.reload()}>{i18nT('components.errorBoundary.reload_page')}</Btn>
            <Btn onClick={onClose}>{i18nT('components.dialog.close')}</Btn>
          </div>
        )}
      />
    </div>
  )
}

export default function CrewEditorChunkBoundary({ editing, onClose, children }: {
  /** Whether an edit has been asked for; until then a failed load draws nothing. */
  editing: boolean
  onClose: () => void
  children: ReactNode
}) {
  return (
    <ErrorBoundary
      scope="crew-editor-chunk"
      fallback={(error) => (editing ? <CrewEditorChunkFailed error={error} onClose={onClose} /> : null)}
    >
      {children}
    </ErrorBoundary>
  )
}
