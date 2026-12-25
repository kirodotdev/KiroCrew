import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { useNavigate } from 'react-router-dom'
import { api } from '../../api/client'
import type { BotChannelConnection, BotChannelsRead } from '../../api/client/agents'
import { Btn } from '../../components/ui'
import ErrorNotice from '../../components/ErrorNotice'
import { CHANNEL_FORMS, botChannelsQueryKey, saveErrorText } from './BotChannelsSection'

/** What a WeCom row needs under its status line: the ids its server last refused,
 *  each with an Add button (an owner rarely knows their own WeCom id, so they find
 *  it here after one message), and a way to the Feature preview it is held for. */
export default function BotChannelWecomNotes({ slug, member, name, connection }: {
  slug: string
  member: string
  /** The Bot's name, for the save error's words. */
  name: string
  connection: BotChannelConnection
}) {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  // The page's own save: tokens and the conversation list left out keep the stored ones.
  // The list is read again first, so a sender another tab removed is not put back.
  const add = useMutation({
    mutationFn: async (id: string) => {
      const now = await api.botChannels(slug, member)
      const current = now.connections.find((c) => c.entry === connection.entry) ?? connection
      return api.saveBotChannel(slug, connection.channel_type, {
        member,
        create: false,
        tokens: {},
        allow_senders: [...current.allow_senders.filter((s) => s !== id), id],
      })
    },
    onSuccess: (data: BotChannelsRead) => queryClient.setQueryData(botChannelsQueryKey(slug, member), data),
  })
  const refused = connection.refused_senders ?? []
  const previewOff = connection.held === 'preview_off'
  if (!refused.length && !previewOff) return null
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
      {refused.map((id) => (
        <div key={id} className="flex flex-wrap items-center gap-x-2 gap-y-1" data-testid="bot-channel-wecom-refused">
          <span className="text-muted break-all">{t('pages.membersPage.bot_channels_wecom_refused', { id })}</span>
          <Btn
            type="button"
            className="px-2 py-0.5 text-[12px]"
            busy={add.isPending && add.variables === id}
            disabled={add.isPending}
            onClick={() => add.mutate(id)}
            data-testid={`bot-channel-wecom-add-${id}`}
          >
            {t('pages.membersPage.bot_channels_wecom_add')}
          </Btn>
        </div>
      ))}
      <ErrorNotice
        title={t('pages.membersPage.bot_channels_save_error')}
        message={add.isError ? saveErrorText(add.error, t, name, CHANNEL_FORMS[connection.channel_type]) : null}
        askAgent
        testId="bot-channel-wecom-add-error"
      />
    </div>
  )
}
