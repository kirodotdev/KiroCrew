import { useTranslation } from 'react-i18next'
import { motion } from 'framer-motion'
import pose1 from '../../assets/ghost-poses/pose-1.svg'
import pose2 from '../../assets/ghost-poses/pose-2.svg'
import pose3 from '../../assets/ghost-poses/pose-3.svg'
import { fmtDateFields, fmtNumber, fmtPercent } from '../../i18n/format'
import { SHARE_REPO_URL } from '../chat/share/shareSupport'
import { CARD_COUNT, localDay, modelLabel, type WrappedData } from './wrappedData'

/** The product logo the gateway serves; html-to-image inlines it into the PNG. */
const LOGO = '/logo.png'
/** The busiest-day chart's shape: the peak in the middle, its neighbours near
 *  the usual day. A picture of "one day stood out", not a day-by-day series. */
const DAY_SHAPE = [0.9, 1.1, 0.8, 1, 1.35, 1.05, -1, 1.25, 0.9, 0.7, 1, 1.15]

/** The story's entrance on each card: the big figure pops in, the lines under
 *  it rise after it. The app-wide MotionConfig (AppMotionConfig) drops the
 *  scale and the rise under reduced motion. Exported images take neither. */
const POP = { initial: { opacity: 0, scale: 0.85 }, animate: { opacity: 1, scale: 1 }, transition: { duration: 0.5, ease: 'easeOut' } } as const
const RISE = { initial: { opacity: 0, y: 10 }, animate: { opacity: 1, y: 0 }, transition: { duration: 0.5, delay: 0.15, ease: 'easeOut' } } as const

function Bars({ at }: { at: number }) {
  return (
    <div className="kw-bars">
      {Array.from({ length: CARD_COUNT }, (_, i) => <span key={i} className={i <= at ? 'kw-bar kw-on' : 'kw-bar'} />)}
    </div>
  )
}

function Foot({ text }: { text: string }) {
  return <div className="kw-foot"><img className="kw-foot-logo" src={LOGO} alt="" />{text}</div>
}

/** Card `i` of the story at its full 360x640 export size. `flat` drops the
 *  rounded corners for the exported PNG. `credits` comes from the host's one
 *  config read: true or false once it settles, null while it is pending or
 *  failed. Only a harness that bills in Kiro credits records them; on any other
 *  the sum is 0, so the clause is left out rather than saying "0 Kiro credits".
 *  While the answer is unknown the hours card draws no sub line at all, so it
 *  never shows the no-credits wording as if it were final. */
