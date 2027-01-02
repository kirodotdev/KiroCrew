/**
 * Settings → Security → Third-party apps → App access: the two switches over what
 * an app may use of what the owner approved on its page (`dashboard.feature_previews.app_browser_sdk`
 * and `dashboard.feature_previews.installed_app_crew_api`). Both are on unless stored `false`, and the gateway
 * reports them off in an LTS build and on a config it cannot read.
 */
import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../../api/client'
import { SettingsCard, SettingsToggle } from '../../components/settings'
import ErrorNotice from '../../components/ErrorNotice'
import { PREVIEW_APP_BROWSER_SDK, PREVIEW_INSTALLED_APP_CREW_API, previewFlagConfigPath } from '../../utils/previewFlags'
import { i18nT } from '../../i18n/t'
import { LOCKED_FEATURE_PREVIEWS, useControlLocked, useFeaturePreviewLockKnown } from '../../utils/editionLocks'
import { PreviewLockReadError } from './PreviewLockReadError'
import { setConfigPathValue, useOptimisticConfigPaths } from './useOptimisticConfigPaths'

const APP_BROWSER_ACCESS_PATH = previewFlagConfigPath(PREVIEW_APP_BROWSER_SDK)
const APP_CREW_API_PATH = previewFlagConfigPath(PREVIEW_INSTALLED_APP_CREW_API)

type ConfigWithAppSwitches = { dashboard?: { feature_previews?: Record<string, boolean> } }

export function AppAccessCard() {
  const qc = useQueryClient()
  const overlay = useOptimisticConfigPaths(qc)
  const [failed, setFailed] = useState<string | null>(null)
  // An LTS build holds both off and refuses a save (`edition_locks.CONFIG_PATH_LOCKS`).
  // They take no click until the edition is known.
  const editionKnown = useFeaturePreviewLockKnown()
  const locked = useControlLocked(LOCKED_FEATURE_PREVIEWS)
  const lockedText = locked ? i18nT('pages.settings.devSwitchesSection.lts_unavailable') : undefined
  const configQ = useQuery<ConfigWithAppSwitches>({
    queryKey: ['kirocrewConfig'],
    queryFn: () => api.kirocrewConfig(),
  })
  const save = useMutation(
    overlay.mutationOpts<{ path: string; on: boolean }>({
      queryKey: ['kirocrewConfig'],
      mutationFn: ({ path, on }) => api.patchConfig(path, on),
      path: ({ path }) => path,
      displayValue: ({ on }) => on,
      applyToCache: (cached, { path, on }) => setConfigPathValue(cached as ConfigWithAppSwitches, path, on),
      onFailure: (_err, { path }) => setFailed(path),
      onSupersede: path => setFailed(prev => (prev === path ? null : prev)),
    }),
  )
  // Off until the read answers: a failed read must not look like a stored "on".
  const previews = configQ.data?.dashboard?.feature_previews
  const browser = overlay.shown<boolean>(APP_BROWSER_ACCESS_PATH, previews?.app_browser_sdk === true)
  const crewApi = overlay.shown<boolean>(APP_CREW_API_PATH, previews?.installed_app_crew_api === true)

  return (
    <div data-testid="app-access">
      <PreviewLockReadError askAgent />
      <ErrorNotice
        variant="inline"
        askAgent
        className="mb-2"
        message={failed
          ? i18nT('pages.settings.securityPanel.appAccess.save_failed')
          : configQ.isError ? i18nT('pages.settings.securityPanel.appAccess.load_failed') : ''}
        testId="app-access-error"
      />
      <SettingsCard>
        <SettingsToggle
          label={i18nT('pages.settings.securityPanel.appAccess.browser_access')}
          description={lockedText ?? i18nT('pages.settings.securityPanel.appAccess.browser_access_desc')}
          checked={browser}
          onChange={on => save.mutate({ path: APP_BROWSER_ACCESS_PATH, on })}
          disabled={locked || !editionKnown || !configQ.isSuccess}
          configKey="dashboard.feature_previews.app_browser_sdk"
        />
        <SettingsToggle
          label={i18nT('pages.settings.securityPanel.appAccess.crew_api')}
          description={lockedText ?? i18nT('pages.settings.securityPanel.appAccess.crew_api_desc')}
          checked={crewApi}
          onChange={on => save.mutate({ path: APP_CREW_API_PATH, on })}
          disabled={locked || !editionKnown || !configQ.isSuccess}
          configKey="dashboard.feature_previews.installed_app_crew_api"
        />
      </SettingsCard>
    </div>
  )
}
