/**
 * Settings > Developer > Feature previews > **Chats that act on their own**: the
 * opt-in config switches of the event and wake work (#59689), one row each.
 *
 * Each row reads and writes its own existing config key through
 * `PATCH /api/config/kirocrew`, then refetches the shared `['kirocrewConfig']`
 * query, as `SessionControlSection` does; the route's own owner check decides who
 * may save, and a refused save reads the config again and says which way the
 * switch stands by that read, and why.
 *
 * Under its name each row says what the person gets while it is on, then that the
 * chat acts with no one watching ("On, ..."). A row that something holds back says
 * so instead, starting with the reason: "Needs the switch above: ..." (and, saved
 * on, that it is saved on), "Setup needed: ... Show me how" while the running gateway
 * has no chat wake inbox (`/api/status` `dev_switches_wake_inbox`; rows 1 and 3, a
 * link to the docs section that sets one up), or "Not in this edition: ..." on an LTS
 * build, which starts neither a chat wake inbox (`scheduling/chat_wakes.entry_error`)
 * nor the webhook inbox (`orchestrator_init.py`; rows 1, 3 and 4). A row held by setup
 * takes an "off" but no "on"; so do rows 1 and 3 while the status read is pending or
 * failed, with no setup line. An LTS row is drawn locked like the dependent row, and
 * saved on, it says so and has its own Turn off button: a saved "on" still changes
 * what the gateway admits, so it must stay clearable. The rows stay drawn, because
 * Settings search and Advanced settings link to them. Only the webhook inbox, loops,
 * Slack listening rules, wake check, webhook messages, missed message and patrol wake keys are `restart=True`; the `mcp_gateway` keys apply on
 * the running gateway, so they never take a tag. The "Restart required" tag shows only while a
 * row's saved value differs from what the gateway started with (`/api/status`
 * `dev_switches_at_start`, which reports only the switches that wait for a restart:
 * `dashboard/dev_switches_at_start.py`). Six rows are the owner's (`OwnerOnly`,
 * `config.security`): webhook messages through the chat's inbox
 * (`channel_servers.webhook_wake_inbox`, nested under the webhook inbox row as a choice under
 * it), and the last five: loops on the quiet-time schedule
 * (`channel_servers.loops_on_schedule`), listening rules for a Bot's own Slack connection
 * (`channel_servers.slack_listen_rules`), a scheduled message rechecked each time it
 * reaches the chat (`channel_servers.wake_policy_at_claim`), a repeating scheduled message
 * missed just before a start, sent once late (`channel_servers.missed_minute_at_start`), and a
 * conductor's patrol wake kept on disk (`channel_servers.patrol_wake_outbox`). An LTS build, which runs no
 * schedule, holds them as rows 1, 3 and 4 (it runs the Slack listening rules, so that row is
 * never held); the webhook messages row also takes the setup line
 * of rows 1 and 3.
 *
 * The event subscriptions row is the agent-facing `mcp_gateway` switch, not the
 * "MCP events" Feature Preview (`mcp_events`) above, which wakes Bots for channel
 * servers; its tip says who sends the message. `event_service` does nothing while
 * `resource_subscriptions.enabled` is off, so that switch, which has no other
 * control, sits right above it; the dependent row shows its own saved value.
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { type ReactNode, useState } from 'react'
import { Trans } from 'react-i18next'
import { LISTEN_RULES_DOC, docSectionHref } from '../../utils/docsLink'
import { ApiError } from '../../api/apiError'
import { api } from '../../api/client'
import ErrorNotice from '../../components/ErrorNotice'
import OwnerOnly from '../../components/OwnerOnly'
import { SettingsLink } from '../../components/SettingsLink'
import { Btn } from '../../components/ui'
import { SettingsCard, SettingsSection, SettingsToggle } from '../../components/settings'
import { RotateCcw } from 'lucide-react'
import { i18nT } from '../../i18n/t'
import { LOCKED_FEATURE_PREVIEWS, useControlLocked, useFeaturePreviewLockKnown } from '../../utils/editionLocks'
import { reportForError } from '../../utils/errorReport'

// Joined from segments, as `RemoteDispatchCard` builds its path: a dotted path whose
// first segment holds `_` reads as copy to the i18n string gate. The rows' literal
// `configKey` attributes name the same paths for the settings registry.
type DevSwitchKey =
  | 'mcp_gateway.event_subscriptions.enabled'
  | 'mcp_gateway.resource_subscriptions.enabled'
  | 'mcp_gateway.resource_subscriptions.event_service'
  | 'channel_servers.webhook_inbox'
  | 'channel_servers.loops_on_schedule'
  | 'channel_servers.slack_listen_rules'
  | 'channel_servers.wake_policy_at_claim'
  | 'channel_servers.webhook_wake_inbox'
  | 'channel_servers.missed_minute_at_start'
  | 'channel_servers.patrol_wake_outbox'
  | 'channel_servers.watches_on_events'
const eventSubscriptionsKey = ['mcp_gateway', 'event_subscriptions', 'enabled'].join('.') as DevSwitchKey
const resourceSubscriptionsKey = ['mcp_gateway', 'resource_subscriptions', 'enabled'].join('.') as DevSwitchKey
const eventServiceKey = ['mcp_gateway', 'resource_subscriptions', 'event_service'].join('.') as DevSwitchKey
const webhookInboxKey = ['channel_servers', 'webhook_inbox'].join('.') as DevSwitchKey
const loopsKey = ['channel_servers', 'loops_on_schedule'].join('.') as DevSwitchKey
const slackListenKey = ['channel_servers', 'slack_listen_rules'].join('.') as DevSwitchKey
const claimPolicyKey = ['channel_servers', 'wake_policy_at_claim'].join('.') as DevSwitchKey
const wakeWebhooksKey = ['channel_servers', 'webhook_wake_inbox'].join('.') as DevSwitchKey
const missedKey = ['channel_servers', 'missed_minute_at_start'].join('.') as DevSwitchKey
const patrolOutboxKey = ['channel_servers', 'patrol_wake_outbox'].join('.') as DevSwitchKey
const watchesKey = ['channel_servers', 'watches_on_events'].join('.') as DevSwitchKey
/** The docs section that sets up a chat inbox, for rows that need one. */
const CHAT_INBOX_DOC = 'https://github.com/kirodotdev/KiroCrew/blob/main/src/kiro_crew/docs/configuration.md#chat-inbox-for-events'

