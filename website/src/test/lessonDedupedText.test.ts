import { describe, it, expect } from 'vitest'
import { lessonDedupedText } from '../pages/overview/lessonDedupedText'

// A `stored_clause_kept` decline kept the person's own lesson that has a NOT part, so
// the note names the kept lesson; every other dedup reason keeps the covered note.
describe('lessonDedupedText', () => {
  it('names the kept lesson for stored_clause_kept', () => {
    const text = lessonDedupedText({
      reason: 'stored_clause_kept',
      winner: 'Always squash commits before merging — NOT: merge commits',
    })
    expect(text).toBe(
      'Lesson not saved: the stored lesson “Always squash commits before merging — NOT: merge commits” '
      + 'overlaps it and was kept (stored_clause_kept).',
    )
    expect(text).not.toMatch(/Reword/)
    expect(text).not.toMatch(/Edit|Forget/)
  })

  it.each([
    [{ reason: 'substring_covered', winner: 'Use dark mode' }],
    [{ reason: 'stored_clause_kept' }],
  ])('keeps the covered note otherwise (%o)', result => {
    expect(lessonDedupedText(result)).toBe(
      `An existing lesson already covers this (${result.reason}). Reword it to add something new.`,
    )
  })
})
