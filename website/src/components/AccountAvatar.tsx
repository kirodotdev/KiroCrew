import { UserRound } from 'lucide-react'
import { accountIdentityName, type KiroAccountUsage } from './KiroAccountModal'
import { emailInitials } from '../lib/emailInitials'
import { principalInitials, principalName } from '../api/sharedCrewUi'
import { useTeammatePrincipal, useViewerIsNotOwner } from '../hooks/sharedCrew/useSharedCrew'

/** Desktop rail diameter: a step above the rail's 20px icons, so the row reads as "you". */
export const ACCOUNT_AVATAR_RAIL_PX = 26
/** Phone drawer diameter, sized to the drawer's larger touch tiles. */
export const ACCOUNT_AVATAR_TOUCH_PX = 30

/**
 * The Account & Settings row's icon: the signed-in account's initials in a
 * circle, or an empty person circle when no account is read. Once
 * `/api/auth/me` says this tab is not the owner's, a Shared Crew teammate gets
 * their own initials instead of those of the account the Crew runs on. A
 * failed owner check, or a failed read of the teammate's own principal, claims
 * no one (Settings > Kiro account says it failed, with Try again). The nav row
 * pins its icon slot to 20px, so the circle is centred on that slot and drawn
 * past it rather than resized by it.
 */
export function AccountAvatar({ usage, size }: { usage: KiroAccountUsage; size: number }) {
  const { notOwner, failed } = useViewerIsNotOwner()
  const teammate = useTeammatePrincipal(notOwner)
  const name = accountIdentityName(usage)
  const initials = failed || teammate.failed
    ? ''
    : notOwner
      ? principalName(teammate.principal) && principalInitials(teammate.principal)
      : name && emailInitials(name)
  return (
    <span aria-hidden="true" data-testid="account-avatar" className="relative flex items-center justify-center">
      <span
        style={{ width: size, height: size, fontSize: Math.round(size * 0.4) }}
        className="absolute flex items-center justify-center rounded-full border border-accent/30 bg-accent/10 font-semibold tracking-[0.02em] text-accent"
      >
        {initials
          ? <span data-testid="account-avatar-initials">{initials}</span>
          : <UserRound data-testid="account-avatar-empty" style={{ width: size * 0.6, height: size * 0.6 }} strokeWidth={1.8} />}
      </span>
    </span>
  )
}
