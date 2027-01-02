import { useState, type ReactNode } from 'react'
import { Eye, Plus, Search, Trash2 } from 'lucide-react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { api } from '../../api/client'
import type { WatchEntry, WatchesView, WatchSource } from '../../api/client/watches'
import { useConfirm } from '../../components/ConfirmDialog'
import ErrorNotice from '../../components/ErrorNotice'
import { SettingsCard, SettingsSection } from '../../components/settings'
import { Badge, Btn, EmptyState, Toggle } from '../../components/ui'
import { i18nT } from '../../i18n/t'
import { timeAgo } from '../../utils/timeAgo'
import { connectionErrorText } from '../webhooks/connectionText'
import { NewWatchDialog } from './NewWatchDialog'
import { WatchTestOutcome } from './WatchTestOutcome'
import { failureText, intervalText, pausedByHand, pausedText, sourceText, targetText } from './watchText'

const WATCHES_KEY = ['webhooks', 'watches']

function WatchRow({ watch, source, webhooksOff, switching, error, onSwitch, onDelete }: {
  watch: WatchEntry
  source: WatchSource | undefined
  /** The one switch above is off, so an enabled watch does not run either. */
  webhooksOff: boolean
  /** What the switch is being set to, or null while no write runs. */
  switching: boolean | null
  error: Error | null
  onSwitch: (on: boolean) => void
  onDelete: () => void
}) {
  const test = useMutation({ mutationFn: () => api.testWatch({ id: watch.id }) })
  const { state } = watch
  const facts = [
    source ? sourceText(source) : watch.source,
    i18nT('pages.membersPage.goals_heartbeat_every', { interval: intervalText(watch.interval_seconds) }),
    state.last_checked_at
      ? i18nT('pages.settings.watchesSection.checked', { when: timeAgo(state.last_checked_at) })
      // After a restart the time of a check that found nothing is not known.
      : state.baseline || state.failures > 0 ? '' : i18nT('pages.settings.watchesSection.not_checked'),
    state.last_woke_at ? i18nT('pages.settings.watchesSection.woke', { when: timeAgo(state.last_woke_at) }) : '',
  ].filter(Boolean)
  const code = watch.enabled || pausedByHand(watch.paused_reason) ? state.error_code : watch.paused_reason
  const trouble = code || state.error ? failureText(code) : ''
  return (
    <div className="flex flex-col gap-2 py-3" data-testid={`watch-${watch.id}`}>
      <div className="min-w-0">
        <div className="flex flex-wrap items-center gap-2">
          <span className="min-w-0 break-words text-[13px] font-semibold text-text-strong">{watch.label}</span>
          {!watch.enabled && (
            <Badge variant={pausedByHand(watch.paused_reason) ? 'muted' : 'warn'}>{pausedText(watch.paused_reason)}</Badge>
          )}
          {watch.enabled && webhooksOff && <Badge variant="muted">{i18nT('pages.automationsPage.state_not_running')}</Badge>}
          <span className={`ml-auto shrink-0 ${webhooksOff ? 'opacity-50' : ''}`}>
            <Toggle checked={switching ?? watch.enabled} busy={switching !== null} onChange={onSwitch} label={watch.label} />
          </span>
        </div>
        <div className="mt-0.5 break-words text-[13px] text-text">{targetText(watch.target)}</div>
        {watch.instruction && (
          <div className="mt-0.5 line-clamp-2 break-words text-[12px] text-muted">{watch.instruction}</div>
        )}
        <div className="mt-0.5 flex flex-wrap gap-x-3 text-[12px] text-muted">
          {facts.map(fact => <span key={fact}>{fact}</span>)}
        </div>
        {state.partial && (
          <div className="mt-0.5 text-[12px] text-muted">{i18nT('pages.settings.watchesSection.partial')}</div>
        )}
        {trouble && (
          <ErrorNotice
            askAgent
            className="mt-1"
            impact="partial"
            testId="watch-trouble"
            title={state.error ? trouble : undefined}
            message={state.error || trouble}
          />
        )}
      </div>
      <div className="flex flex-wrap gap-2">
        <Btn busy={test.isPending} onClick={() => test.mutate()}>
          <Search size={13} /> {i18nT('pages.hooksPage.test')}
        </Btn>
        <Btn danger onClick={onDelete}><Trash2 size={13} /> {i18nT('pages.settings.watchesSection.delete')}</Btn>
      </div>
      <WatchTestOutcome askAgent result={test.data} error={connectionErrorText(test.error)} />
      <ErrorNotice askAgent title={i18nT('pages.webhooksPage.that_action_did_not_go_through')} message={connectionErrorText(error)} />
    </div>
  )
}

