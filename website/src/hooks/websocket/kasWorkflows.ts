/** Keeps the Kiro Workflows run state (`agent.kas_workflows`) and step transcripts current from the socket.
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
 *  A step's own conversation changes without the revision moving (each reply
 *  chunk and tool call), so the gateway sends `kas_step_transcript_changed`
 *  `{workflowId, nodeId}` for it, folded per step over 1 s, and the frame
 *  re-reads that step's transcript, every loop iteration of it included.
 *
 *  A read already out when a frame arrives may answer from before the change.
 *  It is left to answer and show, and read once more after it, however many
 *  frames arrived meanwhile. That rule is `readKasAgain` in
 *  `useKasWorkflows.ts`.
 *
 *  A frame sent while this tab's socket was down is not replayed, so each
 *  socket open re-reads the state, every step transcript and every recipe list
 *  (with the recipe steps kept under it) too, and the engine probe, whose answer
 *  a gateway restart can change. A query that
 *  is not mounted, or that is disabled because the gateway does not run KAS
 *  workflows, is only marked stale: no request goes out for it. */
import type { QueryClient } from '@tanstack/react-query'

import { KAS_ENGINE_KEY, KAS_RECIPES_PREFIX, KAS_STATE_KEY, kasStepTranscriptPrefix, readKasAgain } from '../../components/workflows/kas/useKasWorkflows'

export const KAS_WORKFLOW_REVISION_FRAME = 'kas_workflow_revision'
export const KAS_STEP_TRANSCRIPT_FRAME = 'kas_step_transcript_changed'

/** Re-read the router's state now, so its answer comes from after the change
 *  that sent this frame. */
export function refreshKasWorkflowState(queryClient: QueryClient): void {
  readKasAgain(queryClient, KAS_STATE_KEY)
}

/** Re-read the transcript of the step a `kas_step_transcript_changed` frame
 *  names, so its answer comes from after the change. A frame that names no
 *  run and step is ignored. */
export function refreshKasStepTranscript(queryClient: QueryClient, data: unknown): void {
  const frame = (data ?? {}) as { workflowId?: unknown; nodeId?: unknown }
  if (typeof frame.workflowId !== 'string' || !frame.workflowId) return
  if (typeof frame.nodeId !== 'string' || !frame.nodeId) return
  readKasAgain(queryClient, kasStepTranscriptPrefix(frame.workflowId, frame.nodeId))
}

/** Re-read what a socket that was down may have missed: the engine probe, the state,
 *  every step transcript and every recipe list. The probe has no frame of its own, and
 *  every other read here waits for its answer (`useKasWorkflowsEnabled`). A recipe list
 *  otherwise follows `recipesRevision`, a count a restarted gateway begins again from 0,
 *  so after a restart an equal count can stand for a different set of recipes. */
export function refreshKasWorkflowReads(queryClient: QueryClient): void {
  readKasAgain(queryClient, KAS_ENGINE_KEY)
  refreshKasWorkflowState(queryClient)
  readKasAgain(queryClient, kasStepTranscriptPrefix())
  readKasAgain(queryClient, KAS_RECIPES_PREFIX)
}
