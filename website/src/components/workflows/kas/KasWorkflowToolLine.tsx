/**
 * A compact transcript line for KAS's workflow tools OTHER than `run_workflow`
 * (gap 26): validate / inspect / update / save / send-message. The Kiro IDE
 * gives each a bespoke row with a verdict badge and an "Open run" link; Crew
 * otherwise draws the generic tool pill. The launch tool (`run_workflow`) is
 * handled by `KasInlineRunCard` and must win over this.
 *
 * Detection is best-effort from the tool title in the message content plus the
 * tool's persisted output — the gateway stamps no workflow-tool discriminator
 * on the row. A row this cannot
 * classify falls through to the generic line, so a miss never breaks a row.
 *
 * The line opens and closes the call's recorded input and output in the
 * generic line's own panel (`ToolDetails`), with an invalid validate result's
 * errors above it, and the open state is held by the transcript host so a row
 * the virtualised list mounts again stays as the person left it.
 */
import { useId, useState, type ReactNode } from 'react'
import { CheckCircle2, ChevronDown, ChevronRight, FileCog, FileSearch, Workflow, XCircle } from 'lucide-react'

import type { ChatMessage } from '../../../types'
import { useAppDispatch } from '../../../store'
import { openActivityToTab } from '../../../store/chatSlice'
import { useIsPaneScoped, useSlotId } from '../../../providers/SlotContext'
import { Btn } from '../../../components/ui'
import { i18nT } from '../../../i18n/t'
import { ToolDetails } from '../../../pages/chat/ToolDetails'
import { toolRailColor } from '../../../utils/toolRailColor'
import { setKasSelection } from './kasSelection'
import type { KasWorkflowToolKind } from './kasChatParts'

const WF_ID_RE = /"workflowId"\s*:\s*"(wf_[A-Za-z0-9_]+)"/

/** The run a workflow tool acted on, from its persisted input/output JSON. */
function workflowIdOf(message: ChatMessage): string | null {
  for (const key of ['output', 'input'] as const) {
    const raw = message.meta?.[key]
    if (typeof raw === 'string') {
      const m = WF_ID_RE.exec(raw)
      if (m) return m[1]
    }
  }
  return null
}

type Verdict = { valid: true } | { valid: false; errors: string[] }

/** For `validate`: what the output says of the workflow, or null. An invalid
 *  verdict carries the errors as Kiro Agent wrote them, or the raw output when
 *  it lists none, so opening the line always shows why. */
function verdictOf(message: ChatMessage): Verdict | null {
  const raw = message.meta?.output
  if (typeof raw !== 'string' || !raw.trimStart().startsWith('{')) return null
  let body: { valid?: unknown; errors?: unknown }
  try {
    body = JSON.parse(raw) as { valid?: unknown; errors?: unknown }
  } catch {
    return null
  }
  const entries: unknown[] | null = Array.isArray(body.errors) ? body.errors : null
  const valid = typeof body.valid === 'boolean' ? body.valid : entries ? entries.length === 0 : null
  if (valid === null) return null
  if (valid) return { valid: true }
  const errors = (entries ?? []).map(errorText)
  return { valid: false, errors: errors.length > 0 ? errors : [raw] }
}

/** One error entry: a text entry as it is, an entry's `message`, else its JSON. */
function errorText(entry: unknown): string {
  if (typeof entry === 'string') return entry
  const message = entry && typeof entry === 'object' ? (entry as { message?: unknown }).message : undefined
  return typeof message === 'string' ? message : JSON.stringify(entry)
}

function kindLabel(kind: KasWorkflowToolKind): string {
  switch (kind) {
    case 'validate':
      return i18nT('apps.workflows.kas.tool_validate')
    case 'inspect':
      return i18nT('apps.workflows.kas.tool_inspect')
    case 'update':
      return i18nT('apps.workflows.kas.tool_update')
    case 'save':
      return i18nT('apps.workflows.kas.tool_save')
    case 'report':
      return i18nT('apps.workflows.kas.tool_report')
  }
}

function KindIcon({ kind }: { kind: KasWorkflowToolKind }) {
  if (kind === 'inspect') return <FileSearch size={14} className="text-muted shrink-0" aria-hidden="true" />
  if (kind === 'update' || kind === 'save') return <FileCog size={14} className="text-muted shrink-0" aria-hidden="true" />
  return <Workflow size={14} className="text-muted shrink-0" aria-hidden="true" />
}

