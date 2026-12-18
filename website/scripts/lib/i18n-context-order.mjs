/**
 * Key order for the `entries` of `src/i18n/en.context.json`, and the replay that
 * moves a branch's own entry changes onto a file already in that order.
 *
 * One definition of the order, shared by `scripts/i18n-context-sort.mjs`, which
 * writes it, and `contextSidecar.test.ts`, which fails on an entry out of it: the
 * default string sort, UTF-16 code units, which for these ASCII keys is byte order.
 */

/** The same entries, in key order. */
export function inKeyOrder(entries) {
  return Object.fromEntries(Object.keys(entries).sort().map(key => [key, entries[key]]))
}

/**
 * The `{ base, tip }` a `--replay` argument names: `<commit>` is the commit against
 * its parent, `<base>..<tip>` is that range. Anything else is `null`, so a typo
 * such as `a..b..c` or `a...b` stops the script instead of replaying another range.
 */
export function replayRange(argument) {
  const parts = argument.split('..')
  if (parts.length === 1) return argument ? { base: `${argument}^`, tip: argument } : null
  const [base, tip] = parts
  return parts.length === 2 && base && tip && !tip.startsWith('.') ? { base, tip } : null
}

/**
 * The keys a three-way merge would stop on: the revision changed the key against
 * its parent (a new value, an addition or a deletion), and `entries` also changed
 * it since that parent, to something else. Each comes as
 * `[key, value in entries, value in revision]` in key order, `undefined` standing
 * for a deleted key.
 */
export function replayConflicts(entries, parent, revision) {
  const valueIn = (side, key) => (Object.hasOwn(side, key) ? side[key] : undefined)
  const touched = new Set([...Object.keys(parent), ...Object.keys(revision)])
  return [...touched]
    .sort()
    .map(key => [key, valueIn(entries, key), valueIn(revision, key), valueIn(parent, key)])
    .filter(([, current, changed, before]) => changed !== before && current !== before && current !== changed)
    .map(([key, current, changed]) => [key, current, changed])
}

/**
 * `entries` with one revision's own entry changes applied: every key the revision
 * added or gave a new value, read against its parent, takes the revision's value,
 * and every key it deleted goes. A key the revision did not touch keeps the value
 * in `entries`, so a change main made since the branch forked survives, and so
 * does a key `replayConflicts` names, which the caller reports.
 */
export function replayEntries(entries, parent, revision) {
  const conflicting = new Set(replayConflicts(entries, parent, revision).map(([key]) => key))
  const replayed = { ...entries }
  for (const key of Object.keys(parent)) {
    if (!Object.hasOwn(revision, key) && !conflicting.has(key)) delete replayed[key]
  }
  for (const [key, value] of Object.entries(revision)) {
    if (conflicting.has(key)) continue
    if (!Object.hasOwn(parent, key) || parent[key] !== value) replayed[key] = value
  }
  return replayed
}
