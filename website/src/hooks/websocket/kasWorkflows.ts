/** Keeps the Kiro Workflows run state (`agent.kas_workflows`) current from the socket.
 *
 *  The gateway sends owner sockets one `kas_workflow_revision` frame each time
 *  the router's revision moves: a run starts, pauses or ends, a step starts or
 *  ends, an approval or a question is raised or answered. Bursts are folded
 *  into a leading and a trailing frame over 250 ms. The frame carries only the
 *  number, so every frame re-reads `GET /api/workflows/kas/state` through the
 *  one query every KAS surface shares (`KAS_STATE_KEY`); nothing re-reads it on
 *  a timer. The revision restarts from 0 in each gateway process, so the
 *  number is never compared, only taken as "something moved".
 *
 *  A frame sent while this tab's socket was down is not replayed, so each
 *  socket open re-reads the state too. A query that is not mounted, or that
 *  is disabled because the gateway does not run KAS workflows, is only marked
 *  stale: no request goes out for it. */
import type { QueryClient } from '@tanstack/react-query'

import { KAS_STATE_KEY } from '../../components/workflows/kas/useKasWorkflows'

export const KAS_WORKFLOW_REVISION_FRAME = 'kas_workflow_revision'

/** Re-read the router's state now. A read already in flight is replaced,
 *  because its answer may predate the change that sent this frame. */
export function refreshKasWorkflowState(queryClient: QueryClient): void {
  void queryClient.invalidateQueries({ queryKey: KAS_STATE_KEY })
}
