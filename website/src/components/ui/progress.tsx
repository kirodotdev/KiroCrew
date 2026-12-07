import * as React from 'react'
import * as ProgressPrimitive from '@radix-ui/react-progress'

import { cn } from '@/lib/utils'

/**
 * shadcn/ui Progress over @radix-ui/react-progress.
 *
 * Pass `value={null}` (or omit it) for the INDETERMINATE state -- Radix sets
 * `data-state="indeterminate"` and drops aria-valuenow, and the indicator
 * renders a sweeping segment instead of a fill. A filled-from-left bar with no
 * real value reads as actual progress and then visibly jumps when the first
 * measurement arrives.
 *
 * `sweep={false}` holds the indeterminate bar at its empty track: the segment
 * is not drawn, and a screen reader still finds a progress bar with no value.
 * `glide` moves the fill to each new value over 1 s, linear, for a value that
 * arrives about once a second (reduced motion: no glide, as for the default).
 */
const Progress = React.forwardRef<
  React.ElementRef<typeof ProgressPrimitive.Root>,
  React.ComponentPropsWithoutRef<typeof ProgressPrimitive.Root> & { sweep?: boolean; glide?: boolean }
>(({ className, value, sweep = true, glide = false, ...props }, ref) => (
  <ProgressPrimitive.Root
    ref={ref}
    className={cn('relative h-1 w-full overflow-hidden rounded-full bg-border', className)}
    value={value}
    {...props}
  >
    <ProgressPrimitive.Indicator
      // Plain conditional, NOT a data-[state=...] Tailwind variant:
      // progress-indeterminate is a hand-written CSS class (index.css), and
      // Tailwind variants only generate registered utilities -- the variant
      // form compiles to nothing, silently.
      className={cn(
        'h-full bg-accent transition-transform motion-reduce:transition-none',
        glide ? 'duration-1000 ease-linear' : 'duration-200',
        // Under reduced motion the sweep does not run, and a still solid bar
        // reads as a fill (a quarter as 25 % done, the whole track as
        // finished): the segment becomes a row of dashes along the track.
        value == null && 'w-1/4 progress-indeterminate motion-reduce:w-full motion-reduce:bg-transparent motion-reduce:[background-image:repeating-linear-gradient(90deg,var(--accent)_0_6px,transparent_6px_12px)]',
        value == null && !sweep && 'hidden',
      )}
      style={value == null ? undefined : { transform: `translateX(-${100 - value}%)` }}
    />
  </ProgressPrimitive.Root>
))
Progress.displayName = ProgressPrimitive.Root.displayName

export { Progress }
