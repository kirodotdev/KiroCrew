import { useState } from 'react'
import ErrorNotice from './ErrorNotice'
import { useBranding } from '../hooks/useBranding'
import { i18nT } from '../i18n/t'
import { useLanguageGeneration } from '../i18n/useLanguageGeneration'
import { useAppSelector } from '../store'

/**
 * Says that the name on screen for the local dashboard could not be read again,
 * so it may be old. In a remote crew's pane it also says so for the hub, whose
 * name the pane's switcher shows and whose own notice is hidden behind the pane.
 * A gateway whose last answer carried no label has none to doubt, and shows no notice.
 */
export default function BrandingRefreshNotice() {
  const { localName, nameStaleSince } = useBranding()
  const host = useAppSelector(s => s.instances.host)
  return (
    <>
      <NameNotice name={localName} staleSince={nameStaleSince} testId="branding-refresh-notice" read />
      {/* Not `read`: this pane's own outage says nothing about the hub. */}
      <NameNotice name={host?.localLabel ?? ''} staleSince={host?.localLabelStaleSince ?? 0} testId="hub-branding-refresh-notice" read={false} />
    </>
  )
}

/**
 * One notice per run of failures. `staleSince` is the time of the last answer: the
 * same through every retry of a run and new after a success, so it is what a
 * dismissal remembers.
 */
function NameNotice({ name, staleSince, testId, read }: { name: string; staleSince: number; testId: string; read: boolean }) {
  useLanguageGeneration()
  const [dismissed, setDismissed] = useState(0)
  if (!name || !staleSince || dismissed === staleSince) return null
  return (
    // No hand-off: this shows above every page, and opening the chat would drop
    // that page's unsaved input (a settings form, a comment draft).
    <ErrorNotice
      testId={testId}
      className="mx-3 mb-2 mt-[calc(0.5rem+var(--bar-hang,0px))] shrink-0"
      impact="partial"
      read={read}
      message={i18nT('components.brandingRefreshNotice.message', { name })}
      onDismiss={() => setDismissed(staleSince)}
    />
  )
}
