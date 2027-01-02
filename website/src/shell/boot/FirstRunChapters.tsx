/**
 * The two first-run chapters (Import setup, then the Customize tour) and their
 * chrome, loaded only once one of them opens: `FirstRunChapters` in
 * `./firstRun` mounts this. Most loads of the dashboard open neither.
 */
import { useState } from 'react'
import OnboardingFlow from '../../components/OnboardingFlow'
import AgentImportFlow from '../../components/AgentImportFlow'
import { OnboardingShellHost } from '../../components/OnboardingChapterShell'
import ErrorNotice from '../../components/ErrorNotice'
import { Btn } from '../../components/ui'
import { InAppLinksProvider, OutsideAppExit } from '../../components/InAppLinks'
import { OverlayPortal } from '../../components/overlayRoot'
import { i18nT } from '../../i18n/t'
import { reportOnboardingStep } from '../../lib/onboardingTelemetry'
import { useOnboardingReplayHeld, type FirstRunChaptersProps } from './firstRun'

/** The two chapters, inside the one first-run chrome host. */
export default function FirstRunChapters({ firstRun, onboarded, markOnboarded, markImportOnboarded }: FirstRunChaptersProps) {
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
