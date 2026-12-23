import { describe, expect, it } from 'vitest'
import { LESSON_RULE_MAX_CHARS, rejectionLessonRule } from './rejectionLesson'

describe('rejectionLessonRule', () => {
  it('names the call and keeps the reason whole', () => {
    expect(rejectionLessonRule('git push origin main', '  push to a feature branch ')).toBe(
      'Rejected "git push origin main": push to a feature branch',
    )
  })

  it('is null for an empty reason', () => {
    expect(rejectionLessonRule('git push', '   ')).toBeNull()
  })

  it('shortens a long call name but never the reason', () => {
    const rule = rejectionLessonRule('x'.repeat(400), 'use the staging bucket')!
    expect(rule.endsWith(': use the staging bucket')).toBe(true)
    expect(rule).toContain('…')
    expect(rule.length).toBeLessThanOrEqual(LESSON_RULE_MAX_CHARS)
  })

  it('is refused, not cut, when the reason leaves no room under the cap', () => {
    expect(rejectionLessonRule('git push', 'r'.repeat(LESSON_RULE_MAX_CHARS))).toBeNull()
    const fits = rejectionLessonRule('a', 'r'.repeat(LESSON_RULE_MAX_CHARS - 'Rejected "a": '.length))
    expect(fits?.length).toBe(LESSON_RULE_MAX_CHARS)
  })

  it('shortens the call name to the room a long reason leaves', () => {
    const reason = 'r'.repeat(400)
    const rule = rejectionLessonRule('x'.repeat(100), reason)!
    expect(rule.endsWith(`: ${reason}`)).toBe(true)
    expect(rule).toContain('…')
    expect([...rule].length).toBe(LESSON_RULE_MAX_CHARS)
  })

  it('counts code points, as the server counts the rule', () => {
    // 300 emoji are 600 UTF-16 units but 300 code points: the lesson fits.
    const rule = rejectionLessonRule('ls', '😀'.repeat(300))
    expect(rule).not.toBeNull()
    expect([...rule!].length).toBeLessThanOrEqual(LESSON_RULE_MAX_CHARS)
  })

  it('drops control characters as the server does with the reason', () => {
    expect(rejectionLessonRule('rm\u0007 -rf', 'no\u001b[31m deletes')).toBe('Rejected "rm -rf": no[31m deletes')
  })

  it('does not split an emoji when it shortens the call name', () => {
    const rule = rejectionLessonRule('a'.repeat(118) + '😀😀', 'why')!
    expect(rule).not.toMatch(/[\uD800-\uDBFF](?![\uDC00-\uDFFF])/)
  })
})
