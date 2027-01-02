/**
 * Names the global memory folder's files that are not valid UTF-8, under the
 * memory page header. Every markdown reader skips such a file and only the
 * gateway log says so, so this is where the user learns which file to fix.
 * The names come from the store stats the page already reads (same query key,
 * so one request): `undecodable_files`, relative to the memory folder, and
 * `undecodable_files_more`, how many more the capped list leaves out. The fix is
 * the same once memory has migrated: each session start still reads the files,
 * so the next session reads the re-saved file. It never suggests the manual
 * migration, which re-imports every legacy file and would bring back forgotten
 * episodes.
 */
import { useTranslation } from 'react-i18next'
import ErrorNotice from '../../../components/ErrorNotice'
import { fmtNumber } from '../../../i18n/format'
import { useVectorStats } from '../useVectorMemoryState'

export function MemoryUndecodableNotice({ gate }: {
  /** The page's leave guard: the hand-off asks before it drops a draft below. */
  gate: (proceed: () => void) => void
}) {
  const { t } = useTranslation()
  const stats = useVectorStats().data
  const files = stats?.undecodable_files ?? []
  const more = stats?.undecodable_files_more ?? 0
  const listed = more > 0 ? [...files, t('memoryPage.undecodable_files_more', { more: fmtNumber(more) })] : files
  return (
    <ErrorNotice
      impact="partial"
      testId="memory-undecodable-files"
      title={t('memoryPage.undecodable_files_title')}
      message={files.length > 0 ? t('memoryPage.undecodable_files_fix', { files: listed.join(', ') }) : null}
      askAgent
      gate={gate}
    />
  )
}
