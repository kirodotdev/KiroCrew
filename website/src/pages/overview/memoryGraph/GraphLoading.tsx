import { Check } from 'lucide-react'
import { useEffect, useId, useState } from 'react'
import { Progress } from '../../../components/ui/progress'
import { i18nT } from '../../../i18n/t'

/**
 * The graph's wait: the status line and, under it, the product's one bar.
 * `progress` is how far the wait is, from 0 to 1, when its source knows; with
 * none the bar shows its empty track, and sweeps only after SWEEP_AFTER_MS. The component does not know where the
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
/** How long a wait with no number shows the empty track before it sweeps. */
export const SWEEP_AFTER_MS = 3000

export function GraphLoading({ progress, steps }: { progress?: number | null; steps?: GraphLoadSteps | null }) {
  const id = useId()
  // The status element mounts empty and gets its text a frame later: a screen
  // reader announces a live region's change, not the text it arrived with.
  const [filled, setFilled] = useState(false)
  useEffect(() => {
    const frame = requestAnimationFrame(() => setFilled(true))
    return () => cancelAnimationFrame(frame)
  }, [])
  return <div className="w-full">
    {/* The one live region: the title and the current stage's name, so a screen
        reader hears each stage change and never each new count. */}
    <p id={id} role="status" data-testid="memory-graph-loading-status" className="text-muted text-sm">
      {!filled ? null : steps
        ? <>{steps.title}<span className="sr-only"> {steps.current}</span></>
        : i18nT('pages.overview.memoryGraphTab.loading_graph_data')}
    </p>
    <GraphBar progress={progress} labelledBy={id} stages={steps?.stages} className="mt-2 animate-rise-late" />
  </div>
}

/**
 * The bar alone, named by `labelledBy`, with the build's stages under it when
 * given: the status line's bar above, and the bar under the graph's age while a
 * Refresh reads. The same rules either way: never back, an empty track before
 * a number, a sweep only after SWEEP_AFTER_MS, and a sweep fades before a fill.
 */
export function GraphBar({ progress, labelledBy, stages, className }: {
  progress?: number | null; labelledBy: string; stages?: GraphLoadStage[] | null; className?: string
}) {
  const id = labelledBy
  const [most, setMost] = useState<number | null>(null)
  const given = typeof progress === 'number' && Number.isFinite(progress)
    ? Math.max(0, Math.min(1, progress))
    : null
  // State derived during render (React's documented pattern for "the largest so far").
  if (given !== null && (most === null || given > most)) setMost(given)
  const shown = given !== null && (most === null || given > most) ? given : most
  const value = shown === null ? null : Math.round(shown * 100)
  // With no number yet the bar shows its empty track: a number usually follows
  // within a second, and a sweep segment standing right of where the fill will
  // start reads as the bar going back. Only a wait that has had no number for
  // SWEEP_AFTER_MS (an older gateway, Windows, a child that never reports) sweeps.
  const [sweeping, setSweeping] = useState(false)
  useEffect(() => {
    if (value !== null) return
    const timer = setTimeout(() => setSweeping(true), SWEEP_AFTER_MS)
    return () => clearTimeout(timer)
  }, [value])
  // Once the sweep has shown, a later number fades it out before the fill shows.
  const [swept, setSwept] = useState(false)
  return <>
    {/* The entrance sits on a wrapper, so it does not replace the sweep on the indicator.
        The fill glides to each new share over the 1 s between two polls, linear, so it
        moves steadily instead of stepping (reduced motion: no glide, in progress.tsx).
        When a share follows a sweep that had started, the sweep fades out over it (180 ms) and
        the fill appears only after (`animate-bar-enter`), so a solid segment and a fill
        are never seen one after the other; reduced motion: the fill replaces the dashes
        at once. The fill is a new bar, so it never glides out of the sweep. */}
    <div className={className}>
      <div className="relative">
        {value === null
          // Before the sweep starts the indicator is not drawn: an empty track,
          // still a progress bar with no value for a screen reader.
          ? <Progress key="sweep" value={null} sweep={sweeping} aria-labelledby={id} data-sweeping={sweeping || undefined} />
          // The two fades sit on plain boxes around the bars, so the bar itself
          // is the shared one, unstyled from here.
          : <>
            <div key="fill" className={sweeping ? 'animate-bar-enter motion-reduce:animate-none' : undefined}>
              <Progress value={value} glide aria-labelledby={id} />
            </div>
            {sweeping && !swept && <div
              aria-hidden
              data-testid="graph-loading-leaving"
              className="absolute inset-0 animate-bar-leave motion-reduce:hidden"
              onAnimationEnd={e => { if (e.target === e.currentTarget) setSwept(true) }}
            ><Progress value={null} /></div>}
          </>}
      </div>
      {stages && <StageList stages={stages} />}
    </div>
  </>
}

/** One stage of the wait, as its source reports it. */
/** `brief`: the count with no word, `done / total` in the locale's digits, where a
 *  row has no room for a word (the title row on a phone). */
export type GraphLoadStage = { id: string; label: string; state: 'done' | 'current' | 'todo'; count?: string; brief?: string }
/** What the wait's source reports beside its share: a title for the status
 *  line, the current stage's name (for a screen reader) and the stages in order. */
export type GraphLoadSteps = { title: string; current: string; stages: GraphLoadStage[] }

/**
 * The stages under the bar: finished ones checked, the current one marked with
 * its count when it has one, later ones muted. Nothing here moves on its own: a
 * mark changes only when a poll brings a new stage or count. No live region of
 * its own; the bar above is the overall amount.
 */
function StageList({ stages }: { stages: GraphLoadStage[] }) {
  return <ol data-testid="memory-graph-build" className="m-0 mt-3 flex max-w-sm list-none flex-col gap-1.5 p-0 text-sm">
    {stages.map(stage => {
      const { state } = stage
      return <li key={stage.id} data-phase={stage.id} data-state={state} aria-current={state === 'current' ? 'step' : undefined}
        className={`flex min-w-0 items-start gap-2 ${state === 'current' ? 'font-medium text-text' : 'text-muted'}`}>
        <span aria-hidden="true" className="flex h-5 w-4 shrink-0 items-center justify-center">
          {state === 'done' ? <Check size={14} strokeWidth={2.5} className="text-accent" />
            : <span className={`block h-2 w-2 rounded-full ${state === 'current' ? 'bg-accent' : 'border border-border'}`} />}
        </span>
        {/* The check mark is drawn only: a done stage says so in words for a screen reader. */}
        {state === 'done' ? <>
          <span aria-hidden="true" className="min-w-0 break-words">{stage.label}</span>
          <span className="sr-only">{i18nT('pages.overview.memoryGraphTab.build_phase_done', { phase: stage.label })}</span>
        </> : <span className="min-w-0 break-words">{stage.label}</span>}
        {stage.count && <span data-testid="memory-graph-build-count" className="ml-auto shrink-0 pl-3 font-normal text-muted tabular-nums">{stage.count}</span>}
      </li>
    })}
  </ol>
}
