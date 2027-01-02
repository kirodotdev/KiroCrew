import { useCallback, useContext, useEffect, useRef, useState, useSyncExternalStore } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { api } from '../../api/client'
import { saveFailureText } from '../../api/apiError'
import { clearTourProgress, hasUnsavedProfile } from '../../components/onboardingTourProgress'
import { useFirstRunStart } from '../../components/FirstRunSignInHold'
import { SetupUndecidedContext } from '../../components/KiroPrerequisiteHomeInUse'
import { LeftForSettingsContext } from '../../components/KiroPrerequisiteSettingsExit'
import { lazyRetry } from '../../components/lazyRetry'
import { i18nT } from '../../i18n/t'
import { freshChunkImport } from '../../lib/freshChunkImport'
import { useAppDispatch } from '../../store'
import { setAgentSwitchNotice } from '../../store/chatSlice'
import { safeGetItem } from '../../utils/safeStorage'

// The `/onboarding` address asks for the same replay as the slash command. On a
// fresh load it asks before the host's completion flags and the owner check have
// answered. A replay started then would be shut by the late flags, so the
// request is held here and served once the first-run host below is ready.
let replayHostReady = false
let replayPending = false
const replayListeners = new Set<() => void>()
function setReplayPending(pending: boolean) {
  replayPending = pending
  replayListeners.forEach(notify => notify())
}
function subscribeReplay(notify: () => void) {
  replayListeners.add(notify)
  return () => { replayListeners.delete(notify) }
}

/** Replay all of first run (the import gate, then the tour), as `/onboarding` does. */
export function requestOnboardingReplay() {
  if (!replayHostReady) {
    setReplayPending(true)
    return
  }
  window.dispatchEvent(new CustomEvent('mc-start-import', { detail: { continueOnboarding: true } }))
}

/** Forget a held replay: the person left the chat it was to play over. */
export function dropHeldOnboardingReplay() {
  if (replayPending) setReplayPending(false)
}

/** Whether a replay was asked for and still waits for the first-run host. */
export function useOnboardingReplayHeld(): boolean {
  return useSyncExternalStore(subscribeReplay, () => replayPending)
}

/** The completion flags and writers `useTheme` owns, read afresh every render. */
interface FirstRunFlags {
  onboarded: boolean
  importOnboarded: boolean
  themeBootReady: boolean
  /** The host's first-run state could not be read, or this tab may not write it
   *  (not the owner); nothing may open from this browser's flags. */
  hostStateUnread?: boolean
  /** The owner check failed while first run is still owed or a replay is
   *  held: say so, with a retry. */
  ownerCheckFailed?: boolean
  /** A held replay waits on the host's completion flags, whose read failed. */
  bootReadFailed?: boolean
  /** Read again whichever of the two failed. */
  retryHeld?: () => void
  markOnboarded: () => void
  /** The `first_run_cards` preview is on: first run ends without its screens. A replay still plays them. */
  noScreens?: boolean
}

/**
 * Which first-run chapter is on screen: Import setup, then the Customize tour.
 * Derived from the completion flags on every change, so the hand-offs below and
 * the derive effect cannot disagree.
 */
