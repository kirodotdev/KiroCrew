import type { WatchTestResult } from '../../api/client/watches'
import ErrorNotice from '../../components/ErrorNotice'
import { fmtNumber } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { failureText } from './watchText'

/** What a test found: how much is there, how much of it is new, and the first items. */
export function WatchTestOutcome({ result, error, askAgent = false }: {
  result: WatchTestResult | undefined
  error: string | null
  /** Off in the dialog: the hand-off leaves it, and what was typed so far would be lost. */
  askAgent?: boolean
}) {
  const why = error ?? (result && !result.ok ? result.error : null)
  if (why) {
    const title = !error && result && !result.ok && result.code !== 'unavailable'
      ? failureText(result.code)
      : i18nT('pages.settings.watchesSection.test_failed')
    return <ErrorNotice askAgent={askAgent} variant="inline" title={title} message={why} />
  }
  if (!result?.ok) return null
  return (
    <div className="flex flex-col gap-1 text-[12px] text-muted" role="status" data-testid="watch-test-result">
      <div className="flex flex-wrap gap-x-3 text-text">
        <span>{i18nT('pages.settings.watchesSection.already_there', { total: fmtNumber(result.count - result.new) })}</span>
        <span>{i18nT('pages.settings.watchesSection.new_items', { total: fmtNumber(result.new) })}</span>
      </div>
      {result.partial && <div>{i18nT('pages.settings.watchesSection.partial')}</div>}
      {result.items.map(item => (
        <div key={item.id} className="truncate" title={item.title}>{item.title}</div>
      ))}
    </div>
  )
}
