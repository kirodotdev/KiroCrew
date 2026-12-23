/**
 * The guide's half inside an app's routed page. It gives the page its guide
 * host, draws the page's own guide, and draws the app's components into the
 * elements a guide lends them.
 *
 * It sits BESIDE the app's page in the React tree, never inside it: the app's
 * components still get the SDK's providers, but a press in the card does not
 * reach the page's own handlers, and a drawing that throws does not take the
 * page down with it.
 */
import { Component, Suspense, lazy, useEffect, useLayoutEffect, useMemo, useRef, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { AppGuideHostContext, createAppGuideHost, mountAppGuideHost, useAppGuideHostValue, type AppGuideHostStore, type GuidePart } from './appGuideStore'
import { loadPageGuide } from '../components/unpromptedChunkLoads'

// An unprompted chunk load, so a chunk a redeploy dropped ends the guide instead
// of reloading the page under what the person typed. A rejected load stays
// rejected in its `lazy`, so a guide that fails gets a fresh one and the next
// guide tries the load again.
let PageGuide = lazy(loadPageGuide)

class PartBoundary extends Component<{ onError: (error: unknown) => void; children: ReactNode }, { failed: boolean }> {
  state = { failed: false }
  static getDerivedStateFromError() { return { failed: true } }
  componentDidCatch(error: unknown) { this.props.onError(error) }
  render() { return this.state.failed ? null : this.props.children }
}

const PARTS: readonly GuidePart[] = ['highlight', 'showStep']

function AppDrawing({ host }: { host: AppGuideHostStore }) {
  const surface = useAppGuideHostValue(host, h => h.surface(), null)
  const ui = useAppGuideHostValue(host, h => h.ui(), null)
  if (!surface) return null
  return (
    <>
      {PARTS.map((part) => {
        const box = surface.boxes[part]
        const Drawn = ui?.[part]
        if (!box || !Drawn) return null
        return createPortal(
          <PartBoundary
            onError={(error) => {
              // eslint-disable-next-line no-console -- tells the app's author
              console.error('[app guide] %s: %s threw; the default is drawn instead.', host.app, part, error)
              host.fail(part)
            }}
          >
            <Suspense fallback={null}><Drawn {...surface.props} /></Suspense>
          </PartBoundary>,
          box,
          part,
        )
      })}
    </>
  )
}

export default function AppGuideHost({ app, displayName, active, children }: {
  app: string
  displayName: string
  /** The routed page is on screen; a kept page is hidden while inactive. */
  active: boolean
  children: ReactNode
}) {
  const host = useMemo(() => createAppGuideHost(app), [app])
  useLayoutEffect(() => { host.setShown(active) }, [host, active])
  useEffect(() => mountAppGuideHost(host), [host])
  const guiding = useAppGuideHostValue(host, h => h.guide() !== null, false)
  // Noted here, as the guide starts: `PageGuide` may still have to load, and the
  // person may have moved on to a field by then.
  const opener = useRef<Element | null>(null)
  useLayoutEffect(() => { if (guiding) opener.current = document.activeElement }, [guiding])
  return (
    <>
      <AppGuideHostContext.Provider value={host}>{children}</AppGuideHostContext.Provider>
      <AppDrawing host={host} />
      {guiding && (
        // A guide that cannot load or draw ends; the app's page stays as it is.
        <PartBoundary
          onError={(error) => {
            // eslint-disable-next-line no-console -- tells the app's author
            console.error('[app guide] %s: the guide could not be shown.', app, error)
            PageGuide = lazy(loadPageGuide)
            host.guide()?.onStep(null, false)
          }}
        >
          <Suspense fallback={null}><PageGuide host={host} displayName={displayName} active={active} opener={opener} /></Suspense>
        </PartBoundary>
      )}
    </>
  )
}
