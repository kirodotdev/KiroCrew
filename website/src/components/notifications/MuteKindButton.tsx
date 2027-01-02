/**
 * "Don't remind me about this" on one note: one press mutes the note's channel, on the
 * gateway that holds the note, and marks that kind read there. The line under it says what
 * that covers in words the person has seen: a system channel by its name in Settings, an
 * app's channel by this note's title and that name, and the crew when that is another one. It is the switch
 * Settings > Notifications shows, and is turned back on there. Never offered on a note
 * that asks for an answer; the gateway refuses those too.
 */
import { useId } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { BellOff } from 'lucide-react'
import { api, isCrewWithoutInbox } from '../../api/client'
import type { Notification } from '../../types'
import ErrorNotice from '../ErrorNotice'
import StatusNotice from '../StatusNotice'
import { Btn } from '../ui'
import { channelIdLabel } from './notificationChannels'
import type { RemoteCrew } from './remoteInboxModel'
import { inboxWire } from './remoteInboxWire'
import { remoteInboxKey } from './useRemoteInbox'

/** What was muted: *kind* as Settings names it, notes like *title* for an app's; and on which crew. */
export interface KindMuted { kind: string; title?: string; crew?: string }

const named = (n: Notification): KindMuted => {
  const channel = String(n.channel ?? '')
  return { kind: channelIdLabel(channel), title: channel.startsWith('system.') ? undefined : n.title }
}

const canMute = (n: Notification): boolean =>
  typeof n.channel === 'string' && !!n.channel && n.channel.length <= 256 && !n._local && !n.silenced && n.kind !== 'approval' && n.channel !== 'system.approval' && !n.approval_id && !n.kas_ask && !n.offers_choices

export function MuteKindButton({ n, crew, onPress, onFailed, onMuted }: {
  n: Notification
  /** The crew that holds the note; this gateway's own without one. */
  crew?: RemoteCrew
  onPress?: () => void
  onFailed?: () => void
  onMuted: (muted: KindMuted) => void
}) {
  const { t } = useTranslation()
  const coversId = useId()
  const what = named(n)
  const queryClient = useQueryClient()
  const mute = useMutation({
    retry: false,
    mutationFn: async () => { await (crew ? inboxWire(crew).post('api/notifications/mute', { ts: n.ts }) : api.muteNotificationKind(n.ts)) },
    onSuccess: () => onMuted({ ...what, crew: crew?.name }),
    onError: () => onFailed?.(),
    onSettled: () => { void queryClient.invalidateQueries({ queryKey: crew ? remoteInboxKey(crew.id) : ['notification-channels'] }) },
  })
  if (!canMute(n)) return null
  const old = crew && mute.isError && isCrewWithoutInbox(mute.error)
  return <div>
    <Btn
      data-testid="mute-note-kind"
      aria-describedby={old ? undefined : coversId}
      busy={mute.isPending}
      disabled={!!old}
      onClick={() => { onPress?.(); mute.mutate() }}
    ><BellOff size={13} aria-hidden="true" />{t('components.notifications.muteKind.button')}</Btn>
    {!old && <p id={coversId} className="mt-1.5 text-[12.5px] text-muted break-words">{
      what.title ? crew ? t('components.notifications.muteKind.covers_like_crew', { ...what, crew: crew.name }) : t('components.notifications.muteKind.covers_like', { ...what })
        : crew ? t('components.notifications.muteKind.covers_crew', { kind: what.kind, crew: crew.name }) : t('components.notifications.muteKind.covers', { kind: what.kind })
    }</p>}
    {/* No hand-off: the bell lies over a page that may hold an unsaved draft. */}
    <ErrorNotice variant="inline" testId="mute-note-kind-error" message={!mute.isError ? null
      : old ? t('components.notifications.muteKind.crew_old', { crew: crew.name })
      : t('components.notifications.muteKind.failed')} />
  </div>
}

/** Says which kind was muted and where it is turned back on. */
export function KindMutedNotice({ muted, onDismiss, className = 'mb-2' }: { muted: KindMuted | null; onDismiss?: () => void; className?: string }) {
  const { t } = useTranslation()
  return <StatusNotice tone="info" className={className} testId="note-kind-muted" onDismiss={onDismiss} message={!muted ? null
    : muted.title ? muted.crew ? t('components.notifications.muteKind.done_like_crew', { ...muted }) : t('components.notifications.muteKind.done_like', { ...muted })
    : muted.crew ? t('components.notifications.muteKind.done_crew', { kind: muted.kind, crew: muted.crew })
    : t('components.notifications.muteKind.done', { kind: muted.kind })} />
}
