import { api } from './client'
import type { Notification, NoteAnswer, NoteLearnedRule, NotificationBotRule } from '../types'

/**
 * "Learn when to ping from my answers" (`dashboard.note_feedback`): the shape
 * checks for the five note fields the gateway stamps, and the learned-rules read.
 *
 * The gateway stamps `learn_bot` on a Bot's note that can teach, stores the
 * machine owner's or an admitted teammate's answer on it as `feedback`, and
 * marks a note a rule shaped with `learned_rule`, its `learned_rule_id` (and
 * `held` for a `digest` rule).
 * Two matching answers on two notes from one (Bot, channel) make that pair's
 * rule. Persisted rows and frames are untrusted, so every reader goes through
 * the checks here.
 */

export const NOTE_ANSWERS: readonly NoteAnswer[] = ['sooner', 'later', 'not_needed']
const LEARNED_RULES: readonly NoteLearnedRule[] = ['now', 'digest', 'silent']

export const isNoteAnswer = (v: unknown): v is NoteAnswer =>
  typeof v === 'string' && (NOTE_ANSWERS as readonly string[]).includes(v)

const isLearnedRule = (v: unknown): v is NoteLearnedRule =>
  typeof v === 'string' && (LEARNED_RULES as readonly string[]).includes(v)

/** The Bot this system note can teach, or null. */
export function noteLearnBot(n: Pick<Notification, 'learn_bot' | 'source'>): string | null {
  const bot: unknown = n.learn_bot
  return n.source === 'system' && typeof bot === 'string' && bot ? bot : null
}

/** The machine owner's or an admitted teammate's answer on this note, or null. */
export function noteFeedback(n: Pick<Notification, 'feedback'>): NoteAnswer | null {
  return isNoteAnswer(n.feedback) ? n.feedback : null
}

/** The learned rule that shaped this note at delivery, or null. */
export function noteLearnedRule(n: Pick<Notification, 'learned_rule'>): NoteLearnedRule | null {
  return isLearnedRule(n.learned_rule) ? n.learned_rule : null
}

/** The learned rule instance that shaped this note at delivery, or null. */
export function noteLearnedRuleId(n: Pick<Notification, 'learned_rule_id'>): string | null {
  return typeof n.learned_rule_id === 'string' && n.learned_rule_id ? n.learned_rule_id : null
}

/** The `GET /api/notifications/bot-rules` rows that hold their shape. */
export function parseBotRules(data: unknown): NotificationBotRule[] {
  const rows: unknown = (data as { rules?: unknown } | null)?.rules
  if (!Array.isArray(rows)) return []
  const out: NotificationBotRule[] = []
  for (const row of rows) {
    if (!row || typeof row !== 'object') continue
    const { id, bot, name, source, rule, since, from } = row as Record<string, unknown>
    if (typeof id !== 'string' || !id || typeof bot !== 'string' || !bot || typeof source !== 'string' || !source || !isLearnedRule(rule)) continue
    out.push({
      id,
      bot,
      name: typeof name === 'string' ? name : '',
      source,
      rule,
      since: typeof since === 'string' ? since : '',
      from: Array.isArray(from) ? from.filter((ts): ts is string => typeof ts === 'string') : [],
    })
  }
  return out
}

/** Invalidated by the `notification_bot_rules` frame after any rule change. */
export const NOTIFICATION_BOT_RULES_KEY = ['notification-bot-rules'] as const

export const notificationBotRulesQuery = {
  queryKey: NOTIFICATION_BOT_RULES_KEY,
  queryFn: async (): Promise<NotificationBotRule[]> => parseBotRules(await api.notificationBotRules()),
}

/** The rule whose answers ended on this note: the note is the last one its
 *  `from` names, for the note's own Bot and channel. */
export function ruleMadeBy(rules: readonly NotificationBotRule[], n: Notification): NotificationBotRule | null {
  const bot = noteLearnBot(n)
  if (!bot || !n.channel) return null
  return rules.find(r => r.bot === bot && r.source === n.channel && r.from[r.from.length - 1] === n.ts) ?? null
}

/** The pair's rule while it is still the one that shaped this note. */
export function ruleThatShaped(rules: readonly NotificationBotRule[], n: Notification): NotificationBotRule | null {
  const ruleId = noteLearnedRuleId(n)
  if (n.source !== 'system' || !ruleId || !n.channel) return null
  return rules.find(r => r.source === n.channel && r.id === ruleId) ?? null
}
