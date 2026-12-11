/**
 * Opens what a clicked OS notification banner is about.
 *
 * The click arrives from the service worker (`installSwNotificationClick`) or
 * from a banner the page made itself (`lib/nativeNotify.ts`). A banner for a
 * session switches to that session, the way the notification detail panel's
 * "Go to chat" button does; one with only a deep link goes to that dashboard
 * path. Nothing reloads the page, so a draft in an open composer survives.
 */
import { useEffect } from 'react'
import { useNavigate } from 'react-router-dom'
import { useAppDispatch } from '../store'
import { switchSlot } from '../store/chatSlice'
import { onNotificationClick } from '../lib/notificationClick'
import { safeInternalUrl } from '../components/notifications/notifMeta'

export function useNotificationClickRouting() {
  const dispatch = useAppDispatch()
  const navigate = useNavigate()
  useEffect(
    () =>
      onNotificationClick(({ slot, url }) => {
        if (slot) {
          dispatch(switchSlot({ key: slot, announceOnMissing: true, gesture: true }))
          navigate('/chat')
          return
        }
        const path = safeInternalUrl(url)
        if (path) navigate(path)
      }),
    [dispatch, navigate],
  )
}
