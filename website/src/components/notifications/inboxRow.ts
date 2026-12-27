/** The row of item *id* in the bell's list under *root*. The ids are compared as text, never
 *  put in a selector: a reply's choices are joined by U+0000, which no selector can name. */
export function inboxRow(root: Element | null, id: string): HTMLElement | null {
  const rows = Array.from(root?.querySelectorAll<HTMLElement>('[data-inbox-item]') ?? [])
  return rows.find(row => row.dataset.inboxItem === id) ?? null
}

/** The button of that row, which opens its card and takes the list's focus. */
export const inboxRowToggle = (root: Element | null, id: string): HTMLElement | null =>
  inboxRow(root, id)?.querySelector<HTMLElement>('[data-inbox-toggle]') ?? null
