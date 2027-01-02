/**
 * Says why a switch under `dashboard.feature_previews` takes no click while the
 * edition is unknown: the config schema, which carries the LTS lock, could not be read.
 * Nothing once the edition is known. Retry reads it again. `askAgent` only where leaving
 * the page loses no unsaved draft.
 */
import { useQueryClient } from '@tanstack/react-query'
import { useConfigSchemaQuery } from '../../components/settingRef/useConfigSchema'
import ErrorNotice from '../../components/ErrorNotice'
import { Btn } from '../../components/ui'
import { reportForError } from '../../utils/errorReport'
import { useFeaturePreviewLockKnown } from '../../utils/editionLocks'
import { i18nT } from '../../i18n/t'

export function PreviewLockReadError({ askAgent = false }: { askAgent?: boolean }) {
  const known = useFeaturePreviewLockKnown()
  const { error } = useConfigSchemaQuery()
  const qc = useQueryClient()
  if (known || !error) return null
  return (
    <ErrorNotice
      read
      message={i18nT('pages.settings.devSwitchesSection.failed_to_load')}
      report={reportForError(error)}
      askAgent={askAgent}
      className="mb-2"
      testId="preview-lock-read-error"
      footer={
        <Btn onClick={() => { void qc.refetchQueries({ queryKey: ['config-schema'] }) }} data-testid="preview-lock-read-retry">
          {i18nT('pages.settings.devSwitchesSection.retry')}
        </Btn>
      }
    />
  )
}
