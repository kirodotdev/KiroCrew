/**
 * After the board's agent writes to a diagram board, the open page measures what it
 * drew and reports it to the gateway (`api.tidySurface`): the fixes it can make (a box
 * grown to fit its text), which the gateway applies as a step of the agent's, and the
 * rest, which the agent is told about on its next call.
 *
 * It measures each version once, after the agent's steps have played and the page has
 * laid the new version out, and never while the person edits. A version its own fixes
 * made is measured too, but a report that fixed something holds the next fix back for
 * a moment, so a fix the page cannot settle never loops.
 */

import { useEffect, useRef, type RefObject } from 'react'
import { api } from '../../api/client'
import type { Canvas } from './canvasModel'
import { DIAGRAM_LINES } from './connectorGeometry'
import { lineGlitches, measureDrawn } from './diagramGlitches'
import { planLines, plansLines } from './diagramRoutes'

/** The most findings one report carries (the gateway's own limit). */
const MAX_GLITCHES = 40
/** How long after a report that fixed something the page sends no more fixes. */
const FIX_PAUSE_MS = 4000

interface Args {
  /** The board's surface; with none, nobody is there to fix or tell. */
  surfaceId: string | null
  canvas: Canvas | null
  /** The element the editor draws the board in. */
  host: RefObject<HTMLElement | null>
  /** The token of the agent's version still to measure, or null. */
  pending: string | null
  /** Whether the agent's steps are still playing on the board. */
  playing: boolean
  enabled: boolean
}

export function useDiagramTidy({ surfaceId, canvas, host, pending, playing, enabled }: Args): void {
  const measured = useRef<Set<string>>(new Set())
  const lastFix = useRef(0)
  useEffect(() => {
    if (!enabled || !surfaceId || !pending || playing || !canvas || !plansLines(canvas.mode)) return
    if (measured.current.has(pending)) return
    let frame = 0
    // Two frames: the version is laid out and painted before it is read.
    frame = requestAnimationFrame(() => {
      frame = requestAnimationFrame(() => {
        const root = host.current
        if (!root) return
        measured.current.add(pending)
        const drawn = measureDrawn(root, canvas.shapes)
        const routes = planLines(canvas.shapes, canvas.connectors, DIAGRAM_LINES)
        const glitches = [...drawn.glitches, ...lineGlitches(canvas.shapes, canvas.connectors, routes)].slice(0, MAX_GLITCHES)
        const fixes = Date.now() - lastFix.current < FIX_PAUSE_MS ? [] : drawn.fixes
        if (!fixes.length && !glitches.length) return
        if (fixes.length) lastFix.current = Date.now()
        // A refused or failed report changes nothing on the board; the next version is measured again.
        api.tidySurface(surfaceId, { token: pending, fixes, glitches }).catch(() => {})
      })
    })
    return () => cancelAnimationFrame(frame)
  }, [enabled, surfaceId, canvas, host, pending, playing])
}
