/** The sidebar's persisted width and its resize handle (pointer drag and arrow keys). */
import { useState, useRef, useEffect, useLayoutEffect, useCallback } from 'react'
import { SIDEBAR_MIN, SIDEBAR_MAX, sidebarRoomWidth, parseStoredSidebarWidth, sidebarPaintWidth, foldSidebarWidth, foldInset } from '../chat/sidebarWidth'
import { useViewportSegments } from '../../hooks/useViewportSegments'
import { leadingEdge } from '../../lib/layoutFormTransition'
import { CHAT_PANE_MIN_W } from '../chat/LazySidePanel'
import { useRailWidth } from '../../hooks/useRailWidth'
import { useFocusMode, FOCUS_INSET } from '../../hooks/useFocusMode'
import { useBottomTerminal, useRightDockExitWidth } from '../../hooks/useBottomTerminal'
import { useTerminalEnabled } from '../../utils/terminalRegistry'
import { useTerminalPoppedOut } from '../../utils/terminalPopout'
import { useWindowWidth } from '../../hooks/useWindowWidth'
import { useSafeAreaSideX } from '../../lib/safeAreaSideX'
import { usePointerDrag } from '../../hooks/usePointerDrag'
import { safeGetItem, safeSetItem } from '../../utils/safeStorage'
import { SIDEBAR_LS_KEY, SIDEBAR_PRE_BOARD_LS_KEY } from './persistence'