type KirocrewConfigShape = {
  mcp_gateway?: {
    event_subscriptions?: { enabled?: boolean }
    resource_subscriptions?: { enabled?: boolean; event_service?: boolean }
  }
  channel_servers?: { webhook_inbox?: boolean; loops_on_schedule?: boolean; slack_listen_rules?: boolean; wake_policy_at_claim?: boolean; webhook_wake_inbox?: boolean; missed_minute_at_start?: boolean; patrol_wake_outbox?: boolean; watches_on_events?: boolean }
}

/** Each key's saved value; anything but `true` is off, as the loader reads it. */
function savedValues(cfg: KirocrewConfigShape): Record<DevSwitchKey, boolean> {
  return Object.fromEntries([
    [eventSubscriptionsKey, cfg.mcp_gateway?.event_subscriptions?.enabled === true],
    [resourceSubscriptionsKey, cfg.mcp_gateway?.resource_subscriptions?.enabled === true],
    [eventServiceKey, cfg.mcp_gateway?.resource_subscriptions?.event_service === true],
    [webhookInboxKey, cfg.channel_servers?.webhook_inbox === true],
    [loopsKey, cfg.channel_servers?.loops_on_schedule === true],
    [slackListenKey, cfg.channel_servers?.slack_listen_rules === true],
    [claimPolicyKey, cfg.channel_servers?.wake_policy_at_claim === true],
    [wakeWebhooksKey, cfg.channel_servers?.webhook_wake_inbox === true],
    [missedKey, cfg.channel_servers?.missed_minute_at_start === true],
    [patrolOutboxKey, cfg.channel_servers?.patrol_wake_outbox === true],
    [watchesKey, cfg.channel_servers?.watches_on_events === true],
  ]) as Record<DevSwitchKey, boolean>
}

