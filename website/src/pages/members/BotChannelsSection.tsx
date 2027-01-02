import { useOwnerOnlyAction } from '../../hooks/sharedCrew/useOwnerOnlyAction'
import OwnerOnly from '../../components/OwnerOnly'
import { Fragment, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Trans, useTranslation } from 'react-i18next'
import { LISTEN_RULES_DOC, docSectionHref } from '../../utils/docsLink'
import { SettingsLink } from '../../components/SettingsLink'
import { Link, useNavigate } from 'react-router-dom'
import { Ban, ChevronRight, ExternalLink, FlaskConical, Plus } from 'lucide-react'
import { api } from '../../api/client'
import type { BotChannelConnection, BotChannelSave, BotChannelSender, BotChannelsRead } from '../../api/client/agents'
import { ApiError, apiErrorCode } from '../../api/apiError'
import { Btn, Input, PanelSectionHeader } from '../../components/ui'
import ErrorNotice from '../../components/ErrorNotice'
import { ChannelBrandIcon } from '../../components/ChannelBrandIcon'
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '../../components/ui/collapsible'
import { Dialog, DialogBody, DialogContent, DialogFooter, DialogHeader, DialogTitle } from '../../components/ui/dialog'
import { usePreviewFlag } from '../../hooks/usePreviewFlag'
import { useRestartRefusal } from '../../hooks/useRestartRefusal'
import { PREVIEW_MCP_EVENTS, PREVIEW_SLACK_V2, PREVIEW_WECOM_V2 } from '../../utils/previewFlags'
import { LOCKED_FEATURE_PREVIEWS, useControlLocked } from '../../utils/editionLocks'
import { WorkConfirmDeclined } from '../../utils/workInFlight'
import { fmtList, fmtNumber } from '../../i18n/format'
import { RestartGatewayButton } from '../settings/AboutPanelUpdateFlow'
import { parseAddInput } from '../settings/slackMemberInput'
import BotChannelWecomNotes from './BotChannelWecomNotes'
import { Row, RowGroup, RowIcon, RowText } from './profileRow'
import { slackChannelCreateAppUrl } from './slackChannelManifest'

type TFn = ReturnType<typeof useTranslation>['t']

/** A chat user id's shape, as the fields' placeholder: an id, not copy. */
export const ID_EXAMPLE = 'U0123ABC'
/** A channel id's shape, as its field's placeholder. */
export const CHANNEL_ID_EXAMPLE = 'C0123ABC'

/** The chat apps the page can set up, with the tokens each takes, in row order.
 *  The server's catalog (`kiro_crew/bot_channels.py`) is the authority; a type it
 *  lists that this table does not know is not offered. */
/** The scope Socket Mode needs on the app-level token, as SlackSetupWizard names it
 *  (not imported: that would pull the whole wizard into this chunk). */
const APP_TOKEN_SCOPE = 'connections:write'

type TokenForm = { id: string; label: (t: TFn) => string; where: (t: TFn) => string; prefix: string }

/** One chat app's dialog. The optional fields replace Slack's words and ids. */
type ChannelForm = {
  label: (t: TFn) => string
  tokens: TokenForm[]
  createAppUrl?: (name: string) => string
  /** A user id's shape, as the placeholder. */
  idExample?: string
  sendersHint?: (t: TFn) => string
  /** What the listed senders may do while the Bot is on Trust. */
  trustHint: (t: TFn) => string
  /** Slack: other bots post there (the bot turn limit), and the Bot lists its channels
   *  and its owner. Another chat app has none of these, so the dialog shows none of
   *  their fields or hints. */
  slackRules?: boolean
  /** What a refused id reads as, for senders, owner and conversations alike. */
  idError?: (t: TFn) => string
  /** The list may be saved empty: the Bot then hears nobody, and the row shows the
   *  ids its server refused, so an owner finds their own. */
  sendersOptional?: boolean
  /** The row's line while its server keeps failing to reach this chat app. */
  unreachable: (t: TFn) => string
}

export const CHANNEL_FORMS: Record<string, ChannelForm> = {
  slack: {
    label: (t) => t('pages.membersPage.bot_channels_slack'),
    createAppUrl: slackChannelCreateAppUrl,
    trustHint: (t) => t('pages.membersPage.bot_channels_senders_trust_hint', { trust: t('components.approvalModePicker.trust_label') }),
    slackRules: true,
    // Where each token is found: the Slack setup wizard's own steps.
    tokens: [
      { id: 'bot_token', label: (t) => t('pages.membersPage.bot_channels_bot_token'), where: (t) => t('pages.settings.slackWizard.bot_token_body'), prefix: 'xoxb-' },
      { id: 'app_token', label: (t) => t('pages.membersPage.bot_channels_app_token'), where: (t) => t('pages.settings.slackWizard.app_token_body', { scope: APP_TOKEN_SCOPE }), prefix: 'xapp-' },
    ],
    unreachable: (t) => t('pages.membersPage.bot_channels_status_unreachable_slack'),
  },
  wecom: {
    label: (t) => t('pages.membersPage.bot_channels_wecom'),
    tokens: [
      { id: 'bot_id', label: (t) => t('pages.membersPage.bot_channels_wecom_bot_id'), where: (t) => t('pages.membersPage.bot_channels_wecom_bot_id_where'), prefix: '' },
      { id: 'secret', label: (t) => t('pages.membersPage.bot_channels_wecom_secret'), where: (t) => t('pages.membersPage.bot_channels_wecom_secret_where'), prefix: '' },
    ],
    // A shape, not a value: a name that looks real reads as one already saved.
    idExample: 'user_id',
    sendersHint: (t) => t('pages.membersPage.bot_channels_wecom_senders_hint'),
    trustHint: (t) => t('pages.membersPage.bot_channels_wecom_senders_trust_hint', { trust: t('components.approvalModePicker.trust_label') }),
    idError: (t) => t('pages.membersPage.bot_channels_wecom_err_ids'),
    sendersOptional: true,
    unreachable: (t) => t('pages.membersPage.bot_channels_status_unreachable'),
  },
}

