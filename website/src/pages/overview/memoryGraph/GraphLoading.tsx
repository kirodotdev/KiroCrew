import { useId } from 'react'
import { Progress } from '../../../components/ui/progress'
import { i18nT } from '../../../i18n/t'

/**
 * The graph's wait: the status line and, under it, the product's one bar in its
 * indeterminate state. The server says only "not ready yet" (a pending read, or
 * `{"status": "building"}` with no count), so the bar sweeps and never fills.
 *
 * The bar holds its place from the first frame and enters after 300 ms
 * (`animate-rise-late`, CSS only), so a wait that ends sooner never shows it and
 * nothing moves when it does. It takes its name from the status line.
 */
export function GraphLoading() {
  const id = useId()
  return <div className="w-full">
    <p id={id} role="status" className="text-muted text-sm">{i18nT('pages.overview.memoryGraphTab.loading_graph_data')}</p>
    {/* The entrance sits on a wrapper, so it does not replace the sweep on the indicator. */}
    <div className="mt-2 animate-rise-late"><Progress value={null} aria-labelledby={id} /></div>
  </div>
}
