import type { MutableRefObject } from 'react'
import type { NavigateFunction, NavigationType } from 'react-router-dom'

import type { AppDispatch } from '../../store'
import type { ChatSlot } from '../../types'

/** What ChatPage hands `useChatPageSessionController`. */
export interface UseChatPageSessionControllerArgs {
  activeSlot: string | null
  activeSlotRef: MutableRefObject<string | null>
  connected: boolean
  dispatch: AppDispatch
  embedMode?: 'chat' | 'sessions'
  embedded?: boolean
  filteredSlots: ChatSlot[]
  filteredSlotsRef: MutableRefObject<ChatSlot[]>
  /** "Open Sessions in Their Own Tab": a new chat opens its own tab too. */
  createdChatOpensTab: boolean
  isMobile: boolean
  locationKey: string
  locationPathname: string
  locationHash: string
  mode?: string
  navigate: NavigateFunction
  navigationType: NavigationType
  newSessionRef: MutableRefObject<boolean>
  noUrlSync?: boolean
  popout?: boolean
  searchParams: URLSearchParams
  slots: ChatSlot[]
  /** Whether split view is showing (an app's draft launch shown there is kept). */
  splitMode: boolean
  tokenConsumingRef: MutableRefObject<boolean>
  /** Changes when `tokenConsumingRef` is released, so the auto-select runs again. */
  tokenReleaseTick: number
}
