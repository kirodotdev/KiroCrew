/**
 * An app's guide on its own page (`@kirocrew/app-sdk`, level 105): the steps the
 * page starts, and the app's own drawing of a guide.
 *
 * Both only register with the page's host (`guide/appGuideStore.ts`); the dashboard
 * draws the step, or asks the app's components to. This module is on the SDK
 * barrel the dashboard loads up front, so the drawing itself loads on first use.
 */
import { useContext, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { AppGuideHostContext, type AppGuideProps, type GuideUi } from '../guide/appGuideStore'

export type { AppGuideProps, AppGuideStep, GuideStepProps, GuideUi } from '../guide/appGuideStore'

/** After this many renders in a row with new components, the drawing remounts on every render. */
const UNSTABLE_AFTER = 5

/**
 * Steps on this app's own page, each pointing at a control marked with
 * `useGuideTarget`. The page holds the step: render this with `step: 0` when the
 * person presses your button, and put what `onStep` gives you back in `step`.
 *
 * Draws nothing outside the app's routed page (a side-panel tab, a startup
 * component, a desktop window), and says so in the console.
 */
export function AppGuide({ steps, step, onStep }: AppGuideProps): null {
  const host = useContext(AppGuideHostContext)
  const [owner] = useState(() => Symbol('app-guide'))
  const open = step !== null
  const valid = open && Number.isInteger(step) && step >= 0 && step < steps.length
  // Every render: `steps` and `onStep` are often new each time, and the guide
  // drawn must report to the page as it is now.
  useLayoutEffect(() => {
    host?.setGuide(owner, valid ? { steps, step, onStep } : null)
  }, [host, owner, valid, steps, step, onStep])
  useLayoutEffect(() => () => host?.setGuide(owner, null), [host, owner])
  useEffect(() => {
    if (!open) return
    // eslint-disable-next-line no-console -- tells the app's author
    if (!host) console.warn('[app guide] AppGuide draws only on the app\'s own page, not in a panel, startup component or window.')
    // eslint-disable-next-line no-console -- tells the app's author
    else if (!valid) console.warn(`[app guide] AppGuide has no step ${step}; it has ${steps.length}.`)
  }, [host, open, valid, step, steps.length])
  return null
}

/**
 * Draw this app's guides with its own components, for `AppGuide` and for an
 * agent's `app.show` alike. Call it on the routed page; it holds until the
 * calling component unmounts. Define the components at module level: one made
 * while rendering is a new component each time, so React remounts it.
 *
 * The dashboard still draws "From <app>" and Close above `showStep`, and draws
 * its own part for one that is left out or that throws.
 */
export function useGuideUi({ highlight, showStep }: GuideUi): void {
  const host = useContext(AppGuideHostContext)
  const [owner] = useState(() => Symbol('guide-ui'))
  useLayoutEffect(() => {
    host?.setUi(owner, highlight || showStep ? { highlight, showStep } : null)
  }, [host, owner, highlight, showStep])
  // Renders in a row that brought new components: a page that switches looks has renders between.
  const seen = useRef({ highlight, showStep, inARow: 0 })
  useEffect(() => {
    const before = seen.current
    const same = before.highlight === highlight && before.showStep === showStep
    seen.current = { highlight, showStep, inARow: same ? 0 : before.inARow + 1 }
    // eslint-disable-next-line no-console -- tells the app's author
    if (seen.current.inARow === UNSTABLE_AFTER) console.warn('[app guide] useGuideUi keeps getting new components. Define them outside your component, or each render remounts them.')
  })
  useLayoutEffect(() => () => host?.setUi(owner, null), [host, owner])
}
