import { useState, type ReactNode } from 'react'
import { useNavigate } from 'react-router-dom'
import { ArrowRight, Plus, RefreshCw, Trash2, Webhook } from 'lucide-react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { SETTINGS_CONTENT_MAX_W, SettingsSection, SettingsCard, SettingsToggle } from '../../components/settings'
import { Badge, Btn, EmptyState, FormSkeleton, Toggle } from '../../components/ui'
import { useConfirm } from '../../components/ConfirmDialog'
import { tokenHasExpired } from '../../components/crew/wakesCrew'
import ErrorNotice from '../../components/ErrorNotice'
import { api, type WebhookRunRecord, type WebhookTarget, type WebhookTokenEntry, type WebhooksView } from '../../api/client'
import { fmtDateTime } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { timeAgo } from '../../utils/timeAgo'
import { sessionDisplayTitle } from '../../utils/sessionDisplayTitle'
import { NewConnectionDialog, RotateTokenDialog } from '../webhooks/ConnectionDialogs'
import { connectionErrorText, targetName } from '../webhooks/connectionText'
import { OwnerOnlyNotice } from '../../components/OwnerOnly'
import { useOwnerOnlyAction } from '../../hooks/sharedCrew/useOwnerOnlyAction'

/** Recent calls shown here; the Webhooks page (Advanced) lists all that are kept. */
const RECENT_CALLS = 10
const APP_CREATOR_PREFIX = 'app:'

function targetText(target: WebhookTarget): string {
  if (target.kind === 'chat') {
    return i18nT('pages.settings.webhooksPanel.target_chat', {
      name: sessionDisplayTitle({ key: target.id, title: target.label }),
    })
  }
  if (target.kind === 'bot') return i18nT('pages.settings.webhooksPanel.target_bot', { name: targetName(target) })
  return target.id
    ? i18nT('pages.settings.webhooksPanel.target_new_agent', { agent: target.id })
    : i18nT('pages.settings.webhooksPanel.target_new')
}

/** Who made it, when it was not the person reading. */
function creatorText(createdBy: string | undefined): string {
  if (!createdBy) return ''
  return createdBy.startsWith(APP_CREATOR_PREFIX)
    ? i18nT('pages.settings.webhooksPanel.made_by_app', { app: createdBy.slice(APP_CREATOR_PREFIX.length) })
    : i18nT('pages.settings.webhooksPanel.made_by_agent')
}

/** How a one-off run ends, which no message to a connection does. Its token can be gone
 *  while its run is still listed, so the outcome says whose call it was. */
const ONE_OFF_OUTCOMES = new Set(['completed', 'degraded', 'timeout', 'error', 'rejected_capacity'])

/** What became of one call, in plain words. */
function callText(run: WebhookRunRecord): string {
  switch (run.outcome) {
    case 'delivered': return i18nT('pages.settings.webhooksPanel.call_delivered')
    // A refusal that names a connection knew its token: the signature was at fault.
    case 'unauthorized': return run.token_id
      ? i18nT('pages.settings.webhooksPanel.call_bad_signature')
      : i18nT('pages.settings.webhooksPanel.call_wrong_token')
    // The switch is read before the token, so only a paused connection's call names one.
    case 'disabled': return run.token_id
      ? i18nT('pages.settings.webhooksPanel.call_paused')
      : i18nT('pages.settings.webhooksPanel.call_switched_off')
    default: return i18nT('pages.settings.webhooksPanel.call_not_delivered')
  }
}

/** Whether the gateway's own words add to `callText`: why it was not taken, which part of
 *  the signature was wrong, or that a company policy and not the switch refused it. */
function tellsMore(run: WebhookRunRecord): boolean {
  if (!run.detail) return false
  if (run.outcome === 'unauthorized') return Boolean(run.token_id)
  if (run.outcome === 'disabled') return !run.token_id
  return true
}

