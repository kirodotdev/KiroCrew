/**
 * A notice on Customize step 2 that tells the person which button to press
 * must name a button that step renders, in every language.
 *
 * Step 2 renders Back, Continue (`components.onboardingFlow.continue`) and
 * Skip all (`components.onboardingChapterShell.skip_all`). The tour popovers
 * (steps 3-5) render Skip, Next and Done; a step-2 notice naming those sends
 * the person looking for a button that is not there.
 */

import { describe, it, expect } from 'vitest'

import { CATALOGS } from './catalogs'

/** Step-2 notices that name buttons. */
const STEP2_NOTICES = [
  'api.client.config_unreadable_answers',
  'components.onboardingFlow.couldn_t_save_your_answers_press_next_to_retry_o',
]
/** Buttons step 2 renders that a notice may name. */
const STEP2_BUTTONS = ['components.onboardingFlow.continue', 'components.onboardingChapterShell.skip_all']
/** Buttons only the tour popovers render. */
const POPOVER_BUTTONS = ['components.onboardingFlow.next', 'components.onboardingFlow.skip', 'components.onboardingFlow.done']

const leaf = (catalog: unknown, path: string): string | undefined => {
  let node: unknown = catalog
  for (const part of path.split('.')) {
    if (node === null || typeof node !== 'object') return undefined
    node = (node as Record<string, unknown>)[part]
  }
  return typeof node === 'string' ? node : undefined
}

// The pseudolocale is generated from English, which is checked; its labels are
// padded per string, so a label is never a substring of a sentence there.
const languages = Object.entries(CATALOGS)
  .filter(([code]) => code !== 'en-XA')
  .map(([code, bundle]) => [code, (bundle as { translation: unknown }).translation] as const)

describe.each(languages)('%s: step-2 notices name step 2\u2019s buttons', (_code, catalog) => {
  it.each(STEP2_NOTICES)('%s', (noticeKey) => {
    const notice = leaf(catalog, noticeKey)
    if (notice === undefined) return // falls back to English, checked there
    let rest = notice
    for (const key of STEP2_BUTTONS) {
      const label = leaf(catalog, key)
      expect(label, key).toBeDefined()
      expect(notice, `${noticeKey} names ${key}`).toContain(label)
      rest = rest.split(label as string).join('')
    }
    for (const key of POPOVER_BUTTONS) {
      const label = leaf(catalog, key)
      if (label) expect(rest, `${noticeKey} names the popover button ${key}`).not.toContain(label)
    }
  })
})
