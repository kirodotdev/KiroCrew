/**
 * First run's choice to load memory from an earlier Crew instance of the same
 * Kiro account into this new Crew, once. The gateway decides everything: whether
 * this host and this Crew can take a load, what is staged, and how the page comes
 * back from an answer that is not final. This renders that answer: the list, the
 * confirm step and the outcome. Skipping it (Continue, or closing the step) loads
 * nothing.
 */
import { useEffect, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Trans } from 'react-i18next'
import { apiErrorCode } from '../api/apiError'
import { api } from '../api/client'
import type { MemoryCloudRestoreInstance, MemoryCloudRestoreList } from '../api/client/memory'
import { fmtNumber, fmtRelative } from '../i18n/format'
import { i18nT } from '../i18n/t'
import ErrorNotice, { HiddenWhileWaiting } from './ErrorNotice'
import { RadioChipGroup, radioChip } from './RadioChipGroup'
import { Btn } from './ui'

const RESTART_COMMAND = 'kirocrew restart --when-idle'
/** How often the list is asked again while the gateway says its answer will change. */
const ASK_AGAIN_MS = 3000

export const MEMORY_LOAD_INSTANCES_KEY = ['memory', 'cloud-restore', 'instances'] as const

/** Why the list is empty or a load was refused: the cause, or the owner's next step. */
function reasonText(code: string, hostCanRestore = true): string {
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
    case 'sync_off':
      return i18nT('components.onboardingFlow.load_memory_reason_sync_off')
    case 'sync_forbidden':
      return i18nT('components.onboardingFlow.load_memory_reason_sync_forbidden')
    case 'sync_disabled':
      return i18nT('components.onboardingFlow.load_memory_reason_account_sync_off')
    case 'migration_running':
    case 'sync_pending':
    case 'in_progress':
      return i18nT('components.onboardingFlow.load_memory_reason_busy')
    case 'interrupted':
      return i18nT('components.onboardingFlow.load_memory_reason_interrupted')
    case 'cloud_unavailable':
      return i18nT('components.onboardingFlow.load_memory_failed_cloud')
    case 'unsupported':
      if (!hostCanRestore) return i18nT('components.onboardingFlow.load_memory_reason_unsupported_host')
      return i18nT('components.onboardingFlow.load_memory_reason_refused')
    default:
      return i18nT('components.onboardingFlow.load_memory_reason_refused')
  }
}

const REFUSALS = new Set([
  'not_signed_in', 'sign_in_changed', 'not_empty', 'already_loaded', 'shared_crew', 'provider_managed',
  'migration_running', 'sync_pending', 'in_progress', 'interrupted', 'unsupported', 'unavailable',
  'crewmate_conflict', 'invalid_instance', 'own_instance', 'region_unsupported', 'sync_disabled',
  'sync_off', 'sync_forbidden',
])

/** The sentence for a rejected load: a refusal's reason, else what failed. */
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

/** The terminal command, on one line, where the gateway says it is an option. */
function TerminalRestore({ offered }: { offered: boolean | undefined }) {
  if (!offered) return null
  return (
    <p className="mt-3 text-muted" data-testid="memory-load-terminal">
      <Trans
        i18nKey="components.onboardingFlow.load_memory_terminal"
        values={{ command: 'kirocrew setup --restore-memory NEW_HOME_NAME' }}
        components={{ command: <code dir="ltr" translate="no" className="break-words" /> }}
      />
    </p>
  )
}

export default function FirstRunMemoryLoad() {
  const queryClient = useQueryClient()
  const [open, setOpen] = useState(false)
  const [picked, setPicked] = useState('')
  const [confirming, setConfirming] = useState(false)
  const confirmRow = useRef<HTMLDivElement>(null)
  const list = useQuery({
    queryKey: MEMORY_LOAD_INSTANCES_KEY,
    queryFn: () => api.memoryCloudRestoreInstances(),
    // The owner may return after staging or restarting, and Crew may still be
    // preparing its memory. The gateway says when its answer will change by
    // itself: a staged load waiting for its restart, or `retry: 'auto'`. A failed
    // read during downtime keeps the last answer, so the asking goes on.
    staleTime: 0,
    refetchInterval: query => {
      const answer = query.state.data
      return answer?.status === 'restart_required' || answer?.retry === 'auto' ? ASK_AGAIN_MS : false
    },
    retry: false,
  })
  const load = useMutation({
    mutationFn: (instanceId: string) => api.memoryCloudRestore(instanceId),
    onSuccess: async ({ status, instanceId, importedRecords }) => {
      // A discovery read started before confirm must not put the picker back.
      setPicked('') // A refused activation requires a fresh, explicit selection.
      await queryClient.cancelQueries({ queryKey: MEMORY_LOAD_INSTANCES_KEY })
      queryClient.setQueryData<MemoryCloudRestoreList>(MEMORY_LOAD_INSTANCES_KEY, previous =>
        previous && { ...previous, instances: [], reason: '', retry: '', status, instanceId, importedRecords })
    },
    onError: () => { void queryClient.invalidateQueries({ queryKey: MEMORY_LOAD_INSTANCES_KEY }) },
    onSettled: () => setConfirming(false),
  })

  // The confirm row opens below the list, inside a scrolling step: bring both of
  // its buttons into view instead of leaving them cut off at the edge.
  useEffect(() => {
    if (confirming) confirmRow.current?.scrollIntoView?.({ block: 'nearest' })
  }, [confirming])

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

  // The gateway says whether a refused activation kept its stage. A kept stage
  // needs another restart. A discarded one must be selected and confirmed again.
  // Neither a failed start nor its staged count is a completion.
  const failed = receipt?.status === 'activation_failed'
  const stageKept = failed && receipt.stage_kept
  const refusalNotice = failed && (
    <ErrorNotice variant="inline" noHandoffReason="First run has no chat yet."
      message={stageKept
        ? i18nT('components.onboardingFlow.load_memory_activation_restart', { command: RESTART_COMMAND })
        : i18nT('components.onboardingFlow.load_memory_activation_reselect')} />
  )
  if (failed && (stageKept || !instances.length)) {
    return <div data-testid="memory-load">{refusalNotice}</div>
  }
  if (!open) {
    return (
      <>
        {refusalNotice}
        <Btn type="button" onClick={() => setOpen(true)} data-testid="memory-load-open">
          {i18nT('components.onboardingFlow.load_memory_open')}
        </Btn>
        <TerminalRestore offered={list.data?.terminal_restore} />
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
            <div className="flex flex-wrap items-center gap-2">
              <p data-testid="memory-load-reason" role={list.data.retry === 'auto' ? 'status' : undefined}>
                {reasonText(list.data.reason, list.data.can_restore)}
              </p>
              {list.data.retry === 'ask' && (
                <Btn type="button" disabled={list.isFetching} onClick={() => void list.refetch()} data-testid="memory-load-refresh">
                  {i18nT('components.onboardingFlow.load_memory_retry')}
                </Btn>
              )}
            </div>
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
                <div ref={confirmRow} className="mt-2 scroll-mb-4" data-testid="memory-load-confirm">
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
          <TerminalRestore offered={list.data.terminal_restore} />
        </>
      )}
    </div>
  )
}
