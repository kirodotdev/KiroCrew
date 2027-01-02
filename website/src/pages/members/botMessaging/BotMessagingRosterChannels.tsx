/**
 * Bot messaging channels in the Bot list, Slack style. The Bots are the DMs; the
 * channels sit above them in the same list, with unread badges and a New
 * channel action. A channel opens over the main chat column (drawn by
 * BotMessagingColumn); a Bot row closes it again.
 */
import { useTranslation } from 'react-i18next'
import { Plus } from 'lucide-react'

import { Btn } from '../../../components/ui'
import ErrorNotice from '../../../components/ErrorNotice'
import { RosterPart } from '../RosterPart'
import { ChannelRow } from './BotMessagingView'
import { reportForError } from '../../../utils/errorReport'
import { botMessagingView, useConversations, useBotMessagingDraftHeld, useBotMessagingOn, useBotMessagingReadError, useOpenChannel } from './useBotMessaging'

const HEADER_CLS = 'flex items-center h-7 mt-1 pl-2.5 pr-1.5 text-[12px] text-muted select-none'

function NewChannelAction() {
  const { t } = useTranslation()
  return (
    <Btn
      aria-label={t('pages.botMessaging.new_channel')}
      title={t('pages.botMessaging.new_channel')}
      className="px-1 py-0 border-transparent"
      onClick={() => botMessagingView.setNewOpen(true)}
      data-testid="bot-messaging-new-channel"
    >
      <Plus className="lucide-inline" aria-hidden="true" />
    </Btn>
  )
}

/** A failed channel list, stacked so it reads at the narrowest roster: the title
 *  beside its icon, the gateway's reason under it, the hand-off under that. */
function ListFailed({ askAgent }: { askAgent: boolean }) {
  const { t } = useTranslation()
  const error = useBotMessagingReadError(null)
  const reason = error?.message ?? ''
  return (
    <ErrorNotice
      impact="blocking"
      askAgent={askAgent}
      title={error && reason ? t('pages.botMessaging.list_failed') : undefined}
      message={error ? reason || t('pages.botMessaging.list_failed') : null}
      report={error ? reportForError(error) : undefined}
      className="mt-1.5"
      testId="bot-messaging-roster-error"
    />
  )
}

function useChannels() {
  return useConversations().filter(c => c.kind === 'channel' && !c.homeOf)
}

function RosterRows({ onOpened, compact, clock }: RosterChannelRowsProps) {
  const { t } = useTranslation()
  const channels = useChannels()
  const openId = useOpenChannel()
  // No hand-off while a channel holds unsent text: leaving the page would lose it.
  const draftHeld = useBotMessagingDraftHeld()
  return (
    <>
      <RosterPart of="full" as="li" compact={compact} clock={clock} data-testid="bot-messaging-roster-channels">
        <div className={HEADER_CLS}>
          <span className="flex-1">{t('pages.botMessaging.channels')} <span className="text-[11px] tabular-nums">{channels.length}</span></span>
          <NewChannelAction />
        </div>
      </RosterPart>
      <li className="px-2.5 empty:hidden"><ListFailed askAgent={!draftHeld} /></li>
      {channels.map(c => (
        <li key={c.id}>
          <ChannelRow c={c} bot={null} active={openId === c.id} onOpen={() => { botMessagingView.openChannel(c.id); onOpened?.() }} />
        </li>
      ))}
      {channels.length > 0 && compact && <li className="mx-2.5 my-1 border-t border-border" aria-hidden="true" />}
      <RosterPart of="full" as="li" compact={compact} clock={clock}>
        <div className={HEADER_CLS}>{t('pages.botMessaging.bots')}</div>
      </RosterPart>
    </>
  )
}

interface RosterChannelRowsProps { onOpened?: () => void; compact: boolean; clock: string }

/** `<li>` rows for the roster's list: Channels, then the Bots. The compact list
 *  draws the channels alone, over a hairline. */
export function RosterChannelRows(props: RosterChannelRowsProps) {
  return useBotMessagingOn() ? <RosterRows {...props} /> : null
}