/** The row's name, for the save error that says which switch was refused. */
function switchLabel(key: DevSwitchKey): string {
  switch (key) {
    case eventSubscriptionsKey: return i18nT('pages.settings.devSwitchesSection.event_subscriptions')
    case resourceSubscriptionsKey: return i18nT('pages.settings.devSwitchesSection.resource_subscriptions')
    case eventServiceKey: return i18nT('pages.settings.devSwitchesSection.event_service')
    case webhookInboxKey: return i18nT('pages.settings.devSwitchesSection.webhook_inbox')
    case loopsKey: return i18nT('pages.settings.devSwitchesSection.loops_on_schedule')
    case slackListenKey: return i18nT('pages.settings.devSwitchesSection.slack_listen_rules')
    case claimPolicyKey: return i18nT('pages.settings.devSwitchesSection.wake_policy_at_claim')
    case wakeWebhooksKey: return i18nT('pages.settings.devSwitchesSection.webhook_wake_inbox')
    case patrolOutboxKey: return i18nT('pages.settings.devSwitchesSection.patrol_wake_outbox')
    case watchesKey: return i18nT('pages.settings.devSwitchesSection.watches_on_events')
    default: return i18nT('pages.settings.devSwitchesSection.missed_minute_at_start')
  }
}

export function DevSwitchesSection() {
  const qc = useQueryClient()
  const lts = useControlLocked(LOCKED_FEATURE_PREVIEWS)
  const lockKnown = useFeaturePreviewLockKnown()
  const cfgQ = useQuery<KirocrewConfigShape>({
    queryKey: ['kirocrewConfig'],
    queryFn: () => api.kirocrewConfig(),
  })
  // What the running gateway started with. Re-read on a timer, so a restart from
  // anywhere clears the badge once the new gateway answers.
  const startQ = useQuery({
    queryKey: ['dev-switches-at-start'],
    queryFn: async () => {
      const status = (await api.status()) as { dev_switches_at_start?: Partial<Record<DevSwitchKey, unknown>> | null; dev_switches_wake_inbox?: unknown; dev_switches_local_wake_inbox?: unknown }
      return { atStart: status.dev_switches_at_start ?? null, wakeInbox: status.dev_switches_wake_inbox, localWakeInbox: status.dev_switches_local_wake_inbox }
    },
    staleTime: 30_000,
    refetchInterval: 30_000,
  })
  // `unconfirmed`: the answer was lost, so only a fresh read can say what was saved.
  const [saveError, setSaveError] = useState<{ message: string; error: unknown; unconfirmed?: boolean } | null>(null)
  const mut = useMutation({
    mutationFn: ({ key, value }: { key: DevSwitchKey; value: boolean }) => api.patchConfig(key, value),
    // Returned, so the switches stay busy until the refetch shows the saved values:
    // a dependent row must not take a click against its prerequisite's old value.
    onSuccess: () => {
      setSaveError(null)
      return qc.invalidateQueries({ queryKey: ['kirocrewConfig'] })
    },
    // A refusal says which way the switch stands from a fresh read, not from the
    // click: a stale page may have shown a value another file has since changed.
    onError: async (err, { key, value }) => {
      const name = switchLabel(key)
      let message = i18nT('pages.settings.devSwitchesSection.failed_to_confirm', { name })
      let unconfirmed = true
      if (err instanceof ApiError) {
        try {
          const cfg = await qc.fetchQuery<KirocrewConfigShape>({ queryKey: ['kirocrewConfig'], queryFn: () => api.kirocrewConfig(), staleTime: 0 })
          message = i18nT(savedValues(cfg)[key] ? 'pages.settings.devSwitchesSection.failed_to_save_on' : 'pages.settings.devSwitchesSection.failed_to_save_off', {
            name, reason: err.message || i18nT('pages.settings.devSwitchesSection.try_again'),
          })
          unconfirmed = false
        } catch {
          // The read failed too; its own notice shows, and this one cannot say which way.
        }
      } else {
        // The answer was lost: a fresh read says whether the save landed. Only when
        // that read fails too is it unconfirmed, with a Retry.
        try {
          const cfg = await qc.fetchQuery<KirocrewConfigShape>({ queryKey: ['kirocrewConfig'], queryFn: () => api.kirocrewConfig(), staleTime: 0 })
          const now = savedValues(cfg)[key]
          if (now === value) {
            setSaveError(null)
            return
          }
          message = i18nT(now ? 'pages.settings.devSwitchesSection.failed_to_save_on' : 'pages.settings.devSwitchesSection.failed_to_save_off', {
            name, reason: i18nT('pages.settings.devSwitchesSection.try_again'),
          })
          unconfirmed = false
        } catch {
          // Still unknown: the notice says so and offers Retry.
        }
      }
      setSaveError({ message, error: err, unconfirmed })
    },
  })

  // A failed refresh keeps the last answer, which may predate a save: show none.
  const saved = cfgQ.data && !cfgQ.isError ? savedValues(cfgQ.data) : null
  // A failed refresh keeps the last answer, which may name the gateway before a
  // restart: only a successful read is compared.
  const atStart = startQ.isError ? undefined : startQ.data?.atStart
  const wakeInbox = startQ.isError ? undefined : startQ.data?.wakeInbox
  // The webhook messages row has its own: a chat inbox on this computer, the default one
  // included, which is the one test its start makes (`webhook_wake_inbox_boot.local_inbox`).
  const localWakeInbox = startQ.isError ? undefined : startQ.data?.localWakeInbox
  // An LTS build starts no chat wake inbox and no webhook inbox, so the three
  // switches that need one stay drawn (search and Advanced settings link here),
  // say why, and can only be turned off: a saved "on" still changes what the
  // gateway admits (the subscribe tool, `steer`), so it must stay clearable.
  // Until the edition is known they take no "on" either.
  const editionHeld = lts || !lockKnown
  // The Slack listening rules row needs no inbox or schedule: an LTS build runs it.
  const inboxRow = (key: DevSwitchKey) => key !== resourceSubscriptionsKey && key !== slackListenKey
  // Unknown (the status read is pending or failed) marks no row; a failed read says so.
  // A switch the status leaves out applies on the running gateway: no tag.
  const needsRestart = (key: DevSwitchKey) => {
    const start = atStart?.[key]
    if ((lts && inboxRow(key)) || !saved || typeof start !== 'boolean') return false
    return saved[key] !== start
  }
  const anyTagged = (Object.keys(saved ?? {}) as DevSwitchKey[]).some(needsRestart)
  // The row's restart tag says which way the switch goes at the next restart.
  const willRun = (key: DevSwitchKey) => !!saved?.[key]
  const badge = (key: DevSwitchKey) => (needsRestart(key) ? (
    <span
      className="inline-flex items-center gap-1 text-[10px] text-warn-text bg-warn-subtle px-1.5 py-0.5 rounded"
      data-testid="restart-required-badge"
    >
      <RotateCcw className="lucide-inline" />
      {i18nT(willRun(key) ? 'pages.settings.devSwitchesSection.turns_on_at_restart' : 'pages.settings.devSwitchesSection.turns_off_at_restart')}
    </span>
  ) : undefined)
  const toggle = (key: DevSwitchKey) => (value: boolean) => mut.mutate({ key, value })
  const busy = !cfgQ.isSuccess || mut.isPending
  const resourceOn = !!saved?.[resourceSubscriptionsKey]
  // An LTS row is drawn locked like the dependent row, so it does not look live; its
  // switch shows the saved value. Saved on, its note says what Turn off clears, and the
  // button, named for its switch, clears it: a saved "on" still changes what the
  // gateway admits.
  const ltsLine = (key: DevSwitchKey) => i18nT(saved?.[key]
    ? 'pages.settings.devSwitchesSection.lts_saved_on'
    : 'pages.settings.devSwitchesSection.lts_unavailable')
  const ltsOff = (key: DevSwitchKey) => lts && saved?.[key] && (
    <Btn
      onClick={() => mut.mutate({ key, value: false })}
      disabled={busy}
      aria-label={i18nT('pages.settings.devSwitchesSection.lts_turn_off_named', { name: switchLabel(key) })}
      data-testid={`dev-switches-lts-off-${key}`}
    >
      {i18nT('pages.settings.devSwitchesSection.lts_turn_off')}
    </Btn>
  )
  // Without a chat wake inbox the event subscriptions and waiting-updates switches
  // cannot work: they point at the setup and, as on LTS, take an "off" but no "on".
  // Unknown (pending or failed read) says nothing, but takes no "on" either: only a
  // read that shows an inbox unlocks them.
  const inboxMissing = startQ.isSuccess && wakeInbox === false && !lts
  const inboxUnconfirmed = !lts && wakeInbox !== true
  const setupNotice = (
    <Trans
      i18nKey="pages.settings.devSwitchesSection.needs_setup"
      components={{
        // eslint-disable-next-line jsx-a11y/anchor-has-content, jsx-a11y/control-has-associated-label
        docs: <a href={CHAT_INBOX_DOC} target="_blank" rel="noopener noreferrer" className="text-accent hover:underline" />,
      }}
    />
  )
  const setupLine = inboxMissing && setupNotice
  // A row held off by the switch above says in words whether it is saved on: its faded
  // switch alone does not read as on or off.
  const needsParent = i18nT(!saved?.[eventServiceKey]
    ? 'pages.settings.devSwitchesSection.needs_resource_subscriptions'
    : 'pages.settings.devSwitchesSection.needs_resource_subscriptions_saved_on')
  const heldOn = (key: DevSwitchKey) => editionHeld && !saved?.[key]
  const setupHeldOn = (key: DevSwitchKey) => inboxUnconfirmed && !saved?.[key]
  const localMissing = startQ.isSuccess && localWakeInbox === false && !lts
  const inboxOn = !!saved?.[webhookInboxKey]
  // Held by its parent, it says so by that switch's name, and whether it is saved on.
  const needsWebhookInbox = i18nT(!saved?.[wakeWebhooksKey]
    ? 'pages.settings.devSwitchesSection.needs_webhook_inbox'
    : 'pages.settings.devSwitchesSection.needs_webhook_inbox_saved_on')
  // An inbox that runs, but on another computer (the event rows have one): no setup
  // fits that, so it is named as such; with none at all, the setup line.
  const localReason = wakeInbox === true
    ? i18nT('pages.settings.devSwitchesSection.webhook_wake_inbox_not_local')
    : setupNotice
  const localHeldOn = !lts && localWakeInbox !== true && !saved?.[wakeWebhooksKey]
  // What holds a row back is drawn under the row, outside the part that fades with a
  // locked switch, at full `text-muted`, as the page's "Needs MCP events" line is; the
  // switch is described by it, so a screen reader hears the reason with the switch.
  const reasonId = (key: DevSwitchKey) => `dev-switches-reason-${key}`
  const reasonsOf = (key: DevSwitchKey, items: Array<ReactNode | null | false>) => {
    const lines = items.filter(Boolean)
    const off = ltsOff(key)
    return lines.length || off ? (
      <div id={reasonId(key)} className="flex flex-col items-start gap-1 pb-2 text-[12px] text-muted" data-testid={reasonId(key)}>
        {/* Index keys: a fixed, ordered list of lines that never reorders. */}
        {lines.map((line, i) => <div key={i}>{line}</div>)}
        {off}
      </div>
    ) : null
  }
  const rowReasons: Record<DevSwitchKey, Array<ReactNode | null | false>> = {
    [eventSubscriptionsKey]: [lts ? ltsLine(eventSubscriptionsKey) : setupLine],
    [resourceSubscriptionsKey]: [],
    [eventServiceKey]: lts ? [ltsLine(eventServiceKey)] : [!resourceOn && needsParent, setupLine],
    [webhookInboxKey]: [lts && ltsLine(webhookInboxKey)],
    [loopsKey]: [lts && ltsLine(loopsKey)],
    [slackListenKey]: [],
    [claimPolicyKey]: [lts && ltsLine(claimPolicyKey)],
    [missedKey]: [lts && ltsLine(missedKey)],
    [patrolOutboxKey]: [lts && ltsLine(patrolOutboxKey)],
    [watchesKey]: [lts && ltsLine(watchesKey)],
    [wakeWebhooksKey]: [lts ? ltsLine(wakeWebhooksKey) : !inboxOn ? needsWebhookInbox : localMissing && localReason],
  } as Record<DevSwitchKey, Array<ReactNode | null | false>>
  const describedBy = (key: DevSwitchKey) => (rowReasons[key].some(Boolean) || ltsOff(key) ? reasonId(key) : undefined)

  return (
    <SettingsSection
      title={i18nT('pages.settings.devSwitchesSection.title')}
      // What a tag means, only while a switch shows one: most switches apply at once.
      description={anyTagged ? (
        <Trans
          i18nKey="pages.settings.devSwitchesSection.restart_note"
          components={[<SettingsLink key="l" tab="about" className="text-accent hover:underline" />]}
        />
      ) : undefined}
    >
      {/* askAgent: a toggle holds no draft, so the hand-off loses nothing. */}
      {cfgQ.isError && (
        <ErrorNotice
          read
          message={i18nT('pages.settings.devSwitchesSection.failed_to_load')}
          report={reportForError(cfgQ.error)}
          askAgent
          className="mb-2"
          testId="dev-switches-config-error"
          footer={
            <Btn onClick={() => { void cfgQ.refetch() }} disabled={cfgQ.isFetching} data-testid="dev-switches-config-retry">
              {i18nT('pages.settings.devSwitchesSection.retry')}
            </Btn>
          }
        />
      )}
      {/* The saved values still show; only which of them wait for a restart is unknown. */}
      {saved && startQ.isError && (
        <ErrorNotice
          read
          message={i18nT('pages.settings.devSwitchesSection.failed_to_read_start')}
          report={reportForError(startQ.error)}
          askAgent
          className="mb-2"
          testId="dev-switches-status-error"
          footer={
            <Btn onClick={() => { void startQ.refetch() }} disabled={startQ.isFetching} data-testid="dev-switches-status-retry">
              {i18nT('pages.settings.devSwitchesSection.retry')}
            </Btn>
          }
        />
      )}
      {saveError && (
        <ErrorNotice
          message={saveError.message}
          report={reportForError(saveError.error)}
          onDismiss={() => setSaveError(null)}
          askAgent
          className="mb-2"
          testId="dev-switches-save-error"
          footer={saveError.unconfirmed ? (
            // A fresh read shows what was saved; the switch then shows it.
            <Btn
              onClick={() => { void cfgQ.refetch().then(r => { if (r.isSuccess) setSaveError(null) }) }}
              disabled={cfgQ.isFetching}
              data-testid="dev-switches-save-retry"
            >
              {i18nT('pages.settings.devSwitchesSection.retry')}
            </Btn>
          ) : undefined}
        />
      )}
      {/* No switch until the values have been read, so none shows a wrong state. */}
      {saved && (
        <SettingsCard>
          <div>
            <SettingsToggle
              label={i18nT('pages.settings.devSwitchesSection.event_subscriptions')}
              description={!inboxMissing && !lts ? i18nT('pages.settings.devSwitchesSection.event_subscriptions_effect') : undefined}
              descriptionBadge={badge(eventSubscriptionsKey)}
              describedBy={describedBy(eventSubscriptionsKey)}
              checked={saved[eventSubscriptionsKey]}
              disabled={lts || heldOn(eventSubscriptionsKey) || setupHeldOn(eventSubscriptionsKey)}
              onChange={toggle(eventSubscriptionsKey)}
              busy={busy}
              configKey="mcp_gateway.event_subscriptions.enabled"
            />
            {reasonsOf(eventSubscriptionsKey, rowReasons[eventSubscriptionsKey])}
          </div>
          <SettingsToggle
            label={i18nT('pages.settings.devSwitchesSection.resource_subscriptions')}
            description={i18nT('pages.settings.devSwitchesSection.resource_subscriptions_effect')}
            descriptionBadge={badge(resourceSubscriptionsKey)}
            checked={saved[resourceSubscriptionsKey]}
            onChange={toggle(resourceSubscriptionsKey)}
            busy={busy}
            configKey="mcp_gateway.resource_subscriptions.enabled"
          />
          {/* Locked while the switch above is off: the switch shows its own saved
              value, and its reason says it works only while that switch is on. A
              missing setup adds its own line after that one. */}
          <div>
            <SettingsToggle
              label={i18nT('pages.settings.devSwitchesSection.event_service')}
              description={!lts && resourceOn && !inboxMissing ? i18nT('pages.settings.devSwitchesSection.event_service_effect') : undefined}
              descriptionBadge={badge(eventServiceKey)}
              describedBy={describedBy(eventServiceKey)}
              checked={saved[eventServiceKey]}
              disabled={lts || (editionHeld ? heldOn(eventServiceKey) : !resourceOn || setupHeldOn(eventServiceKey))}
              onChange={toggle(eventServiceKey)}
              busy={busy}
              configKey="mcp_gateway.resource_subscriptions.event_service"
            />
            {reasonsOf(eventServiceKey, rowReasons[eventServiceKey])}
          </div>
          <div>
            <SettingsToggle
              label={i18nT('pages.settings.devSwitchesSection.webhook_inbox')}
              description={!lts ? i18nT('pages.settings.devSwitchesSection.webhook_inbox_effect') : undefined}
              descriptionBadge={badge(webhookInboxKey)}
              describedBy={describedBy(webhookInboxKey)}
              checked={saved[webhookInboxKey]}
              disabled={lts || heldOn(webhookInboxKey)}
              onChange={toggle(webhookInboxKey)}
              busy={busy}
              configKey="channel_servers.webhook_inbox"
            />
            {reasonsOf(webhookInboxKey, rowReasons[webhookInboxKey])}
          </div>
          {/* A choice under the row above, drawn nested under it: where the messages
              that switch keeps wait. It takes an "on" only while that switch is on (the
              waiting-updates row's pattern, saved-on case included), and only one reason
              shows, the first missing step. The owner's (`config.security`): on, other
              programs' messages run later with no one watching. An LTS build holds it as
              the inbox rows are. */}
          <OwnerOnly action="config.security">
            <div className="ml-6 border-l-2 border-[var(--border)] pl-4" data-testid="dev-switches-webhook-wake-inbox-child">
              <SettingsToggle
                label={i18nT('pages.settings.devSwitchesSection.webhook_wake_inbox')}
                description={!lts && inboxOn && !localMissing ? i18nT('pages.settings.devSwitchesSection.webhook_wake_inbox_effect') : undefined}
                // Held by its parent, a saved change does not turn anything on at a restart.
                descriptionBadge={inboxOn ? badge(wakeWebhooksKey) : undefined}
                describedBy={describedBy(wakeWebhooksKey)}
                checked={saved[wakeWebhooksKey]}
                disabled={lts || (editionHeld ? heldOn(wakeWebhooksKey) : !inboxOn || localHeldOn)}
                onChange={toggle(wakeWebhooksKey)}
                busy={busy}
                configKey="channel_servers.webhook_wake_inbox"
              />
              {reasonsOf(wakeWebhooksKey, rowReasons[wakeWebhooksKey])}
            </div>
          </OwnerOnly>
          {/* The owner's (`config.security`): it picks which rights new loops' wakes
              run with. An LTS build runs no schedule, so it is held as the inbox rows are.
              */}
          <OwnerOnly action="config.security" message={i18nT('pages.settings.devSwitchesSection.loops_on_schedule_owner_only')}>
            <div>
              <SettingsToggle
                label={i18nT('pages.settings.devSwitchesSection.loops_on_schedule')}
                description={!lts ? i18nT('pages.settings.devSwitchesSection.loops_on_schedule_effect') : undefined}
                descriptionBadge={badge(loopsKey)}
                describedBy={describedBy(loopsKey)}
                checked={saved[loopsKey]}
                disabled={lts || heldOn(loopsKey)}
                onChange={toggle(loopsKey)}
                busy={busy}
                configKey="channel_servers.loops_on_schedule"
              />
              {reasonsOf(loopsKey, rowReasons[loopsKey])}
            </div>
          </OwnerOnly>
          {/* The owner's (`config.security`): it picks whom a Bot's own Slack connection hears
              and whether its replies there ask first. It needs no schedule or inbox, so an
              LTS build runs it and does not hold it. */}
          <OwnerOnly action="config.security">
            <SettingsToggle
              label={i18nT('pages.settings.devSwitchesSection.slack_listen_rules')}
              description={
                <Trans
                  i18nKey="pages.settings.devSwitchesSection.slack_listen_rules_effect"
                  // eslint-disable-next-line jsx-a11y/anchor-has-content, jsx-a11y/control-has-associated-label
                  components={{ docs: <a href={docSectionHref(LISTEN_RULES_DOC) ?? undefined} target="_blank" rel="noopener noreferrer" className="text-accent hover:underline" /> }}
                />
              }
              descriptionBadge={badge(slackListenKey)}
              checked={saved[slackListenKey]}
              onChange={toggle(slackListenKey)}
              busy={busy}
              configKey="channel_servers.slack_listen_rules"
            />
          </OwnerOnly>
          {/* The owner's (`config.security`): it picks when a scheduled message is checked
              against policy. An LTS build runs no schedule, so it is held as the inbox rows are. */}
          <OwnerOnly action="config.security">
            <div>
              <SettingsToggle
                label={i18nT('pages.settings.devSwitchesSection.wake_policy_at_claim')}
                description={!lts ? i18nT('pages.settings.devSwitchesSection.wake_policy_at_claim_effect') : undefined}
                descriptionBadge={badge(claimPolicyKey)}
                describedBy={describedBy(claimPolicyKey)}
                checked={saved[claimPolicyKey]}
                disabled={lts || heldOn(claimPolicyKey)}
                onChange={toggle(claimPolicyKey)}
                busy={busy}
                configKey="channel_servers.wake_policy_at_claim"
              />
              {reasonsOf(claimPolicyKey, rowReasons[claimPolicyKey])}
            </div>
          </OwnerOnly>
          {/* The owner's (`config.security`): it lets a schedule missed just before a start
              wake its chat, late. An LTS build runs no schedule, so it is held as the inbox rows are. */}
          <OwnerOnly action="config.security">
            <div>
              <SettingsToggle
                label={i18nT('pages.settings.devSwitchesSection.missed_minute_at_start')}
                description={!lts ? i18nT('pages.settings.devSwitchesSection.missed_minute_at_start_effect') : undefined}
                descriptionBadge={badge(missedKey)}
                describedBy={describedBy(missedKey)}
                checked={saved[missedKey]}
                disabled={lts || heldOn(missedKey)}
                onChange={toggle(missedKey)}
                busy={busy}
                configKey="channel_servers.missed_minute_at_start"
              />
              {reasonsOf(missedKey, rowReasons[missedKey])}
            </div>
          </OwnerOnly>
          {/* The owner's (`config.security`): on, a conductor's patrol wake waits on disk
              and is sent again after a restart. Held on an LTS build as the rows above. */}
          <OwnerOnly action="config.security">
            <div>
              <SettingsToggle
                label={i18nT('pages.settings.devSwitchesSection.patrol_wake_outbox')}
                description={!lts ? i18nT('pages.settings.devSwitchesSection.patrol_wake_outbox_effect') : undefined}
                descriptionBadge={badge(patrolOutboxKey)}
                describedBy={describedBy(patrolOutboxKey)}
                checked={saved[patrolOutboxKey]}
                disabled={lts || heldOn(patrolOutboxKey)}
                onChange={toggle(patrolOutboxKey)}
                busy={busy}
                configKey="channel_servers.patrol_wake_outbox"
              />
              {reasonsOf(patrolOutboxKey, rowReasons[patrolOutboxKey])}
            </div>
          </OwnerOnly>
          {/* The owner's (`config.security`): it picks which engine new pull request
              watches run on, and so which rights their wakes run with. */}
          <OwnerOnly action="config.security">
            <div>
              <SettingsToggle
                label={i18nT('pages.settings.devSwitchesSection.watches_on_events')}
                description={!lts ? i18nT('pages.settings.devSwitchesSection.watches_on_events_effect') : undefined}
                hint={!lts ? i18nT('pages.settings.devSwitchesSection.watches_on_events_hint') : undefined}
                descriptionBadge={badge(watchesKey)}
                describedBy={describedBy(watchesKey)}
                checked={saved[watchesKey]}
                disabled={lts || heldOn(watchesKey)}
                onChange={toggle(watchesKey)}
                busy={busy}
                configKey="channel_servers.watches_on_events"
              />
              {reasonsOf(watchesKey, rowReasons[watchesKey])}
            </div>
          </OwnerOnly>
        </SettingsCard>
      )}
    </SettingsSection>
  )
}
