/**
 * The guide an app's page starts itself (the SDK's `AppGuide`): one step at a
 * time beside a control of that page, drawn with `GuideLayer`'s own arrow and
 * panel, or by the app's components (`appDrawing.tsx`). The page holds the
 * step; this draws it and reports Next, Close and Escape to it.
 *
 * It yields to everything else: hidden while the page is off screen, while
 * `GuideLayer` shows anything, and while a modal dialog is open. It comes back
 * at the same step. It is drawn at the page area's own level
 * (`pageAreaLayer.tsx`), so whatever the dashboard puts over the page covers
 * it; while covered it leaves Escape and the keyboard alone (`cardCovered`).
 */
import { Fragment, useEffect, useLayoutEffect, useMemo, useRef, useSyncExternalStore, type MutableRefObject, type RefObject } from 'react'
import { useTranslation } from 'react-i18next'
import { useReducedMotion } from 'framer-motion'
import { Btn } from '../components/ui'
import { OverlayPortal, useLocalCrewHidden } from '../components/overlayRoot'
import { MORE_BELOW_MASK } from '../components/moreBelowMask'
import { anotherEscapeOwnerIsOpen } from '../components/chat-input/escapeOwners'
import { useEscapeLayerAfterHandlers } from '../hooks/useEscapeLayerAfterHandlers'
import { useScrollEdgesY } from '../hooks/useScrollEdges'
import { AppHighlightLayer, AppStepCard, GuideCaution, GuideFromHead, useAppDrawing } from './appDrawing'
import { useAppGuideHostValue, useGuideLayerBusy, type AppGuideHostStore } from './appGuideStore'
import { modalDialogInSight } from './openModalDialog'
import type { GuideStepPlan } from './guideActions'
import { GuideArrow, GuidePanel, clampToViewport, useGuideSurroundings } from './GuideLayer'
import { PageAreaLayer } from './pageAreaLayer'
import { useGuideStepTracker } from './useGuideStepTracker'

const nothingSent = () => false

const watchNothing = () => () => {}
function watchDialogs(onChange: () => void): () => void {
  const mo = new MutationObserver(onChange)
  mo.observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ['aria-modal', 'role', 'data-state', 'hidden', 'class', 'style'] })
  // A dialog that fades to invisible turns so when the fade ends, with no
  // change to the document then.
  document.addEventListener('transitionend', onChange)
  document.addEventListener('animationend', onChange)
  return () => {
    mo.disconnect()
    document.removeEventListener('transitionend', onChange)
    document.removeEventListener('animationend', onChange)
  }
}

/**
 * Whether any page dialog is open and drawn, a Radix one ("Search all chats")
 * included; false while not *enabled*. Read in the render itself, not an effect later:
 * the tracker scrolls to the control as soon as it is enabled, so it must not
 * be enabled for one render behind a dialog that is already open.
 */
function useDialogOver(enabled: boolean): boolean {
  // A new function each render, on purpose. The tracker sets state while it
  // renders a new step, and in that repeated render React records the value
  // only for a changed function; with a fixed one the close would go unseen.
  return useSyncExternalStore(enabled ? watchDialogs : watchNothing, () => enabled && modalDialogInSight())
}

/**
 * Whether something drawn over the page covers the card: what is drawn at the
 * card's centre is not part of it. Names no surface. A card not yet shown, or
 * a point nothing answers for, counts as not covered.
 */
function cardCovered(panel: HTMLElement | null): boolean {
  if (!panel || typeof document.elementFromPoint !== 'function' || getComputedStyle(panel).visibility === 'hidden') return false
  const r = panel.getBoundingClientRect()
  const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2)
  return !!hit && !panel.contains(hit)
}

/**
 * Notes, as the card it sits in is removed, that the keyboard was in that
 * card. It runs before the card's elements leave the page, while focus is
 * still there. Placed first in the card.
 */
function CardFocus({ panel, wasIn }: { panel: MutableRefObject<HTMLElement | null>; wasIn: MutableRefObject<boolean> }) {
  useLayoutEffect(() => () => {
    const el = panel.current
    const at = document.activeElement
    if (el && at && at !== el && el.contains(at)) wasIn.current = true
  }, [panel, wasIn])
  return null
}

