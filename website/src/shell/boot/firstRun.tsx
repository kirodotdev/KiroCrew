import { useCallback, useContext, useEffect, useRef, useState, useSyncExternalStore } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { api } from '../../api/client'
import { saveFailureText } from '../../api/apiError'
import OnboardingFlow, { hasUnsavedProfile } from '../../components/OnboardingFlow'
import AgentImportFlow from '../../components/AgentImportFlow'
import { OnboardingShellHost } from '../../components/OnboardingChapterShell'
import ErrorNotice from '../../components/ErrorNotice'
import { useFirstRunStart } from '../../components/FirstRunSignInHold'
import { SetupUndecidedContext } from '../../components/KiroPrerequisiteHomeInUse'
import { LeftForSettingsContext } from '../../components/KiroPrerequisiteSettingsExit'
import { Btn } from '../../components/ui'
import { InAppLinksProvider, OutsideAppExit } from '../../components/InAppLinks'
import { OverlayPortal } from '../../components/overlayRoot'
import { i18nT } from '../../i18n/t'
import { reportOnboardingStep } from '../../lib/onboardingTelemetry'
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

/** The two chapters, inside the one first-run chrome host. */
export function FirstRunChapters({ firstRun, onboarded, markOnboarded, markImportOnboarded }: {
  firstRun: ReturnType<typeof useFirstRunChapters>
  onboarded: boolean
  markOnboarded: () => void
  markImportOnboarded: () => void
}) {
  const {
    showAgentImport, setShowAgentImport, keepEmptyImport, showOnboarding, setShowOnboarding,
    continueTourAfterImport, openTour, endFirstRun,
    ownerCheckFailed, bootReadFailed, retryHeld, importOnboarded, noScreens,
  } = firstRun
  // A chapter's exit is counted only while its own completion flag is still
  // unset: that is first run's one pass through it. A replay (Settings,
  // `/onboarding`) runs with the flag set and reports nothing.
  const reportImport = (action: 'done' | 'skip') => {
    if (!importOnboarded) reportOnboardingStep({ step: 'import', action })
  }
  const reportTour = (action: 'done' | 'skip') => {
    if (!onboarded) reportOnboardingStep({ step: 'tour', action })
  }
  // Dismissed for this page load: the notice sits over the composer's corner,
  // and an outage that outlasts Try again must not keep send out of reach.
  const [ownerNoticeDismissed, setOwnerNoticeDismissed] = useState(false)
  // A held replay is what the person came for, so its failure is blocking.
  const replayHeld = useOnboardingReplayHeld()
  return (
    <>
    {/* First run is owed or asked for but held: the owner check or the boot read
        failed, so no chapter may open. Said, with a retry, instead of a
        dashboard that looks finished. */}
    {(ownerCheckFailed || bootReadFailed) && !ownerNoticeDismissed && (
      <OverlayPortal>
        <div
          className="fixed bottom-safe-offset-4 right-safe-offset-4 z-[9999] w-[min(360px,calc(100vw-2rem-var(--safe-area-x)-var(--safe-area-x)))] rounded-lg shadow-lg"
          style={{ background: 'var(--bg)' }}
          data-testid={ownerCheckFailed ? 'first-run-owner-check-error' : 'first-run-boot-read-error'}
        >
          <ErrorNotice
            message={ownerCheckFailed
              ? i18nT('components.onboardingChapterShell.owner_check_failed')
              : i18nT('components.kiroPrerequisiteGate.setup_check_unavailable')}
            impact={replayHeld ? 'blocking' : 'partial'}
            askAgent
            actionPlacement="below"
            onDismiss={() => setOwnerNoticeDismissed(true)}
            actions={retryHeld && (
              <Btn type="button" onClick={retryHeld}>
                {i18nT('components.agentImportFlow.try_again')}
              </Btn>
            )}
          />
        </div>
      </OverlayPortal>
    )}
    {/* First-run modal chrome mounted ONCE (scrim + accent panel + floating
        mascots) so the import→customize hand-off swaps only the right-column
        content — the mascots never remount/replay, killing the transition
        glitch. Both flows portal their content into this single shell; each
        still renders standalone (its own chrome) when used outside a host. */}
    <OnboardingShellHost>
      {/* In-app links stay off while first run is owed: a new tab draws
          that chapter again, so a refusal names the chapter's own way out
          (`OutsideAppExit`). A replay (Settings, `/onboarding`) keeps the
          new-tab link, so answers held only in memory stay in place. */}
      <InAppLinksProvider value={importOnboarded && onboarded}>
        {/* First-run chapter 1 — import gate. Existing users inherit the old
            onboarding marker, while new users reach the feature tour only after
            this flow. */}
        <OutsideAppExit label={i18nT('components.agentImportFlow.close_setup_for_now')}>
          <AgentImportFlow
            initialOpen={showAgentImport}
            keepOpenWhenEmpty={keepEmptyImport}
            onComplete={(exit) => {
              // `empty` is the chapter passing by itself, not a step the person took.
              if (exit === 'done' || exit === 'skip') reportImport(exit)
              markImportOnboarded()
              setShowAgentImport(false)
              const wantsTour = (!onboarded && !noScreens) || continueTourAfterImport.current
              continueTourAfterImport.current = false
              if (wantsTour) openTour()
            }}
            onDismiss={() => setShowAgentImport(false)}
            onSkipAll={(exit) => {
              // Skip the rest of first run: the user lands in the product (new
              // chat) straight away.
              if (exit === 'done' || exit === 'skip') {
                reportImport(exit)
                reportTour('skip')
              }
              markImportOnboarded()
              setShowAgentImport(false)
              continueTourAfterImport.current = false
              markOnboarded()
              setShowOnboarding(false)
            }}
          />
        </OutsideAppExit>

        {/* First-run chapter 2 — Customize + feature tour (theme → about you →
            Schedule → Apps → Sessions). Rendered unconditionally so the
            `/onboarding` slash command can reopen it anytime; internal
            visibility is seeded by `initialOpen`. A second Skip all leaves
            without the refused save. */}
        <OutsideAppExit label={i18nT('components.onboardingChapterShell.skip_all')}>
          <OnboardingFlow
            initialOpen={showOnboarding}
            onComplete={() => { reportTour('done'); endFirstRun() }}
            onSkipAll={() => { reportTour('skip'); endFirstRun() }}
          />
        </OutsideAppExit>
      </InAppLinksProvider>
    </OnboardingShellHost>
    </>
  )
}