/** The persisted sidebar width and its drag and keyboard resize. */
export function useSidebarResize({ onWidthChange, onDragChange, onFoldLockChange, fillsHost = false, embedded = false, boardActive }: {
  /** Told the width the root paints at, which the host seats it at. */
  onWidthChange: ((w: number) => void) | undefined
  onDragChange: ((dragging: boolean) => void) | undefined
  /** Told whether the fold owns the width, in the commit that reports it, so
   *  the host never pairs a fold width with a stale flag. */
  onFoldLockChange?: (locked: boolean) => void
  /** The host stretches the sidebar to its own width (the mobile drawer, the
   *  sessions embed), so no chat pane sits beside it to reserve room for. */
  fillsHost?: boolean
  /** Not the dashboard's own chat page, as ChatPage decides it. */
  embedded?: boolean
  /** Board view is showing. Only the board may grow past SIDEBAR_MAX. */
  boardActive: boolean
}) {
  const insetX = useSafeAreaSideX()
  const room = {
    winW: useWindowWidth(),
    railW: useRailWidth(),
    // The row beside chat has already lost the shell insets to padding.
    // A drawer or embed that fills its host does not share that row.
    insetX: fillsHost ? 0 : insetX,
    chatMin: fillsHost ? 0 : CHAT_PANE_MIN_W,
  }
  const viewMax = boardActive ? Infinity : SIDEBAR_MAX
  const sidebarMax = Math.min(viewMax, sidebarRoomWidth(room))
  // Read the current ceiling even if the window resizes mid-drag.
  const sidebarMaxRef = useRef(sidebarMax)
  sidebarMaxRef.current = sidebarMax
  // Sidebar width (self-managed). The saved width is kept as saved (see
  // parseStoredSidebarWidth); the paint below holds it to this view and this
  // window, so going back to board view or widening the window restores it.
  const [sidebarWidth, setSidebarWidth] = useState(() =>
    parseStoredSidebarWidth(safeGetItem(SIDEBAR_LS_KEY)) ?? 260)
  // The width the root is painted at (see sidebarPaintWidth): a window narrowed
  // mid-session after a wide drag must not leave the root, and the resize handle
  // on its right edge, far outside the drawer box that clips it. The stored
  // preference itself is kept for a wider window, as ChatPage keeps it.
  // The fold owns the width only on the dashboard's own chat page: while the
  // device reports a fold there, the list ends at it and `foldLocked` hides
  // the resize handle, so nothing writes the stored preference, which comes
  // back when the device is flattened. An embedded chat or a popout keeps its
  // own width.
  const segments = useViewportSegments()
  // Focus mode publishes a 0px rail but pads the shell's content column by
  // FOCUS_INSET on the left (App.tsx), so that gutter takes room from a left
  // leading segment too.
  // shortcut: reads "focus on and rail 0" as focus mode being active; switch
  // to the shell's focusActive if a 0px rail ever means something else here.
  const focusOn = useFocusMode().enabled
  const leading = leadingEdge()
  const focusGutter = focusOn && room.railW === 0 && leading === 'left' ? FOCUS_INSET : 0
  const foldLocked = segments !== null && !fillsHost && !embedded
  const foldLockedRef = useRef(foldLocked)
  foldLockedRef.current = foldLocked
  // A terminal docked on the right (open, not fullscreen) takes its width out
  // of the chat row (App.tsx). The fold's list has no handle to give that room
  // back, so it is held to what the row leaves beside the chat pane's minimum,
  // as the ordinary paint holds a stored width to the window.
  // Only while the shell renders that dock: enabled and not popped out
  // (App.tsx shows a detached bar below the row instead).
  const terminal = useBottomTerminal()
  const terminalEnabled = useTerminalEnabled()
  const terminalPoppedOut = useTerminalPoppedOut()
  // A closing right dock still holds its width until its exit animation ends,
  // so the list widens only once the dock is gone.
  const exitingDockW = useRightDockExitWidth()
  const terminalW = !terminalEnabled || terminalPoppedOut ? 0
    : terminal.open ? (!terminal.fullscreen && terminal.position === 'right' ? terminal.width : 0)
    : exitingDockW
  const paintedSidebarWidth = foldLocked && segments
    ? Math.min(
      foldSidebarWidth({ segments, railW: room.railW, leading, inset: foldInset() + focusGutter }),
      // Unfloored: beside a right dock the chat pane keeps its minimum first, so
      // the list gives up width, down to 0, rather than push the chat off screen.
      terminalW > 0 ? Math.max(0, room.winW - terminalW - (room.insetX ?? 0) - room.railW - focusGutter - room.chatMin) : Infinity,
    )
    : sidebarPaintWidth({ stored: Math.min(sidebarWidth, viewMax), ...room })
  // The root's inline style. A switch between list and board view repaints at
  // once, as main's board auto-widen and its restore already do.
  const rootStyle = { width: paintedSidebarWidth }
  // Resize logic — Pointer Events (mouse + touch + pen) via usePointerDrag, so
  // the handle works on touch devices too, e.g. a tablet at desktop width where
  // the sidebar is a side-by-side panel (the mouse-only handler ignored touch).
  // setPointerCapture keeps move/up firing when the pointer leaves the thin
  // handle, replacing the old window-level mousemove/mouseup listeners.
  const sidebarStartW = useRef(0)
  // The stored preference when the drag began, restored if the drag ends where
  // it started (see commitResize).
  const sidebarStoredAtStart = useRef(0)
  const sidebarDraggingRef = useRef(false)
  const sidebarWidthRef = useRef(sidebarWidth)
  sidebarWidthRef.current = sidebarWidth
  // A drag or arrow key starts from the PAINTED width, what the user sees, not
  // from a wider stored preference the window is currently clipping.
  const paintedWidthRef = useRef(paintedSidebarWidth)
  paintedWidthRef.current = paintedSidebarWidth
  const onWidthChangeRef = useRef(onWidthChange)
  onWidthChangeRef.current = onWidthChange
  const onDragChangeRef = useRef(onDragChange)
  onDragChangeRef.current = onDragChange
  const onFoldLockChangeRef = useRef(onFoldLockChange)
  onFoldLockChangeRef.current = onFoldLockChange
  // The host seats the sidebar from this report, so it follows every change,
  // a switch between list and board view or a window resize included, before
  // the frame paints.
  useLayoutEffect(() => { onWidthChangeRef.current?.(paintedSidebarWidth) }, [paintedSidebarWidth])
  // Declared after the width report, so one commit carries both.
  useLayoutEffect(() => { onFoldLockChangeRef.current?.(foldLocked) }, [foldLocked])
  // The one place a drag or nudge saves. A resize that ends on the painted width
  // it began from changed nothing the user can see (a press with no travel, or
  // pushing against the ceiling), so the stored preference stands: it may be a
  // wider width this view or window only clips. Any other end saves.
  const commitResize = useCallback((w: number, fromPainted: number, storedBefore: number) => {
    if (w === fromPainted) {
      setSidebarWidth(storedBefore)
      return
    }
    setSidebarWidth(w)
    safeSetItem(SIDEBAR_LS_KEY, String(w))
  }, [])

  // Clears a drag's global side effects: the body styles and the parent's
  // dragging flag. A no-op when no drag is running.
  const abandonDrag = useCallback(() => {
    if (!sidebarDraggingRef.current) return
    sidebarDraggingRef.current = false
    document.body.style.cursor = ''
    document.body.style.userSelect = ''
    onDragChangeRef.current?.(false)
  }, [])

  // threshold 0: a dedicated edge affordance resizes immediately on press (no
  // 10px hysteresis), matching the original mouse resizer's feel.
  const sidebarResize = usePointerDrag({
    threshold: 0,
    onStart: () => {
      sidebarStartW.current = paintedWidthRef.current
      sidebarStoredAtStart.current = sidebarWidthRef.current
      sidebarDraggingRef.current = true
      document.body.style.cursor = 'col-resize'
      document.body.style.userSelect = 'none'
      onDragChangeRef.current?.(true)
    },
    onMove: ({ dx }) => {
      // A drag the fold abandoned (see abandonDrag) stays inert.
      if (!sidebarDraggingRef.current) return
      // A move with no horizontal travel (the zero-delta move threshold 0 fires
      // on press, or a pen's pressure or vertical jitter) lands on the start
      // width, so commitResize keeps the stored preference on release.
      const newW = Math.min(sidebarMaxRef.current, Math.max(SIDEBAR_MIN, sidebarStartW.current + dx))
      setSidebarWidth(newW)
    },
    onEnd: () => {
      if (!sidebarDraggingRef.current) return
      abandonDrag()
      commitResize(sidebarWidthRef.current, sidebarStartW.current, sidebarStoredAtStart.current)
    },
  })
  // Arrow-key resize for the shared handle: the same clamp a drag applies,
  // committed at once since a key press has no "release" to commit on.
  const nudgeSidebar = useCallback((dx: number) => {
    const w = Math.min(sidebarMaxRef.current, Math.max(SIDEBAR_MIN, paintedWidthRef.current + dx))
    commitResize(w, paintedWidthRef.current, sidebarWidthRef.current)
  }, [commitResize])
  /** Widen for a board's lanes, remembering what the user had so leaving board view
   *  can give it back. Persisting the automatic width without that destroys their
   *  chosen width permanently and strands a ~900px sidebar in list view. */
  const widenForBoard = useCallback((next: number) => {
    // The fold owns the width: a board opened while folded saves nothing.
    if (foldLockedRef.current) return
    safeSetItem(SIDEBAR_PRE_BOARD_LS_KEY, String(sidebarWidthRef.current))
    setSidebarWidth(next)
    safeSetItem(SIDEBAR_LS_KEY, String(next))
  }, [])
  /** Leaving board view: give back the width the user chose before the lanes were
   *  auto-widened, rather than stranding a ~900px sidebar in list view. */
  const restorePreBoardWidth = useCallback(() => {
    const prior = parseStoredSidebarWidth(safeGetItem(SIDEBAR_PRE_BOARD_LS_KEY))
    if (prior !== null) {
      setSidebarWidth(prior)
      safeSetItem(SIDEBAR_LS_KEY, String(prior))
      safeSetItem(SIDEBAR_PRE_BOARD_LS_KEY, '')
    }
  }, [])

  // Unmount guard: if the sidebar unmounts mid-drag (collapse / route change),
  // onEnd never fires — setPointerCapture dies with the element — so the global
  // body styles and the parent's dragging state would stay stuck. Restore them
  // on teardown. The old mouse-only handler did this in its listener cleanup;
  // the pointer migration must preserve it.
  useEffect(() => abandonDrag, [abandonDrag])
  // Folding mid-drag removes the handle (foldLocked), and the pointer's release
  // can no longer reach it, so the drag ends here. It saves nothing: the fold
  // owns the width, and the width from before the drag comes back on unfolding.
  useLayoutEffect(() => {
    if (!foldLocked || !sidebarDraggingRef.current) return
    abandonDrag()
    setSidebarWidth(sidebarStoredAtStart.current)
  }, [foldLocked, abandonDrag])
  // Beside a right dock the fold list can be left narrower than it is usable.
  // It stays open (its pin is kept and it returns when the dock leaves), but it
  // is inert and hidden from assistive tech so its clipped controls take no focus.
  const listSqueezed = foldLocked && terminalW > 0 && paintedSidebarWidth < SIDEBAR_MIN
  return { paintedSidebarWidth, foldLocked, listSqueezed, rootStyle, sidebarMax, paintedWidthRef, sidebarResize, nudgeSidebar, widenForBoard, restorePreBoardWidth }
}
