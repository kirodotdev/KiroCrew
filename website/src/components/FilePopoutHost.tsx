/**
 * A page with a side panel (the chat page, the Members page) wraps its tree in
 * `FilePopoutHost`, naming the chat its side panel opens files for. A file
 * link's "Pop out to window" (`FilePathMenu`) then pops a file out for that
 * chat with the side panel's own `openFilePopout`, and greys the row out while
 * that chat's panel holds unsaved edits for the file, as the panel's own row is.
 * With no host above (the file pop-out window, a page with no side panel), and in
 * an app's desktop window, the menu offers no such row.
 *
 * A context rather than a prop beside `onFileOpen`: that handler reaches the
 * menu through many renderers, and the pop-out needs nothing from them but the
 * chat. The context itself lives in `filePopoutContext`, which imports none of
 * this module's dependencies (see there).
 */
import { useMemo, type ReactNode } from 'react'
import { FilePopoutContext, type FilePopoutActions } from './filePopoutContext'
import { panelFileUnsaved, subscribePanelTabs } from '../hooks/usePanelTabs'
import { openFilePopout } from '../utils/filePopout'
import { isHostedDesktopWindow } from '../desktopWindow/desktopWindowTarget'

/** A page with a side panel: file links below it pop out for `slot`. */
export function FilePopoutHost({ slot, children }: { slot: string | null; children: ReactNode }) {
  const value = useMemo<FilePopoutActions | null>(() => (isHostedDesktopWindow() ? null : {
    slot,
    open: openFilePopout,
    unsaved: panelFileUnsaved,
    subscribe: subscribePanelTabs,
  }), [slot])
  return <FilePopoutContext.Provider value={value}>{children}</FilePopoutContext.Provider>
}
