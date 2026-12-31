/**
 * The picture a decision card draws from its Bot's checked facts (`chart`, checked by the
 * gateway's `decision_card_chart`): rows of checks, what changes, values on a scale against a limit, or a
 * timeline. The Bot sends names, states, numbers and times; every colour and place is
 * worked out here. Nothing is told by colour alone: a passed and a failed check have their
 * own sign and word, and a clash is filled where a free slot is an outline.
 */
import { Fragment, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { CircleCheck, TriangleAlert } from 'lucide-react'
import type { CardChartData } from '../api/decisionCards'
import { Changes } from './CardFacts'
import { width } from './CardPageText'
import { LITTLE_ROOM, ROOM, groupValues, layTimeline, pillText, pillWidth, pillsMeet, roomyTicks, scaleAxis, scaleDigits, scaleNumber } from './chartLayout'

type Of<T extends CardChartData['type']> = Extract<CardChartData, { type: T }>
/** A frame under 250 px inside (a card in a narrow page) stacks its two columns. */
const FRAME = 'my-2 rounded-[10px] border border-border bg-card'
const LEGEND = 'flex flex-wrap gap-x-3.5 gap-y-1 mt-2 text-[12px] text-text'

const WORDS = typeof Intl.Segmenter === 'function' ? new Intl.Segmenter(undefined, { granularity: 'word' }) : null

/** A row's name, whole: it wraps where words end, also in a script that writes no spaces between them and in `a_job_id`. */
function Name({ children }: { children: string }) {
  const parts = (children.match(/[^_]+_*|_+/g) ?? []).flatMap((p): { segment: string; isWordLike?: boolean }[] => (WORDS ? [...WORDS.segment(p)] : [{ segment: p, isWordLike: true }]))
  return parts.map((p, i) => <Fragment key={i}>{p.isWordLike && parts[i - 1]?.isWordLike && <wbr />}{p.segment}</Fragment>)
}
const NAME = 'font-semibold break-keep wrap-break-word text-balance'

function Key({ mark, children }: { mark: string; children: ReactNode }) {
  return <span className="inline-flex items-center gap-1.5"><span className={`flex-none ${mark}`} />{children}</span>
}

function Checks({ rows }: Of<'checks'>) {
  const { t } = useTranslation()
  return (
    <ul className={"@container my-2 grid grid-cols-[auto_minmax(0,max-content)_minmax(0,1fr)]"}>
      {rows.map((r, i) => {
        const bad = r.state === 'bad'
        const Sign = bad ? TriangleAlert : CircleCheck
        return (
          <li key={i} data-check={r.state} className="col-span-3 grid grid-cols-subgrid items-start gap-x-2 py-[7px] border-t border-border">
            <Sign aria-hidden className={`w-[15px] h-[15px] mt-[2px] ${bad ? 'text-danger' : 'text-ok'}`} />
            <span className={`${NAME} text-text-strong max-w-[11em] @max-[250px]:col-span-2 @max-[250px]:max-w-none`}>
              <Name>{r.name}</Name>
              <span className="sr-only">{`: ${bad ? t('decisionCards.check_bad') : t('decisionCards.check_ok')}. `}</span>
            </span>
            <span className="text-text break-words @max-[250px]:col-start-2 @max-[250px]:col-span-2">{r.note}</span>
          </li>
        )
      })}
    </ul>
  )
}

function ScaleDrawing({ unit, limit, to, values, axis: { max, ticks }, digits, room, className }: Omit<Of<'scale'>, 'type'> & { axis: ReturnType<typeof scaleAxis>; digits: number; room: number; className: string }) {
  const x = (v: number) => (v / max) * 100
  const groups = groupValues(values, limit, max, room, digits)
  // Then the ones over the limit go on a row of their own.
  const two = pillsMeet(groups, max, room)
  return (
    <div aria-hidden className={className}>
      <div className="relative" style={{ height: two ? 56 : 34 }}>
        <div className="absolute inset-x-0 inset-y-[4px] rounded-[6px] bg-bg-hover overflow-hidden">
          <div className="absolute inset-y-0 left-0 bg-ok-subtle" style={{ width: `${x(to ?? limit)}%` }} />
        </div>
        <div className="absolute inset-y-0 w-[2px] -ml-px bg-text" style={{ left: `${x(limit)}%` }} />
        {to !== undefined && <div className="absolute inset-y-0 w-[2px] -ml-px bg-ok" style={{ left: `${x(to)}%` }} />}
        {groups.map(g => (
          <span
            key={g.from}
            className={`absolute h-[18px] min-w-[18px] px-1.5 rounded-full -translate-x-1/2 grid place-items-center text-[12px] leading-none font-semibold whitespace-nowrap shadow-[0_0_0_2px_var(--card)] ${g.over ? 'bg-danger text-danger-fg' : 'bg-text text-card'}`}
            style={{ top: two && g.over ? 30 : 8, left: `clamp(${pillWidth(g) / 2}px, ${x((g.from + g.to) / 2)}%, calc(100% - ${pillWidth(g) / 2}px))` }}
          >
            {pillText(g)}
          </span>
        ))}
      </div>
      <div className="relative h-[16px] mt-0.5 text-[12px] text-muted">
        {roomyTicks(ticks, unit ? (width(unit) + 1) * 7.5 : 0, room, digits).map((v, i, shown) => {
          const last = i === shown.length - 1
          return <span key={v} className={`absolute whitespace-nowrap ${last ? 'right-0' : i ? '-translate-x-1/2' : ''}`} style={last ? undefined : { left: `${x(v)}%` }}>{last && unit ? `${scaleNumber(v, digits)} ${unit}` : scaleNumber(v, digits)}</span>
        })}
      </div>
    </div>
  )
}

function Scale(chart: Of<'scale'>) {
  const { t } = useTranslation()
  const { unit, limit, to, values } = chart
  const others = to === undefined ? values : [...values, to]
  const axis = scaleAxis(Math.max(limit, ...others)), digits = scaleDigits(limit, others, axis.ticks)
  const amount = (v: number) => (unit ? `${scaleNumber(v, digits)} ${unit}` : scaleNumber(v, digits))
  const over = values.some(v => v > limit)
  const now = t('decisionCards.limit_now', { value: amount(limit) })
  const after = to === undefined ? null : t('decisionCards.limit_after', { value: amount(to) })
  return (
    <div className={`@container ${FRAME} px-3 pt-3 pb-2.5`}>
      <p className="sr-only">{values.map(v => (v > limit ? `${amount(v)} (${t('decisionCards.over_limit_now')})` : amount(v))).join(', ')}</p>
      <ScaleDrawing {...chart} axis={axis} digits={digits} room={ROOM} className="@max-[250px]:hidden" />
      <ScaleDrawing {...chart} axis={axis} digits={digits} room={LITTLE_ROOM} className="@min-[250px]:hidden" />
      <div className={LEGEND}>
        <Key mark="w-[2px] h-3 bg-text">{now}</Key>
        {after && <Key mark="w-[2px] h-3 bg-ok">{after}</Key>}
        {over && <Key mark="w-2 h-2 rounded-full bg-danger">{t('decisionCards.over_limit_now')}</Key>}
      </div>
    </div>
  )
}

function Timeline({ rows }: Of<'timeline'>) {
  const { t } = useTranslation()
  const { bars, ticks, notes } = layTimeline(rows)
  return (
    <div className={`@container ${FRAME} px-3 pt-3 pb-2.5`}>
      <p className="sr-only">{rows.map(r => `${r.name}: ${r.from}–${r.to}${r.move_to ? ` → ${r.move_to}` : ''}`).join('; ')}</p>
      <div aria-hidden className="grid grid-cols-[minmax(0,max-content)_minmax(0,1fr)] gap-x-3 text-[13px]">
        <span className="@max-[250px]:hidden" />
        <div className="@container relative h-[18px] text-[12px] text-muted @max-[250px]:col-span-2 @max-[250px]:ml-2.5">
          {/* Each on its line; the last one stops short of the frame. Five have no room beside long names or on a small phone: every other one goes. */}
          {ticks.map((k, i) => <span key={k.x} className={`absolute -translate-x-1/2 ${ticks.length > 4 && (ticks.length - i) % 2 === 0 ? '@max-[190px]:hidden' : ''}`} style={{ left: `min(${k.x}%, 100% - 10px)` }}>{k.label}</span>)}
        </div>
        {rows.map((r, i) => (
          <div key={i} className="contents">
            <span className={`${NAME} text-text leading-[16px] py-1.5 max-w-[8em] @max-[250px]:col-span-2 @max-[250px]:max-w-none`}><Name>{r.name}</Name></span>
            {/* As tall as its name, two lines or one, with the bar level with its middle. */}
            <div className="relative min-h-[28px] @max-[250px]:col-span-2 @max-[250px]:ml-2.5">
              {ticks.map(k => <span key={k.x} className="absolute inset-y-0 w-px bg-border" style={{ left: `min(${k.x}%, 100% - 1px)` }} />)}
              {bars.filter(b => b.row === i).map(b => (
                <span
                  key={String(b.move)}
                  data-bar={b.clash ? 'clash' : b.move ? 'free' : 'plain'}
                  className={`absolute top-1/2 -translate-y-1/2 h-4 rounded-[4px] min-w-[6px] ${b.move ? `border-2 bg-card ${b.clash ? 'border-danger' : 'border-ok'}` : b.clash ? 'bg-danger' : 'bg-muted'}`}
                  style={{ left: `${b.x}%`, width: `${b.w}%` }}
                />
              ))}
            </div>
          </div>
        ))}
      </div>
      {notes.length > 0 && (
        <div className={LEGEND}>
          {notes.map(n => (
            <Key key={`${n.kind}${n.at}${n.move}`} mark={`w-2.5 h-2.5 rounded-[3px] ${n.kind === 'free' ? 'border-2 border-ok' : n.move ? 'border-2 border-danger' : 'bg-danger'}`}>
              {n.kind === 'free' ? t('decisionCards.free_at', { time: n.at }) : t('decisionCards.clash_at', { time: n.at })}
            </Key>
          ))}
        </div>
      )}
    </div>
  )
}

export function CardChart({ chart }: { chart: CardChartData }) {
  if (chart.type === 'checks') return <Checks {...chart} />
  if (chart.type === 'changes') return <Changes rows={chart.rows} />
  return chart.type === 'scale' ? <Scale {...chart} /> : <Timeline {...chart} />
}
