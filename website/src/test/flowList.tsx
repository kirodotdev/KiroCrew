/** The virtualizer in a list whose rows are empty boxes, on the small browser of
 *  `flowFrames.ts`. */
import { act, render } from '@testing-library/react'
import { startTransition, useLayoutEffect, useRef } from 'react'

import type { UseVirtualChatOptions, UseVirtualChatReturn } from '../hooks/virtualizer/types'
import { useVirtualChat } from '../hooks/virtualizer/useVirtualChat'
import { installFlowFrames, type FlowFrames } from './flowFrames'

interface Item { id: string }
export type ListProps = Pick<UseVirtualChatOptions<Item>, 'items' | 'sessionId'> & Partial<UseVirtualChatOptions<Item>>

export const SCREEN = 400
export const rows = (name: string, count: number): Item[] => Array.from({ length: count }, (_, i) => ({ id: `${name}${i}` }))
const getKey = (it: Item) => it.id
const NEVER = new Promise<never>(() => {})
/** The rows on screen, top to bottom, each with its distance from the top of the list. */
const onScreen = (list: HTMLElement) => [...list.querySelectorAll<HTMLElement>('[data-key]')]
  .map(el => ({ id: el.dataset.key ?? '', box: el.getBoundingClientRect() }))
  .filter(({ box }) => box.bottom > 0 && box.top < SCREEN)
  .map(({ id, box }) => ({ id, top: box.top }))

let browser: FlowFrames

/** After each test. */
export function closeList(): void {
  browser.undo()
}

/** Opens a list on a fake clock. Its row `id` is `heightOf(id)` px tall. */
export function openList(first: ListProps, heightOf: (id: string) => number, width = 300) {
  browser = installFlowFrames({ height: SCREEN, width, heightOf: ({ dataset }) => (dataset.key ? heightOf(dataset.key) : Number(dataset.height ?? 0)) })
  let api!: UseVirtualChatReturn<Item>
  /** What each commit put on screen, as the browser would paint it. */
  const commits: { mounted: string[]; screen: ReturnType<typeof onScreen> }[] = []

  function List({ thrownAway, ...props }: ListProps & { thrownAway?: boolean }) {
    const scrollerRef = useRef<HTMLDivElement>(null)
    const v = useVirtualChat<Item>({ getKey, overscan: 3, externalScrollerRef: scrollerRef, ...props })
    if (thrownAway) throw NEVER
    api = v
    // No deps, and below the virtualizer's own layout effects.
    useLayoutEffect(() => { commits.push({ mounted: v.virtualItems.map(it => it.key), screen: onScreen(scrollerRef.current!) }) })
    return (
      <div ref={scrollerRef} className="chat-container">
        <div ref={v.topSentinelRef} />
        <div data-height={v.offsetBefore} />
        {v.virtualItems.map(it => <div key={it.key} data-key={it.key} ref={v.measureRef(it.index)} />)}
        <div data-height={v.offsetAfter} />
        <div ref={v.bottomSentinelRef} />
      </div>
    )
  }

  const view = render(<List {...first} />)
  const scroller = view.container.querySelector<HTMLElement>('.chat-container')!
  /** Long enough for all that waits: the measurements, and the save of a reading position. */
  const settle = (ms = 1000) => { for (let waited = 0; waited < ms; waited += 40) browser.frame(40) }
  settle()
  return {
    scroller, settle,
    api: () => api,
    screen: () => onScreen(scroller),
    /** How far the rows go on below the screen. */
    below: () => scroller.scrollHeight - SCREEN - scroller.scrollTop,
    /** The observers hear of changed heights, with no frame before that. */
    observe: () => browser.observe(),
    /** Draws another list, and returns the commits that made. */
    show(next: ListProps) {
      const from = commits.length
      act(() => { view.rerender(<List {...next} />) })
      return commits.slice(from)
    },
    /** React draws this list and throws the render away, as it does with a deferred render
     *  that a newer update overtakes. */
    drawInVain(next: ListProps) {
      act(() => { startTransition(() => { view.rerender(<List {...next} thrownAway />) }) })
    },
    /** The reader scrolls to `top` with the wheel, and rests there for `ms`. */
    readAt(top: number, ms?: number) {
      act(() => {
        scroller.dispatchEvent(new WheelEvent('wheel', { deltaY: top - scroller.scrollTop }))
        scroller.scrollTop = top
      })
      settle(ms)
    },
  }
}
