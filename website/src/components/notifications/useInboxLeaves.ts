import { useLayoutEffect, useMemo, useRef } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import { useGuardedLeave, useMayLeaveForNavigation } from '../NavigationLeaveGuard'
import { useAppDispatch, useAppStore } from '../../store'
import { resumeFromHistory, switchSlot } from '../../store/chatSlice'
import { relayPaneOpened, setPendingPaneSlot } from '../../store/instancesSlice'
import { useQuery } from '@tanstack/react-query'
import { api, type InstanceView } from '../../api/client'
import { useSelectInstance } from '../../hooks/useSelectInstance'
import type { Notification } from '../../types'
import { useLoadedInstalledApps } from '../../hooks/panelTabRegistry'
import { hiddenChatAppPage, memberThreadPage, noteResumeTarget } from './chatPlace'
import { useOpenNoteLink } from './openNoteLink'

const NO_INSTANCES: InstanceView[] = []

/** Every way out of the bell's inbox, each through the page's leave guard and
 *  each closing the sheet: the bell is reachable from a page holding an unsaved
 *  draft, and a jump that stays on the same pathname would leave the sheet open. */
export function useInboxLeaves(closePanel: () => void) {
  const leave = useGuardedLeave()
  const navigate = useNavigate()
  const mayLeave = useMayLeaveForNavigation()
  const { pathname } = useLocation()
  const here = useRef<string | null>(pathname)
  // Emptied on unmount too: a page's own inbox goes with its page, and never hears of the next.
  useLayoutEffect(() => {
    here.current = pathname
    return () => { here.current = null }
  }, [pathname])
  const dispatch = useAppDispatch()
  const store = useAppStore()
  const installedApps = useLoadedInstalledApps()
  // The list the bell's own crew read keeps; read here only for the crew an item names.
  const { data: crews } = useQuery({ queryKey: ['instances'], queryFn: () => api.listInstances(), enabled: false })
  const { selectInstance } = useSelectInstance(crews?.instances ?? NO_INSTANCES)
  // A note's link opens as it does from the feed: a local chat link selects its session first.
  const openNoteLink = useOpenNoteLink()
  return useMemo(() => ({
    /** "Ask the agent" on an error goes to a chat by itself; the sheet must not stay over it. */
    onHandoff: closePanel,
    /** Another crew's chat, in that crew's own window; its window alone for a wait that
     *  names no chat, or for a relay Crew, whose page takes no chat from here. This page stays as it is behind it, so no draft is at risk. */
    onOpenCrewChat: (crewId: string, slot: string) => {
      closePanel()
      const relay = store.getState().instances?.relayTabs?.find(t => t.id === crewId)
      if (relay) { dispatch(relayPaneOpened(relay)); return }
      const warm = store.getState().instances?.warm?.[crewId]
      const reloads = selectInstance(crewId)
      if (slot) dispatch(setPendingPaneSlot({ id: crewId, key: slot, staleToken: reloads && warm ? warm.token : undefined }))
    },
    onOpenUrl: (url: string) => leave(() => { closePanel(); openNoteLink(url) }, url),
    onOpenChat: (slot: string, note?: Notification) => leave(async () => {
      closePanel()
      // Where the chat is drawn, by the detail panel's own rule (`chatPlace`): a
      // Bot's DM thread on the Members page, an app's hidden chat on its page.
      const slots = store.getState().dashboard.slots
      const open = slots.find(s => s.key === slot)
      const page = memberThreadPage(slot, open, note?.member ?? null, slots) ?? hiddenChatAppPage(open, installedApps)
      if (page) { navigate(page); return }
      // A note can name a chat that is closed now: reopen it from its saved
      // transcript, as the note's detail panel does. A live one is opened by key.
      const live = !!open
      if (!live && note) {
        const pressedAt = here.current
        try {
          await dispatch(resumeFromHistory(noteResumeTarget(slot, note))).unwrap()
        } catch (e) {
          // eslint-disable-next-line no-console -- /chat explains a failed resume; keep the cause for diagnosis
          console.error('Resume failed', e)
        }
        // They went somewhere else during the resume, and that is the later choice.
        if (here.current !== pressedAt) return
        // Asked again: the page on screen may have started a draft during the resume.
        const go = () => { navigate('/chat') }
        if (mayLeave(go)) go()
        return
      }
      // Switched by the person's own gesture, as the detail panel's Go to chat is: a chat
      // page already on screen follows its open chat, not a pushed `?sid=`.
      dispatch(switchSlot({ key: slot, announceOnMissing: true, gesture: true }))
      navigate('/chat')
    }, '/chat'),
  }), [leave, navigate, mayLeave, openNoteLink, dispatch, store, closePanel, installedApps, selectInstance])
}
