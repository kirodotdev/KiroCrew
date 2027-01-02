/**
 * Settings > Chat > Transcript: the **Link peeks** and **Reply threads on bot chat
 * messages** rows -- `dashboard.feature_previews.link_peeks` and `dashboard.crewmate_threads`, both
 * on by default.
 *
 * Rows of that page's Messages card (`ChatPanel.tsx`). Server-side: each switch
 * PATCHes its key and the shared `['kirocrewConfig']` query is read again, so the
 * readers (`markdown/filePeek.tsx`, `useCrewmateThreadsFlag`) move on the next
 * render without a reload. A failed read is said by the panel's own config notice.
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { api } from '../../api/client'
import { saveFailureText } from '../../api/apiError'
import ErrorNotice from '../../components/ErrorNotice'
import { SettingsToggle } from '../../components/settings'
import { CREWMATE_THREADS_CONFIG_KEY } from '../../hooks/useCrewmateThreadsFlag'
import { LOCKED_FEATURE_PREVIEWS, useControlLocked, useFeaturePreviewLockKnown } from '../../utils/editionLocks'
import { PREVIEW_LINK_PEEKS, previewFlagConfigPath } from '../../utils/previewFlags'
import { i18nT } from '../../i18n/t'
import { PreviewLockReadError } from './PreviewLockReadError'

type KirocrewConfigShape = { dashboard?: { feature_previews?: { link_peeks?: boolean }; crewmate_threads?: boolean } }

export function ChatMessageFeatureRows() {
  const editionKnown = useFeaturePreviewLockKnown()
  const locked = useControlLocked(LOCKED_FEATURE_PREVIEWS)
  const qc = useQueryClient()
  const cfgQ = useQuery<KirocrewConfigShape>({
    queryKey: ['kirocrewConfig'],
    queryFn: () => api.kirocrewConfig(),
  })
  const [saveError, setSaveError] = useState('')
  const mut = useMutation({
    mutationFn: ({ key, on }: { key: string; on: boolean }) => api.patchConfig(key, on),
    onSuccess: () => {
      setSaveError('')
      void qc.invalidateQueries({ queryKey: ['kirocrewConfig'] })
    },
    onError: (err: unknown) => setSaveError(saveFailureText(err, i18nT('pages.settings.chatPanel.failed_to_save_dashboard_config'))),
  })
  const disabled = !cfgQ.isSuccess || mut.isPending

  return (
    <>
      {/* No hand-off here either, for ChatPanel's drafts (see the save error below). */}
      <PreviewLockReadError />
      <SettingsToggle
        label={i18nT('pages.settings.chatPanel.link_peeks')}
        checked={cfgQ.data?.dashboard?.feature_previews?.link_peeks === true}
        onChange={on => mut.mutate({ key: previewFlagConfigPath(PREVIEW_LINK_PEEKS), on })}
        description={locked ? i18nT('pages.settings.devSwitchesSection.lts_unavailable') : undefined}
        disabled={disabled || !editionKnown || locked}
        // A literal: the settings registry reads only literal props.
        configKey="dashboard.feature_previews.link_peeks"
      />
      <SettingsToggle
        label={i18nT('pages.settings.crewmatesSection.reply_threads')}
        description={i18nT('pages.settings.crewmatesSection.reply_threads_desc')}
        checked={cfgQ.data?.dashboard?.crewmate_threads === true}
        onChange={on => mut.mutate({ key: CREWMATE_THREADS_CONFIG_KEY, on })}
        disabled={disabled}
        configKey="dashboard.crewmate_threads"
      />
      {/* No hand-off: these rows sit in ChatPanel, whose `localRoleOther` /
          `localBudget` / `localKeepChars` drafts the navigation would unmount. */}
      {saveError && (
        <ErrorNotice message={saveError} onDismiss={() => setSaveError('')} testId="chat-message-feature-save-error" />
      )}
    </>
  )
}
