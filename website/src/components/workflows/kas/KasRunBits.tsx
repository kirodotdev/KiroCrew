/**
 * Small shared pieces of the IDE-style KAS run surfaces (in-chat card, side
 * panel list and run detail): status icons, step glyphs, a 1 Hz clock for
 * live elapsed times, and the glyph a failed control leaves. The run controls
 * themselves are `KasRunControls.tsx`.
 */
import { useEffect, useRef, useState, type MutableRefObject } from 'react'
import { AlertTriangle, Ban, CheckCircle2, Circle, Loader2, PauseCircle, SkipForward, XCircle } from 'lucide-react'

import { i18nT } from '../../../i18n/t'

const SPIN = 'motion-safe:animate-spin'

/**
 * Gap 25: withdraws an open Stop confirm the moment the thing it would stop
 * can no longer be stopped (the run or step ended while the dialog was up), so
 * the person is never left confirming an act that would only earn a 409.
 *
 * Returns the ref the caller sets to true for the duration of ITS stop ask; a
 * Delete or Run-again confirm from the same `useConfirm` is never withdrawn,
 * because those stay valid on a finished run.
 */
export function useWithdrawStaleStop(stoppable: boolean, withdraw: () => void): MutableRefObject<boolean> {
  const asking = useRef(false)
  useEffect(() => {
    if (asking.current && !stoppable) withdraw()
  }, [stoppable, withdraw])
  return asking
}

/** The run's state icon. Attention overrides it with a warning and no spin. */
export function KasRunStatusIcon({ display, attention, size = 14 }: { display: string; attention?: boolean; size?: number }) {
  if (attention) return <AlertTriangle size={size} className="text-warn shrink-0" aria-hidden="true" data-icon="warning" />
  switch (display) {
    case 'running':
    case 'pausing':
      return <Loader2 size={size} className={`text-accent shrink-0 ${SPIN}`} aria-hidden="true" data-icon="running" />
    case 'paused':
      return <PauseCircle size={size} className="text-warn shrink-0" aria-hidden="true" data-icon="paused" />
    case 'completed':
      return <CheckCircle2 size={size} className="text-ok shrink-0" aria-hidden="true" data-icon="completed" />
    case 'failed':
      return <XCircle size={size} className="text-danger shrink-0" aria-hidden="true" data-icon="failed" />
    default:
      return <Ban size={size} className="text-muted shrink-0" aria-hidden="true" data-icon="stopped" />
  }
}

/** A step's glyph: ✔ done, spinner running, ○ pending, ✕ failed, ⤼ skipped, grey stopped. */
export function KasStepGlyph({ status, size = 13 }: { status: string; size?: number }) {
  switch (status) {
    case 'running':
      return <Loader2 size={size} className={`text-accent shrink-0 ${SPIN}`} aria-hidden="true" data-glyph="running" />
    case 'paused':
      return <PauseCircle size={size} className="text-warn shrink-0" aria-hidden="true" data-glyph="paused" />
    case 'completed':
      return <CheckCircle2 size={size} className="text-ok shrink-0" aria-hidden="true" data-glyph="completed" />
    case 'failed':
      return <XCircle size={size} className="text-danger shrink-0" aria-hidden="true" data-glyph="failed" />
    case 'aborted':
      return <Ban size={size} className="text-muted shrink-0" aria-hidden="true" data-glyph="stopped" />
    case 'skipped':
      return <SkipForward size={size} className="text-muted shrink-0" aria-hidden="true" data-glyph="skipped" />
    default:
      return <Circle size={size} className="text-muted shrink-0" aria-hidden="true" data-glyph="pending" />
  }
}

/** The step status a screen reader hears beside its glyph. */
export function stepStatusLabel(status: string): string {
  switch (status) {
    case 'running':
      return i18nT('apps.workflows.kas.state_running')
    case 'paused':
      return i18nT('apps.workflows.kas.state_paused')
    case 'completed':
      return i18nT('apps.workflows.kas.state_completed')
    case 'failed':
      return i18nT('apps.workflows.kas.state_failed')
    case 'aborted':
      return i18nT('apps.workflows.kas.state_stopped')
    case 'skipped':
      return i18nT('apps.workflows.kas.step_skipped')
    default:
      return i18nT('apps.workflows.kas.step_pending')
  }
}

/** `Date.now()`, re-read every second while `live`; frozen otherwise. */
export function useNow(live: boolean): number {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    if (!live) return
    setNow(Date.now())
    const timer = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [live])
  return now
}

/** A failed control's message as a warning glyph beside a group of icon
 *  controls, the message its name and tooltip: a control that silently does
 *  nothing reads as broken. */
export function KasControlFailure({ failure }: { failure: string | null }) {
  if (!failure) return null
  return (
    <span role="img" className="p-[4px] text-danger inline-flex shrink-0" aria-label={failure} title={failure} data-testid="kas-control-error">
      <AlertTriangle size={13} aria-hidden="true" />
    </span>
  )
}

/** A step's agent, as a small chip. */
export function AgentTag({ agent }: { agent: string }) {
  return (
    <span className="shrink-0 rounded px-1.5 py-px text-[10.5px] font-mono bg-bg-hover text-muted border border-border" data-testid="kas-agent-tag">
      {agent}
    </span>
  )
}
