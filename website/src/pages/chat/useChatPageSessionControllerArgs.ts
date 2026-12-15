import type { MutableRefObject } from 'react'
import type { NavigateFunction, NavigationType } from 'react-router-dom'

import type { AppDispatch } from '../../store'
import type { ChatSlot, SessionInfo } from '../../types'
import type { PasteBlock } from '../../utils/pasteTokens'

/** What ChatPage hands `useChatPageSessionController`. */
export interface UseChatPageSessionControllerArgs {
  activeSlot: string | null
  activeSlotRef: MutableRefObject<string | null>
  connected: boolean
  dispatch: AppDispatch
  drafts: MutableRefObject<Record<string, string>>
  embedMode?: 'chat' | 'sessions'
  embedded?: boolean
  fileDrafts: MutableRefObject<Record<string, string[]>>
  filteredSlots: ChatSlot[]
  filteredSlotsRef: MutableRefObject<ChatSlot[]>
  history: SessionInfo[]
  /** "Open Sessions in Their Own Tab": a new chat opens its own tab too. */
  createdChatOpensTab: boolean
  /** Whether the composer holds any non-whitespace text. A boolean, not the
   *  text: the page must not re-render per keystroke to feed this hook. */
  inputNonBlank: boolean
  isMobile: boolean
  locationKey: string
  locationPathname: string
  locationHash: string
  mode?: string
  navigate: NavigateFunction
  navigationType: NavigationType
  newSessionRef: MutableRefObject<boolean>
  noUrlSync?: boolean
  pasteDrafts: MutableRefObject<Record<string, PasteBlock[]>>
  popout?: boolean
  prevSlot: MutableRefObject<string | null>
  saveDrafts: () => void
  searchParams: URLSearchParams
  slots: ChatSlot[]
  /** Whether split view is showing (an app's draft launch shown there is kept). */
  splitMode: boolean
  tokenConsumingRef: MutableRefObject<boolean>
  /** Changes when `tokenConsumingRef` is released, so the auto-select runs again. */
  tokenReleaseTick: number
}
