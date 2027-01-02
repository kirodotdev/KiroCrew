interface Cover { px: number; animation: Animation }

const covers = new WeakMap<Element, Cover>()

/**
 * Let a scroller reach `px` further down, behind the keyboard, with the same room
 * left empty at its end. Nothing it shows moves: its scroll offset, and how far
 * that is from the end, stay what they were.
 *
 * It is an animation that adds to the element's own spacing, because React writes
 * that spacing too, each time the composer grows.
 */
export function coverBottom(scroller: HTMLElement, px: number): void {
  const old = covers.get(scroller)
  if ((old?.px ?? 0) === px) return
  old?.animation.cancel()
  covers.delete(scroller)
  if (px <= 0 || typeof scroller.animate !== 'function') return
  const more = `${px}px`
  covers.set(scroller, {
    px,
    animation: scroller.animate(
      { marginBottom: [`-${more}`, `-${more}`], paddingBottom: [more, more], scrollPaddingBottom: [more, more] },
      { duration: 1, fill: 'both', composite: 'add' },
    ),
  })
}

/** How much of a scroller's height is behind the keyboard. */
export function coveredHeight(scroller: Element): number {
  return covers.get(scroller)?.px ?? 0
}

/** A scroller's `clientHeight` without the part behind the keyboard. */
export function visibleHeight(scroller: Element): number {
  return scroller.clientHeight - coveredHeight(scroller)
}
