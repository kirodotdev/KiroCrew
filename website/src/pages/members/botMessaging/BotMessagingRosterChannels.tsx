/**
 * Bot messaging channels in the Bot list, Slack style. The Bots are the DMs; the
 * channels sit above them in the same list, with unread badges and a New
 * channel action. A channel opens over the main chat column (drawn by
 * BotMessagingColumn); a Bot row closes it again. Two placements: rows in the
 * roster column, and a section of the folded switcher's list.
 */
import { useTranslation } from 'react-i18next'
import { Plus } from 'lucide-react'

import { Btn, PanelSectionHeader } from '../../../components/ui'
import ErrorNotice from '../../../components/ErrorNotice'
import { ChannelRow } from './BotMessagingView'
import { reportForError } from '../../../utils/errorReport'
import { botMessagingView, useConversations, useBotMessagingDraftHeld, useBotMessagingOn, useBotMessagingReadError, useOpenChannel } from './useBotMessaging'

function NewChannelAction({ before }: { before?: () => void }) {
  const { t } = useTranslation()
  return (
    <Btn
      aria-label={t('pages.botMessaging.new_channel')}
      title={t('pages.botMessaging.new_channel')}
      className="px-1 py-0 border-transparent"
      onClick={() => { before?.(); botMessagingView.setNewOpen(true) }}
      data-testid="bot-messaging-new-channel"
    >
      <Plus className="lucide-inline" aria-hidden="true" />
    </Btn>
  )
}

/** A failed channel list: the gateway's reason under the generic line (blocked by
 *  the channels policy, a failed start), with the refusal's own report for the
 *  agent hand-off. */
function ListFailed({ testId, askAgent, className }: { testId: string; askAgent: boolean; className?: string }) {
  const { t } = useTranslation()
  const error = useBotMessagingReadError(null)
  const reason = error?.message ?? ''
  return (
    <ErrorNotice
      variant="inline"
      messagePlacement="below"
      actionPlacement="below"
      askAgent={askAgent}
      title={error && reason ? t('pages.botMessaging.list_failed') : undefined}
      message={error ? reason || t('pages.botMessaging.list_failed') : null}
      report={error ? reportForError(error) : undefined}
      className={className}
      testId={testId}
    />
  )
}

function useChannels() {
  return useConversations().filter(c => c.kind === 'channel' && !c.homeOf)
}

function RosterRows({ onOpened }: { onOpened?: () => void }) {
  const { t } = useTranslation()
  const channels = useChannels()
  const openId = useOpenChannel()
  // No hand-off while a channel holds unsent text: leaving the page would lose it.
  const draftHeld = useBotMessagingDraftHeld()
  return (
    <>
      <li className="px-3 pt-2 pb-1" data-testid="bot-messaging-roster-channels">
        <PanelSectionHeader label={t('pages.botMessaging.channels')} count={channels.length} trailing={<NewChannelAction />} />
        <ListFailed testId="bot-messaging-roster-error" askAgent={!draftHeld} />
      </li>
      {channels.map(c => (
        <li key={c.id} className="px-2">
          <ChannelRow c={c} bot={null} active={openId === c.id} onOpen={() => { botMessagingView.openChannel(c.id); onOpened?.() }} />
        </li>
      ))}
      <li className="px-3 pt-3 pb-1">
        <PanelSectionHeader label={t('pages.botMessaging.bots')} />
      </li>
    </>
  )
}

function SwitcherRows({ onPicked }: { onPicked: () => void }) {
  const { t } = useTranslation()
  const channels = useChannels()
  const openId = useOpenChannel()
  // No hand-off while a channel holds unsent text: leaving the page would lose it.
  const draftHeld = useBotMessagingDraftHeld()
  return (
    <div className="mb-1 border-b border-border pb-1" data-testid="bot-messaging-switcher-channels">
      <PanelSectionHeader
        label={t('pages.botMessaging.channels')}
        count={channels.length}
        className="px-2.5 pt-1 pb-0.5"
        trailing={<NewChannelAction before={onPicked} />}
      />
      <ListFailed testId="bot-messaging-switcher-error" askAgent={!draftHeld} className="mx-2.5" />
      {channels.map(c => (
        <div key={c.id} role="option" aria-selected={openId === c.id}>
          <ChannelRow c={c} bot={null} active={openId === c.id} onOpen={() => { onPicked(); botMessagingView.openChannel(c.id) }} />
        </div>
      ))}
      <PanelSectionHeader label={t('pages.botMessaging.bots')} className="px-2.5 pt-2 pb-0.5" />
    </div>
  )
}

/** `<li>` rows for the roster's list: Channels, then a Bots header. */
export function RosterChannelRows({ onOpened }: { onOpened?: () => void }) {
  return useBotMessagingOn() ? <RosterRows onOpened={onOpened} /> : null
}

/** The same channels inside the folded switcher's list. */
export function SwitcherChannelRows({ onPicked }: { onPicked: () => void }) {
  return useBotMessagingOn() ? <SwitcherRows onPicked={onPicked} /> : null
}
