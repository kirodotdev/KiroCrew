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

/**
 * What a `reason` on the list answer is, which decides how it is drawn:
 *
 * - `result`: the lookup worked and there is nothing to pick. A plain sentence.
 * - `refusal`: this Crew, this host or the account cannot take a load, or cannot
 *   yet. A plain sentence that says why; the gateway's `retry` says whether a
 *   retry is offered.
 * - `failure`: the list could not be looked up. An error notice with a retry,
 *   never the sentence for an empty list.
 */
export type ListReasonKind = 'result' | 'refusal' | 'failure'

/** Every reason the list route answers with. A code not named here reads as a refusal. */
const LIST_REASON_KINDS: Record<string, ListReasonKind> = {
  no_instances: 'result',
  // This Crew or this host, for good.
  unsupported: 'refusal',
  shared_crew: 'refusal',
  provider_managed: 'refusal',
  already_loaded: 'refusal',
  not_empty: 'refusal',
  crewmate_conflict: 'refusal',
  interrupted: 'refusal',
  sync_forbidden: 'refusal',
  // Something the owner changes elsewhere.
  not_signed_in: 'refusal',
  sign_in_changed: 'refusal',
  sync_off: 'refusal',
  sync_disabled: 'refusal',
  region_unsupported: 'refusal',
  // Clears by itself.
  migration_running: 'refusal',
  sync_pending: 'refusal',
  in_progress: 'refusal',
  // The lookup itself, here or at Kiro.
  unavailable: 'failure',
  cloud_unavailable: 'failure',
  account_unverified: 'failure',
  forbidden: 'failure',
  snapshot_expired: 'failure',
  source_changed: 'failure',
  not_found: 'failure',
}

export function listReasonKind(code: string): ListReasonKind {
  return Object.hasOwn(LIST_REASON_KINDS, code) ? LIST_REASON_KINDS[code] : 'refusal'
}

/**
 * The list's own reason, or `null` when the answer does not carry it.
 *
 * The answer holds three separate things: the list's reason, how to come back
 * from it (`retry`), and the outcome of the last activation (`status`). A gateway
 * that names the activation's code apart (`activation_reason`) leaves `reason` to
 * the list. One that does not writes that code over `reason`, so after a refused
 * activation the list's reason is unknown and is never guessed from it.
 */
export function listReasonOf(answer: MemoryCloudRestoreList): string | null {
  if (answer.status !== 'activation_failed') return answer.reason
  return typeof answer.activation_reason === 'string' ? answer.reason : null
}

/** Why the list is empty or a load was refused: the cause, or the owner's next step.
 *  A list that could not be looked up has its own sentence (`lookupFailureText`). */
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

/** The sentence for a list that could not be looked up, by the code the gateway answered. */
function lookupFailureText(code: string): string {
  return code === 'cloud_unavailable'
    ? i18nT('components.onboardingFlow.load_memory_failed_cloud')
    : i18nT('components.onboardingFlow.load_memory_reason_refused')
}

/** A lookup that failed, whether the route refused the request or answered with a failure code. */
function LookupFailure({ message, onRetry }: { message: string; onRetry: () => void }) {
  return (
    <div className="flex flex-wrap items-center gap-2" data-testid="memory-load-lookup-failed">
      {/* No hand-off: first run has no chat to hand an error to yet. */}
      <ErrorNotice variant="inline" message={message} />
      <HiddenWhileWaiting message={message}>
        <Btn type="button" onClick={onRetry}>{i18nT('components.onboardingFlow.load_memory_retry')}</Btn>
      </HiddenWhileWaiting>
    </div>
  )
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

  // The outcome of the last activation is its own state, apart from the list's
  // reason. The gateway says whether a refused activation kept its stage. A kept
  // stage needs another restart and nothing else. A discarded one must be selected
  // and confirmed again, so its notice sits above whatever the list says now: the
  // instances, or why there are none and the retry.
  // Neither a failed start nor its staged count is a completion.
  const failed = receipt?.status === 'activation_failed'
  const stageKept = failed && receipt.stage_kept
  const activationNotice = failed && (
    <ErrorNotice variant="inline" noHandoffReason="First run has no chat yet."
      message={stageKept
        ? i18nT('components.onboardingFlow.load_memory_activation_restart', { command: RESTART_COMMAND })
        : i18nT('components.onboardingFlow.load_memory_activation_reselect')} />
  )
  if (stageKept) {
    return <div data-testid="memory-load">{activationNotice}</div>
  }
  // With nothing to select, the reason and the retry are the owner's next step:
  // they are shown without a press on the entry point.
  const nothingToSelect = failed && !instances.length
  // Stays open once pressed, so a retry that finds instances shows them in place.
  const askAgain = () => { setOpen(true); void list.refetch() }
  if (!open && !nothingToSelect) {
    return (
      <>
        {activationNotice}
        <Btn type="button" onClick={() => setOpen(true)} data-testid="memory-load-open">
          {i18nT('components.onboardingFlow.load_memory_open')}
        </Btn>
        <TerminalRestore offered={list.data?.terminal_restore} />
      </>
    )
  }
  const listReason = list.data ? listReasonOf(list.data) : null
  const lookupFailure = listReason !== null && listReasonKind(listReason) === 'failure' ? lookupFailureText(listReason) : null
  // A reason this answer does not carry still says how to come back: every reason
  // that clears by itself has the one sentence.
  const reasonSentence = listReason !== null
    ? reasonText(listReason, list.data?.can_restore)
    : list.data?.retry === 'auto' ? reasonText('in_progress') : ''
  return (
    <div data-testid="memory-load" aria-live="polite">
      {activationNotice}
      <div className="text-[11px] uppercase tracking-wide text-muted mb-1.5">{i18nT('components.onboardingFlow.load_memory_open')}</div>
      {load.isPending ? (
        <p role="status" data-testid="memory-load-running">{i18nT('components.onboardingFlow.load_memory_running')}</p>
      ) : list.isPending ? (
        <p role="status">{i18nT('components.onboardingFlow.load_memory_looking')}</p>
      ) : list.isError ? (
        <LookupFailure message={failureText(list.error)} onRetry={askAgain} />
      ) : (
        <>
          {/* No hand-off: first run has no chat to hand an error to yet. */}
          <ErrorNotice variant="inline" message={load.isError ? failureText(load.error) : null} />
          {instances.length === 0 ? (
            lookupFailure !== null ? (
              <LookupFailure message={lookupFailure} onRetry={askAgain} />
            ) : (
              <div className="flex flex-wrap items-center gap-2">
                {reasonSentence && (
                  <p data-testid="memory-load-reason" role={list.data.retry === 'auto' ? 'status' : undefined}>
                    {reasonSentence}
                  </p>
                )}
                {list.data.retry === 'ask' && (
                  <Btn type="button" disabled={list.isFetching} onClick={askAgain} data-testid="memory-load-refresh">
                    {i18nT('components.onboardingFlow.load_memory_retry')}
                  </Btn>
                )}
              </div>
            )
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
