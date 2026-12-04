/**
 * Typing a line's label: a small field over the middle of the line, opened by
 * double-clicking the line, pressing Enter on a selected line or the toolbar's
 * Label button. Enter or a click away keeps the text, Escape leaves the label as
 * it was, and an empty field removes the label.
 */

import { useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'

import { useImeGuard } from '../../hooks/useImeGuard'

import type { Pt } from './canvasModel'
import { LABEL_SIZE } from './ConnectorLabel'

interface Props {
  /** The label as it is now ('' for none). */
  value: string
  /** The middle of the line, in screen pixels. */
  at: Pt
  zoom: number
  /** The new label, '' to remove it, or null when the edit was cancelled. */
  onDone: (text: string | null) => void
}

/** What a finished edit makes of the label: its new text, or undefined for none. */
export function labelFrom(text: string): string | undefined {
  const t = text.trim()
  return t ? t : undefined
}

export default function ConnectorLabelEditor({ value, at, zoom, onDone }: Props) {
  const { t } = useTranslation()
  const ime = useImeGuard()
  // A field holds one line; a label written with line breaks is edited as one.
  const initial = value.replace(/\s*\n\s*/g, ' ')
  const [text, setText] = useState(initial)
  const ref = useRef<HTMLInputElement>(null)
  const finished = useRef(false)
  const finish = (v: string | null) => {
    if (finished.current) return
    finished.current = true
    // An untouched field leaves the label as the file has it (line breaks and all).
    onDone(v === initial ? null : v)
  }
  useEffect(() => {
    ref.current?.focus()
    ref.current?.select()
  }, [])
  return (
    <input ref={ref} data-canvas-ui data-testid="canvas-connector-label-input" aria-label={t('components.canvas.line_label')}
      value={text} onChange={e => setText(e.target.value)} {...ime.bindComposition<HTMLInputElement>({ onBlur: () => finish(text) })}
      onPointerDown={e => e.stopPropagation()} onDoubleClick={e => e.stopPropagation()}
      onKeyDown={e => {
        e.stopPropagation()
        if (e.key === 'Enter') { if (ime.claimEnter(e)) { e.preventDefault(); finish(text) } }
        else if (e.key === 'Escape') { e.preventDefault(); finish(null) }
      }}
      className="focus-ring absolute rounded-md border-2 border-accent bg-bg-elevated text-center text-text outline-none"
      style={{
        left: at.x, top: at.y, transform: 'translate(-50%, -50%)', zIndex: 8,
        fontSize: LABEL_SIZE * zoom, height: 20 * zoom + 4, padding: `0 ${6 * zoom}px`,
        width: `calc(${Math.max(6, text.length + 2)}ch + ${12 * zoom + 4}px)`,
      }} />
  )
}
