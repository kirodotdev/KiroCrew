/**
 * The goal check-ins in the Proactive section of a Bot's Schedules tab: the
 * Check-ins card (three tiles inside ONE button, each saying on or off and when
 * it runs) and the Check-ins page it pushes, where the switches and pickers
 * live. The card and page kept their look when they moved here from the Goals
 * tab (Zezhen Xu, 2026-12-02, issue #46206); only the place changed. Writes go
 * through the Heartbeat row's one mutation (`set`), so the section has one
 * busy publisher and serializes its writes.
 */
import { useContext, useEffect, useId, useState, type ReactNode } from 'react'
import { AlarmClock, CalendarDays, CalendarRange, ChevronLeft, ChevronRight, Sun, type LucideIcon } from 'lucide-react'
import { createPortal } from 'react-dom'
import { useTranslation } from 'react-i18next'
import type { GoalSchedules } from '../../api/client'
import { Toggle } from '../../components/ui'
import SimpleSelect from '../../components/SimpleSelect'
import ErrorNotice from '../../components/ErrorNotice'
import { fmtWeekday } from '../../i18n/format'
import { cn } from '../../lib/utils'
import { RowTile, Section, type Tone } from './CrewGoals'
import { ProfilePagePushContext, ProfileTabSwitchContext } from './CrewProfilePanel'

/** On the wrapper, not the trigger: on touch the native `<select>` is `w-full`
 *  inside a block wrapper, so a width on the control left its chevron at the
 *  row's far edge, and a fixed height clipped the 16px touch text. */
const PICKER_STYLE = { width: '11rem' } as const
const WEEKDAYS = [1, 2, 3, 4, 5, 6, 0] as const
const MONTH_DAYS = Array.from({ length: 28 }, (_, i) => i + 1)

/** One check-in as its own tile: on or off and when it runs. */
function CheckInTile({ icon: Icon, tone, label, status, on, testId }: { icon: LucideIcon; tone: Tone; label: string; status: string; on: boolean; testId: string }) {
  return (
    <span className="flex flex-col items-start gap-1.5 rounded-2xl border border-border bg-bg p-3 min-w-0 text-left" data-testid={testId} data-on={on ? 'true' : 'false'}>
      <RowTile tone={on ? tone : 'quiet'} size="sm"><Icon size={15} /></RowTile>
      <span className={cn('text-[12.5px] font-semibold leading-tight line-clamp-2', on ? 'text-text' : 'text-muted')}>{label}</span>
      <span className="text-[11.5px] text-muted truncate w-full">{status}</span>
    </span>
  )
}

