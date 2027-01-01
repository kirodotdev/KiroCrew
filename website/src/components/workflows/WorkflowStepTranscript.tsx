/**
 * WorkflowStepTranscript — one script step's kept transcript, read-only.
 *
 * Opened beneath the step's row in the run tree (WorkflowRunTree given a run id,
 * the Runs list). The gateway keeps it in memory only
 * (`workflows/step_transcripts.py`): the step's reasoning and reply text, redacted
 * as they streamed, and each tool call with its status, never a tool's output.
 * Re-read every few seconds while the step runs, once more when it ends, and on
 * every open. Nothing here can write to the step: there is no input.
 */
import { useEffect, useMemo, useRef } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { CheckCircle2, Loader2, XCircle } from 'lucide-react'
import { api } from '../../api/client'
import { refreshDashboardReads } from '../../api/dashboardRefresh'
import { isNotFoundError } from '../../api/apiError'
import ErrorNotice from '../ErrorNotice'
import MarkdownRenderer from '../MarkdownRenderer'
import { extractSteeringAcks } from '../../app-sdk/protocol/steering'
import ThinkingBlock from '../../pages/chat/ThinkingBlock'
import { sliceCodePoints } from '../../utils/codePoints'
import { sanitizeLlmOutput } from '../../utils/sanitize'
import { i18nT } from '../../i18n/t'

/** How often a running step's transcript is read again. */
const POLL_MS = 3000

function ToolStatus({ status, running }: { status?: string; running: boolean }) {
  if (status === 'completed') return <CheckCircle2 size={11} className="text-ok shrink-0" />
  if (status === 'failed' || status === 'refused' || status === 'cancelled' || status === 'canceled') {
    return <XCircle size={11} className="text-danger shrink-0" />
  }
  return running ? <Loader2 size={11} className="text-accent animate-spin shrink-0" /> : null
}

export default function WorkflowStepTranscript({
  runId,
  agentId,
  running,
}: {
  runId: string
  agentId: string
  /** The step is still running: poll, and read "nothing kept yet" as waiting. */
  running: boolean
}) {
  const queryClient = useQueryClient()
  const queryKey = useMemo(() => ['workflowStepTranscript', runId, agentId], [runId, agentId])
  const query = useQuery({
    queryKey,
    queryFn: () => api.workflowStepTranscript(runId, agentId),
    refetchInterval: running ? POLL_MS : false,
    // The app's client keeps data fresh forever; this view must not.
    staleTime: 0,
    retry: false,
  })
  // The step's last words (and what its redactor held) land after the last re-read: read again, after any read still out.
  const wasRunning = useRef(running)
  useEffect(() => {
    if (wasRunning.current && !running) refreshDashboardReads(queryClient, queryKey)
    wasRunning.current = running
  }, [running, queryClient, queryKey])
  if (query.isPending) {
    return <div className="px-3 pb-2 pl-8 flex flex-col gap-1.5 text-[12px] text-muted italic">{i18nT('pages.chat.activityViewer.loading')}</div>
  }
  if (query.isError) {
    if (isNotFoundError(query.error)) {
      return (
        <div className="px-3 pb-2 pl-8 flex flex-col gap-1.5 text-[12px] text-muted italic">
          {running
            ? i18nT('apps.workflows.workflowRunTree.waiting_for_events')
            : i18nT('apps.workflows.workflowRunTree.no_transcript')}
        </div>
      )
    }
    return (
      <div className="px-3 pb-2 pl-8 flex flex-col gap-1.5 text-[12px]">
        <ErrorNotice variant="inline" message={i18nT('apps.workflows.workflowRunTree.transcript_load_failed')} askAgent />
      </div>
    )
  }
  const { entries, dropped } = query.data
  return (
    <div className="px-3 pb-2 pl-8 flex flex-col gap-1.5 text-[12px]" data-testid="workflow-step-transcript">
      {dropped && (
        <div className="text-[11px] text-muted italic">{i18nT('apps.workflows.workflowRunTree.transcript_dropped')}</div>
      )}
      {entries.map((entry, i) =>
        entry.kind === 'thinking' ? (
          <ThinkingBlock key={i} content={sanitizeLlmOutput(entry.text)} />
        ) : entry.kind === 'tool' ? (
          <div key={i} className="flex items-center gap-1.5 font-mono text-muted min-w-0">
            <ToolStatus status={entry.status} running={running} />
            <span className="truncate">{sliceCodePoints(sanitizeLlmOutput(entry.text), 0, 80)}</span>
          </div>
        ) : (
          <div key={i} className="break-words text-muted/90 leading-relaxed">
            <MarkdownRenderer content={sanitizeLlmOutput(extractSteeringAcks(entry.text, { hidePartial: running && i === entries.length - 1 }).cleaned)} softBreaks readOnlyCode />
          </div>
        ),
      )}
    </div>
  )
}
