import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { DragEvent as ReactDragEvent } from 'react'
import { AnimatePresence, motion, useReducedMotion } from 'framer-motion'

import kiroFileChomper from '../assets/kiro-file-chomper.png'
import { i18nT } from '../i18n/t'
import { carriesFiles } from '../lib/fileDrag'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../hooks/useEscapeLayer'

type DropHandler = (event: ReactDragEvent) => void
type DropTargetProps = {
  onDragEnter: DropHandler
  onDragOver: DropHandler
  onDragLeave: DropHandler
  onDrop: DropHandler
}

const FILE_COPY_DROP_EFFECT: DataTransfer['dropEffect'] = 'copy'
const BOB_CYCLE_SECONDS = 2.8

/** The drop handlers of a pane that takes no file (a read-only one, or one whose session
 *  is still opening): a dropped file attaches nothing (no upload, no overlay), and the
 *  browser still does not open it in the tab. */
export const READ_ONLY_DROP = {
  onDragOver: (e: ReactDragEvent) => { e.preventDefault() },
  onDrop: (e: ReactDragEvent) => { e.preventDefault() },
} as const

/**
 * Owns one file drag across an entire chat pane. A depth counter absorbs the
 * enter/leave pairs emitted while the pointer crosses nested chat controls,
 * while the file check leaves the session-grid's internal DnD untouched.
 */
export function useChatFileDrop(
  onDrop: (dataTransfer: DataTransfer) => void,
  /** A host that draws no overlay passes false: an Escape that cancels a
   *  drag the user cannot see would only look like a lost key press. */
  { cancelOnEscape = true }: { cancelOnEscape?: boolean } = {},
): { active: boolean; dropTargetProps: DropTargetProps } {
  const [active, setActive] = useState(false)
  const depthRef = useRef(0)
  const suppressedRef = useRef(false)
  const dropTargetRef = useRef<Element | null>(null)
  const claimedEnterRef = useRef<Event | null>(null)
  const onDropRef = useRef(onDrop)
  onDropRef.current = onDrop

  const reset = useCallback(() => {
    depthRef.current = 0
    suppressedRef.current = false
    dropTargetRef.current = null
    setActive(false)
  }, [])

  // Escape cancels the current drag through the page-wide Escape stack
  // (#25202), so one press drops the overlay and nothing under it.
  useEscapeLayer(active && cancelOnEscape, () => {
    suppressedRef.current = true
    setActive(false)
    return 'take'
  }, ESCAPE_PRIORITY.menu)

  useEffect(() => {
    let lastEnter: EventTarget | null = null
    let previousDragEvent: DragEvent | null = null
    // An element removed from under the drag takes its dragleave with it, so
    // the depth count cannot tell when the drag has gone. Every element the
    // drag moves onto gets a dragenter, so one outside the drop target ends
    // the drag, including after the element that took the first dragenter was
    // replaced. A layer the target portals to <body> is outside its DOM yet
    // React still delivers its dragenter to onDragEnter, so an outside
    // dragenter is settled at the next window drag event, once React has had
    // the chance to claim it: the crossing's own dragleave, or its dragover.
    let outsideEnter: DragEvent | null = null
    const settleOutsideEnter = () => {
      if (outsideEnter && outsideEnter !== claimedEnterRef.current) reset()
      outsideEnter = null
    }
    // When the element the drag last entered is removed and the next update
    // leaves the window, the browser sends that dragleave to the detached
    // element, whose event path no longer reaches the window. A listener on
    // the element itself still hears it.
    const onDetachedDragLeave = (event: Event) => {
      if (event.target instanceof Node && !event.target.isConnected) onWindowDragLeave(event as DragEvent)
    }
    // A drop with no drag update since that removal goes to the detached
    // element too, so the window does not hear it, and React hears it only
    // when the element was detached inside a portal container (a kept pane
    // host). The drop ends the drag either way. The hook whose onDragEnter
    // took that element's dragenter attaches the file and stops propagation,
    // so React's onDrop does not attach it a second time; onDragEnter stops
    // propagation too, so nested drop targets never both claim one element.
    const onDetachedDrop = (event: Event) => {
      const drop = event as DragEvent
      if (!(drop.target instanceof Node) || drop.target.isConnected) return
      if (!carriesFiles(drop.dataTransfer)) return
      if (drop.target !== claimedEnterRef.current?.target) {
        reset()
        return
      }
      drop.preventDefault()
      drop.stopPropagation()
      const cancelled = suppressedRef.current
      reset()
      if (!cancelled && drop.dataTransfer) onDropRef.current(drop.dataTransfer)
    }
    const watchLastEnter = (target: EventTarget | null) => {
      lastEnter?.removeEventListener('dragleave', onDetachedDragLeave)
      lastEnter?.removeEventListener('drop', onDetachedDrop)
      lastEnter = target
      lastEnter?.addEventListener('dragleave', onDetachedDragLeave)
      lastEnter?.addEventListener('drop', onDetachedDrop)
    }
    const onWindowDragEnter = (event: DragEvent) => {
      settleOutsideEnter()
      previousDragEvent = event
      watchLastEnter(event.target)
      const dropTarget = dropTargetRef.current
      if (dropTarget && event.target instanceof Node && !dropTarget.contains(event.target)) outsideEnter = event
    }
    const onWindowBlur = () => reset()
    const onDragEnd = () => reset()
    // A drop anywhere ends the drag, including one on another target that
    // stops propagation. Defer cleanup until React has dispatched any
    // pane-level drop handler registered through its delegated event system.
    const onWindowDrop = () => window.setTimeout(reset, 0)
    // A dragleave with no related target means the drag left the window or
    // was cancelled, unless it belongs to a crossing inside the page: WebKit
    // builds can send a crossing's dragleave with no related target. A
    // crossing dispatches the dragenter on the new element, then the dragleave
    // on the element the drag was on before. A window exit or cancel leaves
    // the element the drag last entered, even when it comes right behind a
    // crossing, before any timer could run. WebKit builds that send no
    // related target at all deliver a crossing inside one shadow tree to the
    // window as a dragenter and a dragleave on the same host, back to back in
    // one update. Browsers that set related targets name one on a crossing's
    // dragenter, so a same-host pair counts as a crossing only when its
    // dragenter has none.
    const onWindowDragLeave = (event: DragEvent) => {
      settleOutsideEnter()
      const previous = previousDragEvent
      previousDragEvent = event
      const crossingWithinHost = previous?.type === 'dragenter'
        && previous.target === event.target
        && previous.timeStamp === event.timeStamp
        && previous.relatedTarget == null
      const crossing = crossingWithinHost || (lastEnter !== null && event.target !== lastEnter)
      if (event.relatedTarget != null || crossing) return
      reset()
    }
    const onWindowDragOver = (event: DragEvent) => {
      previousDragEvent = event
      settleOutsideEnter()
    }
    window.addEventListener('blur', onWindowBlur)
    window.addEventListener('dragend', onDragEnd, true)
    window.addEventListener('drop', onWindowDrop, true)
    window.addEventListener('dragenter', onWindowDragEnter, true)
    window.addEventListener('dragover', onWindowDragOver, true)
    window.addEventListener('dragleave', onWindowDragLeave, true)
    return () => {
      watchLastEnter(null)
      window.removeEventListener('blur', onWindowBlur)
      window.removeEventListener('dragend', onDragEnd, true)
      window.removeEventListener('drop', onWindowDrop, true)
      window.removeEventListener('dragenter', onWindowDragEnter, true)
      window.removeEventListener('dragover', onWindowDragOver, true)
      window.removeEventListener('dragleave', onWindowDragLeave, true)
    }
  }, [reset])

  const onDragEnter = useCallback((event: ReactDragEvent) => {
    if (!carriesFiles(event.dataTransfer)) return
    event.preventDefault()
    event.stopPropagation()
    depthRef.current += 1
    claimedEnterRef.current = event.nativeEvent
    dropTargetRef.current = event.currentTarget
    if (!suppressedRef.current) setActive(true)
  }, [])

  const onDragOver = useCallback((event: ReactDragEvent) => {
    if (!carriesFiles(event.dataTransfer)) return
    event.preventDefault()
    event.stopPropagation()
    event.dataTransfer.dropEffect = suppressedRef.current ? 'none' : FILE_COPY_DROP_EFFECT
    if (!suppressedRef.current) setActive(true)
  }, [])

  const onDragLeave = useCallback((event: ReactDragEvent) => {
    if (!carriesFiles(event.dataTransfer)) return
    event.preventDefault()
    event.stopPropagation()
    depthRef.current = Math.max(0, depthRef.current - 1)
    if (depthRef.current === 0) reset()
  }, [reset])

  const onDropEvent = useCallback((event: ReactDragEvent) => {
    if (!carriesFiles(event.dataTransfer)) return
    event.preventDefault()
    event.stopPropagation()
    const cancelled = suppressedRef.current
    reset()
    if (!cancelled) onDrop(event.dataTransfer)
  }, [onDrop, reset])

  const dropTargetProps = useMemo(() => ({
    onDragEnter,
    onDragOver,
    onDragLeave,
    onDrop: onDropEvent,
  }), [onDragEnter, onDragLeave, onDragOver, onDropEvent])

  return { active, dropTargetProps }
}

