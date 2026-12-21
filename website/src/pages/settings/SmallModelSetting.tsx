/**
 * Settings ▸ Chat ▸ Background: the shared small model (`agent.role_models.small_<harness>`).
 *
 * One pick per harness; the row edits the active harness's (`GET /api/small-model`
 * names its key). Auto shows what it resolves to now. A pick the harness cannot run
 * shows the model used instead, and a folded list names each feature that runs on the
 * small model with the model it resolves to now.
 */
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import ErrorNotice from '../../components/ErrorNotice'
import { SettingsSelect } from '../../components/settings'
import { api } from '../../api/client'
import type { SmallModelInfo } from '../../api/client/agents'
import { i18nT } from '../../i18n/t'
import type { ChatPanelConfigOpts } from './useChatPanelModels'
import type { useOptimisticConfigPaths } from './useOptimisticConfigPaths'

export const SMALL_MODEL_QUERY_KEY = ['small-model'] as const

type Overlay = ReturnType<typeof useOptimisticConfigPaths>

const FEATURE_LABEL_KEYS: Record<string, string> = {
  wake_judge: 'pages.settings.chatPanel.small_model_feature_wake_judge',
  dashboard_card: 'pages.settings.chatPanel.small_model_feature_dashboard_card',
  claude_code_background: 'pages.settings.chatPanel.small_model_feature_claude_code_background',
}

function modelText(model: string): string {
  return model || i18nT('pages.settings.chatPanel.small_model_backend_default')
}

export function SmallModelSetting({ modelNames, overlay, optimisticConfigOpts, disabled }: {
  /** The active harness's selectable model ids (the picker's own list). */
  modelNames: string[]
  overlay: Overlay
  optimisticConfigOpts: ChatPanelConfigOpts
  disabled: boolean
}) {
  const qc = useQueryClient()
  const infoQ = useQuery<SmallModelInfo>({ queryKey: SMALL_MODEL_QUERY_KEY, queryFn: () => api.smallModel() })
  const info = infoQ.data
  const key = info?.config_key ?? ''
  const saved = info?.pick || 'auto'
  const shown = key ? overlay.shown(key, saved) : saved
  const opts = ['auto', ...modelNames.filter(m => m !== 'auto')]
  for (const kept of [saved, shown]) {
    if (!opts.includes(kept)) opts.splice(1, 0, kept)
  }
  const resolvedAuto = info && !info.pick ? info.model : ''
  const labels = opts.map(m => {
    if (m !== 'auto') return m
    return resolvedAuto && resolvedAuto !== 'auto'
      ? i18nT('pages.settings.chatPanel.small_model_auto', { model: resolvedAuto })
      : i18nT('pages.settings.chatPanel.small_model_auto_default')
  })
  const saveOpts = optimisticConfigOpts(key, () => i18nT('pages.settings.chatPanel.failed_to_save_role_model'))
  const mut = useMutation({
    ...saveOpts,
    onSuccess: (data: unknown, v: string, token: number) => {
      qc.invalidateQueries({ queryKey: SMALL_MODEL_QUERY_KEY })
      return saveOpts.onSuccess(data, v, token)
    },
  })
  const features = info?.features ?? []
  return (
    <>
      <SettingsSelect
        label={i18nT('pages.settings.chatPanel.small_model')}
        hint={i18nT('pages.settings.chatPanel.small_model_hint')}
        value={shown}
        options={opts}
        optionLabels={labels}
        onChange={v => mut.mutate(v)}
        disabled={disabled || !key || infoQ.isError}
        configKey={key || undefined}
      />
      {infoQ.isError && (
        <ErrorNotice
          title={i18nT('pages.settings.chatPanel.small_model')}
          message={infoQ.error?.message || i18nT('pages.settings.chatPanel.failed_to_load_config')}
          actions={
            <button type="button" onClick={() => { void infoQ.refetch() }} disabled={infoQ.isFetching}>
              {i18nT('pages.settings.chatPanel.retry')}
            </button>
          }
        />
      )}
      {info?.fell_back_from && (
        <div className="text-[12px] text-warn-text px-4 pb-2" data-testid="small-model-fallback">
          {i18nT('pages.settings.chatPanel.small_model_fallback', {
            pick: info.fell_back_from,
            model: modelText(info.model),
          })}
        </div>
      )}
      {features.length > 0 && (
        <details className="px-4 pb-3" data-testid="small-model-features">
          <summary className="cursor-pointer text-[12px] text-muted">
            {i18nT('pages.settings.chatPanel.small_model_features')}
          </summary>
          <ul className="mt-1.5 flex flex-col gap-1 text-[12px]">
            {features.map(f => (
              <li key={f.purpose} className="flex justify-between gap-4" data-testid={`small-model-feature-${f.purpose}`}>
                <span className="text-text">
                  {FEATURE_LABEL_KEYS[f.purpose] ? i18nT(FEATURE_LABEL_KEYS[f.purpose]) : f.purpose}
                </span>
                <span className="text-muted font-mono">
                  {f.source.includes('.')
                    ? i18nT('pages.settings.chatPanel.small_model_own_setting', { model: modelText(f.model) })
                    : modelText(f.model)}
                </span>
              </li>
            ))}
          </ul>
        </details>
      )}
    </>
  )
}
