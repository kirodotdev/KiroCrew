import type { ReactNode } from 'react'

import { useOwnerOnlyAction } from '../hooks/sharedCrew/useOwnerOnlyAction'
import { useViewerIsNotOwner } from '../hooks/sharedCrew/useSharedCrew'
import { i18nT } from '../i18n/t'
import { reportForError } from '../utils/errorReport'
import ErrorNotice from './ErrorNotice'
import StatusNotice from './StatusNotice'

/**
 * The one line a teammate reads above settings only the Crew's owner changes.
 * Nothing while the gateway has not said who the viewer is, and its error when
 * that read failed, so an owner is never told they are not one. `askAgent` hands
 * that error to an agent, which leaves the page: only a host with nothing to
 * lose there turns it on. `message` names the one thing held where "this" would
 * read as the whole dialog.
 */
export function OwnerOnlyNotice({ askAgent = false, message }: { askAgent?: boolean; message?: string }) {
  const { notOwner, failed, error } = useViewerIsNotOwner()
  if (failed) return <ErrorNotice variant="inline" className="mb-3 settings-row-notice" askAgent={askAgent} report={reportForError(error)} message={error instanceof Error ? error.message : String(error)} />
  if (!notOwner) return null
  return <StatusNotice tone="info" className="mb-3 settings-row-notice" testId="owner-only-notice" message={message ?? i18nT('sharedCrew.owner_only')} />
}

/**
 * Settings only the Crew's owner changes. A teammate reads them with one notice
 * above and every control off; the owner sees the children alone. The fieldset
 * is always there, so the answer arriving never remounts a half-typed draft.
 * Directly in a `SettingsCard`, which pads only its direct children, it is a row.
 *
 * It turns off EVERY control inside. A section a teammate searches or unfolds
 * renders `OwnerOnlyNotice` itself and turns off only its writes.
 */
export default function OwnerOnly({ action, askAgent, message, children }: { action: string; askAgent?: boolean; message?: string; children: ReactNode }) {
  const held = useOwnerOnlyAction(action)
  return (
    <>
      {held && <OwnerOnlyNotice askAgent={askAgent} message={message} />}
      <fieldset role="presentation" disabled={held} className="contents [[data-settings-box]>&]:block [[data-settings-box]>&]:min-w-0">{children}</fieldset>
    </>
  )
}
