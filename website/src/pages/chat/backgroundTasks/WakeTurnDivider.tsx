/**
 * The divider above a turn the agent started on its own, where a prompt would
 * stand: it says why the turn began and what it cost, and the reply below it
 * is drawn as any other.
 */
import { Sparkles } from 'lucide-react'
import { i18nT } from '../../../i18n/t'
import { fmtCredits } from '../../../i18n/format'
import type { WakeOrigin } from './wakeTurns'

export function wakeTurnLabel(origin: WakeOrigin): string {
  return origin.reason === 'check_in'
    ? i18nT('pages.chat.backgroundTasks.wake_check_in')
    : i18nT('pages.chat.backgroundTasks.wake_job_end')
}

export default function WakeTurnDivider({ origin }: { origin: WakeOrigin }) {
  return (
    <div className="my-2 flex items-center gap-3" role="separator" aria-label={wakeTurnLabel(origin)} data-testid="wake-turn-divider">
      <div className="h-px flex-1 bg-border" />
      <span className="inline-flex items-center gap-1.5 rounded-full border border-accent/30 bg-accent-subtle px-2.5 py-0.5 text-[12px] font-medium text-accent">
        <Sparkles size={12} />
        {wakeTurnLabel(origin)}
        {origin.credits !== null && (
          <span className="font-normal text-muted" data-testid="wake-turn-credits">· {i18nT('pages.chat.backgroundTasks.wake_credits', { credits: fmtCredits(origin.credits) })}</span>
        )}
      </span>
      <div className="h-px flex-1 bg-border" />
    </div>
  )
}
