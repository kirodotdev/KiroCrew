import { useId } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { useNavigate } from 'react-router-dom'
import { api } from '../../api/client'
import type { BotChannelConnection, BotChannelsRead } from '../../api/client/agents'
import { Btn } from '../../components/ui'
import ErrorNotice from '../../components/ErrorNotice'
import { timeAgo } from '../../utils/timeAgo'
import { CHANNEL_FORMS, botChannelsQueryKey, canStartTurns, saveErrorText } from './BotChannelsSection'

/** What a WeCom row needs under its status line: the ids its server last refused,
 *  each with an Add button (an owner rarely knows their own WeCom id, so they find
 *  it here after one message), and a way to the Feature preview it is held for. */
export default function BotChannelWecomNotes({ slug, member, name, connection, provesLive, previewOnNow = false }: {
  slug: string
  member: string
  /** The Bot's name, for the save error's words. */
  name: string
  connection: BotChannelConnection
  /** The host can prove a message live (`proves_live`). */
  provesLive: boolean
  /** The preview was turned on since the gateway started: the row asks for a restart. */
  previewOnNow?: boolean
}) {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const trustHintId = useId()
  const queryClient = useQueryClient()
  // The page's own save, naming only the id to add: the gateway appends it to the list
  // as it is under its config lock, so a sender another tab removed is not put back.
  // Tokens and the conversation list left out keep the stored ones.
  const add = useMutation({
    mutationFn: (id: string) => api.saveBotChannel(slug, connection.channel_type, {
      member,
      create: false,
      // The row this id was refused on: never added to a connection that replaced it.
      entry: connection.entry,
      tokens: {},
      add_senders: [id],
    }),
    onSuccess: (data: BotChannelsRead) => queryClient.setQueryData(botChannelsQueryKey(slug, member), data),
  })
  // Refused by the Bot ID the connection had before it changed: not this one's to add.
  const refused = connection.bot_id_changed ? [] : connection.refused_senders ?? []
  const previewOff = connection.held === 'preview_off' && !previewOnNow
  if (!refused.length && !previewOff) return null
  const trustHint = refused.length > 0 && provesLive && previewOnNow && canStartTurns(connection, previewOnNow)
  return (
    <div className="flex flex-col gap-1 px-3.5 pb-3 pl-[58px] text-[12px]" data-testid="bot-channel-wecom-notes">
      {previewOff && (
        <Btn
          type="button"
          className="self-start border-0 bg-transparent hover:bg-transparent px-0 py-0 text-[12px] text-accent hover:underline"
          onClick={() => navigate('/settings/developer/feature-previews')}
          data-testid="bot-channel-wecom-preview-link"
        >
          {t('pages.settings.developerPanel.feature_previews')}
        </Btn>
      )}
      {refused.map(({ id, at }) => (
        <div key={id} className="flex flex-wrap items-center gap-x-2 gap-y-1" data-testid="bot-channel-wecom-refused">
          {/* When it last wrote, so the owner can tell their own message from another's. */}
          <span className="text-muted break-all">{t('pages.membersPage.bot_channels_wecom_refused', { id, ago: timeAgo(at * 1000) })}</span>
          <Btn
            type="button"
            className="px-2 py-0.5 text-[12px]"
            busy={add.isPending && add.variables === id}
            disabled={add.isPending}
            onClick={() => add.mutate(id)}
            aria-describedby={trustHint ? trustHintId : undefined}
            data-testid={`bot-channel-wecom-add-${id}`}
          >
            {t('pages.membersPage.bot_channels_wecom_add')}
          </Btn>
        </div>
      ))}
      {trustHint && <span id={trustHintId} className="text-muted">{CHANNEL_FORMS[connection.channel_type].trustHint(t)}</span>}
      <ErrorNotice
        title={t('pages.membersPage.bot_channels_save_error')}
        message={add.isError ? saveErrorText(add.error, t, name, CHANNEL_FORMS[connection.channel_type]) : null}
        askAgent
        testId="bot-channel-wecom-add-error"
      />
    </div>
  )
}
