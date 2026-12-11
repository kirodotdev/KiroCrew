import type { ReactNode } from 'react'
import { useRefreshScheduler } from '../hooks/useRefreshScheduler'
import { InAppLinksProvider } from './InAppLinks'
import KiroPrerequisiteGate from './KiroPrerequisiteGate'

export default function DashboardBootstrap({ children }: { children: ReactNode }) {
  // This must mount outside the prerequisite gate: a stale access cookie may
  // otherwise prevent App from mounting the scheduler that repairs that cookie.
  useRefreshScheduler()
  // In-app recovery links work only inside the app: the gate's own screens
  // (the prerequisite gate, Harness setup) render outside this provider.
  return <KiroPrerequisiteGate><InAppLinksProvider>{children}</InAppLinksProvider></KiroPrerequisiteGate>
}