/** How often the group asks the host again which connections run. */
const RESTART_POLL_MS = 15_000

/** Whether the entry references a stored token for field *id* (`has_<id>`). */
export const hasToken = (c: BotChannelConnection, id: string) =>
  (c as unknown as Record<string, unknown>)[`has_${id}`] === true

/**
 * Saved over the relay, then the transport went back to socket: the host does not
 * start an entry missing a token, so no restart connects it. Only an entry this
 * page wrote: a hand-written one may load its tokens from a file instead.
 */
export const needsTokens = (c: BotChannelConnection, slackRelay: boolean) =>
  c.needs_tokens === true && !(slackRelay && c.channel_type === 'slack')

export const waitsForRestart = (c: BotChannelConnection, slackRelay: boolean) =>
  c.valid && c.restart_needed && !needsTokens(c, slackRelay)

/** Over the relay a Slack Bot needs a channel id: the relay carries no direct message (D…). */
export const relayListens = (ids: Iterable<string>) => [...ids].some((id) => !id.startsWith('D'))

export const botChannelsQueryKey = (slug: string, member: string) => ['bot-channels', slug, member] as const

/** What a Slack entry that stores listening rules hears, by whether the gateway reads
 *  them now (`listen_state`): the one step that helps, or none over the relay. */
const LISTEN_NOTES = {
  active: 'pages.membersPage.bot_channels_listen_rules_active',
  off: 'pages.membersPage.bot_channels_listen_rules_off',
  waiting: 'pages.membersPage.bot_channels_listen_rules_waiting',
  relay: 'pages.membersPage.bot_channels_listen_rules_relay',
  unreadable: 'pages.membersPage.bot_channels_listen_rules_unreadable',
} as const

export function ListenRulesNote({ c }: { c: BotChannelConnection }) {
  return (
    <Trans
      i18nKey={LISTEN_NOTES[c.listen_state ?? 'unreadable']}
      components={{
        dev: <SettingsLink tab="developer" sub="feature-previews" highlight="key:channel_servers.slack_listen_rules" className="text-accent hover:underline" />,
        about: <SettingsLink tab="about" className="text-accent hover:underline" />,
        // eslint-disable-next-line jsx-a11y/anchor-has-content, jsx-a11y/control-has-associated-label
        docs: <a href={docSectionHref(LISTEN_RULES_DOC) ?? undefined} target="_blank" rel="noopener noreferrer" className="text-accent hover:underline" />,
      }}
    />
  )
}

/** A refusal's code, read as the field it names, in plain words. *name* is the Bot's. */
export function saveErrorText(e: unknown, t: TFn, name: string, form?: ChannelForm): string {
  const code = apiErrorCode(e)
  if (form?.idError && /(allow_senders|allow_conversations|owner_id)$/.test(code) && code !== 'everyone_needs_channel') {
    return form.idError(t)
  }
  if (code === 'local_only') return t('pages.membersPage.bot_channels_err_local')
  if (code === 'harness_without_channel_tools') {
    return t('pages.membersPage.bot_channels_no_tools', { name, harness: refusedHarness(e) })
  }
  if (code === 'relay_needs_channel') return t('pages.membersPage.bot_channels_err_relay_channel')
  if (code === 'same_bot_twice') return t('pages.membersPage.bot_channels_status_same_bot_twice', { name: sharedClaim(e).bot })
  // Saved, but the running host did not take it: a retry cannot help, a restart does.
  if (code === 'not_applied') return t('pages.membersPage.bot_channels_restart_caption')
  if (code.endsWith('bot_token')) return t('pages.membersPage.bot_channels_err_bot_token')
  if (code.endsWith('app_token')) return t('pages.membersPage.bot_channels_err_app_token')
  if (code === 'everyone_needs_channel') return t('pages.membersPage.bot_channels_err_everyone')
  if (code.endsWith('allow_senders')) return t('pages.membersPage.bot_channels_err_senders')
  if (code.endsWith('allow_conversations')) return t('pages.membersPage.bot_channels_err_conversations')
  if (code.endsWith('owner_id')) return t('pages.membersPage.bot_channels_err_owner')
  if (code === 'shared_all') return t('pages.membersPage.bot_channels_err_shared_all', { bot: sharedClaim(e).bot })
  if (code === 'shared_direct_messages') return t('pages.membersPage.bot_channels_err_shared_dms', { bot: sharedClaim(e).bot })
  if (code === 'listen_rules_kept') return t('pages.membersPage.bot_channels_err_listen_rules_kept')
  if (code === 'shared_conversation' || code === 'shared_no_list') {
    const { bot, channel } = sharedClaim(e)
    if (code === 'shared_no_list') {
      return bot
        ? t('pages.membersPage.bot_channels_err_shared_no_list', { bot })
        : t('pages.membersPage.bot_channels_err_shared_no_list_unnamed')
    }
    return bot && channel
      ? t('pages.membersPage.bot_channels_err_shared_conversation', { bot, channel })
      : t('pages.membersPage.bot_channels_err_shared_conversation_unnamed')
  }
  return t('pages.membersPage.bot_channels_err_generic')
}

/** The harness a no-tools refusal names; '' when the body names none. */
function refusedHarness(e: unknown): string {
  try {
    const body = JSON.parse(e instanceof ApiError ? e.body : '') as { harness?: unknown }
    return typeof body.harness === 'string' ? body.harness : ''
  } catch {
    return ''
  }
}

/** The other Bot and the channel a shared-connection refusal names; '' when the
 *  body names none. */
function sharedClaim(e: unknown): { bot: string; channel: string } {
  try {
    const body = JSON.parse(e instanceof ApiError ? e.body : '') as { refused_bot?: unknown; refused_conversation?: unknown }
    return {
      bot: typeof body.refused_bot === 'string' ? body.refused_bot : '',
      channel: typeof body.refused_conversation === 'string' ? body.refused_conversation : '',
    }
  } catch {
    return { bot: '', channel: '' }
  }
}