export default function CrewCheckIns({ sched, hasGoal, saveFailed, set }: {
  sched: GoalSchedules
  hasGoal: boolean
  saveFailed: boolean
  set: (changes: Partial<GoalSchedules>) => void
}) {
  const { t } = useTranslation()
  const push = useContext(ProfilePagePushContext)
  const switchTab = useContext(ProfileTabSwitchContext)
  const timeId = useId()
  const [open, setOpen] = useState(false)
  // Kept once opened, so the page does not go blank while the card slides it away.
  const [shown, setShown] = useState(false)
  const title = t('pages.membersPage.goals_checkins')
  const pushOpen = push?.open
  useEffect(() => {
    if (open && pushOpen) pushOpen(title, () => setOpen(false))
  }, [open, pushOpen, title])

  const off = t('pages.membersPage.goals_checkin_off')
  const anyCheckIn = sched.daily || sched.weekly || sched.monthly
  const needGoal = !hasGoal && <span className="block text-[12px] text-muted">{t('pages.membersPage.goals_checkins_need_goal')}</span>

  const checkRow = (opts: { label: string; checked: boolean; onChange: (v: boolean) => void; extra?: ReactNode }) => (
    <div className="border-t border-border first:border-t-0 px-3.5 py-2.5">
      <div className="flex items-center gap-3">
        <span className={cn('flex-1 min-w-0 text-[13px]', hasGoal ? 'text-text' : 'text-muted')}>{opts.label}</span>
        <Toggle checked={opts.checked} disabled={!hasGoal} onChange={opts.onChange} label={opts.label} />
      </div>
      {opts.checked && opts.extra && <div className="mt-2">{opts.extra}</div>}
    </div>
  )

  const page = (
    <div className="flex flex-col gap-3" data-testid="crew-checkins-page">
      {saveFailed && <ErrorNotice message={t('pages.membersPage.goals_save_failed')} askAgent testId="crew-checkins-error" />}
      {!hasGoal && <p className="text-[12.5px] text-muted px-1">{t('pages.membersPage.goals_checkins_need_goal')}</p>}
      <section className="rounded-2xl border border-border bg-bg overflow-hidden">
        {checkRow({ label: t('pages.membersPage.goals_daily'), checked: sched.daily, onChange: v => set({ daily: v }) })}
        {checkRow({
          label: t('pages.membersPage.goals_weekly'),
          checked: sched.weekly,
          onChange: v => set({ weekly: v }),
          extra: (
            <SimpleSelect
              options={WEEKDAYS.map(String)}
              optionLabels={WEEKDAYS.map(d => fmtWeekday(d === 0 ? 7 : d, 'long'))}
              value={String(sched.weekday)}
              onChange={v => set({ weekday: Number(v) })}
              disabled={!hasGoal || !sched.weekly}
              aria-label={t('pages.membersPage.goals_weekday')}
              style={PICKER_STYLE}
            />
          ),
        })}
        {checkRow({
          label: t('pages.membersPage.goals_monthly'),
          checked: sched.monthly,
          onChange: v => set({ monthly: v }),
          extra: (
            <SimpleSelect
              options={MONTH_DAYS.map(String)}
              optionLabels={MONTH_DAYS.map(day => t('pages.membersPage.goals_month_day_option', { day }))}
              value={String(sched.month_day)}
              onChange={v => set({ month_day: Number(v) })}
              disabled={!hasGoal || !sched.monthly}
              aria-label={t('pages.membersPage.goals_month_day')}
              style={PICKER_STYLE}
            />
          ),
        })}
        {anyCheckIn && (
          <label htmlFor={timeId} className="flex items-center gap-3 border-t border-border px-3.5 py-2.5 text-[13px] text-text">
            <span className="flex-1">{t('pages.membersPage.goals_time')}</span>
            <input
              id={timeId}
              type="time"
              aria-label={t('pages.membersPage.goals_time')}
              value={sched.time}
              onChange={e => { if (e.target.value) set({ time: e.target.value }) }}
              className="h-8 rounded-lg border border-border bg-bg px-2 text-[13px] text-text focus-ring"
              data-testid="crew-checkins-time"
            />
          </label>
        )}
      </section>
    </div>
  )

  // Outside the profile card there is no card to push onto: the page replaces
  // the card, with its own back control.
  if (!push && open) {
    return (
      <div className="flex flex-col gap-3">
        <button type="button" onClick={() => setOpen(false)} className="self-start inline-flex items-center gap-0.5 pl-1 pr-2 py-1 rounded-lg text-accent font-medium text-[13px] hover:bg-accent-subtle cursor-pointer" data-testid="crew-checkins-back">
          <ChevronLeft size={18} aria-hidden="true" />
          {title}
        </button>
        {page}
      </div>
    )
  }

  return (
    <>
      <Section title={title} icon={AlarmClock} tone="info" testId="crew-checkins">
        <div className="flex flex-col gap-2">
          {needGoal}
          <button
            type="button"
            onClick={() => { setOpen(true); setShown(true) }}
            className="grid grid-cols-3 gap-2 w-full text-left rounded-2xl cursor-pointer focus-ring [&:hover>span]:bg-bg-hover"
            data-testid="crew-checkins-open"
          >
            <CheckInTile icon={Sun} tone="warn" label={t('pages.membersPage.goals_daily')} on={sched.daily} status={sched.daily ? sched.time : off} testId="crew-checkin-daily" />
            <CheckInTile icon={CalendarDays} tone="info" label={t('pages.membersPage.goals_weekly')} on={sched.weekly} status={sched.weekly ? `${fmtWeekday(sched.weekday === 0 ? 7 : sched.weekday, 'short')} · ${sched.time}` : off} testId="crew-checkin-weekly" />
            <CheckInTile icon={CalendarRange} tone="accent" label={t('pages.membersPage.goals_monthly')} on={sched.monthly} status={sched.monthly ? `${t('pages.membersPage.goals_month_day_option', { day: sched.month_day })} · ${sched.time}` : off} testId="crew-checkin-monthly" />
          </button>
          {/* The Weekly report and Monthly review write reports, which the
              Goals tab lists: say where they land, one tap away. */}
          {switchTab && (
            <button
              type="button"
              onClick={() => switchTab('goals')}
              className="self-start inline-flex items-center gap-0.5 rounded text-[12px] text-accent hover:underline cursor-pointer focus-ring"
              data-testid="crew-checkins-reports"
            >
              {t('pages.membersPage.checkins_reports_on_goals')}
              <ChevronRight size={13} aria-hidden="true" />
            </button>
          )}
        </div>
      </Section>
      {push?.host && shown ? createPortal(page, push.host) : null}
    </>
  )
}
