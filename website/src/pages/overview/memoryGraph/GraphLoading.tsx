import { useId, useState } from 'react'
import { Progress } from '../../../components/ui/progress'
import { i18nT } from '../../../i18n/t'

/**
 * The graph's wait: the status line and, under it, the product's one bar.
 * `progress` is how far the wait is, from 0 to 1, when its source knows; with
 * none the bar sweeps and never fills. The component does not know where the
 * number comes from (the layout build's share today).
 *
 * The bar never goes back while this stays mounted: it shows the largest
 * number it was given, so a build that fails and starts again from 0 holds the
 * bar until the new one passes it.
 *
 * The bar holds its place from the first frame and enters after 300 ms
 * (`animate-rise-late`, CSS only), so a wait that ends sooner never shows it and
 * nothing moves when it does. It takes its name from the status line.
 */
/** The fill's glide, on this bar's indicator only (the shared bar keeps its 200 ms). */
const GLIDE = '[&>*]:duration-1000 [&>*]:ease-linear'

export function GraphLoading({ progress }: { progress?: number | null }) {
  const id = useId()
  const [most, setMost] = useState<number | null>(null)
  const given = typeof progress === 'number' && Number.isFinite(progress)
    ? Math.max(0, Math.min(1, progress))
    : null
  // State derived during render (React's documented pattern for "the largest so far").
  if (given !== null && (most === null || given > most)) setMost(given)
  const shown = given !== null && (most === null || given > most) ? given : most
  const value = shown === null ? null : Math.round(shown * 100)
  return <div className="w-full">
    <p id={id} role="status" className="text-muted text-sm">{i18nT('pages.overview.memoryGraphTab.loading_graph_data')}</p>
    {/* The entrance sits on a wrapper, so it does not replace the sweep on the indicator.
        The fill glides to each new share over the 1 s between two polls, linear, so it
        moves steadily instead of stepping (reduced motion: no glide, in progress.tsx).
        The first share mounts a new bar, so the fill never glides out of the sweep. */}
    <div className="mt-2 animate-rise-late">
      <Progress key={value === null ? 'sweep' : 'fill'} value={value} aria-labelledby={id} className={value === null ? undefined : GLIDE} />
    </div>
  </div>
}