export function useFirstRunChapters({ onboarded, importOnboarded, themeBootReady, hostStateUnread = false, ownerCheckFailed = false, bootReadFailed = false, retryHeld, markOnboarded, noScreens: previewOn = false }: FirstRunFlags) {
  // Whoever left the setup step with its Skip still gets the chapters: the tour's last card names the sign-in that is left to do.
  // So does a tab with tour answers that are not saved yet: after a reload its tour goes on.
  const start = useFirstRunStart()
  const [unsavedAnswers] = useState(hasUnsavedProfile)
  const noScreens = previewOn && start !== 'skipped' && !unsavedAnswers
  // The E2E Playwright suite depends on this onboarding gate: playwright/auth.setup.ts
  // seeds localStorage['mc-onboarded']='1' so the first-run "Choose your look" modal
  // never overlays the shell and intercepts every spec's interactions. If this flag is
  // renamed or the modal moves off localStorage, update auth.setup.ts to match.
  const locallyImportOnboarded =
    !!safeGetItem('mc-import-onboarded') || !!safeGetItem('mc-onboarded')
  // Opened from a setup screen's Settings button: no chapter may cover that page.
  const leftForSettings = useContext(LeftForSettingsContext)
  // The gate may still put a setup screen in place of the app: no chapter opens before it has decided.
  const setupUndecided = useContext(SetupUndecidedContext)
  const [showAgentImport, setShowAgentImport] = useState(false)
  // Set by a replay of the importer alone, never by first run. First run finishes
  // the chapter by itself when nothing is found to import; a replay shows that
  // result, or the click that asked for it gets no answer.
  const [keepEmptyImport, setKeepEmptyImport] = useState(false)
  // Never seeded while the host's state is unread, this tab is not yet confirmed
  // as the owner or setup is undecided: the derive below opens it once all answer.
  const [showOnboarding, setShowOnboarding] = useState(
    () => themeBootReady && !noScreens && !leftForSettings && !setupUndecided && !hostStateUnread && locallyImportOnboarded && !safeGetItem('mc-onboarded'),
  )
  const dispatch = useAppDispatch()
  const queryClient = useQueryClient()
  // Both flags in one write. The page takes the flags alone from its answer: a look picked while the write was out is newer than the one in there.
  // After a refusal they stay unset, and the next page load tries again. A browser that is offline still reaches a gateway on its own computer.
  // A flag that config.local.json holds at false is no refusal: it asks for first run on each load, and this one has no screens.
  const notSaved = (error?: unknown) => dispatch(setAgentSwitchNotice({ message: saveFailureText(error, i18nT('components.onboardingChapterShell.end_not_saved')), error: true }))
  const { mutate: saveEnd } = useMutation({
    networkMode: 'always',
    mutationFn: () => api.updateThemeConfig({ onboarded: true, import_onboarded: true }),
    onSuccess: saved => {
      queryClient.setQueryData(['theme-boot'], { onboarded: saved.onboarded, import_onboarded: saved.import_onboarded, first_run_cards: saved.first_run_cards })
    },
    onError: notSaved,
  })
  const endsNow = noScreens && start === 'passed' && !leftForSettings && themeBootReady && !(importOnboarded && onboarded)
  useEffect(() => { if (endsNow) saveEnd() }, [endsNow, saveEnd])
  // Read by the derive effect without being one of its inputs: closing the
  // importer must not re-run the derive (its onComplete/onSkipAll already set
  // the next chapter, and a re-derive would close a tour `/onboarding` asked
  // for). Mirrored in an effect declared before the derive, so the derive in the
  // same commit reads the current value.
  const agentImportOpen = useRef(false)
  useEffect(() => { agentImportOpen.current = showAgentImport }, [showAgentImport])
  const continueTourAfterImport = useRef(false)
  // Set when a chapter's exit hands off to the tour (the end of a replay
  // `/onboarding` asked for, or of first run itself), cleared once it closes.
  // The derive below opens the tour first run owes and closes one the seed
  // opened from this browser's flags, but never closes a handed-off one: it
  // re-runs when a late input answers (the owner check, say), and its false
  // for an owner who finished first run would shut the tour they asked for.
  const tourHandedOff = useRef(false)
  useEffect(() => { if (!showOnboarding) tourHandedOff.current = false }, [showOnboarding])
  const openTour = useCallback(() => {
    tourHandedOff.current = true
    setShowOnboarding(true)
  }, [])
  // The ONLY way the tour chapter ends first run, shared by BOTH its exits
  // ("Done" and every skip: "Skip all", a popover Skip, Escape).
  const endFirstRun = useCallback(() => {
    setShowOnboarding(false)
    markOnboarded()
  }, [markOnboarded])
  // Dismiss onboarding when server reports user is already onboarded
  // (handles the race: boot fetch completes after useState initializer ran), never one that was asked for.
  useEffect(() => { if (onboarded && !tourHandedOff.current) setShowOnboarding(false) }, [onboarded])
  // The tour's seed above reads this browser's flags before the host answers;
  // when the host cannot be read those flags are all there is, so the seeded
  // tour closes rather than finish first run from them.
  useEffect(() => { if (hostStateUnread) setShowOnboarding(false) }, [hostStateUnread])
  // Seeds — and re-derives — which first-run chapter is open from the two
  // completion flags. Chapter order is Import setup → Customize/tour,
  // so each chapter opens only once its predecessor is marked done. Runs on
  // every flag change (not just boot) so the hand-offs below and this effect
  // can never disagree about what should be on screen.
  useEffect(() => {
    if (!themeBootReady || leftForSettings || setupUndecided || noScreens) return
    // OPEN-ONLY for the import chapter. Deriving `false` here is what made the
    // page close itself: Import is the one chapter with a manual entry point
    // (the `mc-start-import` event below), and for a user who already finished
    // it this effect's own answer is `false`. So any later run — theme boot
    // resolving, or any flag write — drove `initialOpen` true→false, and
    // AgentImportFlow closes on that edge. Nothing is lost by not closing here:
    // the real completion paths (`onComplete`, `onSkipAll`) already call
    // `setShowAgentImport(false)` themselves, so the false branch was redundant
    // for every case except the one it broke. Same split as the `onboarded`
    // effect above, which only ever closes the tour.
    if (!importOnboarded) setShowAgentImport(true)
    // One chapter at a time. A replayed importer is open while the flags still
    // say a later chapter is due; deriving that chapter now would stack it on
    // the importer. The importer's own exits open whatever comes next.
    if (agentImportOpen.current) return
    const tourOwed = importOnboarded && !onboarded
    if (tourOwed || !tourHandedOff.current) setShowOnboarding(tourOwed)
  }, [importOnboarded, onboarded, themeBootReady, leftForSettings, setupUndecided, noScreens])
  useEffect(() => {
    const replay = (event: Event) => {
      continueTourAfterImport.current =
        !!(event as CustomEvent<{ continueOnboarding?: boolean }>).detail?.continueOnboarding
      // `/onboarding` replays all of first run, where an empty import step passes
      // by itself; Settings replays the importer alone.
      setKeepEmptyImport(!continueTourAfterImport.current)
      setShowOnboarding(false)
      setShowAgentImport(true)
    }
    window.addEventListener('mc-start-import', replay)
    return () => window.removeEventListener('mc-start-import', replay)
  }, [])
  // Declared after the listener and the derive, so a held replay is heard and
  // has the last word on which chapter is open. It waits for the gate as they do.
  useEffect(() => {
    if (!themeBootReady || setupUndecided) return
    replayHostReady = true
    if (replayPending) {
      setReplayPending(false)
      requestOnboardingReplay()
    }
    return () => { replayHostReady = false }
  }, [themeBootReady, setupUndecided])
  return {
    showAgentImport, setShowAgentImport, keepEmptyImport, showOnboarding, setShowOnboarding,
    continueTourAfterImport, openTour, endFirstRun,
    ownerCheckFailed, bootReadFailed, retryHeld, importOnboarded, noScreens,
  }
}

