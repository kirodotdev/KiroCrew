import React, { useId } from 'react'
import { Workflow } from 'lucide-react'

import { i18nT } from '../../i18n/t'
import { OverlayPortal } from '../overlayRoot'
import { useBubbleCuedCopy } from './copyFeedback'

/** The look every actionable inline-code chip shares (`InlineCode.tsx`). */
const CHIP_CLASS = 'bg-bg-elevated px-1.5 py-0.5 rounded text-sm font-mono text-accent cursor-pointer hover:underline'

/**
 * Click-to-open inline chip for a workflow run named by its id. It shows the
 * run's name in place of the id, a click opens the run (on its current or last
 * step), and Ctrl/Cmd+click copies the id, which the hint bubble names. The
 * session chip's twin: the same `<code>` element, leading glyph and copy
 * gesture, so a reader who knows one knows the other.
 */
export function RunChip({ workflowId, name, safeProps, onOpen }: {
  workflowId: string
  name: string
  safeProps: Record<string, unknown>
  onOpen: (workflowId: string) => void
}) {
  const openLine = i18nT('apps.workflows.kas.open_run_in_panel', { name })
  const hintLines = [name, workflowId, openLine, i18nT('components.markdownRenderer.ctrl_click_to_copy')]
  const hint = hintLines.map((line, i) => <div key={i} className={i === 0 ? 'font-medium' : undefined}>{line}</div>)
  const descId = useId()
  const { press, tipHandlers, bubble } = useBubbleCuedCopy(workflowId, hint, i18nT('apps.workflows.kas.couldnt_copy_run_id', { id: workflowId }))
  const act = (e: React.MouseEvent<HTMLElement> | React.KeyboardEvent<HTMLElement>) => {
    e.preventDefault()
    e.stopPropagation()
    if (e.ctrlKey || e.metaKey) { press(e.currentTarget); return }
    onOpen(workflowId)
  }
  return (
    <>
      {bubble}
      <code
        className={CHIP_CLASS}
        // eslint-disable-next-line jsx-a11y/no-noninteractive-element-to-interactive-role -- <code> is intentionally interactive (click-to-open), as the session chip
        role="button"
        tabIndex={0}
        onClick={act}
        onKeyDown={e => { if (e.key === 'Enter' || e.key === ' ') act(e) }}
        {...safeProps}
        data-run-id={workflowId}
        data-chip-action="navigate"
        aria-label={openLine}
        // No native title, whatever raw HTML asked for: the bubble is the tooltip.
        title={undefined}
        {...tipHandlers}
        aria-describedby={descId}
      >
        <Workflow size={12} aria-hidden="true" className="inline align-middle mr-1 opacity-70" />
        {name}
      </code>
      {/* The bubble's lines as the chip's description, so a screen reader that
          never opens the bubble still hears the id the name stands for. */}
      <OverlayPortal><span id={descId} hidden>{hintLines.join('\n')}</span></OverlayPortal>
    </>
  )
}
