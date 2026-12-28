import { useEffect, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { api } from '../../api/client'
import ErrorNotice from '../../components/ErrorNotice'
import SimpleSelect from '../../components/SimpleSelect'
import { Btn, Card } from '../../components/ui'
import { fmtRelative } from '../../i18n/format'

/**
 * What the picker shows for each source. Two homes on one machine register
 * under the same host name and can sync within the same minute, so a name that
 * another source shares is followed by the start of its instance id, and by
 * the whole id when two starts are the same too.
 */
export function sourceLabels(instances: readonly { id: string; name?: string }[]): string[] {
  const named = instances.map(source => source.name || source.id)
  const short = instances.map((source, i) => `${named[i]} (${source.id.slice(0, 8)})`)
  const shared = (labels: string[], label: string) => labels.filter(other => other === label).length > 1
  return instances.map((source, i) => {
    if (!shared(named, named[i])) return named[i]
    return shared(short, short[i]) ? `${named[i]} (${source.id})` : short[i]
  })
}

/** Discovery only. A launch names a source; this gateway is never the destination. */
export function useLaunchMemorySource(available: boolean) {
  const { t } = useTranslation()
  // null = not requested; an empty string is an explicit fresh start.
  const [choice, setChoice] = useState<string | null>(null)
  useEffect(() => { if (!available) setChoice(null) }, [available])
  const browsing = available && choice !== null
  const sources = useQuery({
    queryKey: ['cloud', 'launch-memory-sources'],
    queryFn: () => api.memoryCloudRestoreInstances(),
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
      ) : sources.isError || ['cloud_unavailable', 'unavailable'].includes(sources.data?.reason ?? '') ? (
        <ErrorNotice
          message={t('pages.settings.remoteCrewPanel.memory_snapshot_unavailable')}
          actions={<Btn type="button" onClick={() => void sources.refetch()}>{t('components.onboardingFlow.load_memory_retry')}</Btn>}
        />
      ) : sources.data?.reason === 'sync_off' ? (
        // This Crew's own setting is off (the default): it asks the account nothing,
        // so there is nothing to retry until the owner turns it on.
        <p role="status">{t('pages.settings.remoteCrewPanel.memory_snapshot_sync_off')}</p>
      ) : sources.data?.reason === 'sync_forbidden' ? (
        // The security policy forbids account memory: asking again gets the same answer.
        <p role="status">{t('privacyDisclosure.governanceOverrideNote')}</p>
      ) : instances.length ? (
        <div className="flex flex-col gap-1 text-sm">
          {t('pages.settings.remoteCrewPanel.memory_snapshot_source')}
          <SimpleSelect
            aria-label={t('pages.settings.remoteCrewPanel.memory_snapshot_source')}
            options={instances.map(source => source.id)}
            optionLabels={sourceLabels(instances)}
            optionNotes={instances.map(source => source.synced_at
              ? t('components.onboardingFlow.load_memory_last_synced', { when: fmtRelative(source.synced_at * 1000) })
              : undefined)}
            clearLabel={t('pages.settings.remoteCrewPanel.memory_snapshot_none')}
            value={selected}
            onChange={setChoice}
          />
          {selected && (
            <p className="text-[12px] text-muted">{t('pages.settings.remoteCrewPanel.memory_snapshot_once')}</p>
          )}
        </div>
      ) : (
        <div role="status">
          {sources.data?.reason === 'no_instances'
            ? t('components.onboardingFlow.load_memory_reason_no_instances')
            : t('pages.settings.remoteCrewPanel.memory_snapshot_unavailable')}
          <Btn type="button" onClick={() => void sources.refetch()}>{t('components.onboardingFlow.load_memory_retry')}</Btn>
        </div>
      )}
    </Card>
  )
  return { picker, launchFields: selected ? { memory_source_instance_id: selected } : {} }
}