export function KasWorkflowToolLine({
  message,
  kind,
  fallback,
  disclosure,
  disclosureKey,
  onDisclosureChange,
}: {
  message: ChatMessage
  kind: KasWorkflowToolKind
  /** The generic tool line, shown when there is nothing richer to say. */
  fallback: ReactNode
  /** The host's open or closed choice for this row, as the generic tool line
   *  takes it; undefined means the host holds none, so the line's own applies. */
  disclosure?: boolean
  /** This row's key in the host's choices. */
  disclosureKey?: string
  /** Records a choice with the host, so it survives the row being mounted again. */
  onDisclosureChange?: (key: string, expanded: boolean) => void
}) {
  const dispatch = useAppDispatch()
  const slotId = useSlotId()
  const [localOpen, setLocalOpen] = useState(false)
  const detailsId = useId()
  // No Open run in a pane: the side panel shows the main chat's workflows.
  const paneScoped = useIsPaneScoped()
  const workflowId = paneScoped ? null : workflowIdOf(message)
  const verdict = kind === 'validate' ? verdictOf(message) : null
  // Nothing to add over the generic pill: no run to open and no verdict.
  if (!workflowId && verdict === null) return <>{fallback}</>

  const openRun = () => {
    if (!workflowId) return
    setKasSelection(slotId, { workflowId })
    dispatch(openActivityToTab('workflows'))
  }
  const errors = verdict && !verdict.valid ? verdict.errors : null
  const input = typeof message.meta?.input === 'string' ? message.meta.input : ''
  const output = typeof message.meta?.output === 'string' ? message.meta.output : ''
  const hasPayload = !!(input || output)
  const open = disclosure ?? localOpen
  const toggle = () => {
    setLocalOpen(!open)
    if (onDisclosureChange && disclosureKey) onDisclosureChange(disclosureKey, !open)
  }

  const label = (
    <>
      <KindIcon kind={kind} />
      <span className="truncate min-w-0">{kindLabel(kind)}</span>
      {verdict ? (
        verdict.valid ? (
          <span className="inline-flex items-center gap-1 text-[11.5px] text-ok" data-testid="kas-tool-valid">
            <CheckCircle2 size={12} aria-hidden="true" /> {i18nT('apps.workflows.kas.tool_valid')}
          </span>
        ) : (
          <span className="inline-flex items-center gap-1 text-[11.5px] text-danger" data-testid="kas-tool-invalid">
            <XCircle size={12} aria-hidden="true" /> {i18nT('apps.workflows.kas.tool_invalid')}
          </span>
        )
      ) : null}
    </>
  )

  return (
    <div
      className="max-w-[560px] rounded-lg border border-border bg-bg-elevated text-text px-3 py-2 text-[13px]"
      data-testid="kas-workflow-tool-line"
      data-kind={kind}
    >
      {/* At most two controls: the line's own toggle and Open run. */}
      <div className="flex items-center gap-2" data-testid="kas-tool-row">
        {errors || hasPayload ? (
          <Btn
            type="button"
            className="gap-2 min-w-0 p-0 border-0 rounded-none text-left text-[13px] text-text hover:bg-transparent transition-none active:scale-100 focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent"
            onClick={toggle}
            aria-expanded={open}
            data-testid="kas-tool-toggle"
          >
            {open ? (
              <ChevronDown size={12} className="text-muted shrink-0" aria-hidden="true" />
            ) : (
              <ChevronRight size={12} className="text-muted shrink-0" aria-hidden="true" />
            )}
            {label}
          </Btn>
        ) : (
          label
        )}
        {workflowId ? (
          <Btn
            type="button"
            className="ml-auto shrink-0 p-0 border-0 rounded-none text-[12px] text-accent hover:underline hover:bg-transparent transition-none active:scale-100 focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent"
            onClick={openRun}
            data-testid="kas-tool-open-run"
          >
            {i18nT('apps.workflows.kas.tool_open_run')}
          </Btn>
        ) : null}
      </div>
      {errors && open ? (
        <ul className="m-0 mt-1.5 pl-5 list-disc text-[12px] text-text break-words" data-testid="kas-tool-errors">
          {errors.map((text, i) => (
            // Entries have no id and may repeat; the list is fixed for the row.
            <li key={i}>{text}</li>
          ))}
        </ul>
      ) : null}
      {hasPayload && open ? (
        <div className="mt-1.5" data-testid="kas-tool-details">
          <ToolDetails
            purpose=""
            pillLabel={kindLabel(kind)}
            input={input}
            output={output}
            auto={false}
            pending={false}
            ts={0}
            hasEntry
            fmtTime={() => ''}
            barColor={toolRailColor({ isRejected: false, isAutoDenied: false, isDone: true, hasPendingPerm: false })}
            layoutId={`kas-tool-detail-${detailsId}`}
            flush
          />
        </div>
      ) : null}
    </div>
  )
}