/** *live*: a channel host runs, so a saved entry it does not run yet is one
 *  connection restart away, not a restart of the whole product. */
export function statusLine(c: BotChannelConnection, slackRelay: boolean, t: TFn, live: boolean, previewOn: (kind: string) => boolean = () => false): string {
  if (c.denied) return t('pages.membersPage.bot_channels_status_denied')
  // WeCom keeps one connection per AI bot: the built-in's, or another that took it.
  if (c.held === 'builtin_same_bot') return t('pages.membersPage.bot_channels_status_builtin_same_bot')
  if (c.held === 'same_bot_twice') return t('pages.membersPage.bot_channels_status_same_bot_twice', { name: c.held_by ?? '' })
  // The preview was turned on since the gateway started: only a restart starts it.
  if (c.held === 'preview_off' && previewOn(c.channel_type)) return t('pages.membersPage.bot_channels_status_restart')
  if (c.held === 'preview_off') {
    return t('pages.membersPage.bot_channels_status_preview_off', { place: t('pages.settings.developerPanel.feature_previews') })
  }
  if (c.taken_over) return t('pages.membersPage.bot_channels_status_taken_over')
  if (c.credentials_rejected) return t('pages.membersPage.bot_channels_status_credentials_rejected')
  const form = CHANNEL_FORMS[c.channel_type]
  if (c.unreachable && form) return form.unreachable(t)
  if (c.inbox_unreadable) return t('pages.membersPage.bot_channels_status_inbox_unreadable')
  if (c.bot_id_changed) return t('pages.membersPage.bot_channels_status_bot_id_changed')
  if (c.connecting) return t('pages.membersPage.bot_channels_status_connecting')
  // Bots on one Slack app share its connection. Two that would both take one
  // channel are not started: a save fixes that, a restart does not.
  if (c.refused === 'shared_conversation') {
    return c.refused_second
      ? t('pages.membersPage.bot_channels_status_refused_conversation_pair', { bot: c.refused_bot, second: c.refused_second, channel: c.refused_conversation })
      : t('pages.membersPage.bot_channels_status_refused_conversation', { bot: c.refused_bot, channel: c.refused_conversation })
  }
  if (c.refused === 'shared_all') {
    return c.refused_second
      ? t('pages.membersPage.bot_channels_status_refused_all_pair', { bot: c.refused_bot, second: c.refused_second })
      : t('pages.membersPage.bot_channels_status_refused_all', { bot: c.refused_bot })
  }
  if (c.refused === 'shared_direct_messages') {
    return c.refused_second
      ? t('pages.membersPage.bot_channels_status_refused_dms_pair', { bot: c.refused_bot, second: c.refused_second })
      : t('pages.membersPage.bot_channels_status_refused_dms', { bot: c.refused_bot })
  }
  if (c.refused === 'shared_no_list') {
    return c.refused_second
      ? t('pages.membersPage.bot_channels_status_refused_no_list_pair', { bot: c.refused_bot, second: c.refused_second })
      : t('pages.membersPage.bot_channels_status_refused_no_list', { bot: c.refused_bot })
  }
  if (!c.managed || !c.valid) return t('pages.membersPage.bot_channels_status_hand')
  if (needsTokens(c, slackRelay)) return t('pages.membersPage.bot_channels_status_needs_tokens')
  if (c.restart_needed && live) return t('pages.membersPage.bot_channels_status_apply')
  if (c.restart_needed) return t('pages.membersPage.bot_channels_status_restart')
  if (c.shared_with?.length) {
    const bots = fmtList(c.shared_with)
    return c.direct_messages
      ? t('pages.membersPage.bot_channels_status_shared', { bots })
      : t('pages.membersPage.bot_channels_status_shared_no_dm', { bots })
  }
  if (CHANNEL_FORMS[c.channel_type]?.sendersOptional && c.allow_senders.length === 0) {
    return t('pages.membersPage.bot_channels_wecom_hears_nobody')
  }
  return t('pages.membersPage.bot_channels_status_connected')
}

/**
 * The Bot's Channels group on its Profile card, shown only to the owner.
 * While the Channel servers (Slack v2) Feature Preview is off it is one row that
 * leads to Feature Preview, so the group can be found; a build that locks
 * Feature Preview shows nothing.
 * One row per connection (a door to its edit dialog) and one Connect row per
 * chat app it does not have yet. While a channel host runs (`live`), a save or
 * a remove applies at once to that one connection, and each connection has its
 * own Restart button. While none runs, every change takes effect after a
 * restart: the caption says so, each row says when it still waits for one, and
 * the product's Restart button sits under the group while one does.
 * A hand-written `config.json` entry is listed, not edited.
 */
