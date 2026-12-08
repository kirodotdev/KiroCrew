/**
 * The App Store's error notice for a `git_unavailable` refusal. Its footer keeps
 * the way forward: git's download page for the gateway host's OS (the refusal's
 * `downloadUrl`) and a Retry that re-runs the same install in place.
 */
import { ExternalLink, RotateCw } from 'lucide-react'
import ErrorNotice from '../ErrorNotice'
import { Btn } from '../ui'
import { i18nT } from '../../i18n/t'
import type { ErrorReport } from '../../utils/errorReport'
import { safeHref } from '../../utils/safeHref'

/** The refusal code `registry_git_preflight.py` answers a git-less host with. */
export const GIT_UNAVAILABLE = 'git_unavailable'

export default function GitMissingNotice({
  name,
  downloadUrl,
  report,
  busy,
  onRetry,
  onDismiss,
}: {
  name: string // The app's display name, already localised.
  downloadUrl: string
  report: ErrorReport | undefined
  busy: boolean // An action is running, so Retry is disabled.
  onRetry: () => void
  onDismiss: () => void
}) {
  const href = downloadUrl ? safeHref(downloadUrl) : null
  return (
    <ErrorNotice
      message={i18nT('pages.appDetailPage.git_missing_refusal', { app: name })}
      report={report}
      askAgent
      onDismiss={onDismiss}
      footer={(
        <div className="flex items-center gap-3 flex-wrap">
          {href && (
            <a href={href} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 text-accent">
              <ExternalLink size={14} aria-hidden /> {i18nT('pages.appDetailPage.download_git')}
            </a>
          )}
          <Btn onClick={onRetry} disabled={busy}>
            <RotateCw size={14} aria-hidden /> {i18nT('pages.appDetailPage.retry')}
          </Btn>
        </div>
      )}
      className="mb-4 animate-rise"
    />
  )
}
