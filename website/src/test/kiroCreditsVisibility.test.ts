import { describe, expect, it } from 'vitest'
import type { KiroAccountNoReading, KiroAccountUsage } from '../components/KiroAccountModal'
import { creditsVisible } from '../pages/developer/kiroCreditsVisibility'

const reading: KiroAccountUsage = { used: 10, limit: 100, overage: 0, bonusCredits: [], stale: false, email: 'a@example.com' }
const accountOnly: KiroAccountUsage = { accountOnly: true }

// Each state: [label, usage, nothing stored in Kiro Crew, signed in, lapsed, Kiro CLI harness signed out].
// Nothing stored in Kiro Crew off the Kiro CLI harness hides the card: a reading
// there is kiro-cli's login, which the tab is not about. The Kiro CLI harness
// shows it in every state: its login has a balance behind it.
const table: [string, KiroAccountUsage, boolean, boolean, boolean, boolean][] = [
  ['a reading', reading, false, true, true, true],
  ['an account-only answer', accountOnly, false, true, true, true],
  ['nothing read (null)', null, false, true, false, true],
  ['none', 'none', false, true, false, true],
  ['failed', 'failed', false, true, true, true],
  ['signin-required', 'signin-required', false, true, false, true],
  ['signin-rejected', 'signin-rejected', false, true, false, true],
  ['api-key', 'api-key', false, true, false, true],
  ['api-key-no-credits', 'api-key-no-credits', false, true, true, true],
  ['no-limit', 'no-limit', false, true, true, true],
  // The harness is unknown: the card reports the failed config read.
  ['config-unreadable', 'config-unreadable', true, true, true, true],
]

describe('creditsVisible', () => {
  it.each(table)('%s', (_label, usage, nothingStored, signedIn, lapsed, kiroCli) => {
    const base = { showCredits: true, signInOffered: true, kiroCliHarness: false, usage }
    expect(creditsVisible({ ...base, crewStored: false, crewSignedIn: false })).toBe(nothingStored)
    expect(creditsVisible({ ...base, crewStored: true, crewSignedIn: true })).toBe(signedIn)
    expect(creditsVisible({ ...base, crewStored: true, crewSignedIn: false })).toBe(lapsed)
    expect(creditsVisible({ ...base, crewStored: false, crewSignedIn: false, kiroCliHarness: true })).toBe(kiroCli)
    // The Credits entry off hides it in every case; a build without the sign-in shows it in every case.
    expect(creditsVisible({ ...base, showCredits: false, crewStored: true, crewSignedIn: true, kiroCliHarness: true })).toBe(false)
    expect(creditsVisible({ ...base, signInOffered: false, crewStored: false, crewSignedIn: false })).toBe(true)
  })

  // An enabled usage pause can wrap a state with no reading. The card reads the
  // state inside the pause, so each wrapped state gives the bare state's result.
  it.each(table.filter(([, usage]) => usage !== null && usage !== reading))('%s inside an enabled pause', (_label, usage, nothingStored, signedIn, lapsed, kiroCli) => {
    const wrapped: KiroAccountUsage = { usagePauseState: true, state: usage as KiroAccountNoReading, usagePause: { enabled: true, percent: 85 } }
    const base = { showCredits: true, signInOffered: true, kiroCliHarness: false, usage: wrapped }
    expect(creditsVisible({ ...base, crewStored: false, crewSignedIn: false })).toBe(nothingStored)
    expect(creditsVisible({ ...base, crewStored: true, crewSignedIn: true })).toBe(signedIn)
    expect(creditsVisible({ ...base, crewStored: true, crewSignedIn: false })).toBe(lapsed)
    expect(creditsVisible({ ...base, crewStored: false, crewSignedIn: false, kiroCliHarness: true })).toBe(kiroCli)
  })
})
