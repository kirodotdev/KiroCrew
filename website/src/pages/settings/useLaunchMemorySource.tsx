import { useEffect, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { api } from '../../api/client'
import { Btn, Card } from '../../components/ui'
import { fmtRelative } from '../../i18n/format'

/** Discovery only. A launch names a source; this gateway is never the destination. */
export function useLaunchMemorySource(available: boolean) {
  const { t } = useTranslation()
  // null = not requested; an empty string is an explicit fresh start.
  const [choice, setChoice] = useState<string | null>(null)
  useEffect(() => { if (!available) setChoice(null) }, [available])
  const browsing = available && choice !== null
  const sources = useQuery({
    queryKey: ['cloud', 'launch-memory-sources'],
    queryFn: () => api.memoryCloudRestoreInstances({ forLaunch: true }),
    enabled: browsing,
    subscribed: browsing,
    gcTime: 0,
    // Keep the picked list stable while editing; look up the account anew next visit.
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
    retry: false,
  })
  const instances = sources.isSuccess ? sources.data.instances : []
  const selected = available && choice && instances.some(source => source.id === choice) ? choice : ''
  const picker = available && (
    <Card>
      {choice === null ? (
        <Btn type="button" onClick={() => setChoice('')}>{t('pages.settings.remoteCrewPanel.memory_snapshot_choose')}</Btn>
      ) : sources.isPending ? (
        <p role="status">{t('components.onboardingFlow.load_memory_looking')}</p>
      ) : instances.length ? (
        <label className="flex flex-col gap-1 text-sm">
          {t('pages.settings.remoteCrewPanel.memory_snapshot_source')}
          <select className="bg-bg-elevated border border-border rounded-md px-3 py-2" value={selected} onChange={e => setChoice(e.target.value)}>
            <option value="">{t('pages.settings.remoteCrewPanel.memory_snapshot_none')}</option>
            {instances.map(source => (
              <option key={source.id} value={source.id}>
                {source.name || source.id}{source.synced_at ? ` · ${t('components.onboardingFlow.load_memory_last_synced', { when: fmtRelative(source.synced_at * 1000) })}` : ''}
              </option>
            ))}
          </select>
        </label>
      ) : (
        <div role="status">
          {sources.data?.reason === 'no_instances' && !sources.isError
            ? t('components.onboardingFlow.load_memory_reason_no_instances')
            : t('pages.settings.remoteCrewPanel.memory_snapshot_unavailable')}
          <Btn type="button" onClick={() => void sources.refetch()}>{t('components.onboardingFlow.load_memory_retry')}</Btn>
        </div>
      )}
    </Card>
  )
  return { picker, launchFields: selected ? { memory_source_instance_id: selected } : {} }
}
