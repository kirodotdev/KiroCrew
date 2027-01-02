/**
 * Bot messaging around the Bot page's chat column: a channel opened from the Bot
 * list covers the thread (which stays mounted underneath) until Back or a Bot
 * row. Mounted with no Bot picked too (`bot` is ''), so a channel opened from a
 * team view has its pane. The channel header carries a slot the folded Bot switcher moves into
 * (`BotMessagingSwitcherSlot`), so the switcher stays reachable over a channel.
 * With the flag off the column renders untouched.
 */
import { useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { ArrowLeft } from 'lucide-react'

import { Btn } from '../../../components/ui'
import { ChannelPane, NewChannelDialog } from './BotMessagingView'
import { BotMessagingSwitcherSlot, botMessagingView, useConversation, useBotMessagingUsers, useBotMessagingOn, useOpenChannel } from './useBotMessaging'

function Column({ bot, botLabel, covered, children }: { bot: string; botLabel: string; covered: boolean; children: ReactNode }) {
  const { t } = useTranslation()
  const { isBot } = useBotMessagingUsers()
  const channel = useConversation(useOpenChannel())
  const [slot, setSlot] = useState<HTMLDivElement | null>(null)
  // The list holds every channel, so the open one may not hold this Bot: its
  // details then speak for the first Bot that is in it, or for none.
  const paneBot = !channel || channel.members.includes(bot) ? bot : channel.members.find(isBot) ?? ''
  return (
    <BotMessagingSwitcherSlot.Provider value={channel ? slot : null}>
      <div className="relative flex flex-1 min-w-0 min-h-0" data-testid="bot-messaging-column">
        {/* Kept mounted under an open channel, but inert: no Tab, click or typing
            reaches the covered Bot chat. */}
        <div className="contents" {...({ inert: channel ? '' : undefined } as { inert?: string })} data-testid="bot-messaging-covered">
          {children}
        </div>
        {channel && (
          <div className="absolute inset-0 z-30 flex bg-bg">
            <ChannelPane
              // Keyed: a channel's own state and its pending callbacks (a reaction
              // that fails late) stay with it, never land in the next channel.
              key={channel.id}
              bot={paneBot}
              channelId={channel.id}
              covered={covered}
              headerLead={(
                <>
                  <div ref={setSlot} className="flex items-center" data-testid="bot-messaging-switcher-slot" />
                  <Btn onClick={() => botMessagingView.close()} className="mr-1 px-1.5" aria-label={botLabel ? t('pages.botMessaging.back_to_bot', { name: botLabel }) : t('components.modal.close')}>
                    <ArrowLeft className="lucide-inline" aria-hidden="true" />
                  </Btn>
                </>
              )}
            />
          </div>
        )}
        <NewChannelDialog bot={null} />
      </div>
    </BotMessagingSwitcherSlot.Provider>
  )
}

/** *covered*: something over the column (the phone roster drawer), so nothing
 *  in an open channel counts as seen until it is gone. */
export function BotMessagingColumn({ bot, botLabel, covered = false, children }: { bot: string; botLabel: string; covered?: boolean; children: ReactNode }) {
  if (!useBotMessagingOn()) return <>{children}</>
  return <Column bot={bot} botLabel={botLabel} covered={covered}>{children}</Column>
}

/** The Bot's own side panel (Dashboard, Sessions, Workspace), hidden while a
 *  channel is open: a channel is not one Bot's. It returns with the Bot. */
export function HiddenWhileChannelOpen({ children }: { children: ReactNode }) {
  // Kept mounted, so its open tabs and scroll are where they were on the way back.
  const open = useOpenChannel()
  return <div className={open ? 'hidden' : 'contents'} data-testid="bot-messaging-side-panel-host">{children}</div>
}
