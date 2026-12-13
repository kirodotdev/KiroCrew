/**
 * The Proactive section of a Bot's Schedules tab: its Heartbeat and its three
 * goal check-ins (Daily Goal Reminder, Weekly report, Monthly review, the
 * Check-ins card of `CrewCheckIns.tsx`), the wakes that come from the Bot's own
 * record rather than a schedule a person wrote (Zezhen Xu, 2026-12-02, issue
 * #46206).
 *
 * The Heartbeat wakes the mate every 30/60/120/240 minutes to move its own work
 * forward: it is the one thing that wakes the mate without a person or a goal
 * check-in asking, which is what the Schedules tab lists, so it lives there
 * (Zezhen Xu, 2026-10-22, issue #23262) and not among the Goals tab's
 * check-ins. Every switch and picker here is a field of the goal record's
 * `schedules` (`PUT /api/members/{slug}/goals/schedules`, one gateway-owned
 * cron per switch), read through the one goals query the Goals tab shares;
 * with no goal every switch is disabled, since a check-in reads the goal. The
 * Heartbeat's active hours (`active_from` up to `active_to`, whole hours) keep the wakes
 * to part of the day (Bolin Chen, 2026-11-13, issue #35019).
 */
import { useLayoutEffect, useRef } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { HeartPulse } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { api, type GoalSchedules, type MemberGoals } from '../../api/client'
import { Toggle } from '../../components/ui'
import SimpleSelect from '../../components/SimpleSelect'
import ErrorNotice from '../../components/ErrorNotice'
import { cn } from '../../lib/utils'
import CrewCheckIns from './CrewCheckIns'
import { GoalsReadRetry, HEARTBEAT_INTERVALS, fmtInterval, memberGoalsKey, useMemberGoals, wakesPerDay } from './CrewGoals'

/** The heartbeat's options carry their daily bound, so the picker fits the longest one. */
const PICKER_STYLE = { width: '19rem', maxWidth: '100%' } as const
const HOUR_PICKER_STYLE = { width: '5.75rem' } as const
/** Whole hours 0-24, written as the Goals tab writes a check-in time. */
const HOURS = Array.from({ length: 25 }, (_, h) => h)
const fmtHour = (h: number) => `${String(h).padStart(2, '0')}:00`
/** `onBusyChange` publishes an in-flight write into the Profile card's leave
 *  guard (the Goals tab's `onDraftStateChange`, same shape: this row never
 *  holds a draft, so `dirty` is always false), so a tab switch or a close
 *  cannot unmount the request and lose its failure notice. */
