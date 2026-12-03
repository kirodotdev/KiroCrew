import { useInRouterContext } from 'react-router-dom'
import { ArrowRight } from 'lucide-react'

import { ACP_BACKEND_KAS } from '../../api/acpBackend'
import type { CrewmateHarnessReadout } from '../../api/client'
import ErrorNotice from '../../components/ErrorNotice'
import { SettingsLink } from '../../components/SettingsLink'
import { fmtList } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { KIRO_SIGN_IN_TARGET } from './kiroSignInLink'

/**
 * The line above the Agent Harness rows: what Crew bots run on and where it
 * comes from. A fallback (the picked harness cannot run Crew bots) is shown as a
 * warning so the person sees that Crew bots are not on the harness they chose.
 * Bots with no pin that their own settings keep on Kiro Agent (`kept_on_kas`) are
 * named apart. While Bots on Kiro Agent cannot start for want of a Kiro sign-in
 * (`bots_need_sign_in`, the gateway's own answer, false when unknown), a warning
 * says so and links the sign-in.
 */
export function CrewmateHarnessLine({
  readout,
  nameOf,
}: {
  readout: CrewmateHarnessReadout
  nameOf: (value: string) => string
}) {
  const inRouter = useInRouterContext()
  const harness = nameOf(readout.harness)
  const settings = nameOf(readout.settings_harness)
  const kas = nameOf(ACP_BACKEND_KAS)
  const kept = readout.kept_on_kas ?? []
  const fallback = readout.source === 'fallback'
  const text =
    readout.source === 'legacy'
      ? i18nT('pages.developer.agentBackendTab.crewmate_harness_legacy', { harness })
      : fallback
        ? i18nT('pages.developer.agentBackendTab.crewmate_harness_fallback', { harness, settings })
        : kept.length > 0
          ? i18nT('pages.developer.agentBackendTab.crewmate_harness_settings_kept', { harness, kas, bots: fmtList(kept) })
          : i18nT('pages.developer.agentBackendTab.crewmate_harness_settings', { harness })
  const signInMessage = i18nT('pages.developer.agentBackendTab.crewmate_harness_sign_in', { kas })
  const signInLink = inRouter ? (
    <SettingsLink
      {...KIRO_SIGN_IN_TARGET}
      data-testid="crewmate-harness-sign-in-link"
      className="inline-flex items-center gap-1 text-accent hover:underline focus-ring-accent"
    >
      {i18nT('settings.tabs.kiroAccount.go_to')}
      <ArrowRight className="lucide-inline" aria-hidden="true" />
    </SettingsLink>
  ) : undefined
  return (
    <>
      <p
        data-testid="crewmate-harness"
        data-source={readout.source}
        role={fallback ? 'alert' : undefined}
        className={`m-0 mb-3 text-[13px] leading-relaxed ${fallback ? 'text-warn' : 'text-text'}`}
      >
        {text}
      </p>
      {readout.bots_need_sign_in === true &&
        // The hand-off opens the main chat agent, which runs on `settings_harness`: on
        // Kiro Agent it runs as the lapsed sign-in too; on any other harness it can run.
        // shortcut: a Bot whose own pin lacks a sign-in while the main Kiro Agent sign-in
        // still works also hides the hand-off; upgrade when the gateway reports which sign-in failed.
        (readout.settings_harness === ACP_BACKEND_KAS ? (
          <ErrorNotice
            impact="partial"
            className="mb-3"
            testId="crewmate-harness-sign-in"
            message={signInMessage}
            actions={signInLink}
            noHandoffReason="the failed credential is the Kiro sign-in every Bot on Kiro Agent runs as, and the main chat agent the hand-off would open runs on Kiro Agent too, so it cannot start either"
          />
        ) : (
          <ErrorNotice
            impact="partial"
            className="mb-3"
            testId="crewmate-harness-sign-in"
            message={signInMessage}
            actions={signInLink}
            askAgent
          />
        ))}
    </>
  )
}
