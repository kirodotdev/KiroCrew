import { useTranslation } from 'react-i18next'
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
 *  rounded corners for the exported PNG. */
export function WrappedCard({ i, d, anim = false, flat = false }: { i: number; d: WrappedData; anim?: boolean; flat?: boolean }) {
  const { t } = useTranslation()
  const cls = `kw-slide${anim ? ' kw-anim' : ''}${flat ? ' kw-flat' : ''}`
  const wordmark = t('pages.wrapped.wordmark')
  if (i === 0) return (
    <div className={`${cls} kw-purple`}>
      <Bars at={0} />
      <div className="kw-kick">{wordmark}</div>
      <div className="kw-num kw-year">{d.year}</div>
      <div className="kw-sub">{t('pages.wrapped.intro_body')}</div>
      <img className="kw-pose" src={pose1} alt="" style={{ width: 200, right: -20, bottom: 70, transform: 'rotate(-6deg)' }} />
      <Foot text={wordmark} />
    </div>
  )
  if (i === 1) {
    const max = Math.max(1, ...d.weekly_hours)
    const hours = Math.round(d.hours)
    return (
      <div className={`${cls} kw-dark`}>
        <Bars at={1} />
        <div className="kw-kick">{t('pages.wrapped.hours_kicker')}</div>
        <div className="kw-num">{fmtNumber(hours)}</div>
        <div className="kw-unit">{t('pages.wrapped.hours_unit', { count: hours })}</div>
        <div className="kw-sub">{t('pages.wrapped.hours_body', { count: Math.round(d.hours / 24), days: fmtNumber(Math.round(d.hours / 24)), credits: fmtNumber(d.credits) })}</div>
        <div className="kw-weeks">
          {d.weekly_hours.slice(0, 52).map((h, w) => <span key={w} className="kw-week" style={{ opacity: h ? 0.25 + 0.75 * (h / max) : 0.08 }} />)}
        </div>
        <Foot text={t('pages.wrapped.weeks_caption')} />
      </div>
    )
  }
  if (i === 2) return (
    <div className={`${cls} kw-yellow`}>
      <Bars at={2} />
      <div className="kw-kick">{t('pages.wrapped.solo_kicker')}</div>
      <div className="kw-num">{fmtNumber(d.on_their_own)}</div>
      <div className="kw-unit">{t('pages.wrapped.solo_unit', { count: d.on_their_own })}</div>
      <div className="kw-sub">{t('pages.wrapped.solo_body', { percent: fmtPercent(d.on_their_own_share) })}</div>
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
        <div><span className="kw-chip">{top ? modelLabel(top.model) : t('pages.wrapped.model_none')}</span></div>
        <div className="kw-sub">{t('pages.wrapped.model_body', { percent: fmtPercent(top?.share ?? 0) })}</div>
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
      <div className="kw-num">{fmtNumber(d.busiest_sessions)}</div>
      <div className="kw-unit">{t('pages.wrapped.busy_unit', { count: d.busiest_sessions })}</div>
      <div className="kw-sub">{t('pages.wrapped.busy_body', { date: day ? fmtDateFields(day, { weekday: 'short', month: 'short', day: 'numeric' }) : '', usual: fmtNumber(d.usual_sessions) })}</div>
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
