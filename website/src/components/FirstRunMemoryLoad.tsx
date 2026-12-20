/**
 * First run's choice to load memory from an earlier Crew instance of the same
 * Kiro account into this new Crew, once. The gateway checks the owner, the
 * snapshot and that this Crew is still empty; this is the list, the confirm
 * step and the outcome. Skipping it (Next, or closing the step) loads nothing.
 */
import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { apiErrorCode } from '../api/apiError'
import { api } from '../api/client'
import type { MemoryCloudRestoreInstance, MemoryCloudRestoreList } from '../api/client/memory'
import { fmtNumber, fmtRelative } from '../i18n/format'
import { i18nT } from '../i18n/t'
import ErrorNotice, { HiddenWhileWaiting } from './ErrorNotice'
import { RadioChipGroup, radioChip } from './RadioChipGroup'
import { Btn } from './ui'

const RESTART_COMMAND = 'kirocrew restart --when-idle'

export const MEMORY_LOAD_INSTANCES_KEY = ['memory', 'cloud-restore', 'instances'] as const

/** Why the list is empty or a load was refused: one sentence per case the owner can act on. */
function reasonText(code: string): string {
  switch (code) {
    case 'not_signed_in':
    case 'sign_in_changed':
      return i18nT('components.onboardingFlow.load_memory_reason_not_signed_in')
    case 'no_instances':
      return i18nT('components.onboardingFlow.load_memory_reason_no_instances')
    case 'not_empty':
      return i18nT('components.onboardingFlow.load_memory_reason_not_empty')
    case 'already_loaded':
      return i18nT('components.onboardingFlow.load_memory_reason_already_loaded')
    case 'shared_crew':
      return i18nT('components.onboardingFlow.load_memory_reason_shared_crew')
    case 'provider_managed':
      return i18nT('components.onboardingFlow.load_memory_reason_provider_managed')
    case 'migration_running':
    case 'sync_pending':
    case 'in_progress':
      return i18nT('components.onboardingFlow.load_memory_reason_busy')
    case 'interrupted':
      return i18nT('components.onboardingFlow.load_memory_reason_interrupted')
    default:
      return i18nT('components.onboardingFlow.load_memory_reason_refused')
  }
}

const REFUSALS = new Set([
  'not_signed_in', 'sign_in_changed', 'not_empty', 'already_loaded', 'shared_crew', 'provider_managed',
  'migration_running', 'sync_pending', 'in_progress', 'interrupted', 'unsupported', 'unavailable',
  'crewmate_conflict', 'invalid_instance', 'own_instance', 'region_unsupported', 'sync_disabled',
])

/** The sentence for a rejected load: a refusal's reason, else what failed. Nothing was loaded. */
function failureText(error: unknown): string {
  const code = apiErrorCode(error)
  if (REFUSALS.has(code)) return reasonText(code)
  switch (code) {
    case 'source_changed':
    case 'snapshot_expired':
    case 'not_found':
      return i18nT('components.onboardingFlow.load_memory_failed_source_changed')
    case 'cloud_unavailable':
      return i18nT('components.onboardingFlow.load_memory_failed_cloud')
    case 'invalid_snapshot':
      return i18nT('components.onboardingFlow.load_memory_failed_snapshot')
    case 'account_unverified':
    case 'forbidden':
      return i18nT('components.onboardingFlow.load_memory_failed_account')
    default:
      return i18nT('components.onboardingFlow.load_memory_failed')
  }
}

function instanceName(instance: MemoryCloudRestoreInstance): string {
  return instance.name || i18nT('components.onboardingFlow.load_memory_unnamed')
}

function lastSynced(instance: MemoryCloudRestoreInstance): string {
  if (!instance.synced_at) return i18nT('components.onboardingFlow.load_memory_never_synced')
  return i18nT('components.onboardingFlow.load_memory_last_synced', {
    when: fmtRelative(instance.synced_at * 1000, { style: 'long' }),
  })
}

