import type { Notification } from '../../types'

/**
 * What a script job offer note carries for its Convert button
 * (`notifications/cron_script_offer_note.py`): the chat that owns the job, the
 * transcript key to resume that chat from when it is closed, the Bot's name when
 * the chat is a Bot's thread, and the job's name and run counts for the prompt.
 * `same_answer` says which rule fired: every run gave the same answer, or most
 * (possibly all) of them found nothing to do.
 */
export interface ScriptOffer {
  slot: string
  history_key: string
  bot: string
  job_name: string
  repeated: number
  runs: number
  same_answer: boolean
}

/**
 * The note's script job offer, or null for any other note and for a stored row of the wrong shape.
 * Only the system's own note on `system.cron` carries one: an app can push a `cron` kind note with
 * the same fields on its own `<app>.cron` channel, and that note gets no Convert button.
 */
export function scriptOfferOf(n: Notification): ScriptOffer | null {
  const raw = n.script_offer
  if (n.source !== 'system' || n.channel !== 'system.cron') return null
  if (n.kind !== 'cron' || !n.job_id || !raw || typeof raw !== 'object') return null
  const { slot, history_key, bot, job_name, repeated, runs, same_answer } = raw as Record<string, unknown>
  if (typeof slot !== 'string' || !slot || typeof history_key !== 'string' || !history_key) return null
  if (typeof bot !== 'string' || typeof job_name !== 'string') return null
  if (typeof repeated !== 'number' || typeof runs !== 'number' || typeof same_answer !== 'boolean') return null
  return { slot, history_key, bot, job_name, repeated, runs, same_answer }
}
