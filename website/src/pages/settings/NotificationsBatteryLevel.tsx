/**
 * Settings > Notifications > Sources > Host battery: the select that writes
 * `power.low_battery_pct`, the charge at or below which the gateway sends its one
 * note while the host runs on battery. Never (0) is the default. Its visible label
 * is its accessible name: without it, a bare "Never" next to the row's channel
 * switch reads as the opposite of that switch. It writes through the same config
 * PATCH and optimistic overlay as the App sessions rows.
 */
import { useId, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../../api/client'
import { saveFailureText } from '../../api/apiError'
import ErrorNotice from '../../components/ErrorNotice'
import { Select, SelectTrigger, SelectValue, SelectContent, SelectItem } from '../../components/ui/select'
import { i18nT } from '../../i18n/t'
import { fmtPercent } from '../../i18n/format'
import { setConfigPathValue, useOptimisticConfigPaths } from './useOptimisticConfigPaths'

const PATH = 'power.low_battery_pct'
/** The levels the select offers; 0 is Never. */
const LEVELS = [0, 10, 20, 30]

/** The stored level as the gateway reads it (`normalize_low_battery_pct`): 1-99, else 0 (Never). */
function storedLevel(config: unknown): number {
  const value = (config as { power?: { low_battery_pct?: unknown } } | null | undefined)?.power?.low_battery_pct
  return typeof value === 'number' && Number.isInteger(value) && value >= 1 && value <= 99 ? value : 0
}

export function BatteryLevelSelect() {
  const qc = useQueryClient()
  const labelId = useId()
  const overlay = useOptimisticConfigPaths(qc)
  const [failure, setFailure] = useState('')
  const configQ = useQuery({ queryKey: ['kirocrewConfig'], queryFn: () => api.kirocrewConfig() })
  const mut = useMutation({
    ...overlay.mutationOpts<number>({
      queryKey: ['kirocrewConfig'],
      mutationFn: (value: number) => api.patchConfig(PATH, value),
      path: () => PATH,
      displayValue: value => value,
      applyToCache: (cached, value) => setConfigPathValue(cached, PATH, value),
      onFailure: (err: unknown) => setFailure(saveFailureText(err, i18nT('pages.settings.notificationsPanel.battery_level_failed'))),
      onSupersede: () => setFailure(''),
    }),
    // One save at a time, so two quick picks reach the server in pick order.
    scope: { id: PATH },
  })
  const level = overlay.shown(PATH, storedLevel(configQ.data))
  const loadFailed = configQ.isError ? i18nT('pages.settings.notificationsPanel.battery_level_load_failed') : ''
  // A level set from the CLI is listed too, so the select shows what is stored.
  const levels = LEVELS.includes(level) ? LEVELS : [...LEVELS, level].sort((a, b) => a - b)
  return (
    <>
      <div className="shrink-0 w-full sm:w-auto flex items-center gap-2">
        <span id={labelId} className="shrink-0 text-[12px] text-muted">{i18nT('pages.settings.notificationsPanel.battery_level_label')}</span>
        <div className="flex-1 min-w-0 sm:flex-none sm:w-32">
          <Select
            value={configQ.isSuccess ? String(level) : ''}
            onValueChange={v => mut.mutate(Number(v))}
            disabled={!configQ.isSuccess}
          >
            <SelectTrigger aria-labelledby={labelId}>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {levels.map(n => (
                <SelectItem key={n} value={String(n)}>
                  {n === 0 ? i18nT('pages.settings.notificationsPanel.battery_level_off') : fmtPercent(n / 100)}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
      </div>
      {/* askAgent on: the Sources pane holds no draft, and a refused level rolls back. */}
      <ErrorNotice variant="inline" className="basis-full order-last" message={failure || loadFailed} testId="battery-level-error" askAgent />
    </>
  )
}
