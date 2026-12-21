/**
 * Settings > Developer > Feature previews > Kiro Agent background jobs > Auto
 * background: whether a long command moves to the background on its own. Shown
 * only while that preview is on (`FeaturePreviewsSection.tsx` mounts it under
 * the preview's own switch), as kiro-cli's `/settings` "Auto background".
 *
 * Server-side: the switch PATCHes `agent.kas_auto_background` and reads back
 * through the shared `['kirocrewConfig']` query. The gateway reads the key at
 * each chat start and resume (`acp/kas_background_jobs.auto_background_on`) and
 * states it as `autoMoveToBackground`; a cron run or a sub-agent keeps it on.
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { api } from '../../api/client'
import ErrorNotice from '../../components/ErrorNotice'
import { Btn } from '../../components/ui'
import { SettingsToggle } from '../../components/settings'
import { i18nT } from '../../i18n/t'

export const KAS_AUTO_BACKGROUND_CONFIG_KEY = 'agent.kas_auto_background'

type KirocrewConfigShape = { agent?: { kas_auto_background?: unknown } }

export function KasAutoBackgroundRow() {
  const qc = useQueryClient()
  const cfgQ = useQuery<KirocrewConfigShape>({
    queryKey: ['kirocrewConfig'],
    queryFn: () => api.kirocrewConfig(),
  })
  const [saveFailed, setSaveFailed] = useState(false)
  const stored = cfgQ.data?.agent?.kas_auto_background
  const mut = useMutation({
    mutationFn: (on: boolean) => api.patchConfig(KAS_AUTO_BACKGROUND_CONFIG_KEY, on),
    onSuccess: () => {
      setSaveFailed(false)
      void qc.invalidateQueries({ queryKey: ['kirocrewConfig'] })
    },
    onError: () => setSaveFailed(true),
  })
  // On unless stored false, as the gateway reads it. Until the config read
  // answers, the switch shows off: a failed read must not look like a stored "on".
  const checked = cfgQ.isSuccess && stored !== false
  return (
    <div className="pl-4" data-testid="kas-auto-background">
      <SettingsToggle
        configKey="agent.kas_auto_background"
        label={i18nT('pages.developer.featurePreviewsTab.kas_auto_background')}
        hint={i18nT('pages.developer.featurePreviewsTab.kas_auto_background_desc')}
        checked={checked}
        onChange={on => mut.mutate(on)}
        disabled={!cfgQ.isSuccess || mut.isPending}
      />
      {/* askAgent: a toggle holds no draft, so the hand-off loses nothing. */}
      {cfgQ.isError && (
        <ErrorNotice
          message={i18nT('pages.developer.featurePreviewsTab.kas_auto_background_load_failed')}
          askAgent
          className="mt-2"
          testId="kas-auto-background-load-error"
          footer={
            <Btn onClick={() => { void cfgQ.refetch() }} disabled={cfgQ.isFetching} data-testid="kas-auto-background-retry">
              {i18nT('pages.settings.crewmatesSection.retry')}
            </Btn>
          }
        />
      )}
      {saveFailed && (
        <ErrorNotice
          message={i18nT('pages.developer.featurePreviewsTab.kas_auto_background_save_failed')}
          onDismiss={() => setSaveFailed(false)}
          askAgent
          className="mt-2"
          testId="kas-auto-background-save-error"
        />
      )}
    </div>
  )
}