export default function PageGuide({ host, displayName, active, opener }: {
  host: AppGuideHostStore
  displayName: string
  active: boolean
  /** Where the keyboard was when the guide was started. */
  opener: RefObject<Element | null>
}) {
  const { t } = useTranslation()
  const reduceMotion = !!useReducedMotion()
  const guide = useAppGuideHostValue(host, h => h.guide(), null)
  const guideOwner = useAppGuideHostValue(host, h => h.guideOwner(), null)
  const layerBusy = useGuideLayerBusy()
  const crewHidden = useLocalCrewHidden()
  const live = !!guide && active && !layerBusy && !crewHidden
  const dialogOver = useDialogOver(live)
  const shown = live && !dialogOver

  const index = guide?.step ?? 0
  const current = guide?.steps[index] ?? null
  const target = current?.target ?? ''
  const plan = useMemo<GuideStepPlan>(() => ({
    target: { kind: 'appTarget', app: host.app, target },
    complete: { kind: 'ack' },
    // Never read: the page wrote the step's words.
    textKey: '',
  }), [host.app, target])
  const stepId = `${index}:${target}`
  const warned = useRef('')
  const rect = useGuideStepTracker({
    stepId,
    step: plan,
    enabled: shown,
    suppressMissing: false,
    reduceMotion,
    covered: () => modalDialogInSight(),
    onObserved: nothingSent,
    // `false` says nothing was sent, which uses up none of the tracker's
    // attempts: it keeps looking, however late the page draws the control.
    onMissing: () => {
      if (warned.current !== stepId) {
        warned.current = stepId
        // eslint-disable-next-line no-console -- tells the app's author
        console.warn('[app guide] %s: no single control marked "%s" is shown on the page.', host.app, target)
      }
      return false
    },
  })
  const anchor = useMemo(() => (shown && rect ? clampToViewport(rect, { width: window.innerWidth, height: window.innerHeight }) : null), [shown, rect])
  const { obstacles, reserved } = useGuideSurroundings(anchor)

  const last = !!guide && index === guide.steps.length - 1
  const next = () => (last ? guide?.onStep(null, true) : guide?.onStep(index + 1, false))
  const close = () => guide?.onStep(null, false)
  const drawing = useAppDrawing(host, shown && guide && current ? {
    source: 'page',
    app: displayName,
    target,
    text: current.text,
    step: index + 1,
    total: guide.steps.length,
    caution: current.caution === true,
    next,
    close,
  } : null, anchor, guideOwner)

  // The person pressed the page's button, so the keyboard goes to the card, and
  // back when it closes; never away from somewhere they have moved to since.
  const panelEl = useRef<HTMLElement | null>(null)
  useEscapeLayerAfterHandlers(shown, () => (anotherEscapeOwnerIsOpen() || cardCovered(panelEl.current) ? 'pass' : 'act'), close)
  // In a card cut short the step's text fades while more of it is below.
  const [attachBody, bodyEdges, , attachText] = useScrollEdgesY<HTMLDivElement>()
  const focused = useRef(false)
  useEffect(() => () => {
    const at = document.activeElement
    const back = opener.current
    if ((!at || at === document.body) && back instanceof HTMLElement && back.isConnected) back.focus({ preventScroll: true })
  }, [opener])
  const onShown = () => {
    if (focused.current || cardCovered(panelEl.current)) return
    focused.current = true
    const at = document.activeElement
    if (!at || at === document.body || at === opener.current) panelEl.current?.focus({ preventScroll: true })
  }
  // The app's card and ours swap while the panel stays (the next control is
  // measured with ours). The keyboard that was in the card goes to the panel.
  const cardHadFocus = useRef(false)
  useLayoutEffect(() => {
    if (!cardHadFocus.current) return
    cardHadFocus.current = false
    const at = document.activeElement
    const panel = panelEl.current
    if ((!at || at === document.body) && panel?.isConnected) panel.focus({ preventScroll: true })
  })

  if (!shown || !current) return null
  const { area } = drawing
  return (
    <>
      {drawing.highlight
        ? <AppHighlightLayer drawing={drawing} />
        : anchor && <PageAreaLayer><OverlayPortal><GuideArrow rect={anchor} obstacles={obstacles} reduceMotion={reduceMotion} /></OverlayPortal></PageAreaLayer>}
      <GuidePanel
        rect={anchor}
        obstacles={obstacles}
        reserved={reserved}
        label={t('components.guideLayer.region_label')}
        reduceMotion={reduceMotion}
        panelRef={panelEl}
        bare={drawing.showStep}
        area={{ top: area.top, left: area.left, bottom: area.top + area.height, right: area.left + area.width }}
        onShown={onShown}
      >
        {drawing.showStep ? (
          <Fragment key="app">
            <CardFocus panel={panelEl} wasIn={cardHadFocus} />
            <AppStepCard drawing={drawing} />
          </Fragment>
        ) : (
          <Fragment key="ours">
            <CardFocus panel={panelEl} wasIn={cardHadFocus} />
            <GuideFromHead app={displayName} onClose={close} />
            {/* In a card cut to a short page area only this part scrolls: Close and Next stay in view. */}
            <div
              ref={attachBody}
              className={`flex min-h-0 flex-col gap-2 overflow-y-auto ${bodyEdges.bottom ? MORE_BELOW_MASK : ''}`}
              data-testid="guide-step-body"
              // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- while it hides text, the keyboard needs a stop to scroll it
              tabIndex={bodyEdges.top || bodyEdges.bottom ? 0 : undefined}
            >
              <p ref={attachText} className="m-0 break-words" aria-live="polite" data-testid="guide-step-text">{current.text}</p>
              {current.caution === true && <GuideCaution />}
            </div>
            <div className="flex justify-end">
              <Btn primary onClick={next} data-testid="guide-next">{last ? t('components.meetCrewmatesFlow.done') : t('components.guideLayer.next')}</Btn>
            </div>
          </Fragment>
        )}
      </GuidePanel>
    </>
  )
}
