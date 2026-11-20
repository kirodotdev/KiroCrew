/**
 * Plays a canvas change on the board one step at a time (see `playbackPlan`).
 *
 * While it plays, the editor shows `display`, a copy the steps build up, and the
 * board is locked: a shield takes every press and wheel, and a chip at the top
 * says what is happening with a Skip button. A Kiro cursor flies to each step;
 * a new shape is drawn as a dashed outline first, text types out, a moved shape
 * travels along a curve, a line draws itself. Every element plays at one fixed
 * speed (`MS` in `playbackPlan`), so a change takes as long as its elements add up
 * to. The camera eases to any step that would land out of view. When the last step lands `display` goes back to null
 * and the editor shows the saved canvas, which the steps have arrived at.
 *
 * `thinking` shows the cursor in the middle of the board while the agent's turn
 * runs, still, with a "thinking" tag and moving dots; a change that then arrives
 * plays from there.
 */
import { useCallback, useEffect, useRef, useState, type MutableRefObject, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { FLOAT_SHADOW } from '../canvasPaint'
import { connectorRoute } from '../connectorGeometry'
import type { Canvas, Pt } from '../canvasModel'
import {
  MAX_STEPS, MS, applyStep, cameraMove, easeInOut, openingView, planSteps, stepBox, typedAt, viewToShow,
  type Box, type SafeArea, type Step, type View,
} from './playbackPlan'

/** The editor's camera, as the player drives it. */
export interface CanvasCamera {
  get: () => View
  set: (v: View) => void
  size: () => { w: number; h: number }
}

/** Clear of the page's pill (top left), the zoom control (top right) and the dock. */
const safeArea = (size: { w: number; h: number }): SafeArea => ({ l: 24, t: 84, r: size.w - 24, b: size.h - 120 })

const linear = (t: number) => t

interface Marks {
  cursor: Pt | null
  pressed: boolean
  ghost: (Box & { opacity: number }) | null
  ring: Box | null
}


const prefersReducedMotion = () => typeof window !== 'undefined' && !!window.matchMedia?.('(prefers-reduced-motion: reduce)').matches

export function useCanvasPlayback({ camera, thinking }: { camera: MutableRefObject<CanvasCamera | null>; thinking: boolean }) {
  const { t } = useTranslation()
  const [display, setDisplay] = useState<Canvas | null>(null)
  const [progress, setProgress] = useState<{ done: number; total: number } | null>(null)
  const run = useRef<{ skip: boolean; queued: Canvas | null } | null>(null)
  const alive = useRef(true)
  useEffect(() => () => { alive.current = false; if (run.current) run.current.skip = true }, [])

  // What the layer draws, read by its own frame loop rather than through renders.
  const marks = useRef<Marks>({ cursor: null, pressed: false, ghost: null, ring: null })
  const view = useRef<View>({ x: 0, y: 0, zoom: 1 })
  const cursorEl = useRef<HTMLDivElement>(null)
  const ghostEl = useRef<HTMLDivElement>(null)
  const ringEl = useRef<HTMLDivElement>(null)
  const trailEl = useRef<SVGPathElement>(null)
  const trailSvg = useRef<SVGSVGElement>(null)

  const playing = display !== null
  const active = playing || thinking

  useEffect(() => {
    if (!active) return
    let frame = 0
    const draw = () => {
      const v = playing ? view.current : camera.current?.get() ?? view.current
      const m = marks.current
      const box = (el: HTMLElement | null, b: Box | null, opacity = 1) => {
        if (!el) return
        if (!b) { el.style.display = 'none'; return }
        el.style.display = 'block'
        el.style.transform = `translate(${b.x * v.zoom + v.x}px, ${b.y * v.zoom + v.y}px)`
        el.style.width = `${b.w * v.zoom}px`
        el.style.height = `${b.h * v.zoom}px`
        el.style.opacity = String(opacity)
      }
      box(ghostEl.current, m.ghost, m.ghost?.opacity)
      box(ringEl.current, m.ring)
      if (trailSvg.current) trailSvg.current.style.transform = `translate(${v.x}px, ${v.y}px) scale(${v.zoom})`
      if (cursorEl.current) {
        const p = m.cursor
        cursorEl.current.style.opacity = p ? '1' : '0'
        if (p) cursorEl.current.style.transform = `translate(${p.x * v.zoom + v.x - 2}px, ${p.y * v.zoom + v.y - 2}px)`
        cursorEl.current.dataset.pressed = m.pressed ? 'true' : 'false'
      }
      frame = requestAnimationFrame(draw)
    }
    frame = requestAnimationFrame(draw)
    return () => cancelAnimationFrame(frame)
  }, [active, playing, thinking, camera])

  // The thinking cursor waits, still, in the middle of the board while the turn
  // runs. A change that starts playing takes it from there; a turn that ends with
  // nothing to play takes it away.
  useEffect(() => {
    if (playing) return
    const m = marks.current
    if (!thinking) { m.cursor = null; return }
    const cam = camera.current
    if (!cam) return
    const v = cam.get(), a = safeArea(cam.size())
    m.cursor = { x: ((a.l + a.r) / 2 - v.x) / v.zoom, y: ((a.t + a.b) / 2 - v.y) / v.zoom }
  }, [thinking, playing, camera])

  const skip = useCallback(() => { if (run.current) run.current.skip = true }, [])

  /**
   * Play the change from *before* to *after*. False when there is nothing to
   * play, too much to play, or the person asked for less motion: the editor then
   * shows *after* straight away.
   */
  const startRef = useRef<(before: Canvas, after: Canvas) => boolean>(() => false)
  const start = useCallback((before: Canvas, after: Canvas): boolean => {
    // An agent building in batches sends the next one while this one plays: keep
    // the newest and play it, from where this one ends, straight after.
    if (run.current) {
      if (run.current.skip) return false
      run.current.queued = after
      return true
    }
    const cam = camera.current
    if (!cam || prefersReducedMotion()) return false
    const steps = planSteps(before, after)
    if (!steps.length || steps.length > MAX_STEPS) return false

    const me: { skip: boolean; queued: Canvas | null } = { skip: false, queued: null }
    run.current = me
    view.current = cam.get()
    let disp = before
    const show = (c: Canvas) => { disp = c; if (alive.current) setDisplay(c) }
    const setView = (v: View) => { view.current = v; cam.set(v) }

    const animate = (d: number, fn: (e: number) => void, ease: (t: number) => number = easeInOut) => {
      if (me.skip || d <= 4) { fn(1); return Promise.resolve() }
      return new Promise<void>(res => {
        const t0 = performance.now()
        const tick = (now: number) => {
          if (me.skip) { fn(1); res(); return }
          const k = Math.min(1, (now - t0) / d)
          fn(ease(k))
          if (k < 1) requestAnimationFrame(tick); else res()
        }
        requestAnimationFrame(tick)
      })
    }
    const pause = (ms: number) => animate(ms, () => {}, linear)
    const m = marks.current

    const bringIntoView = async (b: Box | null) => {
      if (!b) return
      const area = safeArea(cam.size())
      const to = viewToShow(b, view.current, area)
      if (!to) return
      const move = cameraMove(view.current, to, area)
      await animate(MS.camera, e => setView(move.at(e)))
    }
    const fly = async (p: Pt, ms: number = MS.fly) => {
      if (!m.cursor) {
        const a = safeArea(cam.size()), v = view.current
        m.cursor = { x: ((a.l + a.r) / 2 - v.x) / v.zoom, y: ((a.t + a.b) / 2 - v.y) / v.zoom }
      }
      const from = { ...m.cursor }
      const dx = p.x - from.x, dy = p.y - from.y, d = Math.hypot(dx, dy)
      if (d < 1) return
      const k = Math.min(90, d * 0.18)
      const q = { x: (from.x + p.x) / 2 - (dy / d) * k, y: (from.y + p.y) / 2 + (dx / d) * k }
      await animate(ms, e => {
        const a = (1 - e) * (1 - e), b = 2 * (1 - e) * e, c = e * e
        m.cursor = { x: a * from.x + b * q.x + c * p.x, y: a * from.y + b * q.y + c * p.y }
      })
    }
    /** Where the cursor waits while text types: clear of the text, at the lower right. */
    const typingSpot = (s: Box & { kind?: string }): Pt =>
      s.kind === 'section' ? { x: s.x + Math.min(s.w - 20, 150), y: s.y - 12 } : { x: s.x + s.w - 30, y: s.y + s.h - 26 }
    const shapeIn = (id: string) => disp.shapes.find(s => s.id === id)

    const type = async (step: Step & ({ op: 'add' } | { op: 'text' }), from: string, to: string, box: Box) => {
      m.ring = box
      await animate(MS.type, e => show(applyStep(disp, step, typedAt(from, to, e))), linear)
      show(applyStep(disp, step, to))
      m.ring = null
    }

    const play = async (step: Step) => {
      switch (step.op) {
        case 'unlink': show(applyStep(disp, step)); await pause(MS.unlink); return
        case 'delete': {
          const s = shapeIn(step.id)
          if (s) { await bringIntoView(s); await fly({ x: s.x + s.w / 2, y: s.y + s.h / 2 }); m.ring = s; await pause(MS.delete); m.ring = null }
          show(applyStep(disp, step)); return
        }
        case 'add': {
          const s = step.shape
          await bringIntoView(s)
          await fly({ x: s.x, y: s.y })
          m.pressed = true
          await animate(MS.outline, e => {
            m.ghost = { x: s.x, y: s.y, w: s.w * e, h: s.h * e, opacity: 1 }
            m.cursor = { x: s.x + s.w * e, y: s.y + s.h * e }
          })
          m.pressed = false
          show(applyStep(disp, step, ''))
          await animate(MS.drop, e => { m.ghost = { ...s, opacity: 1 - e } })
          m.ghost = null
          if (s.text) {
            await fly(typingSpot(s), MS.toText)
            await type(step, '', s.text, s)
          }
          return
        }
        case 'text': {
          const s = shapeIn(step.id)
          if (!s) { show(applyStep(disp, step)); return }
          await bringIntoView(s)
          await fly(typingSpot(s), MS.toEdit)
          await type(step, step.from, step.to, s)
          return
        }
        case 'move': {
          const s = shapeIn(step.id)
          if (!s) { show(applyStep(disp, step)); return }
          await bringIntoView(stepBox(step, disp))
          const gx = s.w / 2, gy = Math.min(22, s.h / 2)
          await fly({ x: s.x + gx, y: s.y + gy })
          m.pressed = true
          const a = { x: s.x, y: s.y, w: s.w, h: s.h }, b = { x: step.x, y: step.y, w: step.w, h: step.h }
          const dx = b.x - a.x, dy = b.y - a.y, d = Math.hypot(dx, dy) || 1
          const k = Math.min(70, d * 0.15)
          const q = { x: (a.x + b.x) / 2 - (dy / d) * k, y: (a.y + b.y) / 2 + (dx / d) * k - 30 }
          await animate(MS.move, e => {
            const u = (1 - e) * (1 - e), v = 2 * (1 - e) * e, w = e * e
            const x = u * a.x + v * q.x + w * b.x, y = u * a.y + v * q.y + w * b.y
            const box = { x, y, w: a.w + (b.w - a.w) * e, h: a.h + (b.h - a.h) * e }
            show(applyStep(disp, { ...step, ...box }))
            m.ring = box
            m.cursor = { x: x + gx, y: y + gy }
          })
          show(applyStep(disp, step))
          m.ring = null; m.pressed = false
          return
        }
        case 'style': {
          const s = shapeIn(step.id)
          if (s) { await bringIntoView(s); await fly({ x: s.x + s.w - 18, y: s.y + 18 }) }
          m.pressed = true
          show(applyStep(disp, step))
          await pause(MS.style)
          m.pressed = false
          return
        }
        case 'connect': {
          const c = step.connector
          const a = shapeIn(c.from), b = shapeIn(c.to)
          if (!a || !b) { show(applyStep(disp, step)); return }
          await bringIntoView(stepBox(step, disp))
          const route = connectorRoute(a, b, c)
          await fly(route.a)
          m.pressed = true
          const path = trailEl.current
          if (path) path.setAttribute('d', route.d)
          const len = path && typeof path.getTotalLength === 'function' ? path.getTotalLength() : 0
          await animate(MS.connect, e => {
            if (path && len) {
              path.style.strokeDasharray = String(len)
              path.style.strokeDashoffset = String(len * (1 - e))
              const p = path.getPointAtLength(len * e)
              m.cursor = { x: p.x, y: p.y }
            }
          })
          show(applyStep(disp, step))
          m.pressed = false
          if (path) path.removeAttribute('d')
        }
      }
    }

    void (async () => {
      const counted = steps.filter(s => s.op !== 'unlink').length
      let done = 0
      show(before)
      if (alive.current) setProgress({ done: 0, total: counted })
      const area = safeArea(cam.size())
      const opening = openingView(steps, before, after, view.current, area)
      if (opening) {
        const move = cameraMove(view.current, opening, area)
        await animate(MS.camera, e => setView(move.at(e)))
      }
      for (let i = 0; i < steps.length; i++) {
        await play(steps[i])
        if (steps[i].op !== 'unlink') { done++; if (alive.current) setProgress({ done, total: counted }) }
        await pause(MS.gap)
      }
      run.current = null
      const next = me.skip ? null : me.queued
      // The next batch plays on from this one's last frame, cursor and all.
      if (next && alive.current && startRef.current(after, next)) return
      marks.current = { cursor: null, pressed: false, ghost: null, ring: null }
      if (alive.current) { setDisplay(null); setProgress(null) }
    })()
    return true
  }, [camera])
  startRef.current = start

  const cursor = (
    <div ref={cursorEl} aria-hidden data-testid="canvas-playback-cursor" data-thinking={thinking && !playing ? 'true' : 'false'}
      className="pointer-events-none absolute left-0 top-0 transition-opacity duration-200 [&[data-pressed=true]_svg]:scale-[.86]"
      style={{ opacity: 0, zIndex: 13, willChange: 'transform' }}>
      <svg width="22" height="24" viewBox="0 0 22 24" className="block transition-transform duration-100" style={{ filter: 'drop-shadow(0 2px 3px rgba(0,0,0,.25))' }}>
        <path d="M2 2 L2 19 L7 14.5 L10.5 22 L13.5 20.6 L10 13.3 L17 13 Z" fill="var(--accent)" stroke="var(--bg)" strokeWidth={1.6} strokeLinejoin="round" />
      </svg>
      <div className="absolute left-[18px] top-5 flex items-center gap-1.5 whitespace-nowrap rounded-full bg-accent px-2 py-0.5 text-[12px] font-semibold text-accent-fg shadow">
        {thinking && !playing ? (
          <>
            {t('components.canvas.playback_thinking')}
            <span className="flex items-center gap-[3px]" aria-hidden data-testid="canvas-playback-thinking">
              {[0, 1, 2].map(i => (
                <span key={i} className="h-1 w-1 animate-bounce rounded-full bg-current" style={{ animationDelay: `${i * 0.15}s` }} />
              ))}
            </span>
          </>
        ) : t('components.canvas.playback_cursor')}
      </div>
    </div>
  )

  const layer: ReactNode = active ? (
    <>
      {playing && (
        // The lock: presses and the wheel stop here, short of the editor.
        <div className="absolute inset-0" style={{ zIndex: 11, cursor: 'progress' }} data-testid="canvas-playback-shield"
          onPointerDown={e => e.stopPropagation()} onWheel={e => e.stopPropagation()} />
      )}
      <div className="pointer-events-none absolute inset-0 overflow-hidden" style={{ zIndex: 12 }}>
        <div ref={ghostEl} className="absolute left-0 top-0 rounded-lg border-2 border-dashed border-accent"
          style={{ display: 'none', background: 'color-mix(in srgb, var(--accent) 9%, transparent)' }} />
        <div ref={ringEl} className="absolute left-0 top-0 rounded-xl" style={{ display: 'none', outline: '3px solid var(--accent)', outlineOffset: 5 }} />
        <svg ref={trailSvg} className="absolute left-0 top-0 overflow-visible" width={1} height={1} style={{ transformOrigin: '0 0' }} aria-hidden>
          <path ref={trailEl} fill="none" stroke="var(--accent)" strokeWidth={4} strokeLinecap="round" vectorEffect="non-scaling-stroke" />
        </svg>
      </div>
      {cursor}
      {playing && progress && (
        <div className="absolute left-1/2 top-3 flex -translate-x-1/2 items-center gap-3 rounded-2xl bg-bg-elevated py-1.5 pl-4 pr-1.5 text-[13px] text-text"
          style={{ zIndex: 14, boxShadow: FLOAT_SHADOW }} data-testid="canvas-playback-status" aria-live="polite">
          <span className="h-2 w-2 shrink-0 animate-pulse rounded-full bg-accent" aria-hidden />
          <span className="whitespace-nowrap">{t('components.canvas.playback_editing')}</span>
          <span className="h-1 w-20 overflow-hidden rounded bg-border" aria-hidden>
            <span className="block h-full bg-accent transition-[width] duration-300" style={{ width: `${progress.total ? (100 * progress.done) / progress.total : 0}%` }} />
          </span>
          <span className="whitespace-nowrap tabular-nums text-muted">{t('components.canvas.playback_progress', { done: progress.done, total: progress.total })}</span>
          <button type="button" onClick={skip} data-testid="canvas-playback-skip"
            className="rounded-lg border border-border bg-transparent px-2.5 py-1 text-[12px] text-text hover:bg-bg-hover">
            {t('components.canvas.playback_skip')}
          </button>
        </div>
      )}
    </>
  ) : null

  return { display, playing, start, skip, layer }
}

