import { api } from '../api/client'
import { i18nT } from '../i18n/t'

/** The longest rule the lessons route takes (`MAX_SHORT_STRING` in `LEARN_ADD_SCHEMA`). */
export const LESSON_RULE_MAX_CHARS = 500

/** The most of a call's name a lesson keeps. The name only says which call the
 *  rule came from; the room under the cap goes to the person's own words. */
const CALL_MAX_CHARS = 120

/** Control characters other than newline and tab, which the server also drops
 *  from the reason it sends with the rejection (`rejection_reason_text`). */
const CONTROL_RE = /[\u0000-\u0008\u000b-\u001f\u007f-\u009f]/g

const clean = (text: string) => text.replace(CONTROL_RE, '').trim()

/** The lesson "Remember this" saves for a rejection: the call it came from and
 *  the person's reason, or null when there is no reason or the reason leaves no
 *  room under the lessons cap. The reason is never cut, as the server never
 *  cuts it from the rejection; only the call's name is shortened, to the room the
 *  translated frame and the reason leave. Lengths are code points, as the server
 *  counts the rule. */
export function rejectionLessonRule(call: string, reason: string): string | null {
  const text = clean(reason)
  if (!text) return null
  const name = [...clean(call)]
  const frame = [...i18nT('components.rejectDropdown.lesson_rule', { call: '', reason: text })].length
  const room = Math.min(CALL_MAX_CHARS, LESSON_RULE_MAX_CHARS - frame)
  if (name.length > room && room < 2) return null
  const shown = name.length > room ? name.slice(0, room - 1).join('') + '…' : name.join('')
  return i18nT('components.rejectDropdown.lesson_rule', { call: shown, reason: text })
}

/** What became of a Remember this lesson: kept (stored now, or already stored),
 *  or not saved, with the route's own words for why. */
export type LessonOutcome = { saved: true } | { saved: false; error: string }

/** Save *rule* through the lessons route, the one lesson writer, as the person
 *  whose click this is; *sessionKey* names the chat it is for (absent: the Crew
 *  store). Never rejects: the rejection it follows already stands. */
export async function saveRejectionLesson(rule: string, sessionKey?: string): Promise<LessonOutcome> {
  try {
    // `tool`: a rule about how to use a tool, one of the route's three categories.
    const result = await api.createLesson(rule, 'tool', undefined, sessionKey)
    // `ok` is the route's answer to "is this rule in the store now": true for a new,
    // merged or repeated rule, false when a dedup rule or the store kept it out.
    if (!result.ok) return { saved: false, error: result.reason || result.outcome }
    return { saved: true }
  } catch (err) {
    return { saved: false, error: err instanceof Error ? err.message : String(err) }
  }
}
