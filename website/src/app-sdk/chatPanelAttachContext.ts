import { createContext, useContext, useEffect } from 'react'

/** Puts files into the composer on screen, as a drop on it does. */
export type PanelFileIntake = (files: File[]) => void

/** Where the nearest `ChatPanel` keeps the file intake of the chat it mounts, or null
 *  outside a panel and under one with no `attachRef`. */
export const ChatPanelAttachContext = createContext<{ current: PanelFileIntake | null } | null>(null)

/** Hands the chat page's own upload to the nearest `ChatPanel` while the page is mounted. */
export function usePanelFileIntake(intake: PanelFileIntake): void {
  const holder = useContext(ChatPanelAttachContext)
  useEffect(() => {
    if (!holder) return
    holder.current = intake
    return () => { if (holder.current === intake) holder.current = null }
  }, [holder, intake])
}