export default function CrewHeartbeatRow({ slug, member, onBusyChange }: { slug: string; member: string; onBusyChange?: (dirty: boolean, busy: boolean) => void }) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const q = useMemberGoals(slug, member)
  // Synchronous latch, as the Goals tab's: a second flip in the same tick
  // cannot race the pending write.
  const busyRef = useRef(false)
  const save = useMutation({
    mutationFn: (changes: Partial<GoalSchedules>) => api.memberGoals.setSchedules(slug, member, changes),
    // A write answers without the spend line (only the GET reads it): keep the one shown.
    onSuccess: (data: MemberGoals) => { qc.setQueryData<MemberGoals>(memberGoalsKey(slug, member), prev => ({ ...data, spend: data.spend ?? prev?.spend })) },
    onError: () => { void qc.invalidateQueries({ queryKey: memberGoalsKey(slug, member) }) },
    onSettled: () => { busyRef.current = false },
  })
  const busy = save.isPending
  useLayoutEffect(() => { onBusyChange?.(false, busy) }, [busy, onBusyChange])
  useLayoutEffect(() => () => { onBusyChange?.(false, false) }, [onBusyChange])
  const set = (changes: Partial<GoalSchedules>) => {
    if (busyRef.current) return
    busyRef.current = true
    save.mutate(changes)
  }
  // The Schedules tab has no other surface for this record, so a failed read
  // is said here; nothing typed can be lost, so the hand-off is on.
  if (q.isError) return <ErrorNotice message={t('pages.membersPage.goals_load_failed')} askAgent testId="crew-heartbeat-load-error" actions={<GoalsReadRetry q={q} />} />
  if (!q.data?.schedules) return null
  const sched = q.data.schedules
  const hasGoal = q.data.goals.length > 0
  const on = sched.heartbeat
  const { active_from: from, active_to: to } = sched
  const label = t('pages.membersPage.goals_heartbeat')
  // A start at or past the end moves the end to the hour after it, so the
  // window is never empty; the end picker offers only hours after the start.
  const setFrom = (h: number) => set(h < to ? { active_from: h } : { active_from: h, active_to: h + 1 })
  return (
    <div className="flex flex-col gap-2" data-testid="crew-heartbeat">
      {save.isError && <ErrorNotice message={t('pages.membersPage.goals_save_failed')} askAgent testId="crew-heartbeat-error" />}
      <div className="rounded-2xl border border-border bg-bg px-3.5 py-3 flex flex-col gap-2.5" data-testid="crew-heartbeat-row" data-on={on ? 'true' : 'false'}>
        <div className="flex items-center gap-3 min-w-0">
          <span className={cn('w-8 h-8 rounded-[9px] grid place-items-center shrink-0', on ? 'bg-ok-subtle text-ok-text' : 'bg-bg-hover text-muted')} aria-hidden="true"><HeartPulse size={15} /></span>
          <span className="flex-1 min-w-0 leading-tight">
            <span className={cn('block text-[13px] font-semibold', hasGoal ? 'text-text' : 'text-muted')}>{label}</span>
            {/* One short line: off, what it would do; on, what it costs, since the
                interval picker under it already says how often and how many. */}
            <span className="block text-[12px] text-muted truncate" data-testid="crew-heartbeat-sub">
              {on ? t('pages.membersPage.goals_heartbeat_credits') : t('pages.membersPage.goals_heartbeat_hint', { interval: fmtInterval(sched.interval) })}
            </span>
            {!hasGoal && <span className="block text-[12px] text-muted">{t('pages.membersPage.goals_checkins_need_goal')}</span>}
          </span>
          <Toggle checked={on} disabled={!hasGoal || busy} onChange={v => set({ heartbeat: v })} label={label} />
        </div>
        {on && (
          <SimpleSelect
            options={HEARTBEAT_INTERVALS.map(String)}
            optionLabels={HEARTBEAT_INTERVALS.map(m => `${t('pages.membersPage.goals_heartbeat_every', { interval: fmtInterval(m) })} · ${t('pages.membersPage.goals_heartbeat_per_day', { count: wakesPerDay(m, from, to) })}`)}
            value={String(sched.interval)}
            onChange={v => set({ interval: Number(v) })}
            disabled={!hasGoal || busy}
            aria-label={t('pages.membersPage.goals_heartbeat_interval')}
            style={PICKER_STYLE}
          />
        )}
        {on && (
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1.5" data-testid="crew-heartbeat-hours">
            <span className="text-[12px] text-muted">{t('pages.membersPage.goals_heartbeat_hours')}</span>
            {/* Start, dash and end wrap as one: the end never drops alone. */}
            <span className="inline-flex items-center gap-2 whitespace-nowrap" data-testid="crew-heartbeat-hours-range">
            <SimpleSelect
              options={HOURS.slice(0, 24).map(String)}
              optionLabels={HOURS.slice(0, 24).map(fmtHour)}
              value={String(from)}
              onChange={v => setFrom(Number(v))}
              disabled={!hasGoal || busy}
              aria-label={t('pages.membersPage.goals_heartbeat_hours_from')}
              style={HOUR_PICKER_STYLE}
            />
            <span className="text-[12px] text-muted" aria-hidden="true">–</span>
            <SimpleSelect
              options={HOURS.slice(from + 1).map(String)}
              optionLabels={HOURS.slice(from + 1).map(fmtHour)}
              value={String(to)}
              onChange={v => set({ active_to: Number(v) })}
              disabled={!hasGoal || busy}
              aria-label={t('pages.membersPage.goals_heartbeat_hours_to')}
              style={HOUR_PICKER_STYLE}
            />
            </span>
          </div>
        )}
      </div>
      <CrewCheckIns sched={sched} hasGoal={hasGoal} saveFailed={save.isError} set={set} />
    </div>
  )
}
