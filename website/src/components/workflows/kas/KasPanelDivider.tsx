/**
 * The horizontal divider between the run view's top block (its asks and steps
 * tree) and the step chat under it: drag it, or focus it and press the arrow
 * keys, Home or End, to give the tree more or less room; double-click it to
 * hand the height back to the default (at most half the panel). The heights it
 * offers come from `kasPanelResize.ts`.
 */
import { useEffect, useRef, useState, type RefObject } from 'react'

import { usePointerDrag } from '../../../hooks/usePointerDrag'
import { i18nT } from '../../../i18n/t'
import { CARD_MIN_HEIGHT, cardHeightForKey, clampCardHeight, type PanelGeometry } from './kasPanelResize'

/** Where the run view, the sized block and the divider sit now; null until both are mounted. */
function geometryOf(panel: HTMLElement | null, card: HTMLElement | null, separator: HTMLElement): PanelGeometry | null {
  if (!panel || !card) return null
  return {
    panelBottom: panel.getBoundingClientRect().bottom,
    cardTop: card.getBoundingClientRect().top,
    separatorHeight: separator.getBoundingClientRect().height,
  }
}

export function KasPanelDivider({
  panelRef,
  cardRef,
  height,
  onHeight,
}: {
  /** The run view, whose bottom bounds the step chat. */
  panelRef: RefObject<HTMLElement | null>
  /** The block the divider sizes. */
  cardRef: RefObject<HTMLElement | null>
  /** The block's dragged height; null while it keeps its default. */
  height: number | null
  /** Sets the dragged height, or null to go back to the default. */
  onHeight: (height: number | null) => void
}) {
  /** How far below the block's bottom edge the pointer grabbed the divider;
   *  null when no drag is on or the block was not mounted at the grab. */
  const grab = useRef<number | null>(null)
  const separatorRef = useRef<HTMLDivElement>(null)
  const [dragging, setDragging] = useState(false)

  const geometry = (separator: HTMLElement): PanelGeometry | null => geometryOf(panelRef.current, cardRef.current, separator)

  // The shared pointer drag: captured, and ended by a lost capture too, or by
  // a release anywhere when the capture could not be taken. With no threshold
  // the block follows the pointer's first move; the press alone sets no
  // height, so a click keeps the default.
  const drag = usePointerDrag({
    threshold: 0,
    onStart: e => {
      const card = cardRef.current
      grab.current = card ? e.clientY - card.getBoundingClientRect().bottom : null
      if (grab.current == null) return
      separatorRef.current?.focus({ preventScroll: true })
      setDragging(true)
    },
    onMove: ({ y, first }) => {
      const separator = separatorRef.current
      const g = separator ? geometry(separator) : null
      if (first || grab.current == null || !g) return
      onHeight(clampCardHeight(y - grab.current - g.cardTop, g))
    },
    onEnd: () => {
      grab.current = null
      setDragging(false)
    },
  })

  // A dragged height is held inside the range the run view leaves it each time
  // the view changes size (a window or panel resize), so the step chat under the
  // divider never gets less than its least height.
  useEffect(() => {
    const panel = panelRef.current
    const separator = separatorRef.current
    if (height == null || !panel || !separator || typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(() => {
      const g = geometryOf(panel, cardRef.current, separator)
      if (!g) return
      const held = clampCardHeight(height, g)
      if (held !== height) onHeight(held)
    })
    observer.observe(panel)
    return () => observer.disconnect()
  }, [height, onHeight, panelRef, cardRef])

  return (
    // ARIA gives `separator` two flavours and jsx-a11y only models the static
    // one: a FOCUSABLE separator is the window-splitter widget, which owns a tab
    // stop and the arrow keys below (as `ResizeHandle` does for a column).
    // eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions -- focusable separator = the window-splitter widget; onKeyDown IS its documented operation
    <div
      ref={separatorRef}
      role="separator"
      aria-orientation="horizontal"
      aria-label={i18nT('apps.workflows.kas.resize_tree')}
      // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- the window-splitter widget is operable from the keyboard, so it takes a tab stop
      tabIndex={0}
      aria-valuenow={height == null ? undefined : Math.round(height)}
      aria-valuemin={CARD_MIN_HEIGHT}
      title={i18nT('components.resizeHandle.drag_to_resize')}
      className="group/divider relative shrink-0 h-3 -my-1 cursor-row-resize select-none focus-ring rounded-full"
      style={{ touchAction: 'none' }}
      data-testid="kas-panel-divider"
      data-dragging={dragging ? 'true' : undefined}
      {...drag}
      onKeyDown={e => {
        const g = geometry(e.currentTarget)
        const card = cardRef.current
        if (!g || !card) return
        const next = cardHeightForKey(e.key, card.getBoundingClientRect().height, g)
        if (next == null) return
        e.preventDefault()
        onHeight(next)
      }}
      onDoubleClick={() => onHeight(null)}
    >
      <span
        aria-hidden="true"
        className={`absolute inset-x-0 top-[5px] h-[2px] rounded-full transition-colors ${
          dragging ? 'bg-accent' : 'bg-border group-hover/divider:bg-accent group-focus-visible/divider:bg-accent'
        }`}
      />
    </div>
  )
}