export default function BotChannelsSection({ slug, member, name, onChooseHarness }: {
  slug: string; member: string; name: string
  /** Opens this Bot's Agent harness picker, offered on the no-tools row. */
  onChooseHarness?: () => void
}) {
  // Each chat app's preview is in force only while MCP events, which it requires,
  // is on too; the group shows while any of them is.
  const slackV2 = usePreviewFlag(PREVIEW_SLACK_V2)
  const wecomV2 = usePreviewFlag(PREVIEW_WECOM_V2)
  const mcpEvents = usePreviewFlag(PREVIEW_MCP_EVENTS)
  const on = (slackV2 || wecomV2) && mcpEvents
  // Each chat app's preview as saved now, which a row held for it at start reads.
  // The host's own rule (app_previews.preview_for): WeCom v2 for WeCom, Slack v2 for any other.
  const previewOn = (kind: string) => mcpEvents && (kind === 'wecom' ? wecomV2 : slackV2)
  const previewsLocked = useControlLocked(LOCKED_FEATURE_PREVIEWS)
  const navigate = useNavigate()
  const { t } = useTranslation()
  const queryKey = botChannelsQueryKey(slug, member)
  const read = useQuery({
    queryKey,
    queryFn: () => api.botChannels(slug, member),
    enabled: on && !!slug && !!member,
    retry: false,
    // Server liveness changes without an event, so poll while the host can run a connection.
    refetchInterval: (query) =>
      query.state.data?.connections.some((c) =>
        c.valid && !c.denied && !c.refused && !needsTokens(c, query.state.data?.slack_transport === 'relay'))
        ? RESTART_POLL_MS
        : false,
  })
  const [editing, setEditing] = useState<{ kind: string; connection: BotChannelConnection | null } | null>(null)
  if (!slug || !member || (!on && previewsLocked)) return null
  if (!on) {
    return (
      <section className="flex flex-col gap-1.5" data-testid="bot-channels">
        <PanelSectionHeader label={t('pages.membersPage.bot_channels_title')} className="px-1" />
        <RowGroup testId="bot-channels-group">
          <Row
            icon={<FlaskConical size={16} />}
            label={t('pages.membersPage.bot_channels_preview_off', { place: t('pages.settings.developerPanel.feature_previews') })}
            sub={`${t('pages.developer.featurePreviewsTab.mcp_events')} → ${fmtList([t('pages.developer.featurePreviewsTab.slack_v2'), t('pages.developer.featurePreviewsTab.wecom_v2')], { type: 'disjunction' })}`}
            onClick={() => navigate('/settings/developer/feature-previews')}
            wrap
            testId="bot-channels-preview-off"
          />
        </RowGroup>
      </section>
    )
  }
  const connections = read.data?.connections ?? []
  const offered = (read.data?.channel_types ?? []).filter(
    (kind) => CHANNEL_FORMS[kind] && !connections.some((c) => c.channel_type === kind),
  )
  const live = read.data?.live === true
  const noToolsHarness = read.data?.no_tools_harness ?? ''
  const replyHarnesses = read.data?.reply_harnesses ?? []
  // While the Restart button shows, the caption would repeat what it says.
  // Slack over the Kiro relay takes no token of a Bot's own.
  const slackRelay = read.data?.slack_transport === 'relay'
  const waiting = connections.some((c) => waitsForRestart(c, slackRelay))
  const caption = live ? t('pages.membersPage.bot_channels_live_caption') : t('pages.membersPage.bot_channels_restart_caption')
  // A denied row keeps its button: the denial is the host's last read, and a
  // restart reads the policy again (409 while it still denies). A row that
  // needs tokens has none: the host does not start it, so no restart connects it.
  // A WeCom row whose Bot ID changed in place never starts: a restart cannot help it.
  const restartable = live
    ? connections.filter((c) => c.valid && !c.refused && !c.held && !c.bot_id_changed && !needsTokens(c, slackRelay))
    : []
  return (
    <section className="flex flex-col gap-1.5" data-testid="bot-channels">
      <PanelSectionHeader label={t('pages.membersPage.bot_channels_title')} className="px-1" />
      <ErrorNotice
        message={read.isError ? t('pages.membersPage.bot_channels_load_error') : null}
        askAgent
        testId="bot-channels-load-error"
      />
      {read.isSuccess && (
        <>
        <RowGroup caption={waiting && !live ? undefined : caption} testId="bot-channels-group">
          {connections.map((c) => {
            const form = CHANNEL_FORMS[c.channel_type]
            const label = form ? form.label(t) : c.channel_type
            return c.managed && c.valid && form ? (
              <Fragment key={c.server}>
                <Row
                  icon={<ChannelBrandIcon channel={c.channel_type} size={16} />}
                  label={label}
                  sub={statusLine(c, slackRelay, t, live, previewOn)}
                  // A shared or refused connection's line names Bots and a channel:
                  // it wraps so none of it is cut off.
                  wrap
                  onClick={() => setEditing({ kind: c.channel_type, connection: c })}
                  testId={`bot-channel-${c.channel_type}`}
                />
                {c.channel_type === 'wecom' && <BotChannelWecomNotes slug={slug} member={member} name={name} connection={c} provesLive={read.data?.proves_live === true} previewOnNow={previewOn(c.channel_type)} />}
              </Fragment>
            ) : (
              <div key={c.server} className="flex items-center gap-3 w-full px-3.5 py-3 border-t border-border first:border-t-0" data-testid={`bot-channel-${c.server}`}>
                <RowIcon icon={<ChannelBrandIcon channel={c.channel_type} size={16} />} />
                <RowText label={label} sub={statusLine(c, slackRelay, t, live, previewOn)} />
              </div>
            )
          })}
          {/* A harness that cannot mount the tools hears and never replies: say so, connected or not, and offer no Connect. */}
          {noToolsHarness && (onChooseHarness ? (
            <Row
              icon={<Ban size={16} />}
              label={t('pages.membersPage.bot_channels_no_tools', { name, harness: noToolsHarness })}
              sub={replyHarnesses.length
                ? t('pages.membersPage.bot_channels_no_tools_fix', { harnesses: fmtList(replyHarnesses, { type: 'disjunction' }) })
                : t('pages.membersPage.profile_harness_choose')}
              onClick={onChooseHarness}
              wrap
              testId="bot-channels-no-tools"
            />
          ) : (
            <div className="flex items-center gap-3 w-full px-3.5 py-3 border-t border-border first:border-t-0" data-testid="bot-channels-no-tools">
              <RowIcon icon={<Ban size={16} />} />
              <RowText label={t('pages.membersPage.bot_channels_no_tools', { name, harness: noToolsHarness })} wrap />
            </div>
          ))}
          {!noToolsHarness && offered.map((kind) => (
            <Row
              key={kind}
              icon={<Plus size={16} />}
              label={t('pages.membersPage.bot_channels_connect', { channel: CHANNEL_FORMS[kind].label(t) })}
              onClick={() => setEditing({ kind, connection: null })}
              testId={`bot-channel-connect-${kind}`}
            />
          ))}
        </RowGroup>
        {/* A restart is what a waiting row needs, and what a WeCom row held for the
            built-in's bot needs once the built-in is turned off. */}
        {/* Also a stopped WeCom row while no host applies saves (over the Slack relay,
            say): its own restart button is not offered then, and a restart is what it needs. */}
        {((waiting && !live) || connections.some((c) => c.held === 'builtin_same_bot' || (!live && c.taken_over) || (c.held === 'preview_off' && previewOn(c.channel_type)))) && <BotChannelsRestart />}
        {restartable.map((c) => (
          <BotChannelRestartConnection
            key={c.server}
            slug={slug}
            member={member}
            connection={c}
            // Two rows of one type: each button names the server it restarts.
            channel={(CHANNEL_FORMS[c.channel_type]?.label(t) ?? c.channel_type)
              + (restartable.some((o) => o !== c && o.channel_type === c.channel_type) ? ` (${c.server})` : '')}
          />
        ))}
        </>
      )}
      {editing && (
        <BotChannelDialog
          slug={slug}
          member={member}
          name={name}
          live={live}
          provesLive={read.data?.proves_live === true}
          previewOnNow={previewOn(editing.kind)}
          kind={editing.kind}
          connection={editing.connection}
          current={connections.find((c) => c.entry === editing.connection?.entry) ?? editing.connection}
          savedOwnerId={read.data?.saved_owner_id ?? ''}
          relay={slackRelay && editing.kind === 'slack'}
          onClose={() => setEditing(null)}
        />
      )}
    </section>
  )
}

