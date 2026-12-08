import { useCallback } from 'react'
import { useNavigate } from 'react-router-dom'
import { useMayLeaveForNavigation } from '../NavigationLeaveGuard'
import { useViewerIsNotOwner } from '../../hooks/sharedCrew/useSharedCrew'
import AppReleaseNotesDialog from './AppReleaseNotesDialog'
import { useAppReleaseNotes } from './useAppReleaseNotes'

/** What the shell knows about its other launch dialogs (rfc-app-release-notes §7.1). */
export interface LaunchDialogsState {
  /** `useUpdateFlow` has decided whether this launch owes What's new. */
  changelogSettled: boolean
  showChangelog: boolean
  /** The update overlay. */
  updating: boolean
  showUpdateModal: boolean
  /** `UpdateModal` and `UpdateFoundModal` on screen, as they report it. */
  updateModalOpen: boolean
  updateFoundOpen: boolean
  shortcutsOpen: boolean
  /** A first-run chapter is still owed, or one is open. */
  firstRunUnfinished: boolean
  mobileConnectOpen: boolean
}

/**
 * Whether the app release-notes dialog must wait. Not the corner update offer
 * (`RemoteUpdateOffer`): it traps no focus and stays until dismissed, so waiting on
 * it could hold the dialog for the whole page load.
 */
export function appReleaseNotesHeld(s: LaunchDialogsState): boolean {
  return !s.changelogSettled || s.showChangelog || s.updating || s.showUpdateModal
    || s.updateModalOpen || s.updateFoundOpen || s.shortcutsOpen || s.firstRunUnfinished || s.mobileConnectOpen
}

/**
 * The app release-notes dialog as a launch surface. App.tsx mounts it in its
 * launch-surface block, out of the look-preview frame, with `held` true while any
 * other launch dialog is due or open: this is the one launch dialog that waits
 * for all the others, and it holds none of them. It also waits for the owner
 * check: the routes are the owner's only.
 */
export default function AppReleaseNotesLaunch({ held }: { held: boolean }) {
  // The routes are the owner's only, so another person's tab never asks.
  const { owner } = useViewerIsNotOwner()
  const flow = useAppReleaseNotes(held || !owner)
  const navigate = useNavigate()
  const mayLeave = useMayLeaveForNavigation()
  const { close } = flow
  const openApp = useCallback((name: string) => {
    close()
    if (mayLeave()) navigate('/apps/' + encodeURIComponent(name))
  }, [close, mayLeave, navigate])
  if (!flow.open) return null
  return <AppReleaseNotesDialog parts={flow.parts} onClose={close} onOpen={openApp} onMute={flow.mute} muteFailed={flow.muteFailed} />
}
