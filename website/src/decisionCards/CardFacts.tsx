/**
 * The two facts a decision card draws in words: one reading before and after (`big`), and what
 * is set now and what it becomes (`changes`). The gateway checked both (`decision_card_chart`).
 */
import { useTranslation } from 'react-i18next'
import { ArrowRight } from 'lucide-react'
import type { BigReading as Reading, SettingChange } from '../api/decisionCards'

export function BigReading({ name, now, to }: Reading) {
  const { t } = useTranslation()
  return (
    <div data-testid="decision-card-big" className="my-2">
      <p className="text-[12px] text-muted break-words">{name}</p>
      <p className="mt-0.5 flex flex-wrap items-center gap-x-2 text-[22px] leading-[1.25] font-bold tracking-[-0.01em] text-text-strong [&>span]:min-w-0 [&>span]:break-words">
        <span><span className="sr-only">{`${t('decisionCards.change_before')}: `}</span>{now}</span>
        <ArrowRight aria-hidden className="flex-none w-5 h-5 text-ok" strokeWidth={2.5} />
        <span><span className="sr-only">{`${t('decisionCards.change_after')}: `}</span>{to}</span>
      </p>
    </div>
  )
}

export function Changes({ rows }: { rows: SettingChange[] }) {
  const { t } = useTranslation()
  const head = 'pb-1.5 text-left text-[12px] font-normal text-muted whitespace-nowrap'
  // `table-fixed`: a name with no space in it breaks inside its column and never widens the card.
  const cell = 'py-[7px] pr-3 last:pr-0 text-left align-top break-words'
  return (
    <table data-testid="decision-card-changes" className="my-2 w-full table-fixed border-collapse text-[13px]">
      <thead>
        <tr>
          <td aria-hidden />
          <th scope="col" className={`${head} pr-3`}>{t('decisionCards.change_before')}</th>
          <th scope="col" className={head}>{t('decisionCards.change_after')}</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((r, i) => (
          <tr key={i} className="border-t border-border">
            <th scope="row" className={`${cell} font-normal text-text`}>{r.name}</th>
            <td className={`${cell} text-muted`}>{r.now}</td>
            <td className={`${cell} font-semibold text-text-strong`}>{r.to}</td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}
