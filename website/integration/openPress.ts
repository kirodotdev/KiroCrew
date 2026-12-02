// React DOM keeps one module-level "mouse is down" flag for its onSelect plugin:
// a mousedown that reaches a React root or portal container sets it, and only a
// mouseup, contextmenu or dragend clears it. While it is set React drops every
// onSelect. A browser always ends a press, but a test that fires mousedown alone
// leaves the flag set for every later test in its file, which then passes or fails
// by order. This module tracks the press the way React sees it, so setup.ts can
// fail the test that leaves one open and release it before the next test runs.

const PRESS_START = 'mousedown'
const PRESS_ENDS = ['mouseup', 'contextmenu', 'dragend'] as const

// React marks every container it delegates events from with this key prefix.
// It also marks the document, but only for selectionchange, so the document and
// window do not count.
const REACT_LISTENING_PREFIX = '_reactListening'

const reactListensOn = (target: EventTarget): boolean =>
  target instanceof Node &&
  target.nodeType !== Node.DOCUMENT_NODE &&
  Object.keys(target).some((key) => key.startsWith(REACT_LISTENING_PREFIX))

// The body counts as a container too. It outlives every test, and React starts
// listening on it the first time any test portals into it, so whether a press
// there reaches React depends on test order. Counting it always makes the check
// independent of order.
const listensOrMayListen = (target: EventTarget): boolean =>
  reactListensOn(target) || target === document.body

// React's onSelect plugin runs on the bubble phase only, so a non-bubbling event
// reaches it only when dispatched on a container itself.
const reactContainerOnPath = (event: Event): EventTarget | undefined => {
  const path = event.bubbles ? event.composedPath() : [event.target]
  return path.find((target): target is EventTarget => target !== null && listensOrMayListen(target))
}

interface OpenPress {
  pressed: EventTarget | null
  container: EventTarget
  firedAt: string
  stopWatching: AbortController
}
let openPress: OpenPress | null = null

const endPress = (): OpenPress | null => {
  const press = openPress
  openPress = null
  press?.stopWatching.abort()
  return press
}

// Dispatched on the container itself and not bubbling, so it reaches React's own
// listener there and no component listener on an ancestor, the document or the
// window sees a second mouseup.
const sendMouseUp = (container: EventTarget) => {
  container.dispatchEvent(new MouseEvent('mouseup', { bubbles: false }))
}

// A test can end the press on an element its own mousedown removed: a Radix
// option that closes its menu on pointerup, clicked with user-event. A browser
// sends that mouseup to whatever is under the pointer, so React sees it; happy-dom
// dispatches it on the detached element, where no container is above it. The test
// did end its press, so pass the mouseup on to the container, as the browser would.
const watchPressedElement = (press: OpenPress) => {
  if (!press.pressed) return
  for (const type of PRESS_ENDS) {
    press.pressed.addEventListener(
      type,
      (event) => {
        if (openPress !== press || reactContainerOnPath(event)) return
        endPress()
        sendMouseUp(press.container)
      },
      { capture: true, signal: press.stopWatching.signal },
    )
  }
}

// The test-file line that dispatched the press, so the failure names it.
const TEST_FRAME = /([^\s(]+\.test\.tsx?):(\d+):\d+/
const testCallSite = (): string => {
  // The dispatch passes through deep happy-dom and React frames before this listener.
  const limit = Error.stackTraceLimit
  Error.stackTraceLimit = 60
  const stack = new Error().stack ?? ''
  Error.stackTraceLimit = limit
  const frame = stack.split('\n').find((line) => TEST_FRAME.test(line))
  const match = frame?.match(TEST_FRAME)
  return match ? `${match[1].replace(/^.*\/website\//, '')}:${match[2]}` : 'an unknown line'
}

export function installOpenPressTracking(win: Window): void {
  win.addEventListener(
    PRESS_START,
    (event) => {
      const container = reactContainerOnPath(event)
      if (!container) return
      endPress()
      openPress = { pressed: event.target, container, firedAt: testCallSite(), stopWatching: new AbortController() }
      watchPressedElement(openPress)
    },
    true,
  )
  // A test can also end the press on the window or the document, the way a drag
  // test releases "outside" the element. A browser never targets those: the
  // mouseup goes to the pressed element, which holds implicit capture, so React
  // sees it. Pass it on to React the same way.
  // happy-dom hands a listener the window's internal object, not `window`, as
  // the target of an event dispatched on the window, so test for "not an element".
  const isWindowOrDocument = (target: EventTarget | null) =>
    !(target instanceof Node) || target.nodeType === Node.DOCUMENT_NODE
  for (const type of PRESS_ENDS) {
    win.addEventListener(
      type,
      (event) => {
        const press = openPress
        if (!press) return
        if (reactContainerOnPath(event)) {
          endPress()
        } else if (isWindowOrDocument(event.target)) {
          endPress()
          sendMouseUp(press.container)
        }
      },
      true,
    )
  }
}

const describeTarget = (target: EventTarget): string => {
  if (!(target instanceof Element)) return String(target)
  const id = target.id ? `#${target.id}` : ''
  const classes = [...target.classList].slice(0, 2).map((name) => `.${name}`).join('')
  return `<${target.tagName.toLowerCase()}${id}${classes}>`
}

/**
 * Ends a press a test left open with a mouseup, so React clears its flag.
 * The mouseup goes to the React container the mousedown passed through, not to
 * the pressed element: by now cleanup may have unmounted that element, and a
 * detached element no longer has a container above it. Returns the pressed
 * element's description, or null when no press was open.
 */
export function releaseOpenPress(): { pressed: string; firedAt: string } | null {
  const press = endPress()
  if (!press) return null
  sendMouseUp(press.container)
  return {
    pressed: press.pressed ? describeTarget(press.pressed) : 'an unknown target',
    firedAt: press.firedAt,
  }
}

export const openPressFailure = ({ pressed, firedAt }: { pressed: string; firedAt: string }): Error =>
  new Error(
    `The test ended with a mouse press open: a mousedown on ${pressed} (fired at ${firedAt}) ` +
      'reached React with no mouseup after it. React DOM then drops every later onSelect in this file. ' +
      'End the press as a browser does: fire mouseUp on the same element after the mouseDown.',
  )
