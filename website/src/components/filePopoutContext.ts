/**
 * What a file link's "Pop out to window" (`FilePathMenu`) needs from the page
 * it sits on: the chat its side panel opens files for, how to pop a file out,
 * and whether that chat's panel holds unsaved edits for a file.
 *
 * Kept apart from its provider (`FilePopoutHost`), which brings the side
 * panel's tab store and the pop-out window controller. The menu renders in app
 * windows too, and importing those here would put both into the first load the
 * dashboard shares with every app window.
 */
import { createContext, useContext, useSyncExternalStore } from 'react'
import { usePaneSlot } from '../providers/paneSlot'

export interface FilePopoutActions {
  /** The chat this page's side panel opens files for; `null` for none. */
  slot: string | null
  /** Open `path` in its own window, for `chat`. */
  open: (path: string, chat: string | null) => void
  /** Whether `chat`'s side panel holds unsaved edits for `path`. */
  unsaved: (chat: string | null, path: string) => boolean
  /** Subscribe to changes of what `unsaved` answers. */
  subscribe: (onChange: () => void) => () => void
}

/** `null` where no side-panel page is above: the file pop-out window, and
 *  every page without a side panel. */
export const FilePopoutContext = createContext<FilePopoutActions | null>(null)

const noSubscribe = () => () => {}

/**
 * The pop-out for a file link here, or `null` where no side-panel page is above.
 * `chat` is the chat it pops out for: inside one chat's pane (a split pane, a
 * Members thread: a `SlotProvider`) that pane's chat, the one whose transcript
 * the link sits in, as its "Open in side panel" uses; elsewhere the page's.
 * A page that names no chat (the Members page before the thread endpoint
 * confirms the crewmate's session, or after it refuses it) pops out for no
 * chat, whatever pane is below, because its "Open in side panel" stays unbound
 * there too. `unsaved` is read from the panel's store as the row renders, so the
 * row is disabled in the same render that shows it.
 */
export function useFilePopout(path: string): { chat: string | null; unsaved: boolean; open: () => void } | null {
  const host = useContext(FilePopoutContext)
  const pane = usePaneSlot()
  const chat = !host || host.slot === null ? null : pane !== undefined ? pane : host.slot
  const unsaved = useSyncExternalStore(
    host ? host.subscribe : noSubscribe,
    () => (host ? host.unsaved(chat, path) : false),
  )
  if (!host) return null
  return { chat, unsaved, open: () => host.open(path, chat) }
}