/** The Restart button under the group while a connection waits for one: the same
 *  `POST /api/restart` and two-step button the About tab uses, with what a
 *  restart does to open work beside it. */
export function BotChannelsRestart() {
  const { t } = useTranslation()
  const [restarting, setRestarting] = useState(false)
  const [error, setError] = useState('')
  // A refusal can land before the POST answers; its 200 must not then lock the
  // button in "Restarting...".
  const refusedRef = useRef(false)
  const failed = t('pages.settings.aboutPanel.restart_failed')
  const restartRefusal = useRestartRefusal((detail) => {
    refusedRef.current = true
    setRestarting(false)
    setError(detail || failed)
  })
  const restart = useMutation({
    mutationFn: () => api.restartGateway(),
    onMutate: () => { refusedRef.current = false; setError(''); restartRefusal.begin() },
    onSuccess: () => { if (!refusedRef.current) setRestarting(true) },
    onError: (e: unknown) => {
      restartRefusal.end()
      // Declining the "work is running" confirmation is a quiet cancel.
      if (!(e instanceof WorkConfirmDeclined)) setError(e instanceof ApiError && e.message ? e.message : failed)
    },
  })
  return (
    <div className="flex flex-col gap-1.5 px-1">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <RestartGatewayButton
          pending={restart.isPending}
          restarting={restarting}
          onConfirm={() => restart.mutate()}
          testId="bot-channels-restart"
          label={t('pages.developer.featurePreviewsTab.slack_v2_restart_button')}
        />
        <span className="text-[12px] text-muted" data-testid="bot-channels-restart-note">
          {t('pages.membersPage.bot_channels_restart_note')}
        </span>
      </div>
      <ErrorNotice message={error || null} askAgent testId="bot-channels-restart-error" />
    </div>
  )
}

/** Restart one connection's server from its saved entry (`POST .../channels/restart`).
 *  No other connection restarts, and open chats stay open. */
export function BotChannelRestartConnection({ slug, member, connection, channel }: {
  slug: string
  member: string
  connection: BotChannelConnection
  channel: string
}) {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const restart = useMutation({
    mutationFn: () => api.restartBotChannel(slug, member, connection.server),
    onSuccess: (data: BotChannelsRead) => queryClient.setQueryData(botChannelsQueryKey(slug, member), data),
    // A connection that did not come back reads as waiting: ask for its row again.
    onError: () => { void queryClient.invalidateQueries({ queryKey: botChannelsQueryKey(slug, member) }) },
  })
  const testId = `bot-channel-restart-${connection.channel_type}`
  return (
    <div className="flex flex-col gap-1.5 px-1">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <Btn busy={restart.isPending} onClick={() => restart.mutate()} data-testid={testId}>
          {t('pages.membersPage.bot_channels_restart_connection', { channel })}
        </Btn>
      </div>
      <ErrorNotice
        message={restart.isError ? t('pages.membersPage.bot_channels_restart_connection_error') : null}
        askAgent
        testId={`${testId}-error`}
      />
    </div>
  )
}

/** Split a typed list of member ids on commas and white space. */
export function senderList(text: string): string[] {
  return text.split(/[\s,]+/).map((s) => s.trim()).filter(Boolean)
}

/** The typed senders as ids: a Slack profile link (Copy link to profile) becomes
 *  the member id in it. Anything else is sent as typed, for the server to check. */
export function senderIds(text: string): string[] {
  return senderList(text).map((v) => {
    const parsed = parseAddInput(v)
    return parsed && 'user_id' in parsed ? parsed.user_id : v
  })
}

/** One saved sender: the owner-given name over the id, the role a Bot turn reads,
 *  and why that role does or does not reach it. */
export function senderReason(s: BotChannelSender, t: TFn): string {
  if (s.status === 'owner') return t('pages.membersPage.bot_channels_sender_owner')
  if (s.status === 'applied') return roleWord(s.role, t)
  if (s.status === 'builtin_off') return t('pages.membersPage.bot_channels_sender_builtin_off')
  if (s.status === 'sharing_off') return t('pages.membersPage.bot_channels_sender_sharing_off')
  return t('pages.membersPage.bot_channels_sender_not_shared')
}

export function roleWord(role: string, t: TFn): string {
  return role === 'member'
    ? t('pages.settings.slackSharedAccess.role_member')
    : t('pages.settings.slackSharedAccess.role_guest')
}