export default function FirstRunMemoryLoad() {
  const queryClient = useQueryClient()
  const [open, setOpen] = useState(false)
  const [picked, setPicked] = useState('')
  const [confirming, setConfirming] = useState(false)
  const list = useQuery({
    queryKey: MEMORY_LOAD_INSTANCES_KEY,
    queryFn: () => api.memoryCloudRestoreInstances(),
    // The owner may return after staging or restarting. Only a pending import
    // polls; a failed read during downtime keeps the last known pending status.
    staleTime: 0,
    refetchInterval: query => query.state.data?.status === 'restart_required' ? 3000 : false,
    retry: false,
  })
  const load = useMutation({
    mutationFn: (instanceId: string) => api.memoryCloudRestore(instanceId),
    onSuccess: async ({ status, instanceId, importedRecords }) => {
      // A discovery read started before confirm must not put the picker back.
      setPicked('') // A refused activation requires a fresh, explicit selection.
      await queryClient.cancelQueries({ queryKey: MEMORY_LOAD_INSTANCES_KEY })
      queryClient.setQueryData<MemoryCloudRestoreList>(MEMORY_LOAD_INSTANCES_KEY, previous =>
        previous && { ...previous, instances: [], status, instanceId, importedRecords })
    },
    onError: () => { void queryClient.invalidateQueries({ queryKey: MEMORY_LOAD_INSTANCES_KEY }) },
    onSettled: () => setConfirming(false),
  })

  const instances = list.data?.instances ?? []
  const duplicated = new Set(instances.map(instanceName).filter((name, i, all) => all.indexOf(name) !== i))
  const chosen = instances.find(instance => instance.id === picked)

  const receipt = list.data
  if (receipt?.status === 'restart_required' || receipt?.status === 'completed') {
    const pending = receipt.status === 'restart_required'
    const n = fmtNumber(receipt.importedRecords)
    return (
      <div role="status" data-testid="memory-load">
        <h3 className="font-medium">{pending ? i18nT('components.onboardingFlow.load_memory_pending_heading') : i18nT('components.onboardingFlow.load_memory_completed_heading')}</h3>
        <p>{pending
          ? i18nT('components.onboardingFlow.load_memory_pending', { n, command: RESTART_COMMAND })
          : i18nT('components.onboardingFlow.load_memory_done', { n })}</p>
      </div>
    )
  }

  const failed = receipt?.status === 'activation_failed'
  // A retained stage needs another boot. A discarded one must be selected and
  // confirmed again. Neither a failed boot nor its staged count is a completion.
  const retryBoot = failed && ['in_progress', 'migration_running', 'sync_pending', 'cloud_unavailable', 'unavailable'].includes(receipt.reason)
  const refusalNotice = failed && (
    <ErrorNotice variant="inline" noHandoffReason="First run has no chat yet."
      message={retryBoot
        ? i18nT('components.onboardingFlow.load_memory_activation_restart', { command: RESTART_COMMAND })
        : i18nT('components.onboardingFlow.load_memory_activation_reselect')} />
  )
  if (failed && (retryBoot || !instances.length)) {
    return <div data-testid="memory-load">{refusalNotice}</div>
  }
  if (!open) {
    return (
      <>
        {refusalNotice}
        <Btn type="button" onClick={() => setOpen(true)} data-testid="memory-load-open">
          {i18nT('components.onboardingFlow.load_memory_open')}
        </Btn>
        <p className="mt-3 text-muted">{i18nT('components.onboardingFlow.restore_memory_terminal', { name: 'NEW_HOME_NAME' })}</p>
        <code dir="ltr" translate="no" className="mt-1 block break-words">kirocrew setup --restore-memory NEW_HOME_NAME</code>
      </>
    )
  }
  return (
    <div data-testid="memory-load" aria-live="polite">
      {refusalNotice}
      <div className="text-[11px] uppercase tracking-wide text-muted mb-1.5">{i18nT('components.onboardingFlow.load_memory_open')}</div>
      {load.isPending ? (
        <p role="status" data-testid="memory-load-running">{i18nT('components.onboardingFlow.load_memory_running')}</p>
      ) : list.isPending ? (
        <p role="status">{i18nT('components.onboardingFlow.load_memory_looking')}</p>
      ) : list.isError ? (
        <div className="flex flex-wrap items-center gap-2">
          {/* No hand-off: first run has no chat to hand an error to yet. */}
          <ErrorNotice variant="inline" message={failureText(list.error)} />
          <HiddenWhileWaiting message={failureText(list.error)}>
            <Btn type="button" onClick={() => void list.refetch()}>{i18nT('components.onboardingFlow.load_memory_retry')}</Btn>
          </HiddenWhileWaiting>
        </div>
      ) : (
        <>
          {/* No hand-off: first run has no chat to hand an error to yet. */}
          <ErrorNotice variant="inline" message={load.isError ? failureText(load.error) : null} />
          {instances.length === 0 ? (
            <p data-testid="memory-load-reason">{reasonText(list.data.reason)}</p>
          ) : (
            <>
              {list.data.interrupted && <p data-testid="memory-load-reason">{reasonText('interrupted')}</p>}
              <RadioChipGroup className="flex flex-col gap-1.5" ariaLabel={i18nT('components.onboardingFlow.load_memory_pick')}>
                {instances.map(instance => (
                  <Btn
                    key={instance.id}
                    type="button"
                    {...radioChip(picked === instance.id)}
                    onClick={() => { setPicked(instance.id); setConfirming(false); load.reset() }}
                    className={`focus-ring-accent flex w-full min-w-0 items-baseline justify-between gap-3 rounded-lg py-1.5 text-start ${
                      picked === instance.id ? 'border-accent font-medium' : ''
                    }`}
                  >
                    <span className="min-w-0 truncate" translate="no" data-i18n-opaque="">
                      {instanceName(instance)}
                      {duplicated.has(instanceName(instance)) && <span className="text-muted"> · {instance.id.slice(0, 8)}</span>}
                    </span>
                    <span className="shrink-0 text-muted">{lastSynced(instance)}</span>
                  </Btn>
                ))}
              </RadioChipGroup>
              {chosen && confirming ? (
                <div className="mt-2" data-testid="memory-load-confirm">
                  <p>{i18nT('components.onboardingFlow.load_memory_confirm', { name: instanceName(chosen) })}</p>
                  <div className="mt-1.5 flex gap-2">
                    <Btn type="button" primary onClick={() => load.mutate(chosen.id)}>{i18nT('components.onboardingFlow.load_memory_confirm_action')}</Btn>
                    <Btn type="button" onClick={() => setConfirming(false)}>{i18nT('components.onboardingFlow.load_memory_cancel')}</Btn>
                  </div>
                </div>
              ) : (
                <div className="mt-2">
                  <Btn type="button" disabled={!chosen} onClick={() => setConfirming(true)}>{i18nT('components.onboardingFlow.load_memory_confirm_action')}</Btn>
                </div>
              )}
            </>
          )}
        </>
      )}
    </div>
  )
}
