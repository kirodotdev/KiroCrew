/**
 * A note the gateway wrote names its dashboard copy (`i18n.id`), so the bell
 * reads in the dashboard's language. A note whose id the dashboard holds no copy
 * for shows the English it was stored with.
 */
import { describe, it, expect, afterEach } from 'vitest'
import { screen } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import NotificationCard from '../components/notifications/NotificationCard'
import { i18next } from '../i18n/all'
import zh from '../i18n/locales/zh-CN.json'
import type { Notification } from '../types'

const note = (over: Partial<Notification> = {}): Notification => ({
  kind: 'agent',
  ts: '2026-11-06T10:00:00Z',
  title: 'Conversation paused: turn limit',
  body: 'A discord conversation reached its turn ceiling and is paused. Reset it from the dashboard to continue.',
  i18n: { id: 'turn_limit', params: { surface: 'discord' } },
  ...over,
})

describe('a gateway-written note', () => {
  afterEach(async () => { await i18next.changeLanguage('en') })

  // The turn-limit, default-model and folder Default agent notes.
  it.each(['turn_limit', 'default_model_applied', 'default_model_failed', 'folder_agent_label', 'folder_agent_key'] as const)('renders the %s copy in the dashboard language', async (id) => {
    await i18next.changeLanguage('zh-CN')
    renderWithProviders(<NotificationCard n={note({ i18n: { id, params: { surface: 'discord', folders: 'Jira Tickets (jira-ticket)' } } })} />)
    const copy = zh.components.notifications.systemNote
    const body = copy[`${id}_body`].replace('{{surface}}', 'discord').replace('{{productName}}', 'Kiro Crew')
      .replace('{{folders}}', 'Jira Tickets (jira-ticket)')
    expect(screen.getByText(copy[`${id}_title`])).toBeInTheDocument()
    expect(screen.getByText(body.slice(0, 140))).toBeInTheDocument()
  })

  it.each([
    ['cron_script_offer_same', { name: 'Inbox check', runs: 5, repeated: 5 }],
    ['cron_script_offer_same_bot', { name: 'Inbox check', runs: 5, repeated: 5, bot: 'Scout' }],
    ['cron_script_offer_noop', { name: 'Inbox check', runs: 5, repeated: 4 }],
    ['cron_script_offer_noop_bot', { name: 'Inbox check', runs: 5, repeated: 4, bot: 'Scout' }],
  ] as const)('renders the %s offer copy in the dashboard language', async (id, params) => {
    await i18next.changeLanguage('zh-CN')
    renderWithProviders(<NotificationCard n={note({ title: 'English title', body: 'English body', i18n: { id, params } })} />)
    const copy = zh.components.notifications.systemNote
    const fill = (text: string) => Object.entries(params).reduce(
      (value, [name, replacement]) => value.replaceAll(`{{${name}}}`, String(replacement)),
      text,
    )
    expect(screen.getByText(fill(copy.cron_script_offer_title))).toBeInTheDocument()
    expect(screen.getByText(fill(copy[`${id}_body`]).slice(0, 140))).toBeInTheDocument()
  })

  // A chat that stopped: one shared title, a body per way the turn died.
  it.each([
    'chat_stopped_signed_out', 'chat_stopped_error', 'chat_stopped_connection_dropped', 'chat_stopped_agent_restarting',
    'chat_stopped_unrecovered', 'chat_stopped_busy', 'chat_stopped_refused', 'chat_stopped_stalled',
    'chat_stopped_time_limit', 'chat_stopped_step_limit',
  ] as const)('renders the %s copy in the dashboard language', async (id) => {
    await i18next.changeLanguage('zh-CN')
    renderWithProviders(<NotificationCard n={note({ title: '⚠️ A chat stopped', body: 'English body', i18n: { id } })} />)
    const copy = zh.components.notifications.systemNote
    expect(screen.getByText(copy.chat_stopped_title)).toBeInTheDocument()
    expect(screen.getByText(copy[`${id}_body`])).toBeInTheDocument()
  })

  // Tabs that left the sidebar for History: one shared title, a body per path, counted.
  const history = { count: 3, days: 7, limit: 500 }
  const fill = (text: string) => text.replace('{{count}}', '3').replace('{{days}}', '7').replace('{{limit}}', '500')

  it.each(['moved_to_history_startup', 'moved_to_history_idle'] as const)('renders the %s copy in the dashboard language', async (id) => {
    await i18next.changeLanguage('zh-CN')
    renderWithProviders(<NotificationCard n={note({ title: 'Sessions moved to History', body: 'English body', i18n: { id, params: history } })} />)
    const copy = zh.components.notifications.systemNote
    expect(screen.getByText(copy.moved_to_history_title)).toBeInTheDocument()
    expect(screen.getByText(fill(copy[`${id}_body_other`]).slice(0, 140))).toBeInTheDocument()
  })

  it('picks the form its count needs', () => {
    renderWithProviders(<NotificationCard n={note({ title: 'Sessions moved to History', body: 'English body', i18n: { id: 'moved_to_history_idle', params: { ...history, count: 1 } } })} />)
    expect(screen.getByText(/^Archived 1 session idle past the 7-day mark/)).toBeInTheDocument()
  })

  // The conductor mode migration notes: chats that did not move, and an unusable agent name.
  it.each([
    ['crew_mode_chats_not_moved', { target: 'better-conductor', names: 'r1 (agent_choice_unavailable)' }],
    ['crew_mode_agent_unusable', { configured: 'typo-conductr', why: 'agent_not_found', fallback: 'kirocrew-conductor' }],
  ] as const)('renders the %s copy in the dashboard language', async (id, params) => {
    await i18next.changeLanguage('zh-CN')
    renderWithProviders(<NotificationCard n={note({ title: 'English title', body: 'English body', i18n: { id, params } })} />)
    const copy = zh.components.notifications.systemNote
    const body = Object.entries(params).reduce((text, [k, v]) => text.replace(`{{${k}}}`, v), copy[`${id}_body`])
      .replace('{{productName}}', 'Kiro Crew')
    expect(screen.getByText(copy[`${id}_title`])).toBeInTheDocument()
    expect(screen.getByText(body.slice(0, 140))).toBeInTheDocument()
  })

  // A heartbeat result: the title is the copy; the body, the task and its result, is shown as stored.
  it('renders the heartbeat_result title in the dashboard language and keeps its body', async () => {
    await i18next.changeLanguage('zh-CN')
    renderWithProviders(<NotificationCard n={note({ kind: 'heartbeat', title: 'Heartbeat', body: 'check the deploy\n\nAll green', i18n: { id: 'heartbeat_result' } })} />)
    expect(screen.getByText(zh.components.notifications.systemNote.heartbeat_result_title)).toBeInTheDocument()
    expect(screen.getByText('check the deploy · All green')).toBeInTheDocument()
  })

  // A damaged knowledge library was moved aside: the body names the file it was kept as.
  it('renders the knowledge_reset copy in the dashboard language', async () => {
    await i18next.changeLanguage('zh-CN')
    const file = 'knowledge.db.corrupt-20261202T040000.123456Z-4242'
    renderWithProviders(<NotificationCard n={note({ title: 'Knowledge library was reset', body: 'English body', i18n: { id: 'knowledge_reset', params: { file } } })} />)
    const copy = zh.components.notifications.systemNote
    expect(screen.getByText(copy.knowledge_reset_title)).toBeInTheDocument()
    expect(screen.getByText(copy.knowledge_reset_body.replace('{{file}}', file))).toBeInTheDocument()
  })

  // A user's skill that lost its name to a built-in: the copy names the skill and the folder it moved to.
  it('renders the skill_set_aside copy in the dashboard language', async () => {
    await i18next.changeLanguage('zh-CN')
    const params = { name: 'web-verify', path: '/srv/crew/skills/.web-verify.user-backup' }
    renderWithProviders(<NotificationCard n={note({ kind: 'skills', title: 'English title', body: 'English body', i18n: { id: 'skill_set_aside', params } })} />)
    const copy = zh.components.notifications.systemNote
    const body = copy.skill_set_aside_body.replace('{{name}}', params.name).replace('{{path}}', params.path)
    expect(screen.getByText(copy.skill_set_aside_title.replace('{{name}}', params.name))).toBeInTheDocument()
    expect(screen.getByText(body.slice(0, 140))).toBeInTheDocument()
  })

  // The KAS telemetry opt-out the engine does not confirm: fixed copy, no params.
  it('renders the kas_telemetry_unconfirmed copy in the dashboard language', async () => {
    await i18next.changeLanguage('zh-CN')
    renderWithProviders(<NotificationCard n={note({ title: 'English title', body: 'English body', i18n: { id: 'kas_telemetry_unconfirmed' } })} />)
    const copy = zh.components.notifications.systemNote
    expect(screen.getByText(copy.kas_telemetry_unconfirmed_title.replace('{{productName}}', 'Kiro Crew'))).toBeInTheDocument()
    expect(screen.getByText(copy.kas_telemetry_unconfirmed_body.replaceAll('{{productName}}', 'Kiro Crew').slice(0, 140))).toBeInTheDocument()
  })

  // Bots that left Kiro Agent to follow the Settings harness: the copy names that harness.
  it('renders the bots_follow_settings_harness copy in the dashboard language', async () => {
    await i18next.changeLanguage('zh-CN')
    renderWithProviders(<NotificationCard n={note({ title: 'English title', body: 'English body', i18n: { id: 'bots_follow_settings_harness', params: { harness: 'Claude Code' } } })} />)
    const copy = zh.components.notifications.systemNote
    expect(screen.getByText(copy.bots_follow_settings_harness_title.replace('{{harness}}', 'Claude Code'))).toBeInTheDocument()
    expect(screen.getByText(copy.bots_follow_settings_harness_body.replace('{{harness}}', 'Claude Code').slice(0, 140))).toBeInTheDocument()
  })

  // Unattended app tasks that moved to Kiro Agent: the copy names the app whose task ran.
  it('renders the unattended_tasks_on_kas copy in the dashboard language', async () => {
    await i18next.changeLanguage('zh-CN')
    renderWithProviders(<NotificationCard n={note({ title: 'English title', body: 'English body', i18n: { id: 'unattended_tasks_on_kas', params: { app: 'demo-app' } } })} />)
    const copy = zh.components.notifications.systemNote
    expect(screen.getByText(copy.unattended_tasks_on_kas_title)).toBeInTheDocument()
    expect(screen.getByText(copy.unattended_tasks_on_kas_body.replace('{{app}}', 'demo-app').slice(0, 140))).toBeInTheDocument()
  })

  // A terminal shell that exited non-zero: one shared title, a body per way it ended.
  it.each([
    ['terminal_exited_code', { code: 137 }],
    ['terminal_exited_signal', { signal: 'SIGKILL' }],
    ['terminal_exited_signal_number', { signal: 250 }],
  ] as const)('renders the %s copy in the dashboard language', async (id, params) => {
    await i18next.changeLanguage('zh-CN')
    renderWithProviders(<NotificationCard n={note({ kind: 'terminal', title: 'English title', body: 'English body', i18n: { id, params } })} />)
    const copy = zh.components.notifications.systemNote
    const [name, value] = Object.entries(params)[0]
    expect(screen.getByText(copy.terminal_exited_title)).toBeInTheDocument()
    expect(screen.getByText(copy[`${id}_body`].replace(`{{${name}}}`, String(value)))).toBeInTheDocument()
  })

  // A chat's Trust or Read that a restart kept or turned off, named by the chat's title.
  it.each([
    'trust_kept_after_restart', 'reads_kept_after_restart', 'trust_turned_off_by_restart', 'reads_turned_off_by_restart',
  ] as const)('renders the %s copy in the dashboard language', async (id) => {
    await i18next.changeLanguage('zh-CN')
    renderWithProviders(<NotificationCard n={note({ title: 'English title', body: 'English body', i18n: { id, params: { chat: 'Nightly monitor loop' } } })} />)
    const copy = zh.components.notifications.systemNote
    const body = copy[`${id}_body`].replace('{{chat}}', 'Nightly monitor loop').replaceAll('{{productName}}', 'Kiro Crew')
    expect(screen.getByText(copy[`${id}_title`])).toBeInTheDocument()
    expect(screen.getByText(body.slice(0, 140))).toBeInTheDocument()
  })

  // Many chats a restart turned off share one note: the one-chat title, a counted body.
  it.each([
    ['trust_turned_off_in_chats', 'trust_turned_off_by_restart'],
    ['reads_turned_off_in_chats', 'reads_turned_off_by_restart'],
  ] as const)('renders the %s copy with its count', async (id, titleId) => {
    await i18next.changeLanguage('zh-CN')
    renderWithProviders(<NotificationCard n={note({ title: 'English title', body: 'English body', i18n: { id, params: { count: 149 } } })} />)
    const copy = zh.components.notifications.systemNote
    const body = copy[`${id}_body_other`].replace('{{count}}', '149').replaceAll('{{productName}}', 'Kiro Crew')
    expect(screen.getByText(copy[`${titleId}_title`])).toBeInTheDocument()
    expect(screen.getByText(body.slice(0, 140))).toBeInTheDocument()
  })

  // A plural form can serve counts other than one (Russian picks it for 21), so every
  // counted body sends the reader to each chat, never to one.
  it.each(['trust_turned_off_in_chats', 'reads_turned_off_in_chats'] as const)(
    'renders the %s copy for 21 chats in Russian as a note about each chat',
    async (id) => {
      await i18next.changeLanguage('ru')
      const body = i18next.t(`components.notifications.systemNote.${id}_body`, { count: 21, productName: 'Kiro Crew' })
      expect(body).toContain('21 чат ')
      expect(body).toContain('в каждом чате')
    },
  )

  // Auto-approve that a restart kept: one shared title, a body for a grant with no end and one with time left.
  it.each([
    ['auto_approve_kept_until_stop', {}],
    ['auto_approve_kept_timed', { minutes: 42 }],
  ] as const)('renders the %s copy in the dashboard language', async (id, params) => {
    await i18next.changeLanguage('zh-CN')
    renderWithProviders(<NotificationCard n={note({ kind: 'safety', title: 'English title', body: 'English body', i18n: { id, params } })} />)
    const copy = zh.components.notifications.systemNote
    const body = copy[`${id}_body`].replace('{{minutes}}', '42').replaceAll('{{productName}}', 'Kiro Crew')
    expect(screen.getByText(copy.auto_approve_kept_title)).toBeInTheDocument()
    expect(screen.getByText(body)).toBeInTheDocument()
  })

  // Auto-approve that a restart dropped: one shared title, a body per unit of the time it had left.
  it.each([
    ['auto_approve_dropped_hours', { source: 'dashboard', hours: 2 }],
    ['auto_approve_dropped_minutes', { source: 'dashboard', minutes: 30 }],
  ] as const)('renders the %s copy in the dashboard language', async (id, params) => {
    await i18next.changeLanguage('zh-CN')
    renderWithProviders(<NotificationCard n={note({ kind: 'safety', title: 'English title', body: 'English body', i18n: { id, params } })} />)
    const copy = zh.components.notifications.systemNote
    const body = Object.entries(params)
      .reduce((text, [name, value]) => text.replace(`{{${name}}}`, String(value)), copy[`${id}_body`])
      .replaceAll('{{productName}}', 'Kiro Crew')
    expect(screen.getByText(copy.auto_approve_dropped_title)).toBeInTheDocument()
    expect(screen.getByText(body.slice(0, 140))).toBeInTheDocument()
  })

  // Auto-approve that expired while monitor loops ran: one shared title, a body per wording, counted.
  it.each(['auto_approve_expired_unattended', 'auto_approve_expired_unattended_policy'] as const)('renders the %s copy in the dashboard language', async (id) => {
    await i18next.changeLanguage('zh-CN')
    renderWithProviders(<NotificationCard n={note({ kind: 'safety_override', title: 'English title', body: 'English body', i18n: { id, params: { loops: 2 } } })} />)
    const copy = zh.components.notifications.systemNote
    expect(screen.getByText(copy.auto_approve_expired_unattended_title)).toBeInTheDocument()
    expect(screen.getByText(copy[`${id}_body`].replace('{{loops}}', '2').slice(0, 140))).toBeInTheDocument()
  })

  // A resource subscription that used its wakes for the day: the copy names it, its server, the limit and the day.
  it('renders the resource_wake_budget_paused copy in the dashboard language', async () => {
    await i18next.changeLanguage('zh-CN')
    const params = { subscription: 'rsub_0000000000000007', server: 'crux', limit: 48, day: '2026-12-11' }
    renderWithProviders(<NotificationCard n={note({ title: 'English title', body: 'English body', i18n: { id: 'resource_wake_budget_paused', params } })} />)
    const copy = zh.components.notifications.systemNote
    const body = Object.entries(params).reduce((text, [name, value]) => text.replace(`{{${name}}}`, String(value)), zh.pages.chat.gatewayNotice.resource_wake_budget_paused)
    expect(screen.getByText(copy.resource_wake_budget_paused_title)).toBeInTheDocument()
    expect(screen.getByText(body.slice(0, 140))).toBeInTheDocument()
  })

  // An overnight restart that came back on the version it left: the copy names the version it did not install.
  it('renders the overnight_update_not_installed copy in the dashboard language', async () => {
    await i18next.changeLanguage('zh-CN')
    renderWithProviders(<NotificationCard n={note({ kind: 'update', title: 'English title', body: 'English body', i18n: { id: 'overnight_update_not_installed', params: { version: '0.16.0' } } })} />)
    const copy = zh.components.notifications.systemNote
    const title = copy.overnight_update_not_installed_title.replace('{{productName}}', 'Kiro Crew').replace('{{version}}', '0.16.0')
    expect(screen.getByText(title)).toBeInTheDocument()
    expect(screen.getByText(copy.overnight_update_not_installed_body.replace('{{productName}}', 'Kiro Crew'))).toBeInTheDocument()
  })

  // A send owed to a linked Slack thread that a failed Slack reconnect left with no client: one copy per send.
  it.each(['slack_reply_not_delivered', 'slack_approval_not_posted', 'slack_thread_not_tidied'] as const)('renders the %s copy in the dashboard language', async (id) => {
    await i18next.changeLanguage('zh-CN')
    renderWithProviders(<NotificationCard n={note({ title: 'English title', body: 'English body', i18n: { id } })} />)
    const copy = zh.components.notifications.systemNote
    expect(screen.getByText(copy[`${id}_title`])).toBeInTheDocument()
    expect(screen.getByText(copy[`${id}_body`])).toBeInTheDocument()
  })

  // A held Slack message a failed Slack reconnect left undelivered: one copy per kind of message and of place, one title.
  it.each([
    'slack_undelivered_text_named', 'slack_undelivered_text_dm', 'slack_undelivered_text_channel',
    'slack_undelivered_voice_memo_named', 'slack_undelivered_voice_memo_dm', 'slack_undelivered_voice_memo_channel',
    'slack_undelivered_attachment_named', 'slack_undelivered_attachment_dm', 'slack_undelivered_attachment_channel',
    'slack_undelivered_message_named', 'slack_undelivered_message_dm', 'slack_undelivered_message_channel',
  ] as const)('renders the %s copy in the dashboard language', async (id) => {
    await i18next.changeLanguage('zh-CN')
    const params = { text: 'deploy now', channel: 'general' }
    renderWithProviders(<NotificationCard n={note({ title: 'English title', body: 'English body', i18n: { id, params } })} />)
    const copy = zh.components.notifications.systemNote
    const body = copy[`${id}_body`].replace('{{text}}', params.text).replace('{{channel}}', params.channel)
    expect(screen.getByText(copy.slack_undelivered_title)).toBeInTheDocument()
    expect(screen.getByText(body.slice(0, 140))).toBeInTheDocument()
  })

  it.each(['not_a_copy', 'constructor'])('keeps the stored English for the id %s', async (id) => {
    await i18next.changeLanguage('zh-CN')
    renderWithProviders(<NotificationCard n={note({ title: 'Build finished', body: '42 rows', i18n: { id } })} />)
    expect(screen.getByText('Build finished')).toBeInTheDocument()
    expect(screen.getByText('42 rows')).toBeInTheDocument()
  })
})
