/**
 * Plays a canvas change on the board in at most five sweeps (see `groupSteps` in
 * `playbackPlan`): removals, new sections, new cards, edits, then lines.
 *
 * While it plays, the editor shows `display`, a copy the sweeps build up, and the
 * board is locked: a shield takes every press and wheel, and a chip at the top
 * says what is happening with a Skip button. In each sweep the Kiro cursor glides
 * across its items in order and they draw in overlapping windows, so several
 * outlines drag out, several texts type and several lines draw at once. A sweep
 * takes at most 1.6 s however many items it holds (`sweepMs`). The camera eases to
 * a sweep that would land out of view. When the last sweep lands `display` goes
 * back to null and the editor shows the saved canvas, which the sweeps arrived at.
 *
 * `thinking` shows the cursor in the middle of the board while the agent's turn
 * runs, still, with a "thinking" tag and moving dots; a change that then arrives
 * plays from there.
 */
import { useCallback, useEffect, useRef, useState, type MutableRefObject, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { FLOAT_SHADOW } from '../canvasPaint'
import { connectorRoute, lineLookOf } from '../connectorGeometry'
import type { Canvas, Pt } from '../canvasModel'
import {
  MAX_STEPS, MS, applyStep, cameraMove, easeInOut, groupSteps, openingView, planSteps, stepBox, sweepMs, sweepWindow,
  typedAt, union, viewToShow, within,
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
  /** Outlines being dragged out for new shapes, several at once in a sweep. */
  ghosts: (Box & { opacity: number })[]
  /** Shapes being worked on. */
  rings: Box[]
  /** Lines drawing themselves: a path in canvas units and how much of it shows. */
  trails: { d: string; t: number }[]
}

const noMarks = (): Marks => ({ cursor: null, pressed: false, ghosts: [], rings: [], trails: [] })

/** Keeps *layer* holding exactly *n* children made by *make*, reusing those it has. */
function pool<T extends Element>(layer: Element | null, n: number, make: () => T): T[] {
  if (!layer) return []
  while (layer.children.length < n) layer.appendChild(make())
  while (layer.children.length > n) layer.lastChild?.remove()
  return Array.from(layer.children) as T[]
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
  const marks = useRef<Marks>(noMarks())
  const view = useRef<View>({ x: 0, y: 0, zoom: 1 })
  const cursorEl = useRef<HTMLDivElement>(null)
  const ghostLayer = useRef<HTMLDivElement>(null)
  const ringLayer = useRef<HTMLDivElement>(null)
  const trailSvg = useRef<SVGSVGElement>(null)

  const playing = display !== null
  const active = playing || thinking

  useEffect(() => {
    if (!active) return
    let frame = 0
    const draw = () => {
      const v = playing ? view.current : camera.current?.get() ?? view.current
      const m = marks.current
      const place = (el: HTMLElement, b: Box, opacity = 1) => {
        el.style.transform = `translate(${b.x * v.zoom + v.x}px, ${b.y * v.zoom + v.y}px)`
        el.style.width = `${b.w * v.zoom}px`
        el.style.height = `${b.h * v.zoom}px`
        el.style.opacity = String(opacity)
      }
      const ghostEls = pool(ghostLayer.current, m.ghosts.length, () => {
        const el = document.createElement('div')
        el.className = 'absolute left-0 top-0 rounded-lg border-2 border-dashed border-accent'
        el.style.background = 'color-mix(in srgb, var(--accent) 9%, transparent)'
        return el
      })
      m.ghosts.forEach((g, i) => place(ghostEls[i], g, g.opacity))
      const ringEls = pool(ringLayer.current, m.rings.length, () => {
        const el = document.createElement('div')
        el.className = 'absolute left-0 top-0 rounded-xl'
        el.style.outline = '3px solid var(--accent)'
        el.style.outlineOffset = '5px'
        return el
      })
      m.rings.forEach((r, i) => place(ringEls[i], r))
      const svg = trailSvg.current
      if (svg) {
        svg.style.transform = `translate(${v.x}px, ${v.y}px) scale(${v.zoom})`
        const paths = pool(svg, m.trails.length, () => {
          const el = document.createElementNS('http://www.w3.org/2000/svg', 'path')
          el.setAttribute('fill', 'none')
          el.setAttribute('stroke', 'var(--accent)')
          el.setAttribute('stroke-width', '4')
          el.setAttribute('stroke-linecap', 'round')
          el.setAttribute('vector-effect', 'non-scaling-stroke')
          el.setAttribute('pathLength', '1')
          el.setAttribute('stroke-dasharray', '1')
          return el
        })
        m.trails.forEach((tr, i) => {
          if (paths[i].getAttribute('d') !== tr.d) paths[i].setAttribute('d', tr.d)
          paths[i].setAttribute('stroke-dashoffset', String(1 - tr.t))
        })
      }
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
    const show = (c: Canvas) => { if (alive.current) setDisplay(c) }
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

    /** Where the cursor is while an item draws: inside a new shape, at a line's start, else the middle. */
    const anchorOf = (step: Step, c: Canvas): Pt => {
      if (step.op === 'add') return { x: step.shape.x + step.shape.w * 0.6, y: step.shape.y + step.shape.h * 0.6 }
      if (step.op === 'connect') {
        const a = c.shapes.find(s => s.id === step.connector.from)
        if (a) return { x: a.x + a.w / 2, y: a.y + a.h / 2 }
      }
      const b = stepBox(step, c)
      return b ? { x: b.x + b.w / 2, y: b.y + b.h / 2 } : m.cursor ?? { x: 0, y: 0 }
    }

    let counted = 0

    /**
     * One stroke: every item of the sweep draws in its own overlapping window, so
     * several outlines drag out and several texts type at once while the cursor
     * glides across them in order.
     */
    const sweep = async (items: Step[], base: Canvas): Promise<Canvas> => {
      const n = items.length
      const windows = items.map((_, i) => sweepWindow(i, n))
      const anchors = items.map(s => anchorOf(s, base))
      const boxes = items.map(s => stepBox(s, base)).filter((b): b is Box => !!b)
      if (boxes.length) await bringIntoView(boxes.reduce(union))
      await fly(anchors[0])
      // Lines are routed between the shapes as they stand when the sweep starts.
      const routes = items.map(s => {
        if (s.op !== 'connect') return null
        const a = base.shapes.find(x => x.id === s.connector.from), b = base.shapes.find(x => x.id === s.connector.to)
        return a && b ? connectorRoute(a, b, s.connector, lineLookOf(base.mode)).d : null
      })
      const frame = (t: number): Canvas => {
        let c = base
        const ghosts: Marks['ghosts'] = [], rings: Box[] = [], trails: Marks['trails'] = []
        items.forEach((step, i) => {
          const p = within(t, windows[i])
          if (p <= 0) return
          switch (step.op) {
            case 'add': {
              const s = step.shape
              if (p < 0.4) {
                const g = easeInOut(p / 0.4)
                ghosts.push({ x: s.x, y: s.y, w: s.w * g, h: s.h * g, opacity: 1 })
                return
              }
              c = applyStep(c, step, s.text ? typedAt('', s.text, Math.min(1, (p - 0.4) / 0.6)) : '')
              if (p < 1) {
                ghosts.push({ x: s.x, y: s.y, w: s.w, h: s.h, opacity: Math.max(0, 1 - (p - 0.4) / 0.2) })
                if (s.text) rings.push(s)
              }
              return
            }
            case 'text': {
              c = applyStep(c, step, typedAt(step.from, step.to, p))
              const b = stepBox(step, c)
              if (p < 1 && b) rings.push(b)
              return
            }
            case 'move': {
              const a = c.shapes.find(x => x.id === step.id)
              if (!a) { c = applyStep(c, step); return }
              const e = easeInOut(p)
              const box = { x: a.x + (step.x - a.x) * e, y: a.y + (step.y - a.y) * e, w: a.w + (step.w - a.w) * e, h: a.h + (step.h - a.h) * e }
              c = applyStep(c, { ...step, ...box })
              if (p < 1) rings.push(box)
              return
            }
            case 'style': {
              if (p >= 0.5) c = applyStep(c, step)
              const b = stepBox(step, c)
              if (p < 1 && b) rings.push(b)
              return
            }
            case 'delete': {
              const b = stepBox(step, c)
              if (p >= 1) c = applyStep(c, step)
              else if (b) rings.push(b)
              return
            }
            case 'unlink':
              if (p >= 1) c = applyStep(c, step)
              return
            case 'connect': {
              const d = routes[i]
              if (p >= 1) c = applyStep(c, step)
              else if (d) trails.push({ d, t: easeInOut(p) })
            }
          }
        })
        m.ghosts = ghosts
        m.rings = rings
        m.trails = trails
        return c
      }
      m.pressed = true
      await animate(sweepMs(n), t => {
        show(frame(t))
        // The cursor glides from item to item as each one starts.
        const u = Math.min(n - 1, Math.max(0, t * (n - 1)))
        const k = Math.floor(u), f = easeInOut(u - k)
        const a = anchors[k], b = anchors[Math.min(n - 1, k + 1)]
        m.cursor = { x: a.x + (b.x - a.x) * f, y: a.y + (b.y - a.y) * f }
        const doneNow = counted + windows.filter(w => t >= w[1]).length
        if (alive.current) setProgress(cur => (cur && cur.done !== doneNow ? { ...cur, done: doneNow } : cur))
      }, linear)
      m.pressed = false
      const end = items.reduce((c, s) => applyStep(c, s), base)
      show(end)
      m.ghosts = []
      m.rings = []
      m.trails = []
      return end
    }

    void (async () => {
      show(before)
      if (alive.current) setProgress({ done: 0, total: steps.length })
      const area = safeArea(cam.size())
      const opening = openingView(steps, before, after, view.current, area)
      if (opening) {
        const move = cameraMove(view.current, opening, area)
        await animate(MS.camera, e => setView(move.at(e)))
      }
      let c = before
      for (const items of groupSteps(steps)) {
        c = await sweep(items, c)
        counted += items.length
        if (alive.current) setProgress({ done: counted, total: steps.length })
        await animate(MS.gap, () => {}, linear)
      }
      run.current = null
      const next = me.skip ? null : me.queued
      // The next batch plays on from this one's last frame, cursor and all.
      if (next && alive.current && startRef.current(after, next)) return
      marks.current = noMarks()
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
        <div ref={ghostLayer} className="absolute inset-0" />
        <div ref={ringLayer} className="absolute inset-0" />
        <svg ref={trailSvg} className="absolute left-0 top-0 overflow-visible" width={1} height={1} style={{ transformOrigin: '0 0' }} aria-hidden />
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

