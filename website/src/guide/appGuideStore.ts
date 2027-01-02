/**
 * What an app's routed page and the dashboard's guides tell each other: the
 * steps the page started (`AppGuide`), the app's own drawing (`useGuideUi`),
 * and the step a guide asks that drawing to draw.
 *
 * `AppHost` makes one host per mounted routed page (`AppGuideHost.tsx`) and
 * gives it to the page by context. `GuideLayer`, which is outside the app's
 * React tree, finds it by the app's name for an agent's `app.show`.
 *
 * A leaf module: the SDK barrel imports it, so it pulls in none of the guide.
 */
import { createContext, useSyncExternalStore, type ComponentType } from 'react'
import { registerModuleStateReset } from '../lib/moduleStateReset'

/** What an app's own drawing gets, for each step, whoever started the guide. */
export interface GuideStepProps {
  /** This page's `AppGuide`, or an agent's `app.show` guide. */
  source: 'page' | 'agent'
  /** The app's display name. */
  app: string
  /** The id given to `useGuideTarget`. */
  target: string
  /** The control's box, in pixels from the corner of the layer `highlight` draws in. */
  rect: { top: number; left: number; width: number; height: number }
  /** The step's line, in the language shown. */
  text: string
  /** 1-based, over the whole guide. */
  step: number
  total: number
  /** The control removes data. The host shows the warning above your drawing. */
  caution: boolean
  /** The person went on. On the last step this finishes the guide. Does nothing once another step is shown. */
  next: () => void
  /** The person ended the guide early. */
  close: () => void
}

/** An app's own drawing. Either part may be left out; ours is drawn for it. */
export interface GuideUi {
  /** Marks the control. Drawn over the page area; takes no clicks. */
  highlight?: ComponentType<GuideStepProps>
  /** The step's words and buttons. Drawn in the card beside the control. */
  showStep?: ComponentType<GuideStepProps>
}

export type GuidePart = keyof GuideUi

export interface AppGuideStep {
  target: string
  text: string
  /** The control removes data: the step says so before the person presses it. */
  caution?: boolean
}

export interface AppGuideProps {
  steps: readonly AppGuideStep[]
  /** The index of the step shown; null is closed. */
  step: number | null
  /** `finished` is true only when null follows the last step's Next. */
  onStep: (next: number | null, finished: boolean) => void
}

/** A step handed to the app's drawing, with the host's elements it draws in. */
export interface GuideSurface {
  props: GuideStepProps
  boxes: Readonly<Partial<Record<GuidePart, HTMLElement>>>
}

export interface AppGuideHostStore {
  readonly app: string
  readonly subscribe: (listener: () => void) => () => void
  /** The routed page is on screen (a kept page is not). */
  readonly isShown: () => boolean
  readonly setShown: (shown: boolean) => void
  /** The drawing registered last, or null. */
  readonly ui: () => GuideUi | null
  readonly setUi: (owner: symbol, ui: GuideUi | null) => void
  /** The page's guide mounted last, or null. */
  readonly guide: () => AppGuideProps | null
  /** Which `AppGuide` that is, so a step of one is never taken for another's. */
  readonly guideOwner: () => symbol | null
  readonly setGuide: (owner: symbol, guide: AppGuideProps | null) => void
  readonly failed: (part: GuidePart) => boolean
  readonly fail: (part: GuidePart) => void
  readonly surface: () => GuideSurface | null
  readonly setSurface: (owner: symbol, surface: GuideSurface | null) => void
}

/** The last entry of *map*, or null. */
function last<T>(map: ReadonlyMap<symbol, T>): T | null {
  let value: T | null = null
  for (const v of map.values()) value = v
  return value
}

// A part that threw stays ours until the page loads again, so a remounted app
// page does not throw at the person a second time.
const failedParts = new Set<string>()

