/** Reads every page of a list that pages by `after=last_id`. */
export async function allPages<T>(
  page: (after: string | undefined) => Promise<{ data: T[]; has_more: boolean; last_id?: string | null }>,
): Promise<T[]> {
  const out: T[] = [];
  const seen = new Set<string>();
  let after: string | undefined;
  for (;;) {
    const list = await page(after);
    out.push(...list.data);
    // A page that names no next id, or one already read, ends the list even when it
    // says there is more: a server whose cursor goes round would be read forever.
    if (!list.has_more || !list.last_id || seen.has(list.last_id)) return out;
    seen.add(list.last_id);
    after = list.last_id;
  }
}
