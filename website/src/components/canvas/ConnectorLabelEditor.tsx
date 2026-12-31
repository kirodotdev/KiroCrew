/**
 * Typing a line's label: a small field over the middle of the line, opened by
 * double-clicking the line, pressing Enter on a selected line or the toolbar's
 * Label button. Enter or a click away keeps the text, Escape leaves the label as
 * it was, and an empty field removes the label.
 */

import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'

import { useImeGuard } from '../../hooks/useImeGuard'

import type { Pt } from './canvasModel'
import { LABEL_SIZE, labelSize } from './ConnectorLabel'

interface Props {
  /** The label as it is now ('' for none). */
  value: string
  /** The middle of the line, in screen pixels. */
  at: Pt
  zoom: number
  /** The new label, '' to remove it, or null when the edit was cancelled; *byKey* when Enter or Escape ended it. */
  onDone: (text: string | null, byKey: boolean) => void
  /** Each keystroke, so the draft is held where the page's leave guards can see it. */
  onType?: (text: string) => void
}

/** What a finished edit makes of the label: its new text, or undefined for none. */
export function labelFrom(text: string): string | undefined {
  const t = text.trim()
  return t ? t : undefined
}

export default function ConnectorLabelEditor({ value, at, zoom, onDone, onType }: Props) {
  const { t } = useTranslation()
  const ime = useImeGuard()
  // A field holds one line; a label written with line breaks is edited as one.
  const [initial] = useState(() => value.replace(/\s*\n\s*/g, ' '))
  const [text, setText] = useState(initial)
  const ref = useRef<HTMLInputElement>(null)
  const finished = useRef(false)
  const finish = (v: string | null, byKey = false) => {
    if (finished.current) return
    finished.current = true
    // An untouched field leaves the label as the file has it (line breaks and all).
    onDone(v === initial ? null : v, byKey)
  }
  useEffect(() => {
    ref.current?.focus()
    ref.current?.select()
  }, [])
  // Kept inside the canvas: the field never grows past it, and slides back in when
  // the line's middle is near or past an edge. Longer text scrolls within the field.
  const [pos, setPos] = useState({ left: at.x, top: at.y })
  useLayoutEffect(() => {
    const el = ref.current
    const parent = el?.offsetParent
    if (!el || !parent?.clientWidth) { setPos({ left: at.x, top: at.y }); return }
    const clamp = (v: number, size: number, room: number) => Math.min(Math.max(v, size / 2 + 8), Math.max(size / 2 + 8, room - size / 2 - 8))
    setPos({ left: clamp(at.x, el.offsetWidth, parent.clientWidth), top: clamp(at.y, el.offsetHeight, parent.clientHeight) })
  }, [at.x, at.y, text, zoom])
  return (
    <input ref={ref} data-canvas-ui data-testid="canvas-connector-label-input" aria-label={t('components.canvas.line_label')}
      value={text} onChange={e => { setText(e.target.value); onType?.(e.target.value) }} {...ime.bindComposition<HTMLInputElement>({ onBlur: () => finish(text) })}
      onPointerDown={e => e.stopPropagation()} onDoubleClick={e => e.stopPropagation()}
      onKeyDown={e => {
        e.stopPropagation()
        if (e.key === 'Enter') { if (ime.claimEnter(e)) { e.preventDefault(); finish(text, true) } }
        else if (e.key === 'Escape' && ime.claimKey(e)) { e.preventDefault(); finish(null, true) }
      }}
      className="focus-ring absolute rounded-md border-2 border-accent bg-bg-elevated text-center text-text outline-none"
      style={{
        left: pos.left, top: pos.top, maxWidth: 'calc(100% - 16px)', transform: 'translate(-50%, -50%)', zIndex: 8,
        fontSize: LABEL_SIZE * zoom, height: 20 * zoom + 4, padding: `0 ${6 * zoom}px`,
        width: Math.max(labelSize('xxxxxx').w, labelSize(text).w) * zoom + 4,
      }} />
  )
}
