/**
 * Where a first-run tour has got to, kept in the browser: its step and its
 * unsaved step-2 answers. Apart from `OnboardingFlow` so the first-run host
 * (`shell/boot/firstRun.tsx`) reads and clears them without loading the flow,
 * which loads only once a chapter opens.
 */
import { capRoleOther } from '../lib/userProfile'
import { ROLE_SLUGS, TECH_SLUGS } from '../lib/profileOptions'
import { safeGetItem, safeGetSessionItem, safeRemoveItem, safeRemoveSessionItem } from '../utils/safeStorage'

/**
 * The step a first-run tour has reached, kept in the browser so a reload
 * resumes it. `mc-onboarded` is written only when the tour ends, so without
 * this a reload anywhere in steps 2-5 reopened the flow at step 1 and the user
 * met "Pick your look" again on every reload until they reached "Done".
 * Kept twice: in sessionStorage, so a reload returns to this tab's own step
 * whatever another tab does, and in localStorage for a tab that has none yet.
 * Removed when the flow ends and whenever the user becomes onboarded by any
 * path; ignored once `mc-onboarded` is set, so a
 * `/onboarding` replay never resumes a stale step.
 */
export const TOUR_STEP_KEY = 'mc-onboarding-step'

export function alreadyOnboarded(): boolean {
  return safeGetItem('mc-onboarded') !== null
}

/**
 * The step-2 answers picked on first run but not saved to config yet, kept so a
 * reload that resumes step 2 also brings back what was selected there. In
 * sessionStorage: a reload keeps it, and no other tab can overwrite or remove
 * this tab's answers. Holds only the fields the user changed, so the saved
 * config still fills the others. Removed once the answers are saved and
 * wherever the step is.
 */
export const PROFILE_DRAFT_KEY = 'mc-onboarding-profile'

export interface ProfileDraft { role?: string; other?: string; tech?: string }

export function readProfileDraft(): ProfileDraft {
  if (alreadyOnboarded()) return {}
  try {
    const saved = JSON.parse(safeGetSessionItem(PROFILE_DRAFT_KEY) ?? '{}') as Record<string, unknown> | null
    const draft: ProfileDraft = {}
    const role = ROLE_SLUGS.find(slug => slug === saved?.role)
    const tech = TECH_SLUGS.find(slug => slug === saved?.tech)
    if (role) draft.role = role
    if (tech) draft.tech = tech
    if (typeof saved?.other === 'string') draft.other = capRoleOther(saved.other)
    return draft
  } catch {
    return {}
  }
}

/** Whether this tab holds step-2 answers that were not saved yet: finishing first run would drop them. */
export const hasUnsavedProfile = () => Object.keys(readProfileDraft()).length > 0

/** Forget where the first run was: its step and its unsaved answers. */
export function clearTourProgress(): void {
  safeRemoveItem(TOUR_STEP_KEY)
  safeRemoveSessionItem(TOUR_STEP_KEY)
  safeRemoveSessionItem(PROFILE_DRAFT_KEY)
}
