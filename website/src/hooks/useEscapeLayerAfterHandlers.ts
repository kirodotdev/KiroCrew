import { useEffect, useRef } from 'react'
import { ESCAPE_PRIORITY, useEscapeLayer } from './useEscapeLayer'

/* An Escape stack layer (hooks/useEscapeLayer.ts, issue #25202) that acts only
 * after the key handlers on the press's way have run.
 *
 * Some surfaces close on an Escape pressed anywhere, a field included, and
 * used to answer it from a page-wide bubble listener: by then the field's own
 * handler (a picker in the chat composer, a search box) had its turn. On the
 * stack's capture listener they would answer first and starve those handlers.
 * So the layer never acts at capture. When `onCapture` says 'act', it arms a
 * one-shot document bubble listener, the old listener's place, and ends the
 * walk so no layer under it is asked. That listener acts only when no handler
 * stopped the press or claimed it with preventDefault (see `actOnClaimed`),
 * and then claims it, so
 * a later listener that acts only on an unclaimed press (the notification
 * banner, Modal) stays out.
 *
 * `onCapture` answers 'pass' (not mine, ask the layer under it) or 'yield'
 * (leave the press untouched, ask no other layer) as a plain layer does.
 * 'act-and-pass' arms like 'act' but still asks the layers under it, for a
 * surface that acts on a press aimed elsewhere only once that surface's own
 * layer had its turn (the file panel over the chat composer).
 *
 * The default priority is just above the composer's layer and below every
 * other: that layer yields a press while another Escape owner is open, which
 * would end the walk before this one could arm. */

export type AfterHandlersVerdict = 'act' | 'act-and-pass' | 'pass' | 'yield'

export interface AfterHandlersOptions {
  priority?: number
  /** Act on a press a handler claimed with preventDefault too. For a host
   *  whose own content claims every Escape and acts on nothing the host cares
   *  about (the code editor's selection collapse); a stopped press still
   *  leaves it alone. */
  actOnClaimed?: boolean
}

export function useEscapeLayerAfterHandlers(
  active: boolean,
  onCapture: (e: KeyboardEvent) => AfterHandlersVerdict,
  act: (e: KeyboardEvent) => void,
  { priority = ESCAPE_PRIORITY.composer + 1, actOnClaimed = false }: AfterHandlersOptions = {},
): void {
  const actRef = useRef(act)
  actRef.current = act
  const disarmRef = useRef<(() => void) | null>(null)
  useEffect(() => () => disarmRef.current?.(), [])
  useEscapeLayer(active, e => {
    const verdict = onCapture(e)
    if (verdict === 'pass' || verdict === 'yield') return verdict
    disarmRef.current?.()
    const after = (ev: KeyboardEvent) => {
      if (ev !== e) return
      disarm()
      if (e.defaultPrevented && !actOnClaimed) return
      e.preventDefault()
      actRef.current(e)
    }
    // A press stopped on the way never reaches document bubble: drop the
    // listener once the press is over.
    const timer = setTimeout(() => disarm(), 0)
    const disarm = () => { clearTimeout(timer); document.removeEventListener('keydown', after); disarmRef.current = null }
    document.addEventListener('keydown', after)
    disarmRef.current = disarm
    return verdict === 'act-and-pass' ? 'pass' : 'yield'
  }, priority)
}
