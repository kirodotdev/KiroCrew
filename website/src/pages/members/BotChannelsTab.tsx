/**
 * The Bot card's Channels tab (`bot_channels_tab` Feature Preview): one row per chat
 * app connection, then one Connect row per chat app it does not have yet, also when
 * it has none. A row opens that connection's page, pushed over the card
 * (`ProfilePagePushContext`), and the page's status row opens its Connection
 * settings one level deeper. While this preview is on, the Profile tab shows no
 * Channels group, so nothing can be edited in two places. The owner's only, as that
 * group is; it reads and writes the same `/api/members/{slug}/channels` routes.
 */
import { Fragment, useContext, useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { useQuery } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { Ban, ChevronLeft, Plus } from 'lucide-react'
import { api } from '../../api/client'
import ErrorNotice from '../../components/ErrorNotice'
import { Btn } from '../../components/ui'
import { ChannelBrandIcon } from '../../components/ChannelBrandIcon'
import { usePreviewFlag } from '../../hooks/usePreviewFlag'
import { PREVIEW_MCP_EVENTS, PREVIEW_SLACK_V2, PREVIEW_WECOM_V2 } from '../../utils/previewFlags'
import { fmtList } from '../../i18n/format'
import BotChannelsSection, { BotChannelRestartConnection, BotChannelsRestart, CHANNEL_FORMS, botChannelsQueryKey, needsTokens, waitsForRestart } from './BotChannelsSection'
import BotChannelWecomNotes from './BotChannelWecomNotes'
import { ConnectPage, ConnectionPage, ConnectionSettingsPage, connectionStatus, type ChannelPageCtx } from './BotChannelPages'
import { ProfilePagePushContext } from './CrewProfilePanel'
import { Row, RowGroup, RowIcon, RowText } from './profileRow'

/** How often the tab asks the host again which connections run. */
const POLL_MS = 15_000

/** The page over the tab: one connection's (by its entry name), or a Connect page. */
type Page = { entry: string } | { connect: string }

export default function BotChannelsTab({ slug, member, name, onChooseHarness }: {
  slug: string; member: string; name: string
  /** Opens this Bot's Agent harness picker, offered on the no-tools row. */
  onChooseHarness?: () => void
}) {
  const { t } = useTranslation()
  const slackV2 = usePreviewFlag(PREVIEW_SLACK_V2)
  const wecomV2 = usePreviewFlag(PREVIEW_WECOM_V2)
  const mcpEvents = usePreviewFlag(PREVIEW_MCP_EVENTS)
  const on = (slackV2 || wecomV2) && mcpEvents
  const previewOn = (kind: string) => mcpEvents && (kind === 'wecom' ? wecomV2 : slackV2)
  const read = useQuery({
    queryKey: botChannelsQueryKey(slug, member),
    queryFn: () => api.botChannels(slug, member),
    enabled: on && !!slug && !!member,
    retry: false,
    refetchInterval: (query) =>
      query.state.data?.connections.some((c) =>
        c.valid && !c.denied && !c.refused && !needsTokens(c, query.state.data?.slack_transport === 'relay'))
        ? POLL_MS
        : false,
  })
  const push = useContext(ProfilePagePushContext)
  const [page, setPage] = useState<Page | null>(null)
  // The page on top now, for a save that answers after the owner went back.
  const pageRef = useRef<Page | null>(null)
  pageRef.current = page
  // Kept once shown, so a page does not go blank while the card slides it away.
  const [shown, setShown] = useState<Page | null>(null)
  const [settings, setSettings] = useState(false)
  const [shownSettings, setShownSettings] = useState(false)
  // A removal that was written but not applied, said on the tab after its page closed.
  const [notice, setNotice] = useState('')
  const data = read.data
  const find = (p: Page | null) => (p && 'entry' in p ? data?.connections.find((c) => c.entry === p.entry) ?? null : null)
  const connection = find(page)
  const title = (p: Page | null) => {
    if (!p) return ''
    const kind = 'connect' in p ? p.connect : find(p)?.channel_type ?? ''
    const channel = CHANNEL_FORMS[kind]?.label(t) ?? kind
    return 'connect' in p ? t('pages.membersPage.bot_channels_connect', { channel }) : channel
  }
  const pageTitle = title(page)
  const settingsTitle = t('pages.membersPage.bot_channels_settings')
  const pushOpen = push?.open
  const pushClose = push?.close
  useEffect(() => {
    if (page && pushOpen && pageTitle) pushOpen(pageTitle, () => { setPage(null); setSettings(false) }, 0)
  }, [page, pushOpen, pageTitle])
  useEffect(() => {
    if (page && settings && pushOpen) pushOpen(settingsTitle, () => setSettings(false), 1)
  }, [page, settings, pushOpen, settingsTitle])
  // The connection went away (removed here or from another tab): its pages go too.
  const gone = !!page && 'entry' in page && read.isSuccess && !connection
  useEffect(() => {
    if (!gone) return
    setPage(null)
    setSettings(false)
    pushClose?.(0)
  }, [gone, pushClose])

  if (!on) return <BotChannelsSection slug={slug} member={member} name={name} onChooseHarness={onChooseHarness} />
  const open = (p: Page) => { setPage(p); setShown(p); setSettings(false) }
  const openSettings = () => { setSettings(true); setShownSettings(true) }
  const ctx: ChannelPageCtx | null = data ? { slug, member, name, read: data } : null
  const slackRelay = data?.slack_transport === 'relay'
  const live = data?.live === true
  const connections = data?.connections ?? []
  const offered = (data?.channel_types ?? []).filter((kind) => CHANNEL_FORMS[kind] && !connections.some((c) => c.channel_type === kind))
  const noToolsHarness = data?.no_tools_harness ?? ''
  const replyHarnesses = data?.reply_harnesses ?? []
  const productRestart = (connections.some((c) => waitsForRestart(c, slackRelay)) && !live)
    || connections.some((c) => c.held === 'builtin_same_bot' || (!live && c.taken_over) || (c.held === 'preview_off' && previewOn(c.channel_type)))

  const pageBody = (p: Page | null) => {
    if (!ctx || !p) return null
    if ('connect' in p) {
      return (
        <ConnectPage
          ctx={ctx}
          kind={p.connect}
          onConnected={(next) => {
            // Land on the new connection's own page, where its people are added, unless
            // the owner has left the Connect page meanwhile.
            if (pageRef.current !== p) return
            const made = next.connections.find((c) => c.channel_type === p.connect && c.managed)
            if (made) { setPage({ entry: made.entry }); setShown({ entry: made.entry }) } else { setPage(null); pushClose?.(0) }
          }}
        />
      )
    }
    const c = find(p)
    return c ? <ConnectionPage ctx={ctx} connection={c} previewOn={previewOn} onOpenSettings={openSettings} /> : null
  }
  const settingsBody = () => {
    const c = find(shown)
    return ctx && c ? <ConnectionSettingsPage ctx={ctx} connection={c} onNotice={setNotice} /> : null
  }

  // Outside the card there is nothing to push onto: the page replaces the list,
  // with its own back control.
  if (!push && page) {
    const back = (label: string, onBack: () => void) => (
      <Btn onClick={onBack} className="self-start gap-0.5 pl-1 pr-2 border-0 text-accent font-medium hover:bg-accent-subtle" data-testid="bot-channels-tab-back">
        <ChevronLeft size={18} aria-hidden="true" />
        {label}
      </Btn>
    )
    return (
      <div className="flex flex-col gap-3">
        {settings ? back(pageTitle, () => setSettings(false)) : back(name, () => setPage(null))}
        {settings ? settingsBody() : pageBody(page)}
      </div>
    )
  }

  return (
    <div className="flex flex-col gap-3" data-testid="bot-channels-tab">
      <ErrorNotice message={read.isError ? t('pages.membersPage.bot_channels_load_error') : null} askAgent testId="bot-channels-load-error" />
      <ErrorNotice message={notice || null} askAgent onDismiss={() => setNotice('')} testId="bot-channels-tab-notice" />
      {read.isSuccess && (
        <RowGroup testId="bot-channels-tab-list">
          {connections.map((c) => {
            const form = CHANNEL_FORMS[c.channel_type]
            const label = form ? form.label(t) : c.channel_type
            const sub = data ? connectionStatus(c, data, t, previewOn) : ''
            return c.managed && c.valid && form ? (
              <Fragment key={c.server}>
                <Row
                  icon={<ChannelBrandIcon channel={c.channel_type} size={16} />}
                  label={label}
                  sub={sub}
                  wrap
                  onClick={() => open({ entry: c.entry })}
                  testId={`bot-channel-${c.channel_type}`}
                />
                {c.channel_type === 'wecom' && <BotChannelWecomNotes slug={slug} member={member} name={name} connection={c} provesLive={data?.proves_live === true} previewOnNow={previewOn(c.channel_type)} />}
              </Fragment>
            ) : (
              // A hand-written entry is listed, not edited.
              <div key={c.server} className="flex items-center gap-3 w-full px-3.5 py-3 border-t border-border first:border-t-0" data-testid={`bot-channel-${c.server}`}>
                <RowIcon icon={<ChannelBrandIcon channel={c.channel_type} size={16} />} />
                <RowText label={label} sub={sub} />
              </div>
            )
          })}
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
              onClick={() => open({ connect: kind })}
              testId={`bot-channel-connect-${kind}`}
            />
          ))}
        </RowGroup>
      )}
      {read.isSuccess && productRestart && <BotChannelsRestart />}
      {/* A hand-written entry has no page, so its own restart stays here, as on the Profile group. */}
      {read.isSuccess && live && connections
        .filter((c) => !(c.managed && CHANNEL_FORMS[c.channel_type]) && c.valid && !c.refused && !c.held && !c.bot_id_changed && !needsTokens(c, slackRelay))
        .map((c) => (
          <BotChannelRestartConnection key={c.server} slug={slug} member={member} connection={c} channel={`${CHANNEL_FORMS[c.channel_type]?.label(t) ?? c.channel_type} (${c.server})`} />
        ))}
      {push?.hosts[0] && shown ? createPortal(pageBody(shown), push.hosts[0]) : null}
      {push?.hosts[1] && shownSettings ? createPortal(settingsBody(), push.hosts[1]) : null}
    </div>
  )
}
