/**
 * The signed-in person's menu in the top bar: who they are, light or dark,
 * and sign out.
 */
import { useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { LogOut, Moon, Sun } from 'lucide-react'
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuTrigger,
} from '../../components/ui/dropdown-menu'
import { Btn } from '../../components/ui'
import { Badge } from '../Badge'
import { useTheme } from '../../hooks/useTheme'
import { NavItem } from '../../shell/nav/navRow'
import { emailInitials } from '../../lib/emailInitials'
import { i18nT } from '../../i18n/t'
import { portalApi } from '../api'
import { QK } from '../queries'
import type { Member } from '../types'

/** Accent-coloured text that still reads at 4.5:1: the accent mixed toward the strongest text. */
export const ACCENT_INK = 'text-[color-mix(in_srgb,var(--accent)_72%,var(--text-strong))]'

/** Up to two letters for a person: from their name, else their email. */
export function personInitials(person: Pick<Member, 'email' | 'name'>): string {
  const fromName = person.name ? emailInitials(person.name) : '?'
  return fromName !== '?' ? fromName : emailInitials(person.email || person.name || '')
}

/** A person's initials in the dashboard's account circle (`AccountAvatar`'s look). */
export function MemberInitials({ member, size = 28 }: { member: Pick<Member, 'email' | 'name'>; size?: number }) {
  return (
    <span
      aria-hidden="true"
      className={`inline-flex shrink-0 items-center justify-center rounded-full border border-accent/30 bg-accent/10 font-semibold tracking-[0.02em] ${ACCENT_INK}`}
      style={{ width: size, height: size, fontSize: Math.max(10, Math.round(size * 0.4)) }}
    >
      {personInitials(member)}
    </span>
  )
}

/**
 * The account row at the foot of the rail, as the dashboard's Account &
 * Settings row: the person's initials as its icon, their name as its label.
 * On a phone the top bar carries the bare initials instead (`compact`).
 */
export function AccountMenu({ member, collapsed = false, compact = false }: { member: Member; collapsed?: boolean; compact?: boolean }) {
  const [open, setOpen] = useState(false)
  const client = useQueryClient()
  const { theme, setTheme } = useTheme()
  const signOut = async () => {
    try { await portalApi.logout() } catch { /* the session is gone either way */ }
    client.setQueryData(QK.me, null)
  }
  const label = i18nT('kiroCrewServer.account.menu', { name: member.name || member.email })
  return (
    <DropdownMenu open={open} onOpenChange={setOpen}>
      {compact ? (
        <DropdownMenuTrigger asChild>
          <Btn className="!border-transparent !bg-transparent !px-1 !py-1 hover:!bg-bg-hover" aria-label={label} data-testid="portal-account">
            <MemberInitials member={member} />
          </Btn>
        </DropdownMenuTrigger>
      ) : (
        <DropdownMenuTrigger asChild>
          <div data-testid="portal-account">
            <NavItem
              path=""
              label={member.name || member.email}
              icon={<MemberInitials member={member} size={26} />}
              active={false}
              collapsed={collapsed}
              navId="account"
              onClickOverride={() => setOpen(true)}
            />
          </div>
        </DropdownMenuTrigger>
      )}
      <DropdownMenuContent align={compact ? 'end' : 'start'} side={compact ? 'bottom' : 'top'} className="min-w-[240px]">
        <DropdownMenuLabel>
          <div className="flex items-center gap-2.5 py-1">
            <MemberInitials member={member} size={34} />
            <div className="min-w-0">
              <div className="truncate text-[13px] font-semibold text-text-strong">{member.name || member.email}</div>
              <div className="truncate text-[12px] font-normal text-muted">{member.email}</div>
            </div>
          </div>
          {member.role === 'admin' && <Badge variant="aim" className="mt-1">{i18nT('kiroCrewServer.members.role_admin')}</Badge>}
        </DropdownMenuLabel>
        <DropdownMenuSeparator />
        <DropdownMenuItem onSelect={() => setTheme(theme === 'dark' ? 'light' : 'dark')}>
          {theme === 'dark' ? <Sun size={13} className="shrink-0 text-muted" /> : <Moon size={13} className="shrink-0 text-muted" />}
          <span>{theme === 'dark' ? i18nT('kiroCrewServer.account.light') : i18nT('kiroCrewServer.account.dark')}</span>
        </DropdownMenuItem>
        <DropdownMenuSeparator />
        <DropdownMenuItem onSelect={() => { void signOut() }} data-testid="portal-sign-out">
          <LogOut size={13} className="shrink-0 text-muted" />
          <span>{i18nT('kiroCrewServer.account.sign_out')}</span>
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
