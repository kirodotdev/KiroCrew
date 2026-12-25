/**
 * Bot messaging channels in the Bot list, Slack style. The Bots are the DMs; the
 * channels sit above them in the same list, with unread badges and a New
 * channel action. A channel opens over the main chat column (drawn by
 * BotMessagingColumn); a Bot row closes it again. Two placements: rows in the
 * roster column, and a section of the folded switcher's list.
 */
import { useId } from 'react'
import { useTranslation } from 'react-i18next'
import { Plus } from 'lucide-react'

import { Btn, PanelSectionHeader } from '../../../components/ui'
import ErrorNotice from '../../../components/ErrorNotice'
import { ChannelRow } from './BotMessagingView'
import { reportForError } from '../../../utils/errorReport'
import { botMessagingView, isBotMessagingBlocked, useConversations, useBotMessagingBlocked, useBotMessagingDraftHeld, useBotMessagingOn, useBotMessagingReadError, useOpenChannel } from './useBotMessaging'

/** New channel. While the channels policy keeps bot messaging off it opens
 *  nothing (the dialog could not make a channel): its tooltip and the notice
 *  under it (*noticeId*) say why. */
function NewChannelAction({ before, noticeId }: { before?: () => void; noticeId: string }) {
  const { t } = useTranslation()
  const blocked = useBotMessagingBlocked()
  return (
    <Btn
      aria-label={t('pages.botMessaging.new_channel')}
      title={blocked ? t('pages.botMessaging.policy_off_title') : t('pages.botMessaging.new_channel')}
      aria-disabled={blocked || undefined}
      aria-describedby={blocked ? noticeId : undefined}
      className={`px-1 py-0 border-transparent${blocked ? ' opacity-40 cursor-not-allowed hover:bg-transparent' : ''}`}
      onClick={() => { if (blocked) return; before?.(); botMessagingView.setNewOpen(true) }}
      data-testid="bot-messaging-new-channel"
    >
      <Plus className="lucide-inline" aria-hidden="true" />
    </Btn>
  )
}

/** A failed channel list, stacked so it reads at the narrowest roster: the title
 *  beside its icon, the gateway's reason under it, the hand-off under that. The
 *  channels policy's refusal is a setting, not a failure, so it says that in
 *  plain words, in the amber of a part that is off. */
function ListFailed({ id, testId, askAgent, className }: { id: string; testId: string; askAgent: boolean; className?: string }) {
  const { t } = useTranslation()
  const error = useBotMessagingReadError(null)
  const blocked = isBotMessagingBlocked(error)
  const reason = error?.message ?? ''
  return (
    <ErrorNotice
      id={id}
      impact={blocked ? 'partial' : 'blocking'}
      askAgent={askAgent}
      title={!error ? undefined : blocked ? t('pages.botMessaging.policy_off_title') : reason ? t('pages.botMessaging.list_failed') : undefined}
      message={!error ? null : blocked ? t('pages.botMessaging.policy_off_body') : reason || t('pages.botMessaging.list_failed')}
      report={error ? reportForError(error) : undefined}
      className={`mt-1.5 ${className ?? ''}`}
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
  const noticeId = useId()
  return (
    <>
      <li className="px-3 pt-2 pb-1" data-testid="bot-messaging-roster-channels">
        <PanelSectionHeader label={t('pages.botMessaging.channels')} count={channels.length} trailing={<NewChannelAction noticeId={noticeId} />} />
        <ListFailed id={noticeId} testId="bot-messaging-roster-error" askAgent={!draftHeld} />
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
  const noticeId = useId()
  return (
    <div className="mb-1 border-b border-border pb-1" data-testid="bot-messaging-switcher-channels">
      <PanelSectionHeader
        label={t('pages.botMessaging.channels')}
        count={channels.length}
        className="px-2.5 pt-1 pb-0.5"
        trailing={<NewChannelAction before={onPicked} noticeId={noticeId} />}
      />
      <ListFailed id={noticeId} testId="bot-messaging-switcher-error" askAgent={!draftHeld} className="mx-2.5 mb-1" />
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
