/**
 * The prompt a script job offer's Convert button puts in the composer of the chat
 * that owns the job. Model-facing text only, per the `*.prompt.ts` convention in
 * `eslint.i18n.config.js`: the agent reads it, and the person reads it in the
 * composer before they send it. It names the skill by its inline `$name` token, so
 * the turn loads the skill's scan and its rules for replacing a job safely.
 */

import type { ScriptOffer } from './cronScriptOffer'

export function buildScriptOfferPrompt(offer: ScriptOffer, jobId: string): string {
  const runs = offer.same_answer
    ? `its last ${offer.runs} successful runs gave the same answer, apart from numbers`
    : `${offer.repeated} of its last ${offer.runs} successful runs look like they found nothing to do, so check their results first`
  // The name and the id come from the note: quoted as JSON strings, each stays one literal value.
  return `Use $cron-cost-optimize on my scheduled job ${JSON.stringify(offer.job_name)} (id ${JSON.stringify(jobId)}): ${runs}. `
    + 'If a script job can do the same check, draft one that reports only when something changes, and preview it. '
    + 'Show me the plan, and do not pause, add or remove any job until I approve it.'
}
