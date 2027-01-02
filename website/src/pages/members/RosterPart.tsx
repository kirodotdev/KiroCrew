import type { ComponentPropsWithoutRef } from 'react'
import { cn } from '../../lib/utils'

/** A part only one density of the Bot list draws: the full list's header, team
 *  headers and labels, or the compact list's add rows. It stays mounted in the
 *  other one at no height and opens and folds on the card's own clock
 *  (`rosterClock`), so when the list is pinned everything under it glides to its
 *  new place. `data-roster-part`: read when the floating card is sized
 *  (`useRosterFloat`). */
export function RosterPart({ of, as: Tag = 'div', compact, clock, className, children, ...rest }: {
  of: 'full' | 'compact'
  as?: 'div' | 'li'
  compact: boolean
  clock: string
} & Omit<ComponentPropsWithoutRef<'div'>, 'ref'>) {
  const shown = compact === (of === 'compact')
  const props = {
    ...rest,
    ...(shown ? {} : { inert: '' }),
    'data-roster-part': of,
    className: cn('grid shrink-0 transition-[grid-template-rows,opacity] motion-reduce:transition-none', clock, shown ? 'grid-rows-[1fr] opacity-100' : 'grid-rows-[0fr] opacity-0', className),
  }
  const body = <div className="min-h-0 min-w-0 overflow-clip">{children}</div>
  return Tag === 'li' ? <li {...(props as ComponentPropsWithoutRef<'li'>)}>{body}</li> : <div {...props}>{body}</div>
}
