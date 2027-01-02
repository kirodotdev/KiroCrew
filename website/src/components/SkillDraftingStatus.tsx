import { useQuery } from '@tanstack/react-query'
import { Loader2 } from 'lucide-react'
import { api } from '../api/client'
import { fmtDateTime } from '../i18n/format'
import { i18nT } from '../i18n/t'
import ErrorNotice from './ErrorNotice'
import { reportForError } from '../utils/errorReport'

/** One line while the gateway drafts skill proposals, in the Skills tab and the bell.
 *  Reads the review queue's own query, which `skills.drafting_changed` refreshes.
 *  `reportsFailure`: say a read failed (`askAgent` as in `ErrorNotice`); the Capabilities rail does so where it shows.
 *  `showsLast`: between passes, say when the last one ended. A clock time: a ticking age would be read out again and again. */
export default function SkillDraftingStatus({ className = '', reportsFailure = false, askAgent = false, showsLast = false }: { className?: string; reportsFailure?: boolean; askAgent?: boolean; showsLast?: boolean }) {
  const { data, error } = useQuery<{ drafting?: boolean; last_check?: { at: number; found: boolean } | null }>({
    queryKey: ['skills-pending'],
    queryFn: () => api.skillsPending(),
    // As the review queue: the interval covers a frame missed while the socket was down.
    refetchInterval: 30000,
    staleTime: 0,
    refetchOnMount: 'always',
  })
  // A failed re-read keeps the old `data`, so the failure is answered first.
  const failure = reportsFailure ? error : null
  const drafting = !error && !!data?.drafting
  const last = showsLast && !error && !drafting ? data?.last_check : null
  // The region is mounted even when empty: a screen reader announces only a change inside one already there.
  // The notice stays outside it: it is a live region of its own, and nesting the two could read it out twice.
  return (
    <div className={failure || drafting || last ? className : undefined}>
      {failure && <ErrorNotice askAgent={askAgent} variant="inline" impact="minor" title={i18nT('pages.capabilitiesPage.skills_awaiting_review_failed')} message={failure.message} report={reportForError(failure)} messagePlacement="below" />}
      <div role="status">{drafting && <span className="flex items-center gap-2 text-[12px] text-muted">
        <Loader2 size={14} className="animate-spin shrink-0" aria-hidden="true" />
        <span className="min-w-0">{i18nT('pages.overview.skillsTab.drafting_status')}</span>
      </span>}
      {last && <span className="text-[12px] text-muted">{last.found
        ? i18nT('pages.overview.skillsTab.last_check', { when: fmtDateTime(last.at) })
        : i18nT('pages.overview.skillsTab.last_check_none', { when: fmtDateTime(last.at) })}</span>}</div>
    </div>
  )
}