export function createAppGuideHost(app: string): AppGuideHostStore {
  const listeners = new Set<() => void>()
  const uis = new Map<symbol, GuideUi>()
  const guides = new Map<symbol, AppGuideProps>()
  const surfaces = new Map<symbol, GuideSurface>()
  let shown = false
  const notify = () => { for (const l of [...listeners]) l() }
  const put = <T,>(map: Map<symbol, T>, owner: symbol, value: T | null) => {
    if (value === null ? !map.delete(owner) : map.get(owner) === value) return
    if (value !== null) map.set(owner, value)
    notify()
  }
  return {
    app,
    subscribe: (l) => { listeners.add(l); return () => { listeners.delete(l) } },
    isShown: () => shown,
    setShown: (next) => { if (shown !== next) { shown = next; notify(); notifyHosts() } },
    ui: () => last(uis),
    setUi: (owner, ui) => {
      const before = uis.get(owner)
      if (ui && before && before.highlight === ui.highlight && before.showStep === ui.showStep) return
      put(uis, owner, ui)
    },
    guide: () => last(guides),
    guideOwner: () => [...guides.keys()].pop() ?? null,
    setGuide: (owner, guide) => {
      if (guide && !guides.has(owner) && guides.size > 0) {
        // eslint-disable-next-line no-console -- tells the app's author
        console.warn('[app guide] %s has more than one AppGuide open; the last one is shown.', app)
      }
      put(guides, owner, guide)
    },
    failed: (part) => failedParts.has(`${app}:${part}`),
    fail: (part) => { failedParts.add(`${app}:${part}`); notify() },
    surface: () => last(surfaces),
    setSurface: (owner, surface) => put(surfaces, owner, surface),
  }
}

/** The host of the routed page this component is on; null anywhere else. */
export const AppGuideHostContext = createContext<AppGuideHostStore | null>(null)

// ── the tab's hosts, for the guide layer ──

const hosts = new Map<symbol, AppGuideHostStore>()
const hostListeners = new Set<() => void>()
const notifyHosts = () => { for (const l of [...hostListeners]) l() }

export function mountAppGuideHost(store: AppGuideHostStore): () => void {
  const key = Symbol(store.app)
  hosts.set(key, store)
  notifyHosts()
  return () => { hosts.delete(key); notifyHosts() }
}

function subscribeHosts(listener: () => void): () => void {
  hostListeners.add(listener)
  return () => { hostListeners.delete(listener) }
}

/** The host of *app*'s routed page that is on screen (a kept page is mounted but hidden); null when none is. */
export function useMountedAppGuideHost(app: string | null): AppGuideHostStore | null {
  const read = () => {
    let found: AppGuideHostStore | null = null
    if (app !== null) for (const h of hosts.values()) if (h.app === app && h.isShown()) found = h
    return found
  }
  return useSyncExternalStore(subscribeHosts, read, read)
}

const NEVER = () => () => {}

/** *read* of a host's state, re-read on each change; *read* must return a stable value. */
export function useAppGuideHostValue<T>(host: AppGuideHostStore | null, read: (host: AppGuideHostStore) => T, none: T): T {
  const get = () => (host ? read(host) : none)
  return useSyncExternalStore(host?.subscribe ?? NEVER, get, get)
}

// ── whose turn it is ──

let layerBusy = false
const layerListeners = new Set<() => void>()

/** `GuideLayer` says whether it has anything on screen: the page's guide waits then. */
export function setGuideLayerBusy(busy: boolean): void {
  if (layerBusy === busy) return
  layerBusy = busy
  for (const l of [...layerListeners]) l()
}

export function useGuideLayerBusy(): boolean {
  const get = () => layerBusy
  return useSyncExternalStore((l) => { layerListeners.add(l); return () => { layerListeners.delete(l) } }, get, get)
}

/** Test seam: a fresh tab. */
export function __resetAppGuideHostForTests(): void {
  failedParts.clear()
  hosts.clear()
  layerBusy = false
}
registerModuleStateReset(__resetAppGuideHostForTests)