export function WrappedCard({ i, d, credits, anim = false, flat = false }: { i: number; d: WrappedData; credits: boolean | null; anim?: boolean; flat?: boolean }) {
  const { t } = useTranslation()
  const cls = `kw-slide${flat ? ' kw-flat' : ''}`
  const pop = anim ? POP : {}
  const rise = anim ? RISE : {}
  const wordmark = t('pages.wrapped.wordmark')
  if (i === 0) return (
    <div className={`${cls} kw-purple`}>
      <Bars at={0} />
      <div className="kw-kick">{wordmark}</div>
      <motion.div className="kw-num kw-year" {...pop}>{d.year}</motion.div>
      <motion.div className="kw-sub" {...rise}>{t('pages.wrapped.intro_body')}</motion.div>
      <img className="kw-pose" src={pose1} alt="" style={{ width: 200, right: -20, bottom: 70, transform: 'rotate(-6deg)' }} />
      <Foot text={wordmark} />
    </div>
  )
  if (i === 1) {
    const max = Math.max(1, ...d.weekly_hours)
    const hours = Math.round(d.hours)
    // Whole days only: rounding up would claim a day the hours do not fill.
    const days = Math.floor(d.hours / 24)
    const sub = credits === null ? '' : days >= 1
      ? credits
        ? t('pages.wrapped.hours_body', { count: days, days: fmtNumber(days), credits: fmtNumber(d.credits) })
        : t('pages.wrapped.hours_body_plain', { count: days, days: fmtNumber(days) })
      : credits ? t('pages.wrapped.hours_body_credits_only', { credits: fmtNumber(d.credits) }) : ''
    return (
      <div className={`${cls} kw-dark`}>
        <Bars at={1} />
        <div className="kw-kick">{t('pages.wrapped.hours_kicker')}</div>
        <motion.div className="kw-num" {...pop}>{fmtNumber(hours)}</motion.div>
        <motion.div className="kw-unit" {...rise}>{t('pages.wrapped.hours_unit', { count: hours })}</motion.div>
        {sub && <motion.div className="kw-sub" {...rise}>{sub}</motion.div>}
        <div className="kw-weeks">
          {d.weekly_hours.map((h, w) => <span key={w} className="kw-week" style={{ opacity: h ? 0.25 + 0.75 * (h / max) : 0.08 }} />)}
        </div>
        <Foot text={t('pages.wrapped.weeks_caption')} />
      </div>
    )
  }
  if (i === 2) return (
    <div className={`${cls} kw-yellow`}>
      <Bars at={2} />
      <div className="kw-kick">{t('pages.wrapped.solo_kicker')}</div>
      <motion.div className="kw-num" {...pop}>{fmtNumber(d.on_their_own)}</motion.div>
      <motion.div className="kw-unit" {...rise}>{t('pages.wrapped.solo_unit', { count: d.on_their_own })}</motion.div>
      <motion.div className="kw-sub" {...rise}>{t('pages.wrapped.solo_body', { percent: fmtPercent(d.on_their_own_share) })}</motion.div>
      <img className="kw-pose" src={pose3} alt="" style={{ width: 150, right: 10, bottom: 60 }} />
      <Foot text={wordmark} />
    </div>
  )
  if (i === 3) {
    const top = d.models[0]
    return (
      <div className={`${cls} kw-purple`}>
        <Bars at={3} />
        <div className="kw-kick">{t('pages.wrapped.model_kicker')}</div>
        <div><motion.span className="kw-chip" {...pop}>{top ? modelLabel(top.model) : t('pages.wrapped.model_none')}</motion.span></div>
        <motion.div className="kw-sub" {...rise}>{t('pages.wrapped.model_body', { percent: fmtPercent(top?.share ?? 0) })}</motion.div>
        <div className="kw-meter">
          {d.models.map((m, k) => (
            <div className="kw-m" key={m.model || 'other'}>
              {t('pages.wrapped.model_row', { model: modelLabel(m.model), percent: fmtPercent(m.share) })}
              <div className="kw-track"><span className="kw-fill" style={{ width: `${m.share * 100}%`, opacity: 1 - k * 0.2 }} /></div>
            </div>
          ))}
        </div>
        <Foot text={wordmark} />
      </div>
    )
  }
  const usualShare = d.busiest_sessions ? d.usual_sessions / d.busiest_sessions : 0
  const day = localDay(d.busiest_day)
  return (
    <div className={`${cls} kw-dark`}>
      <Bars at={4} />
      <div className="kw-kick">{t('pages.wrapped.busy_kicker')}</div>
      <motion.div className="kw-num" {...pop}>{fmtNumber(d.busiest_sessions)}</motion.div>
      <motion.div className="kw-unit" {...rise}>{t('pages.wrapped.busy_unit', { count: d.busiest_sessions })}</motion.div>
      <motion.div className="kw-sub" {...rise}>{t('pages.wrapped.busy_body', { date: day ? fmtDateFields(day, { weekday: 'short', month: 'short', day: 'numeric' }) : '', usual: fmtNumber(d.usual_sessions) })}</motion.div>
      <div className="kw-days">
        {DAY_SHAPE.map((v, k) => (
          <span key={k} className={v < 0 ? 'kw-day kw-peak' : 'kw-day'} style={{ height: `${(v < 0 ? 1 : Math.min(0.9, usualShare * v)) * 100}%` }} />
        ))}
      </div>
      <Foot text={wordmark} />
    </div>
  )
}

export type StatId = 'hours' | 'solo' | 'model' | 'busy'
export const STAT_IDS: StatId[] = ['hours', 'solo', 'model', 'busy']

/** The square summary image; `on` picks which stats it carries. */
export function WrappedSummary({ d, on }: { d: WrappedData; on: Record<StatId, boolean> }) {
  const { t } = useTranslation()
  const day = localDay(d.busiest_day)
  return (
    <div className="kw-sq">
      <img className="kw-pose" src={pose2} alt="" style={{ width: 70, right: 150, top: -18, transform: 'rotate(10deg)' }} />
      <div className="kw-sq-top">
        <img className="kw-sq-logo" src={LOGO} alt="" />
        <span className="kw-sq-word">{t('pages.wrapped.wordmark')}</span>
        <span className="kw-sq-year">{d.year}</span>
      </div>
      <div className="kw-sq-title">{t('pages.wrapped.summary_title')}</div>
      <div className="kw-grid">
        {on.hours && <div className="kw-cell"><div className="kw-cell-k">{t('pages.wrapped.stat_hours')}</div><div className="kw-cell-v">{fmtNumber(Math.round(d.hours))}</div></div>}
        {on.solo && <div className="kw-cell"><div className="kw-cell-k">{t('pages.wrapped.stat_solo')}</div><div className="kw-cell-v">{fmtNumber(d.on_their_own)}</div></div>}
        {on.model && <div className="kw-cell kw-wide"><div className="kw-cell-k">{t('pages.wrapped.stat_model')}</div><div className="kw-cell-v kw-small">{modelLabel(d.models[0]?.model ?? '')}</div></div>}
        {on.busy && (
          <div className="kw-cell kw-wide">
            <div className="kw-cell-k">{t('pages.wrapped.stat_busy')}</div>
            <div className="kw-cell-v">{t('pages.wrapped.busy_value', { count: d.busiest_sessions, value: fmtNumber(d.busiest_sessions) })}</div>
            <div className="kw-cell-k">{day ? fmtDateFields(day, { month: 'short', day: 'numeric' }) : ''}</div>
          </div>
        )}
      </div>
      <div className="kw-sq-foot"><span>{t('pages.wrapped.summary_cta')}</span><span>{SHARE_REPO_URL.replace('https://', '')}</span></div>
    </div>
  )
}
