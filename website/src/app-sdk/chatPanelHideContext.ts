import { createContext, useContext } from 'react'
import type { ChatPanelHideKey } from './chatEmbedHide'

const NOTHING_HIDDEN: readonly ChatPanelHideKey[] = []

/** The parts the nearest `ChatPanel` hides. Empty outside a panel, so the chat
 *  page and every panel that passed no `hide` keep all their parts. */
export const ChatPanelHideContext = createContext<readonly ChatPanelHideKey[]>(NOTHING_HIDDEN)

const NO_FOLLOW_UPS: readonly string[] = []

/** The follow-up options a composer may show: none under a panel that hides
 *  `followUps`, so every composer it mounts, a Split View cell's included,
 *  draws no chips and no Tab suggestion. */
export const useShownFollowUps = (options: readonly string[]): readonly string[] =>
  useContext(ChatPanelHideContext).includes('followUps') ? NO_FOLLOW_UPS : options