/** The saved senders, folded by default so a long list stays short. Every row is
 *  the same three fields: the name the owner gave (or "No name"), the Slack id,
 *  and the role a Bot turn reads or why it has none. */
function SavedSenders({ senders }: { senders: BotChannelSender[] }) {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  if (senders.length === 0) return null
  return (
    <div className="flex flex-col gap-1" data-testid="bot-channel-senders-saved">
      <Collapsible open={open} onOpenChange={setOpen}>
      <CollapsibleTrigger data-testid="bot-channel-senders-toggle">
        <span className="inline-flex items-center gap-1 text-[12px] font-medium text-text hover:underline">
        <ChevronRight size={13} aria-hidden="true" className={open ? 'rotate-90 transition-transform' : 'transition-transform'} />
        {t('pages.membersPage.bot_channels_senders_saved')}
        <span className="text-muted" data-testid="bot-channel-senders-count">{fmtNumber(senders.length)}</span>
        </span>
      </CollapsibleTrigger>
      <CollapsibleContent>
        <ul id="bot-channel-senders-list" className="mt-1 mb-0 mx-0 p-0 list-none grid grid-cols-1 sm:grid-cols-[minmax(0,1fr)_auto_minmax(0,1.3fr)] gap-x-3 gap-y-1 text-[12px]">
          {senders.map((s) => (
            <li key={s.id} className="grid grid-cols-1 sm:col-span-3 sm:grid-cols-subgrid items-baseline" data-testid={`bot-channel-sender-${s.id}`}>
              <span className={s.name ? 'font-medium text-text break-words min-w-0' : 'text-muted min-w-0'}>
                {s.name || t('pages.membersPage.bot_channels_sender_no_name')}
              </span>
              <code className="text-muted break-all">{s.id}</code>
              <span className="text-muted break-words min-w-0">{senderReason(s, t)}</span>
            </li>
          ))}
        </ul>
      </CollapsibleContent>
      </Collapsible>
      <span className="text-[12px] text-muted">
        {/* A new tab, so the dialog's typed edits stay open here. */}
        <Trans
          i18nKey="pages.membersPage.bot_channels_senders_roles_hint"
          components={{ go: <Link to="/settings/channels/slack" target="_blank" rel="noopener noreferrer" className="text-accent hover:underline" data-testid="bot-channel-share-access-link" /> }}
        />
      </span>
    </div>
  )
}

/** No one must change the entry or a policy before a message can start a turn. A row
 *  that waits for a restart or a reconnect counts as one that can, including a
 *  preview hold once the preview is on now. */
export const canStartTurns = (c: BotChannelConnection, previewOnNow: boolean) =>
  c.valid && !c.denied && (!c.held || (c.held === 'preview_off' && previewOnNow)) && !c.refused && !c.bot_id_changed && !c.credentials_rejected

/** WeCom connection *c* as a save of the typed *tokens* leaves it: either one answers
 *  rejected credentials, and a new Bot ID also a changed or already used one. */
function withTyped(c: BotChannelConnection, tokens: Record<string, string>): BotChannelConnection {
  const botId = !!tokens.bot_id?.trim()
  return {
    ...c,
    credentials_rejected: c.credentials_rejected && !botId && !tokens.secret?.trim(),
    bot_id_changed: c.bot_id_changed && !botId,
    held: botId && c.held !== 'preview_off' ? '' : c.held,
  }
}

