// Folds the render benchmark's per-run counters into the one value --check
// compares with a budget, and names where a run's extra commits came from.
//
// Commits and renders are gated on the lowest run. Timing can split one commit
// into two (a frame lands just after the commit it would have joined), and one
// extra commit high in the tree re-renders hundreds of components, so a single
// run can jump by more than the tolerance while the code is unchanged. A change
// that adds renders raises every run, the lowest included. Dispatches and
// selector calls follow the frames sent, so they keep the median.

/** Counters gated on their lowest run rather than the median. */
export const LOWEST_GATED = ['commits', 'renders']

export const median = (xs) => {
  const s = [...xs].sort((a, b) => a - b)
  return s.length % 2 ? s[(s.length - 1) / 2] : (s[s.length / 2 - 1] + s[s.length / 2]) / 2
}

/** The value `--check` compares with the budget for counter `k`. */
export function gatedValue(runs, k) {
  const xs = runs.map((x) => x[k])
  return LOWEST_GATED.includes(k) ? Math.min(...xs) : median(xs)
}

const diffCounts = (a = {}, b = {}, n) => {
  const d = {}
  for (const key of new Set([...Object.keys(a), ...Object.keys(b)])) {
    const v = (a[key] ?? 0) - (b[key] ?? 0)
    if (v) d[key] = v
  }
  return Object.fromEntries(Object.entries(d).sort((x, y) => Math.abs(y[1]) - Math.abs(x[1])).slice(0, n))
}

/**
 * For each run with more commits than the lowest one: its 1-based number, the
 * extra commits and renders, the commit roots counted more (or less) often, and
 * the components that rendered a different number of times.
 */
export function extraCommits(runs, n = 5) {
  if (runs.length < 2) return []
  const low = runs.reduce((a, b) => (b.commits < a.commits ? b : a))
  return runs.flatMap((r, i) => (r.commits > low.commits
    ? [{
        run: i + 1,
        commits: r.commits - low.commits,
        renders: r.renders - low.renders,
        roots: diffCounts(r.roots, low.roots, n),
        components: diffCounts(
          Object.fromEntries(Object.entries(r.comp ?? {}).map(([k, v]) => [k, v.n])),
          Object.fromEntries(Object.entries(low.comp ?? {}).map(([k, v]) => [k, v.n])),
          n,
        ),
      }]
    : []))
}
