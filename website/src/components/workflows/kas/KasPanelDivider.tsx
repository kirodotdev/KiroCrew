/**
 * The horizontal divider between the run view's top block (its asks and steps
 * tree) and the step chat under it: drag it, or focus it and press the arrow
 * keys, Home or End, to give the tree more or less room; double-click it to
 * hand the height back to the default (at most half the panel). The heights it
 * offers come from `kasPanelResize.ts`.
 */
import { useRef, useState, type RefObject } from 'react'

import { i18nT } from '../../../i18n/t'
import { CARD_MIN_HEIGHT, cardHeightForKey, clampCardHeight, type PanelGeometry } from './kasPanelResize'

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
  const drag = useRef<{ pointerId: number; offset: number } | null>(null)
  const [dragging, setDragging] = useState(false)

  const geometry = (separator: HTMLElement): PanelGeometry | null => {
    const panel = panelRef.current
    const card = cardRef.current
    if (!panel || !card) return null
    return {
      panelBottom: panel.getBoundingClientRect().bottom,
      cardTop: card.getBoundingClientRect().top,
      separatorHeight: separator.getBoundingClientRect().height,
    }
  }
  const finish = (el: HTMLElement) => {
    const held = drag.current
    if (!held) return
    if (el.hasPointerCapture?.(held.pointerId)) el.releasePointerCapture(held.pointerId)
    drag.current = null
    setDragging(false)
  }

  return (
    // ARIA gives `separator` two flavours and jsx-a11y only models the static
    // one: a FOCUSABLE separator is the window-splitter widget, which owns a tab
    // stop and the arrow keys below (as `ResizeHandle` does for a column).
    // eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions -- focusable separator = the window-splitter widget; onKeyDown IS its documented operation
    <div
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
      onPointerDown={e => {
        if (e.pointerType === 'mouse' && e.button !== 0) return
        const card = cardRef.current
        if (!card) return
        e.preventDefault()
        e.currentTarget.focus({ preventScroll: true })
        drag.current = { pointerId: e.pointerId, offset: e.clientY - card.getBoundingClientRect().bottom }
        e.currentTarget.setPointerCapture?.(e.pointerId)
        setDragging(true)
      }}
      onPointerMove={e => {
        const held = drag.current
        if (!held || e.pointerId !== held.pointerId) return
        const g = geometry(e.currentTarget)
        if (g) onHeight(clampCardHeight(e.clientY - held.offset - g.cardTop, g))
      }}
      onPointerUp={e => finish(e.currentTarget)}
      onPointerCancel={e => finish(e.currentTarget)}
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
