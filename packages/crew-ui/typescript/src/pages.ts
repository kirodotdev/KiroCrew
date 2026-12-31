import { CrewApiError } from '@aws/kiro-crew';

/** Times a list whose cursor left it is read again from page one: a number the kit chose, not measured. */
const RESTARTS = 3;

/**
 * Reads every page of a list that pages by `after=last_id`. The gateway answers 400 to an
 * `after` that is no longer in the list, such as an approval answered between two page
 * reads, so the list is then read again from its first page.
 */
export async function allPages<T>(
  page: (after: string | undefined) => Promise<{ data: T[]; has_more: boolean; last_id?: string | null }>,
): Promise<T[]> {
  let out: T[] = [];
  let seen = new Set<string>();
  let restarts = 0;
  let after: string | undefined;
  for (;;) {
    let list;
    try {
      list = await page(after);
    } catch (error) {
      const gone = after !== undefined && error instanceof CrewApiError && error.status === 400;
      if (!gone || ++restarts > RESTARTS) throw error;
      out = [];
      seen = new Set();
      after = undefined;
      continue;
    }
    out.push(...list.data);
    // A page that names no next id, or one already read, ends the list even when it
    // says there is more: a server whose cursor goes round would be read forever.
    if (!list.has_more || !list.last_id || seen.has(list.last_id)) return out;
    seen.add(list.last_id);
    after = list.last_id;
  }
}