export default function ChatDropOverlay({
  active,
  label,
}: {
  active: boolean
  /** Overrides the default "Drop to attach" copy — the Files rail reuses
   *  this same overlay for its own drop target with its own wording. */
  label?: string
}) {
  const reduceMotion = useReducedMotion()

  return (
    <AnimatePresence initial={false}>
      {active && (
        <motion.div
          data-testid="chat-drop-overlay"
          className="pointer-events-none absolute inset-0 z-[60] flex items-center justify-center overflow-hidden bg-bg/95 p-6"
          initial={reduceMotion ? false : { opacity: 0 }}
          animate={{ opacity: 1 }}
          exit={{ opacity: 0 }}
          transition={{ duration: reduceMotion ? 0 : 0.14, ease: 'easeOut' }}
          role="status"
          aria-live="polite"
        >
          <span
            aria-hidden="true"
            className="pointer-events-none absolute inset-2 rounded-xl border-2 border-dashed border-accent/60"
          />
          <motion.div
            className="relative flex flex-col items-center"
            initial={reduceMotion ? false : { opacity: 0, scale: 0.97, y: 4 }}
            animate={{ opacity: 1, scale: 1, y: 0 }}
            exit={{ opacity: 0, scale: 0.98, y: 2 }}
            transition={{ duration: reduceMotion ? 0 : 0.14, ease: 'easeOut' }}
          >
            <motion.img
              src={kiroFileChomper}
              alt=""
              draggable={false}
              aria-hidden="true"
              className="chat-drop-art h-[140px] w-[200px] select-none object-contain [will-change:transform]"
              animate={reduceMotion ? undefined : { y: [0, -5, 0], rotate: [-1, 1.2, -1] }}
              transition={reduceMotion ? undefined : {
                duration: BOB_CYCLE_SECONDS,
                ease: 'easeInOut',
                repeat: Infinity,
              }}
            />
            <span className="mt-4 text-[13px] font-medium text-text-strong">
              {label ?? i18nT('components.chatInput.drop_to_attach')}
            </span>
          </motion.div>
        </motion.div>
      )}
    </AnimatePresence>
  )
}
