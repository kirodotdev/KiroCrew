/** The `parent` edge when it names who opened the row. A `via: 'nest'` edge only
 *  places the row in the sidebar tree, which reads `parent` itself. */
export function creatorParent<P extends object>(parent: P | null | undefined): P | null {
  if (parent == null) return null
  return (parent as { via?: unknown }).via === 'nest' ? null : parent
}
