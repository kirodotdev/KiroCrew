import { Link } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { api } from '../api/client'
import { i18nT } from '../i18n/t'
import { useHeldReadError } from '../utils/queryReadFailed'
import ErrorNotice from './ErrorNotice'
import { reportForError } from '../utils/errorReport'

/** The list of open requests the shell already keeps: every approval frame and
 *  every reconnect refreshes it. With no run in flight it is not read. */
function useApprovals(running: boolean) {
  return useQuery({ queryKey: ['global-approvals'], queryFn: () => api.approvals(), enabled: running })
}

/** The approval request that this scheduled job's run has open, as the address of
 *  its row under Notifications. A failed read is `JobApprovalsError`'s to say. */
export function useJobApproval(jobId: string, running: boolean): string | null {
  const request = useApprovals(running).data?.find(a => a.job_id === jobId)
  // The address of the request's own row, on purpose: a person answers it there. For a
  // row they dismissed, Notifications opens with none selected.
  return request ? `/notifications?note=${request.ts}` : null
}

/** The way to that request. A job's row opens on a press, so this press stays its own. */
export function JobApprovalLink({ to }: { to: string }) {
  return <Link to={to} className="text-[12px] text-accent hover:underline" onClick={e => e.stopPropagation()}>{i18nT('pages.overview.skillsTab.review')}</Link>
}

/** The list could not be read, so a run shown as running may be waiting for the person.
 *  Stays through a new try, until one succeeds. */
export function JobApprovalsError({ running }: { running: boolean }) {
  const { failed, error } = useHeldReadError(useApprovals(running))
  if (!running || !failed) return null
  // askAgent on: no draft to lose. The job list has none, and the job dialog's Logs tab
  // is drawn in place of its form, whose draft lives only while the form is mounted.
  return <ErrorNotice impact="partial" className="mb-2" title={i18nT('commandCenter.approvals')} message={error instanceof Error && error.message ? error.message : i18nT('components.agentSelector.retrying')} report={reportForError(error)} askAgent testId="job-approvals-error" />
}
