/**
 * "Documents for this bot: 3 sources" under a bot's memory page header. It
 * counts the Knowledge sources the owner gave this bot alone, and opens the
 * Knowledge page with this bot picked, where more can be added.
 */
import { useQuery } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { BookOpen } from 'lucide-react'
import { knowledgeApi } from '../../knowledge/api'
import type { Source } from '../../knowledge/types'
import { AUDIENCE_PARAM } from '../../knowledge/audience'
import { fmtNumber } from '../../../i18n/format'
import { Btn } from '../../../components/ui'
import ErrorNotice from '../../../components/ErrorNotice'
import { errMessage } from '../../../utils/thunkError'

export function knowledgeForBotPath(bot: string): string {
  return `/capabilities?tab=knowledge&${AUDIENCE_PARAM}=${encodeURIComponent(bot)}`
}

export function KnowledgeDocsLine({ bot, onOpen }: { bot: string; onOpen: (path: string) => void }) {
  const { t } = useTranslation()
  // Same key and read as the Knowledge page's sources list, so one request serves both.
  const { data, isError, error } = useQuery({ queryKey: ['knowledge-sources'], queryFn: () => knowledgeApi<Source[]>('/sources'), retry: false })
  // A failed read is not "no sources", and a failed refresh is not the current count:
  // either way say so. A list read before stays shown under the notice.
  const failed = isError
    ? <ErrorNotice askAgent testId="memory-knowledge-docs-error"
        title={t('memoryPage.knowledge_docs_failed')} message={errMessage(error)} />
    : null
  if (!Array.isArray(data)) return failed
  const count = data.filter(s => s.audience && s.audience_bot === bot).length
  return <>
    {failed}
    <p className="flex items-center gap-1.5 text-[12px] text-muted" data-testid="memory-knowledge-docs-line">
      <BookOpen size={12} aria-hidden="true" />
      <Btn type="button" className="min-h-0 px-1.5 py-0.5 text-[12px]" onClick={() => onOpen(knowledgeForBotPath(bot))}>
        {t('memoryPage.knowledge_docs', { formatted: fmtNumber(count) })}
      </Btn>
    </p>
  </>
}
