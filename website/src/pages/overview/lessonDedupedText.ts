import { i18nT } from '../../i18n/t'

/** The note for a `deduped` answer from `POST /api/lessons`.
 *
 * `stored_clause_kept` means the person's own stored lesson with a NOT part overlaps
 * the new rule and was kept, so the note names that lesson instead of asking for a
 * rewording. */
export function lessonDedupedText(result: { reason: string; winner?: string }): string {
  if (result.reason === 'stored_clause_kept' && result.winner) {
    return i18nT('pages.overview.memoryTab.lesson_clause_kept', { winner: result.winner, reason: result.reason })
  }
  return i18nT('pages.overview.memoryTab.lesson_already_covered', { reason: result.reason })
}