function CallRow({ run, connections }: { run: WebhookRunRecord; connections: WebhookTokenEntry[] }) {
  const taken = run.outcome === 'delivered'
  const sender = connections.find(c => c.id === run.token_id)?.label
    || (run.token_id ? run.name : '')
    || i18nT('pages.settings.webhooksPanel.unknown_sender')
  return (
    <div className="flex items-start gap-2.5 py-2" data-testid="webhook-call">
      <span aria-hidden="true" className={`mt-1.5 size-2 shrink-0 rounded-full ${taken ? 'bg-ok' : 'bg-danger'}`} />
      <div className="min-w-0 flex-1">
        <div className="truncate text-[13px] text-text">{sender}</div>
        {taken
          ? <div className="text-[12px] text-muted">{callText(run)}</div>
          : (
            <ErrorNotice
              variant="inline"
              askAgent
              actionPlacement="below-on-phone"
              messagePlacement="below"
              showIcon={false}
              impact="partial"
              title={tellsMore(run) ? callText(run) : undefined}
              message={tellsMore(run) ? run.detail : callText(run)}
            />
          )}
      </div>
      <span className="shrink-0 text-[12px] text-muted">{timeAgo(run.started_at)}</span>
    </div>
  )
}

function ConnectionRow({ connection, held, switching, error, onSwitch, onRotate, onDelete, onReplace }: {
  connection: WebhookTokenEntry
  /** Only the Crew's owner may change a connection, and the viewer is not the owner. */
  held: boolean
  /** What the switch is being set to, or null while no write runs. */
  switching: boolean | null
  error: Error | null
  onSwitch: (on: boolean) => void
  onRotate: () => void
  onDelete: () => void
  onReplace: () => void
}) {
  const now = Date.now() / 1000
  const paused = connection.enabled === false
  const expired = tokenHasExpired(connection)
  const facts = [
    connection.last_used_at
      ? i18nT('pages.settings.webhooksPanel.last_used', { when: timeAgo(connection.last_used_at) })
      : i18nT('pages.settings.webhooksPanel.never_used'),
    expired ? '' : connection.expires_at
      ? i18nT('pages.settings.webhooksPanel.expires', { when: fmtDateTime(connection.expires_at * 1000) })
      : i18nT('pages.settings.webhooksPanel.no_end_date'),
    creatorText(connection.created_by),
  ].filter(Boolean)
  return (
    <div className="flex flex-col gap-2 py-3" data-testid={`webhook-connection-${connection.id}`}>
      <div className="min-w-0">
        <div className="flex flex-wrap items-center gap-2">
          <span className="min-w-0 break-words text-[13px] font-semibold text-text-strong">{connection.label}</span>
          {expired
            ? <Badge variant="warn">{i18nT('pages.settings.webhooksPanel.expired')}</Badge>
            : paused && <Badge variant="muted">{i18nT('pages.schedulePage.paused')}</Badge>}
          {!expired && (
            <span className="ml-auto shrink-0">
              <Toggle checked={switching ?? !paused} busy={switching !== null} disabled={held} onChange={onSwitch} label={connection.label} />
            </span>
          )}
        </div>
        {connection.target && <div className="mt-0.5 break-words text-[13px] text-text">{targetText(connection.target)}</div>}
        {connection.instruction && (
          <div className="mt-0.5 line-clamp-2 break-words text-[12px] text-muted">
            {i18nT('pages.settings.webhooksPanel.asked_to', { instruction: connection.instruction })}
          </div>
        )}
        <div className="mt-0.5 flex flex-wrap gap-x-3 text-[12px] text-muted">
          {facts.map(fact => <span key={fact}>{fact}</span>)}
        </div>
        {!expired && !!connection.previous_until && connection.previous_until > now && (
          <div className="mt-0.5 text-[12px] text-warn">
            {i18nT('pages.settings.webhooksPanel.old_token_until', { when: fmtDateTime(connection.previous_until * 1000) })}
          </div>
        )}
      </div>
      <div className="flex flex-wrap gap-2">
        {expired
          // An expired token cannot be renewed (`WebhookTokenStore.rotate`), only replaced.
          ? <Btn onClick={onReplace} disabled={held}><Plus size={13} /> {i18nT('pages.settings.webhooksPanel.make_new_one')}</Btn>
          : <Btn onClick={onRotate} disabled={held}><RefreshCw size={13} /> {i18nT('pages.settings.webhooksPanel.rotate_token_open')}</Btn>}
        <Btn danger onClick={onDelete} disabled={held}><Trash2 size={13} /> {i18nT('pages.settings.webhooksPanel.delete')}</Btn>
      </div>
      <ErrorNotice
        askAgent
        title={i18nT('pages.webhooksPage.that_action_did_not_go_through')}
        message={connectionErrorText(error)}
        testId="webhook-connection-error"
      />
    </div>
  )
}
import { WatchesSection } from './WatchesSection'

