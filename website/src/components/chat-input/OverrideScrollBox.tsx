import type { ComponentPropsWithoutRef } from 'react'
import { useScrollEdgesY } from '../../hooks/useScrollEdges'
import { MORE_BELOW_MASK } from '../ModelEffortDropdown'

/**
 * A box of a security-rule override card that gives way and scrolls when the
 * card is capped to a short pane: the mirror of the tool call and the warning.
 * It fades its bottom edge while more sits below, because the scrollbar is
 * hidden at rest and a cut between two blocks would read as the end. The inner
 * wrapper is what the edge measurement watches: the content grows (a payload
 * that mounts late, an opened details row) without the box itself resizing.
 */
export function OverrideScrollBox({ children, className = '', ...props }: ComponentPropsWithoutRef<'div'>) {
  const [attachScroller, edges, , attachContent] = useScrollEdgesY<HTMLDivElement>()
  return (
    <div {...props} ref={attachScroller} className={`${className} min-h-0 overflow-y-auto${edges.bottom ? ` ${MORE_BELOW_MASK}` : ''}`}>
      <div ref={attachContent}>{children}</div>
    </div>
  )
}