function BotChannelDialog({ slug, member, name, live, provesLive, previewOnNow, kind, connection, current, savedOwnerId, relay, onClose }: {
  slug: string
  member: string
  name: string
  /** A channel host runs: a save or a remove applies at once. */
  live: boolean
  provesLive: boolean
  /** The chat app's preview is on now: a save is refused while it is off. */
  previewOnNow: boolean
  kind: string
  connection: BotChannelConnection | null
  /** *connection* as last read: another tab may have changed it since this dialog opened. */
  current: BotChannelConnection | null
  /** The built-in Slack's saved owner id, offered for the owner field. It is a
   *  member id of the built-in Slack's workspace, which may not be this app's, so
   *  it is never filled in unasked. */
  savedOwnerId: string
  /** Slack runs over the Kiro relay: no token fields, and at least one channel id. */
  relay: boolean
  onClose: () => void
}) {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const form = CHANNEL_FORMS[kind]
  const creating = connection === null
  const [tokens, setTokens] = useState<Record<string, string>>({})
  const showTrustHint = kind !== 'wecom' || (provesLive && previewOnNow && (!current || canStartTurns(withTyped(current, tokens), previewOnNow)))
  // Empty on a new connection: the saved owner id is the built-in Slack's, which may
  // not be this app's workspace.
  const [senders, setSenders] = useState((connection?.allow_senders ?? []).join(', '))
  const savedConversations = (connection?.allow_conversations ?? []).join(', ')
  const [conversations, setConversations] = useState(savedConversations)
  const [ownerId, setOwnerId] = useState(connection?.owner_id ?? '')
  const [confirming, setConfirming] = useState(false)
  const channel = form.label(t)
  const settle = (data: BotChannelsRead) => {
    queryClient.setQueryData(botChannelsQueryKey(slug, member), data)
    onClose()
  }
  const save = useMutation({
    mutationFn: (body: BotChannelSave) => api.saveBotChannel(slug, kind, body),
    onSuccess: settle,
  })
  const remove = useMutation({
    mutationFn: () => api.removeBotChannel(slug, kind, member, connection?.entry ?? ''),
    onSuccess: settle,
  })
  const held = useOwnerOnlyAction('bot_channels.connect')
  const busy = save.isPending || remove.isPending
  // A field may be left empty only when a token is stored for it, or over the relay.
  const tokenForms = relay ? [] : form.tokens
  const missingToken = tokenForms.some(
    (f) => !(tokens[f.id] ?? '').trim() && (creating || !connection || !hasToken(connection, f.id)),
  )
  // The owner id goes out on a create, and on an edit only when it changed: as with
  // the channels, an id saved from another tab since this dialog opened is kept.
  const ownerSent = form.slackRules && (creating || ownerId.trim() !== (connection?.owner_id ?? '').trim())
  const conversationIds = new Set(senderList(conversations))
  const ids = (text: string) => (kind === 'slack' ? senderIds(text) : senderList(text))
  // An entry under listening rules keeps an empty sender list: a token-only edit saves.
  // An entry that stores listening rules edits no list here: a token or owner id saves.
  const rules = connection?.listen_rules === true
  const canSave = !busy && !missingToken && (form.sendersOptional || rules || ids(senders).length > 0) && (rules || !relay || relayListens(conversationIds))
  // Untouched text sends nothing. Edited text is compared with the stored
  // entries as the host reads them, each trimmed and none split: spacing, order
  // and separators are not a change, and splitting a two-id entry is one.
  const savedIds = new Set((connection?.allow_conversations ?? []).map((id) => id.trim()).filter(Boolean))
  const conversationsChanged = conversations !== savedConversations
    && (conversationIds.size !== savedIds.size || [...conversationIds].some((id) => !savedIds.has(id)))
  // The senders the same way: an edit that keeps the set sends no list, so a sender
  // removed from another tab since this dialog opened is not put back.
  const senderSet = new Set(ids(senders))
  const savedSenders = new Set((connection?.allow_senders ?? []).map((id) => id.trim()).filter(Boolean))
  const sendersChanged = senderSet.size !== savedSenders.size || [...senderSet].some((id) => !savedSenders.has(id))
  // An edit sends what the person changed, as ids added and removed, never a full copy:
  // the gateway applies it to the list as it is now, so an old dialog cannot bring back
  // a sender removed elsewhere.
  const senderEdit = creating
    ? { allow_senders: ids(senders) }
    : sendersChanged
      ? {
          add_senders: [...senderSet].filter((id) => !savedSenders.has(id)),
          remove_senders: [...savedSenders].filter((id) => !senderSet.has(id)),
        }
      : {}
  const submit = () => save.mutate({
    member,
    create: creating,
    ...(connection ? { entry: connection.entry } : {}),
    // Only the fields the form shows: over the relay none, even if typed before a switch.
    tokens: Object.fromEntries(tokenForms.map((f) => [f.id, tokens[f.id] ?? '']).filter(([, v]) => v.trim())),
    ...senderEdit,
    ...(ownerSent ? { owner_id: ownerId.trim() } : {}),
    // An edit that leaves the set of ids unchanged sends no list, so the stored
    // one is kept: a list saved from another tab since this dialog opened survives.
    // Only Slack lists conversations: another chat app's Bot takes its one-to-one chats.
    ...(form.slackRules && (creating || conversationsChanged) ? { allow_conversations: senderList(conversations) } : {}),
  })
  const error = save.error ?? remove.error
  // Remove asks in this same dialog, as its second step: a second modal over a
  // Radix dialog would sit outside the dialog's focus and pointer trap.
  if (confirming) {
    return (
      <Dialog open onOpenChange={(open) => { if (!open && !busy) onClose() }}>
        <DialogContent maxWidth={460} data-testid="bot-channel-dialog">
          <DialogHeader>
            <DialogTitle>{t('pages.membersPage.bot_channels_remove_title', { channel })}</DialogTitle>
          </DialogHeader>
          <DialogBody>
          <OwnerOnly action="bot_channels.connect">
            <p className="m-0 text-[13px] text-text">{t(live ? 'pages.membersPage.bot_channels_remove_body_live' : 'pages.membersPage.bot_channels_remove_body', { name, channel, settings: t('nav.settings'), secrets: t('settings.tabs.secrets.label') })}</p>
            <ErrorNotice
              title={t('pages.membersPage.bot_channels_save_error')}
              message={remove.error ? saveErrorText(remove.error, t, name, form) : null}
              askAgent
              testId="bot-channel-remove-error"
            />
            </OwnerOnly>
        </DialogBody>
          <DialogFooter>
            <Btn disabled={busy} onClick={() => setConfirming(false)} data-testid="bot-channel-remove-back">{t('pages.membersPage.bot_channels_cancel')}</Btn>
            <Btn danger busy={remove.isPending} onClick={() => remove.mutate()} data-testid="bot-channel-remove-confirm">
              {t('pages.membersPage.bot_channels_remove')}
            </Btn>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    )
  }
  return (
    <Dialog open onOpenChange={(open) => { if (!open && !busy) onClose() }}>
      <DialogContent maxWidth={460} data-testid="bot-channel-dialog">
        <DialogHeader>
          <DialogTitle>
            {creating
              ? t('pages.membersPage.bot_channels_dialog_add', { name, channel })
              : t('pages.membersPage.bot_channels_dialog_edit', { channel })}
          </DialogTitle>
        </DialogHeader>
        <DialogBody>
          <OwnerOnly action="bot_channels.connect">
          <form
            className="flex flex-col gap-3"
            onSubmit={(e) => { e.preventDefault(); if (canSave) submit() }}
            data-testid="bot-channel-form"
          >
            {creating && !relay && form.createAppUrl && (
              <div className="flex flex-col gap-1.5">
                <span className="text-[13px] text-text">{t('pages.membersPage.bot_channels_create_app_body', { channel })}</span>
                <a
                  href={form.createAppUrl(name)}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="self-start inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md text-[13px] font-medium border border-accent bg-accent text-accent-fg hover:bg-accent-hover transition-all"
                  data-testid="bot-channel-create-app"
                >
                  {t('pages.membersPage.bot_channels_create_app', { channel })} <ExternalLink size={13} aria-hidden="true" />
                </a>
              </div>
            )}
            {tokenForms.map((f) => (
              <label key={f.id} className="flex flex-col gap-1">
                <span className="text-[13px] text-text">{f.label(t)}</span>
                <Input
                  type="password"
                  autoComplete="off"
                  spellCheck={false}
                  value={tokens[f.id] ?? ''}
                  placeholder={connection && hasToken(connection, f.id) ? t('pages.membersPage.bot_channels_token_kept') : `${f.prefix}…`}
                  aria-describedby={`bot-channel-${f.id}-hint`}
                  onChange={(e) => { save.reset(); setTokens((prev) => ({ ...prev, [f.id]: e.target.value })) }}
                  data-testid={`bot-channel-${f.id}`}
                />
                <span id={`bot-channel-${f.id}-hint`} className="text-[12px] text-muted">{f.where(t)}</span>
              </label>
            ))}
            {rules && <p className="m-0 text-[13px] text-muted" data-testid="bot-channel-listen-rules"><ListenRulesNote c={connection} /></p>}
            {!rules && (
            <label className="flex flex-col gap-1">
              <span className="text-[13px] text-text">{t('pages.membersPage.bot_channels_senders')}</span>
              <Input
                value={senders}
                spellCheck={false}
                placeholder={form.idExample ?? ID_EXAMPLE}
                aria-describedby={`bot-channel-senders-hint${showTrustHint ? ' bot-channel-senders-trust-hint' : ''}${form.slackRules ? ' bot-channel-senders-bot-limit-hint' : ''}`}
                onChange={(e) => { save.reset(); setSenders(e.target.value) }}
                data-testid="bot-channel-allow_senders"
              />
              <span id="bot-channel-senders-hint" className="text-[12px] text-muted">{form.sendersHint ? form.sendersHint(t) : t('pages.membersPage.bot_channels_senders_hint')}</span>
              {showTrustHint && <span id="bot-channel-senders-trust-hint" className="text-[12px] text-muted">{form.trustHint(t)}</span>}
              {/* Slack only: no other bot posts in another chat app's conversations. */}
              {form.slackRules && (
                <span id="bot-channel-senders-bot-limit-hint" className="text-[12px] text-muted">{t('pages.membersPage.bot_channels_senders_bot_limit_hint')}</span>
              )}
            </label>
            )}
            {!rules && connection?.senders && <SavedSenders senders={connection.senders} />}
            {form.slackRules && !rules && (
            <label className="flex flex-col gap-1">
              <span className="text-[13px] text-text">{t('pages.membersPage.bot_channels_conversations')}</span>
              <Input
                value={conversations}
                spellCheck={false}
                placeholder={CHANNEL_ID_EXAMPLE}
                aria-describedby="bot-channel-conversations-hint"
                onChange={(e) => { save.reset(); setConversations(e.target.value) }}
                data-testid="bot-channel-allow_conversations"
              />
              <span id="bot-channel-conversations-hint" className="text-[12px] text-muted" data-testid="bot-channel-conversations-hint">
                {relay ? t('pages.membersPage.bot_channels_relay_conversations_hint') : t('pages.membersPage.bot_channels_conversations_hint')}
              </span>
            </label>
            )}
            {/* Slack's owner id only: another chat app's entry holds none. It names the
                owner to the model and never decides what a message may do. */}
            {/* A div, not a label: the Use button must not be the label's first
                labelable element, or a click on the label text would press it. */}
            {form.slackRules && (
            <div className="flex flex-col gap-1">
              <div className="flex items-center justify-between gap-2">
                <label htmlFor="bot-channel-owner-input" className="text-[13px] text-text">
                  {t('pages.membersPage.bot_channels_owner')}
                </label>
                {savedOwnerId && ownerId.trim() !== savedOwnerId && (
                  <Btn
                    type="button"
                    className="border-0 bg-transparent hover:bg-transparent px-0 py-0 text-[12px] text-accent hover:underline"
                    onClick={() => { save.reset(); setOwnerId(savedOwnerId) }}
                    data-testid="bot-channel-owner-use-saved"
                  >
                    {t('pages.membersPage.bot_channels_owner_use_saved', { id: savedOwnerId })}
                  </Btn>
                )}
              </div>
              <Input
                id="bot-channel-owner-input"
                value={ownerId}
                spellCheck={false}
                placeholder={ID_EXAMPLE}
                aria-describedby={rules ? undefined : 'bot-channel-owner-hint'}
                onChange={(e) => { save.reset(); setOwnerId(e.target.value) }}
                data-testid="bot-channel-owner_id"
              />
              {/* It points at the sender list, which an entry under listening rules does not edit. */}
              {!rules && <span id="bot-channel-owner-hint" className="text-[12px] text-muted">{t('pages.membersPage.bot_channels_owner_hint')}</span>}
            </div>
            )}
            {/* No hand-off: the tokens typed above live only in this dialog, and
                the hand-off navigates to /chat and would discard them. */}
            <ErrorNotice
              title={t('pages.membersPage.bot_channels_save_error')}
              message={error ? saveErrorText(error, t, name, form) : null}
              askAgent={false}
              testId="bot-channel-save-error"
            />
            <p className="m-0 text-[12px] text-muted">{t(live ? 'pages.membersPage.bot_channels_live_caption' : 'pages.membersPage.bot_channels_restart_caption')}</p>
          </form>
          </OwnerOnly>
        </DialogBody>
        <DialogFooter>
          {!creating && (
            <Btn danger className="mr-auto" disabled={busy || held} onClick={() => setConfirming(true)} data-testid="bot-channel-remove">
              {t('pages.membersPage.bot_channels_remove')}
            </Btn>
          )}
          {/* Two buttons per row: editing has Remove beside Save, and the dialog's
              own close button cancels. */}
          {creating && (
            <Btn disabled={busy} onClick={onClose} data-testid="bot-channel-cancel">{t('pages.membersPage.bot_channels_cancel')}</Btn>
          )}
          <Btn primary busy={save.isPending} disabled={!canSave || held} onClick={submit} data-testid="bot-channel-save">
            {t('pages.membersPage.bot_channels_save')}
          </Btn>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
