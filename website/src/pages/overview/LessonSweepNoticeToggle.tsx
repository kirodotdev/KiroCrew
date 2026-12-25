import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../../api/client'
import { saveFailureText } from '../../api/apiError'
import ErrorNotice from '../../components/ErrorNotice'
import { SettingsToggle } from '../../components/settings'
import { Btn } from '../../components/ui'
import { i18nT } from '../../i18n/t'

/** The config field this switch writes (`MemoryConfig.show_lesson_sweep_notice`). */
export const LESSON_SWEEP_NOTICE_KEY = 'memory.show_lesson_sweep_notice'

/**
 * Whether the chat that saved a lesson shows a line when that lesson made the
 * agent remove an older one that contradicts it. Off unless the stored value is
 * exactly `true`, the same reading the gateway makes. The agent is told about the
 * removal either way. Saved through the ordinary config PATCH, like the other
 * Settings rows; the row waits for the first read.
 */
export default function LessonSweepNoticeToggle() {
  const qc = useQueryClient()
  const cfgQ = useQuery<{ memory?: { show_lesson_sweep_notice?: unknown } }>({
    queryKey: ['kirocrewConfig'],
    queryFn: () => api.kirocrewConfig(),
  })
  const save = useMutation({
    mutationFn: (value: boolean) => api.patchConfig(LESSON_SWEEP_NOTICE_KEY, value),
    onSettled: () => qc.invalidateQueries({ queryKey: ['kirocrewConfig'] }),
  })
  if (cfgQ.isPending) return null
  const checked = cfgQ.data?.memory?.show_lesson_sweep_notice === true
  return (
    <div className="basis-full mt-2">
      <SettingsToggle
        // A literal: the settings registry reads only literal props.
        configKey="memory.show_lesson_sweep_notice"
        label={i18nT('pages.overview.memoryTab.lesson_sweep_notice_label')}
        hint={i18nT('pages.overview.memoryTab.lesson_sweep_notice_hint')}
        checked={checked}
        onChange={value => save.mutate(value)}
        disabled={!cfgQ.isSuccess}
        busy={save.isPending}
      />
      {/* No hand-off on either notice: the Memory settings card around this switch may hold unsaved idle-hours and retention edits. */}
      <ErrorNotice
        title={i18nT('pages.overview.memoryTab.settings_load_failed')}
        message={cfgQ.isError ? (cfgQ.error instanceof Error ? cfgQ.error.message : String(cfgQ.error)) : null}
        askAgent={false}
        footer={<Btn type="button" onClick={() => void cfgQ.refetch()}>{i18nT('pages.developer.agentBackendTab.retry')}</Btn>}
      />
      <ErrorNotice
        title={i18nT('pages.overview.memoryTab.settings_save_failed')}
        message={save.error ? saveFailureText(save.error, save.error instanceof Error ? save.error.message : String(save.error)) : null}
        onDismiss={() => save.reset()}
        askAgent={false}
      />
    </div>
  )
}