/**
 * Settings > Webhooks > Watches: places this gateway checks itself, for a service that
 * cannot call in. One of them wakes its chat or Bot only when something new appears.
 */
export function WatchesSection() {
  const queryClient = useQueryClient()
  const { confirm, confirmDialog } = useConfirm()
  const [creating, setCreating] = useState(false)
  const { data, isError } = useQuery<WatchesView | null>({
    // Under the webhook page's prefix: its switch also turns watches off.
    queryKey: WATCHES_KEY,
    queryFn: () => Promise.resolve(api.watches?.()).then(view => view ?? null),
    refetchInterval: 30_000,
  })
  // Returned, so a write stays pending until the list shows it.
  const refresh = () => queryClient.invalidateQueries({ queryKey: WATCHES_KEY })
  const setEnabled = useMutation({
    mutationFn: ({ id, enabled }: { id: string; enabled: boolean }) => api.updateWatch(id, { enabled }),
    onSettled: refresh,
  })
  const turnOn = useMutation({
    mutationFn: () => api.setWebhooksEnabled(true),
    // The page's own switch reads the same prefix.
    onSettled: () => queryClient.invalidateQueries({ queryKey: ['webhooks'] }),
  })
  const remove = useMutation({ mutationFn: (id: string) => api.deleteWatch(id), onSettled: refresh })
  // The newest row action's failure only: a later one that worked clears it.
  const switchedLast = setEnabled.submittedAt > remove.submittedAt
  const rowError = switchedLast ? setEnabled.error : remove.error
  const rowErrorId = switchedLast ? setEnabled.variables?.id : remove.variables

  const askDelete = async (watch: WatchEntry) => {
    const yes = await confirm({
      title: i18nT('pages.settings.watchesSection.delete_confirm', { name: watch.label }),
      body: i18nT('pages.settings.webhooksPanel.waiting_dropped'),
      confirmLabel: i18nT('pages.settings.watchesSection.delete'),
    })
    if (yes) remove.mutate(watch.id)
  }

  const title = i18nT('pages.automationsPage.group_watches')
  if (isError) {
    return (
      <SettingsSection title={title}>
        <SettingsCard>
          <ErrorNotice askAgent message={i18nT('pages.settings.watchesSection.could_not_read')} />
        </SettingsCard>
      </SettingsSection>
    )
  }
  if (!data) return null

  let list: ReactNode
  if (data.watches.length === 0) {
    list = (
      <EmptyState
        icon={<Eye size={40} />}
        title={i18nT('pages.settings.watchesSection.none')}
        subtitle={i18nT('pages.settings.watchesSection.hint')}
      />
    )
  } else {
    list = data.watches.map(watch => (
      <WatchRow
        key={watch.id}
        watch={watch}
        source={data.sources.find(s => s.kind === watch.source)}
        webhooksOff={!data.switch_enabled}
        switching={setEnabled.isPending && setEnabled.variables.id === watch.id ? setEnabled.variables.enabled : null}
        error={rowErrorId === watch.id ? rowError : null}
        onSwitch={enabled => setEnabled.mutate({ id: watch.id, enabled })}
        onDelete={() => { void askDelete(watch) }}
      />
    ))
  }
  return (
    <>
      <SettingsSection
        title={title}
        hint={data.watches.length > 0 ? i18nT('pages.settings.watchesSection.hint') : undefined}
        action={(
          <Btn primary onClick={() => setCreating(true)} disabled={data.watches.length >= data.max_watches}>
            <Plus size={13} /> {i18nT('pages.settings.watchesSection.new_watch')}
          </Btn>
        )}
      >
        {!data.switch_enabled && data.watches.length > 0 && (
          <div role="status" className="mb-2 flex flex-wrap items-center gap-2 rounded-md border border-border bg-warn-subtle px-3 py-2 text-[13px] text-text">
            <span className="min-w-0 flex-1">{i18nT('pages.settings.watchesSection.switched_off')}</span>
            <Btn busy={turnOn.isPending} onClick={() => turnOn.mutate()}>{i18nT('pages.webhooksPage.turn_on')}</Btn>
          </div>
        )}
        <ErrorNotice askAgent title={i18nT('pages.webhooksPage.that_action_did_not_go_through')} message={connectionErrorText(turnOn.error)} />
        <SettingsCard>{list}</SettingsCard>
      </SettingsSection>
      {creating && <NewWatchDialog view={data} onClose={() => setCreating(false)} onCreated={() => { void refresh() }} />}
      {confirmDialog}
    </>
  )
}
