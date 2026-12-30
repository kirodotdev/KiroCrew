import type { KiroAccountUsage, KiroAccountUsageWithoutPause } from '../../components/KiroAccountModal'
import { isAccountOnly, unwrapUsagePauseState } from '../../api/kiroUsage'

/**
 * Whether Settings > Kiro account draws the Credits card.
 *
 * - The Credits entry is off (`showCredits` false): hidden.
 * - A build with no Kiro sign-in: always shown, it is the tab's only card.
 * - Shown when Kiro Crew is signed in (and not lapsed), or when a failed config
 *   read (`config-unreadable`) leaves the harness unknown.
 * - Shown in every usage state on the Kiro CLI harness: kiro-cli's login has a
 *   balance behind it, `none` there means "no reading yet, refresh", and a
 *   missing or refused credential gets the card's kiro-cli remedy.
 * - On any other harness with no sign-in stored in Kiro Crew: hidden. The tab
 *   is about the account signed in to Kiro Crew, so a reading of kiro-cli's
 *   login, which sessions may still run on, is not shown there. A `KIRO_API_KEY`
 *   the built-in engine signs in with counts as stored (`crewStored`): its
 *   reading is the key's account.
 * - A lapsed Kiro Crew sign-in: shown when there is something to report, a
 *   reading (an object, account-only included), `no-limit` or a failed usage
 *   read (`failed`), each with its own notice. So is a key whose credits Kiro
 *   does not give (`api-key-no-credits`).
 */
export function creditsVisible({ showCredits, signInOffered, crewStored, crewSignedIn, kiroCliHarness, usage }: {
  showCredits: boolean
  signInOffered: boolean
  crewStored: boolean
  crewSignedIn: boolean
  kiroCliHarness: boolean
  usage: KiroAccountUsage
}): boolean {
  const usageState = unwrapUsagePauseState<KiroAccountUsageWithoutPause>(usage)
  if (!showCredits) return false
  if (!signInOffered || crewSignedIn || kiroCliHarness || usageState === 'config-unreadable') return true
  if (!crewStored) return false
  if (typeof usageState === 'object' && usageState !== null) return true
  return usageState === 'no-limit' || usageState === 'failed' || usageState === 'api-key-no-credits'
}

/**
 * Whether the Credits card names the reading's account itself. Only a reading
 * names one, and the card stays quiet when the header above already names it:
 * Crew signed in with a name from the shared reading, or Crew signed out while
 * sessions run on kiro-cli's login and the reading or the sources read has the
 * account's e-mail or name.
 */
export function creditsShowIdentity({ usage, signInOffered, crewSignedIn, headerName, kiroCliHeader, sourcesEmail }: {
  usage: KiroAccountUsage
  signInOffered: boolean
  crewSignedIn: boolean
  headerName: string
  kiroCliHeader: boolean
  sourcesEmail: string | undefined
}): boolean {
  const usageState = unwrapUsagePauseState<KiroAccountUsageWithoutPause>(usage)
  if (typeof usageState !== 'object' || usageState === null) return false
  const readingNamesAccount = !isAccountOnly(usageState) && Boolean(usageState.email || usageState.account)
  if (kiroCliHeader && (readingNamesAccount || Boolean(sourcesEmail))) return false
  return !(signInOffered && crewSignedIn && headerName !== '')
}
