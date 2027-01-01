import type { ReactNode } from 'react'

import { useOwnerOnlyAction } from '../hooks/sharedCrew/useOwnerOnlyAction'
import type { CronJob } from '../types'

/**
 * Tells *children* whether this viewer may not start or resume *job*, nor set it
 * on Trust: a routine works in the owner's apps, so on a shared Crew those are
 * the owner's. Any other job asks the gateway nothing.
 */
export default function RoutineStart({ job, children }: { job?: Pick<CronJob, 'works_in_apps'>; children: (held: boolean) => ReactNode }) {
  return job?.works_in_apps === true ? <Asked>{children}</Asked> : <>{children(false)}</>
}

function Asked({ children }: { children: (held: boolean) => ReactNode }) {
  return <>{children(useOwnerOnlyAction('routines.start'))}</>
}