export interface FirstRunChaptersProps {
  firstRun: ReturnType<typeof useFirstRunChapters>
  onboarded: boolean
  markOnboarded: () => void
  markImportOnboarded: () => void
}

// A Try Again fetches the failed chunk again (freshChunkImport). A plain load
// that fails takes main.tsx's budgeted stale-chunk reload, as a route page does:
// nothing is typed yet when first run opens, and a replay was asked for.
const LoadedFirstRunChapters = lazyRetry<FirstRunChaptersProps>(freshChunkImport(() => import('./FirstRunChapters')), {
  layout: 'overlay',
  title: () => i18nT('components.onboardingChapterShell.chapter_load_failed'),
  scope: 'first-run-chapters',
  // Mounted by the page itself, when a chapter is owed.
  read: true,
})

/**
 * The two chapters, inside the one first-run chrome host
 * (`./FirstRunChapters`), loaded the first time either has something to show:
 * a chapter opens, or the notice that a held one cannot open. Once mounted
 * they stay, as they always did, so a later `/onboarding` replays in place.
 * While the chunk loads nothing shows: the chapter opens over the page a
 * moment later.
 */
export function FirstRunChapters(props: FirstRunChaptersProps) {
  const { showAgentImport, showOnboarding, ownerCheckFailed, bootReadFailed } = props.firstRun
  const wanted = showAgentImport || showOnboarding || !!ownerCheckFailed || !!bootReadFailed
  const [mounted, setMounted] = useState(wanted)
  if (wanted && !mounted) setMounted(true)
  // The flow forgets a first run's progress once the person is onboarded; it
  // is not mounted on most loads, so the host forgets it too.
  const { onboarded } = props
  useEffect(() => { if (onboarded) clearTourProgress() }, [onboarded])
  return mounted ? <LoadedFirstRunChapters {...props} /> : null
}