/**
 * Settings > Webhooks: the connections (a token bound to one chat, Bot or new chat per
 * message), one switch for every webhook, and the calls that came in. Tokens with no
 * target start isolated runs; they, their contexts and the full history are on the
 * Webhooks page, linked here as Advanced.
 */
export function WebhooksPanel() {
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const { confirm, confirmDialog } = useConfirm()
  /** What the open New connection dialog starts from; null while it is closed. */
  const [creating, setCreating] = useState<Partial<WebhookTokenEntry> | null>(null)
  const [rotating, setRotating] = useState<WebhookTokenEntry | null>(null)

  const { data, isLoading, isError } = useQuery<WebhooksView | null>({
    // Under the page's `webhooks` prefix, so its writes refresh this too; its own leaf,
    // because the page's read substitutes an empty view where this one keeps the failure.
    queryKey: ['webhooks', 'settings'],
    queryFn: () => Promise.resolve(api.webhooks?.()).then(v => v ?? null),
    // No push says that a call was refused, and Recent calls is where a person looks for it.
    refetchOnMount: 'always',
    refetchInterval: 30_000,
  })
  // Returned, so a write stays pending until the list shows it.
  const refresh = () => queryClient.invalidateQueries({ queryKey: ['webhooks'] })

  const switchHeld = useOwnerOnlyAction('webhooks.switch')
  const connectionsHeld = useOwnerOnlyAction('webhooks.connections')
  const setSwitch = useMutation({
    mutationFn: (on: boolean) => api.setWebhooksEnabled(on),
    onSettled: refresh,
  })
  const setPaused = useMutation({
    mutationFn: ({ id, paused }: { id: string; paused: boolean }) => api.updateWebhookToken(id, { enabled: !paused }),
    onSettled: refresh,
  })
  const remove = useMutation({
    mutationFn: (id: string) => api.deleteWebhookToken(id),
    onSettled: refresh,
  })
  const askDelete = async (connection: WebhookTokenEntry) => {
    const yes = await confirm({
      title: i18nT('pages.settings.webhooksPanel.delete_confirm', { name: connection.label }),
      // An expired token already does nothing.
      body: tokenHasExpired(connection) ? undefined : (
        <>
          <p>{i18nT('pages.settings.webhooksPanel.delete_effect')}</p>
          <p>{i18nT('pages.settings.webhooksPanel.delete_effect_unread')}</p>
        </>
      ),
      confirmLabel: i18nT('pages.settings.webhooksPanel.delete'),
    })
    if (yes) remove.mutate(connection.id)
  }
  // The newest row action's failure only: a later one that worked clears it.
  const pausedLast = setPaused.submittedAt > remove.submittedAt
  const rowError = pausedLast ? setPaused.error : remove.error
  const rowErrorId = pausedLast ? setPaused.variables?.id : remove.variables

  const connections = (data?.tokens ?? []).filter(t => t.target)
  const otherTokens = new Set((data?.tokens ?? []).filter(t => !t.target).map(t => t.id))
  const calls = (data?.runs ?? [])
    .filter(r => !ONE_OFF_OUTCOMES.has(r.outcome) && !otherTokens.has(r.token_id || ''))
    .slice(0, RECENT_CALLS)

  let list: ReactNode
  if (isLoading) list = <FormSkeleton rows={['info', 'info']} />
  else if (connections.length === 0) {
    list = (
      <EmptyState
        icon={<Webhook size={40} />}
        title={i18nT('pages.settings.webhooksPanel.no_connections')}
        subtitle={i18nT('pages.settings.webhooksPanel.connections_hint')}
      />
    )
  } else {
    list = connections.map(connection => (
      <ConnectionRow
        key={connection.id}
        connection={connection}
        held={connectionsHeld}
        switching={setPaused.isPending && setPaused.variables.id === connection.id ? !setPaused.variables.paused : null}
        error={rowErrorId === connection.id ? rowError : null}
        onSwitch={on => setPaused.mutate({ id: connection.id, paused: !on })}
        onRotate={() => setRotating(connection)}
        onDelete={() => { void askDelete(connection) }}
        onReplace={() => setCreating(connection)}
      />
    ))
  }

  const unreadable = isError && (
    <ErrorNotice askAgent message={i18nT('pages.settings.webhooksPanel.could_not_read_webhook_status')} />
  )
  // The dialogs stay mounted whatever a background read answers: one of them may hold a
  // token that is shown only once.
  const dialogs = (
    <>
      {creating && <NewConnectionDialog from={creating} onClose={() => setCreating(null)} />}
      {rotating && <RotateTokenDialog connection={rotating} onClose={() => setRotating(null)} />}
      {confirmDialog}
    </>
  )
  const body = unreadable && !data ? (
    <div className={SETTINGS_CONTENT_MAX_W}>
      <SettingsCard>{unreadable}</SettingsCard>
    </div>
  ) : (
    <>
      {/* No heading: the page's own says the same word. */}
      <div className={SETTINGS_CONTENT_MAX_W}>
        {switchHeld && <OwnerOnlyNotice askAgent />}
        <SettingsCard>
          {/* no-config-key: the switch lives in the webhook store, not a config path */}
          <SettingsToggle
            label={i18nT('pages.settings.webhooksPanel.accept_webhooks')}
            hint={i18nT('pages.settings.webhooksPanel.accept_webhooks_hint')}
            checked={setSwitch.isPending ? setSwitch.variables : data?.switch_on !== false}
            onChange={on => setSwitch.mutate(on)}
            disabled={isLoading || switchHeld}
            busy={setSwitch.isPending}
          />
        </SettingsCard>
        {unreadable}
        <ErrorNotice
          askAgent
          title={i18nT('pages.webhooksPage.that_action_did_not_go_through')}
          message={connectionErrorText(setSwitch.error)}
          testId="webhooks-action-error"
        />
      </div>
      <SettingsSection
        title={i18nT('pages.settings.webhooksPanel.connections')}
        hint={connections.length > 0 ? i18nT('pages.settings.webhooksPanel.connections_hint') : undefined}
        action={(
          <Btn primary onClick={() => setCreating({})} disabled={isLoading || connectionsHeld}>
            <Plus size={13} /> {i18nT('pages.settings.webhooksPanel.new_connection')}
          </Btn>
        )}
      >
        <SettingsCard>{list}</SettingsCard>
      </SettingsSection>
      <WatchesSection />
      {calls.length > 0 && (
        <SettingsSection title={i18nT('pages.settings.webhooksPanel.recent_calls')}>
          <SettingsCard>
            {calls.map(run => <CallRow key={run.id} run={run} connections={connections} />)}
          </SettingsCard>
        </SettingsSection>
      )}
      <div>
        <Btn onClick={() => navigate('/webhooks')}>
          {i18nT('pages.settings.webhooksPanel.advanced')} <ArrowRight className="lucide-inline" />
        </Btn>
      </div>
    </>
  )
  // One tree for both answers, so the dialogs keep their place and their state.
  return <>{body}{dialogs}</>
}

export default WebhooksPanel
