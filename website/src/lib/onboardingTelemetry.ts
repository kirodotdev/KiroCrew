/**
 * Fire-and-forget usage count for a finished first-run step.
 *
 * Sends only which step ended and how (`OnboardingStepReport`): the first page
 * (a Kiro sign-in, Kiro CLI, another harness, or a skip), Import setup and the
 * Customize tour (done or skipped). The gateway records
 * `kirocrew.onboarding.step` and answers 204; with telemetry consent off it
 * records nothing. A failure is swallowed here, so reporting can never change
 * what the step does.
 *
 * Callers report a step only when it ends first run's own pass through it, so a
 * replay from Settings or `/onboarding` adds nothing.
 */

import { api } from '../api/client'
import type { OnboardingStepReport } from '../api/client/telemetry'

export type { OnboardingStepReport }

/** The ways past first run's first page. */
export type OnboardingStartAction = Extract<OnboardingStepReport, { step: 'start' }>['action']

export function reportOnboardingStep(report: OnboardingStepReport): void {
  try {
    void Promise.resolve(api.reportOnboardingStep(report)).catch(() => {})
  } catch {
    // Never let the usage count affect first run.
  }
}
