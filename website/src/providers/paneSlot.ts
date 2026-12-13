import { createContext, useContext } from 'react'

/**
 * The context `SlotProvider` (`SlotContext.tsx`) sets: the slot of the chat pane
 * a component renders in, or `undefined` outside any pane.
 *
 * Kept apart from `SlotContext.tsx`, whose `useSlotId` reads the Redux store,
 * so that a component that renders in app windows too (the file-path menu) can
 * ask which pane it is in without bringing the store into the first load the
 * dashboard shares with every app window.
 */
export const PaneSlotContext = createContext<string | null | undefined>(undefined)

/**
 * The pane's slot inside a <SlotProvider>, or `undefined` outside one. Unlike
 * useSlotId it reads no store, so a component that may render without one
 * (a shared menu) can ask which pane it is in.
 */
export function usePaneSlot(): string | null | undefined {
  return useContext(PaneSlotContext)
}
