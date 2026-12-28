import { createContext, useContext, type ReactNode } from 'react'

/**
 * Whether an in-app recovery link (the config.json note in Notifications, a
 * pending change in Settings -> Security) can be followed from here.
 *
 * Off by default: a screen drawn before the app (the Kiro prerequisite gate,
 * Harness setup, any first-run hold) stays in front of every page a new tab
 * opens, so a link there would lead to the same screen. Only the app, the place
 * that renders the routed pages, turns it on (`DashboardBootstrap.tsx`, inside
 * the gate), so a new screen outside it gets the plain sentence without any
 * code of its own. A hold drawn inside the app (the first-run chapters while
 * first run is owed) turns it off again with `value={false}`.
 */
const InAppLinksContext = createContext(false)

export function InAppLinksProvider({ value = true, children }: { value?: boolean; children: ReactNode }) {
  return <InAppLinksContext.Provider value={value}>{children}</InAppLinksContext.Provider>
}

export function useInAppLinks(): boolean {
  return useContext(InAppLinksContext)
}

/**
 * On a screen a new tab draws again (one drawn before the app, a first-run
 * chapter while first run is owed), the label of a control ON that screen that
 * leaves it without the refused save (Harness setup's "Set up later", Import
 * setup's "Close setup for now"). While in-app links are off, a pending-review
 * refusal names it as the way to Settings -> Security. None by default: a screen
 * with no such control (the prerequisite gate) gets the sentence that only says
 * what happened.
 */
const OutsideAppExitContext = createContext<string | null>(null)

export function OutsideAppExit({ label, children }: { label: string; children: ReactNode }) {
  return <OutsideAppExitContext.Provider value={label}>{children}</OutsideAppExitContext.Provider>
}

export function useOutsideAppExit(): string | null {
  return useContext(OutsideAppExitContext)
}
