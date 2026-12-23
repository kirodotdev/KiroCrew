/**
 * A guide step drawn by the app's own components (`useGuideUi`). The host keeps
 * the elements they draw in: a layer over the page area for `highlight`, and a
 * box in the card for `showStep`, under a strip that says which app this is and
 * always holds Close. Each element contains what is drawn in it, `position:
 * fixed` included, so a drawing cannot cover the sidebar or that strip.
 *
 * Used by `GuideLayer` (an agent's `app.show`) and `PageGuide` (the page's own).
 */
import { useEffect, useLayoutEffect, useMemo, useReducer, useRef, useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { AlertTriangle, Compass, X } from 'lucide-react'
import { OverlayPortal } from '../components/overlayRoot'
import { MORE_BELOW_MASK } from '../components/moreBelowMask'
import { IconButton } from '../components/ui'
import { useScrollEdgesY } from '../hooks/useScrollEdges'
import { guideUntrusted } from './guideMarkers'
import { PageAreaLayer } from './pageAreaLayer'
import { useAppGuideHostValue, type AppGuideHostStore, type GuideStepProps } from './appGuideStore'
import type { GuideRect } from './useGuideStepTracker'

/** The dashboard's page area (`#main-content`), or the viewport when it has no box. */
function pageAreaBox(): GuideRect {
  const r = document.getElementById('main-content')?.getBoundingClientRect()
  return r && r.width > 0 && r.height > 0
    ? { top: r.top, left: r.left, width: r.width, height: r.height }
    : { top: 0, left: 0, width: window.innerWidth, height: window.innerHeight }
}

const NO_AREA: GuideRect = { top: 0, left: 0, width: 0, height: 0 }

/** A step as the guide knows it; the drawing's `rect` is worked out here. */
type AppDrawnStep = Omit<GuideStepProps, 'rect'>

export interface AppDrawing {
  /** The app draws this part of the step now; false draws ours. */
  highlight: boolean
  showStep: boolean
  step: AppDrawnStep | null
  area: GuideRect
  setHighlightBox: (el: HTMLElement | null) => void
  setStepBox: (el: HTMLElement | null) => void
}

/**
 * Which parts of *step* the app on *host* draws, and the hand-off to it. Only
 * while its page is shown and the control is on screen (*anchor*, in viewport
 * pixels): in every other state our own card says what is going on. *guide*
 * names the guide the step is from (an `AppGuide`'s owner, an agent guide's
 * id); it never reaches the app.
 */
export function useAppDrawing(host: AppGuideHostStore | null, step: AppDrawnStep | null, anchor: GuideRect | null, guide: unknown = null): AppDrawing {
  const [owner] = useState(() => Symbol('guide-surface'))
  const [highlightBox, setHighlightBox] = useState<HTMLElement | null>(null)
  const [stepBox, setStepBox] = useState<HTMLElement | null>(null)
  const drawable = !!step && !!anchor
  const highlight = useAppGuideHostValue(host, h => h.isShown() && !h.failed('highlight') && !!h.ui()?.highlight, false) && drawable
  const showStep = useAppGuideHostValue(host, h => h.isShown() && !h.failed('showStep') && !!h.ui()?.showStep, false) && drawable
  // Measured only for an app's step: the dashboard's own guides render often.
  const area = step ? pageAreaBox() : NO_AREA
  // Measured again when the page area changes size (a terminal docked under
  // it, the sidebar collapsed): nothing else re-renders while the control is
  // missing or stays put.
  const [, remeasure] = useReducer((n: number) => n + 1, 0)
  const stepUp = !!step
  useEffect(() => {
    const main = stepUp ? document.getElementById('main-content') : null
    if (!main || typeof ResizeObserver === 'undefined') return
    const ro = new ResizeObserver(remeasure)
    ro.observe(main)
    return () => ro.disconnect()
  }, [stepUp])

  // The app may hold `next` and `close` from an earlier render, or call them
  // late (a timer): they act only while the app still draws the step they were
  // given with, or do nothing. Each time the app starts drawing a step it gets
  // a new token, so a step drawn again does not take calls from its earlier
  // drawing, and none is current while ours is shown or nothing is. A step of
  // another guide, or with other words, is another step, even on the same
  // control; a re-render with the same words keeps the token.
  const drawn = highlight || showStep
  const key = step && drawn ? JSON.stringify([step.source, step.step, step.total, step.target, step.text]) : ''
  const token = useMemo(() => ({ key, guide }), [key, guide])
  const now = useRef<{ token: object; step: AppDrawnStep | null } | null>(null)
  useLayoutEffect(() => {
    now.current = { token, step }
    return () => { now.current = null }
  })
  const acts = useMemo(() => {
    const current = () => (now.current?.token === token ? now.current.step : null)
    return { next: () => current()?.next(), close: () => current()?.close() }
  }, [token])
  // Compared by value, so the app's components re-render only on a real change.
  const data = step && anchor && drawn ? JSON.stringify({
    ...step,
    rect: { top: anchor.top - area.top, left: anchor.left - area.left, width: anchor.width, height: anchor.height },
  }) : ''
  const props = useMemo(() => (data ? { ...(JSON.parse(data) as Omit<GuideStepProps, 'next' | 'close'>), ...acts } : null), [data, acts])

  // Before paint, so the card never shows an empty box.
  useLayoutEffect(() => {
    const boxes = { ...(highlight && highlightBox ? { highlight: highlightBox } : {}), ...(showStep && stepBox ? { showStep: stepBox } : {}) }
    host?.setSurface(owner, props && Object.keys(boxes).length > 0 ? { props, boxes } : null)
  }, [host, owner, props, highlight, showStep, highlightBox, stepBox])
  useLayoutEffect(() => () => host?.setSurface(owner, null), [host, owner])

  return { highlight, showStep, step, area, setHighlightBox, setStepBox }
}

/**
 * The layer an app's `highlight` draws in: over the page area only, never
 * pressed or read out. Part of the guide's own layer, so nothing drawn here
 * counts as the page's (a dialog, a busy mark, a control found by name).
 */
export function AppHighlightLayer({ drawing }: { drawing: AppDrawing }) {
  const { area, setHighlightBox } = drawing
  const [ref] = useState(() => (el: HTMLDivElement | null) => {
    // React 18 has no `inert` prop.
    el?.setAttribute('inert', '')
    setHighlightBox(el)
  })
  return (
    <PageAreaLayer>
      <OverlayPortal>
        <div
          ref={ref}
          aria-hidden="true"
          data-testid="guide-app-highlight"
          data-guide-layer=""
          {...guideUntrusted}
          className="pointer-events-none fixed z-[10002]"
          style={{ contain: 'layout paint', top: area.top, left: area.left, width: area.width, height: area.height }}
        />
      </OverlayPortal>
    </PageAreaLayer>
  )
}

/** Which app this guide is from, and its Close. */
export function GuideFromHead({ app, onClose }: { app: string; onClose: () => void }) {
  const { t } = useTranslation()
  const close = t('components.guideLayer.close')
  return (
    <div className="flex items-center gap-2">
      <Compass size={16} className="shrink-0 text-accent" aria-hidden="true" />
      <span className="min-w-0 flex-1 break-words font-semibold text-text-strong" data-testid="guide-from-app">{t('components.guideLayer.note_from', { name: app })}</span>
      <IconButton aria-label={close} title={close} onClick={onClose} className="shrink-0" data-testid="guide-app-close"><X size={14} aria-hidden="true" /></IconButton>
    </div>
  )
}

/** The control the step points at removes data. */
export function GuideCaution() {
  const { t } = useTranslation()
  return (
    <p className="m-0 flex items-start gap-1.5 text-warn" role="note" data-testid="guide-step-caution">
      <AlertTriangle size={13} className="mt-0.5 shrink-0" aria-hidden="true" />
      <span>{t('components.guideLayer.step_caution')}</span>
    </p>
  )
}

/**
 * The card around an app's own `showStep`: our strip, stacked above the box the
 * app draws in. The step's line is read out from here, so it is announced
 * whatever the app draws. *children* are ours too (an agent's note): with the
 * caution they sit above the app's box, outside it, and scroll with it, so a
 * long note never leaves the app's part no room. *error* stays in the strip.
 */
export function AppStepCard({ drawing, onFocus, onBlur, error, children }: {
  drawing: AppDrawing
  /** Focus moving in the app's part, which React reports to the app's tree instead. */
  onFocus?: (e: FocusEvent) => void
  onBlur?: (e: FocusEvent) => void
  error?: ReactNode
  children?: ReactNode
}) {
  const { step, setStepBox } = drawing
  const [box, setBox] = useState<HTMLDivElement | null>(null)
  // In a card cut short the note and the app's part scroll, under our strip,
  // and fade while more is below; whatever either draws re-measures it.
  const [attachScroller, edges, , attachContent] = useScrollEdgesY<HTMLDivElement>()
  useLayoutEffect(() => {
    setStepBox(box)
    return () => setStepBox(null)
  }, [box, setStepBox])
  useLayoutEffect(() => {
    if (!box) return
    if (onFocus) box.addEventListener('focusin', onFocus)
    if (onBlur) box.addEventListener('focusout', onBlur)
    return () => {
      if (onFocus) box.removeEventListener('focusin', onFocus)
      if (onBlur) box.removeEventListener('focusout', onBlur)
    }
  }, [box, onFocus, onBlur])
  if (!step) return null
  // The note block hides when empty (a note can render nothing); while it
  // shows, the strip and it join into one block, with no gap between them.
  return (
    <>
      <div className="sticky top-0 z-10 flex flex-col gap-1.5 rounded-xl border border-border bg-card px-3 py-2 [&:has(+div>div>[data-guide-note]:not(:empty))]:rounded-b-none [&:has(+div>div>[data-guide-note]:not(:empty))]:border-b-0 [&:has(+div>div>[data-guide-note]:not(:empty))]:pb-0" data-testid="guide-app-strip">
        <GuideFromHead app={step.app} onClose={step.close} />
        <p className="sr-only" aria-live="polite">{step.text}</p>
        {error}
      </div>
      <div
        ref={attachScroller}
        data-testid="guide-app-scroll"
        className={`min-h-0 overflow-y-auto has-[>div>[data-guide-note]:not(:empty)]:-mt-1.5 ${edges.bottom ? MORE_BELOW_MASK : ''}`}
        // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- while it hides text, the keyboard needs a stop to scroll it
        tabIndex={edges.top || edges.bottom ? 0 : undefined}
      >
        <div ref={attachContent} className="flex flex-col gap-1.5">
          <div data-guide-note="" data-testid="guide-app-note" className="flex flex-col gap-1.5 rounded-b-xl border border-t-0 border-border bg-card px-3 pt-1.5 pb-2 empty:hidden">
            {step.caution && <GuideCaution />}
            {children}
          </div>
          <div ref={setBox} data-testid="guide-app-step" {...guideUntrusted} className="relative isolate" style={{ contain: 'layout paint' }} />
        </div>
      </div>
    </>
  )
}
