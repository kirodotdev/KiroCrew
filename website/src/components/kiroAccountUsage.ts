/**
 * The account reading the Kiro account modal is handed, and the two facts
 * read beside it without the modal: the name a reading carries and the key of
 * the e-mail hide toggle. Kept apart from `KiroAccountModal.tsx` so the rail
 * avatar and the sign-in card do not load the modal with the dashboard.
 */
import type { KiroCreditUsage } from '../api/client'
import { isAccountOnly, type KiroAccountOnly } from '../api/kiroUsage'

/**
 * What the modal can be handed: a reading, `null` while the gateway's usage
 * cache warms (or a `signin-required` reading's config read is in flight),
 * `'none'` when the gateway holds no reading (no plan from the API and none
 * from the scrape; the pill shows this state only on a Kiro harness or
 * beside a Bot on KAS, where the Refresh below can fill it), `'failed'` when
 * the fetch itself failed with nothing cached, `'signin-required'`
 * when no live Kiro credential could be read, `'signin-rejected'` when the
 * usage API refused the one that was, `'api-key'` when the sessions run on a
 * `KIRO_API_KEY` and so spend credits no login here owns, `'no-limit'`
 * when the usage service reports no credit limit for the account (so there is no
 * balance to show), or `'config-unreadable'` when the gateway holds no reading
 * or asks for a sign-in AND the config read that decides whether this is a Kiro
 * harness at all failed -- so nothing can be shown as a fact, not even which
 * sign-in to restore, and the read is retried from here. `null` is the ONLY
 * value that means "still loading" —
 * the others have nothing more to wait for, so spinning on them would repeat
 * the defect this distinction exists to remove.
 */
export type KiroAccountUsage =
  | KiroCreditUsage
  | KiroAccountOnly
  | null
  | 'none'
  | 'failed'
  | 'signin-required'
  | 'signin-rejected'
  | 'api-key'
  | 'api-key-no-credits'
  | 'no-limit'
  | 'config-unreadable'

/** True only for an actual reading, so the sentinels cannot reach a field access. */
export const isUsageReading = (usage: KiroAccountUsage): usage is KiroCreditUsage =>
  typeof usage === 'object' && usage !== null && !isAccountOnly(usage)

/** The name a reading carries (its email, else its account), or `''` with no reading. */
export function accountIdentityName(usage: KiroAccountUsage): string {
  const reading = isUsageReading(usage) ? usage : undefined
  return reading?.email || reading?.account || ''
}

/** The e-mail hide toggle, read through `usePersistedBool(key, true)` here and on the Kiro sign-in card, which live-syncs both. */
export const KIRO_ACCOUNT_EMAIL_HIDDEN_KEY = 'kirocrew:account-email-hidden'
