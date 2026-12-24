/**
 * One Crew row in the Crew switcher's "Remote Crews" list (`TeamCrewsGroup`): a
 * live dot, the name, and a second line reading "<type> · <status>", the type
 * Shared (group icon) or Private (lock icon). What a row does when chosen, and
 * the mark at its end, are the caller's.
 */
import type { ComponentProps, ReactNode } from 'react'
import { Lock, Users } from 'lucide-react'
import { DropdownMenuItem } from './ui/dropdown-menu'
import { i18nT } from '../i18n/t'

/** The type's word and icon: Shared (a group) or Private (a lock); a type this
 *  build does not know shows its raw value and no icon. */
export function crewTypeOf(kind: string): { label: string; Icon: typeof Users | null; key: string } {
  const key = kind.toUpperCase()
  if (key === 'TEAM') return { label: i18nT('components.relayCrews.type_team'), Icon: Users, key }
  if (key === 'PERSONAL') return { label: i18nT('components.relayCrews.type_personal'), Icon: Lock, key }
  return { label: kind, Icon: null, key }
}

export function RemoteCrewMenuRow({
  name,
  kind,
  status,
  statusId,
  online,
  nameMark,
  end,
  after,
  ...item
}: Omit<ComponentProps<typeof DropdownMenuItem>, 'children'> & {
  name: string
  /** The relay's `TEAM`, `PERSONAL` (either case), or a type this build does not
   *  know. Left out, the row shows no type. */
  kind?: string
  /** The second line's words after the type. */
  status: string
  statusId?: string
  /** The dot: filled while the Crew answers. */
  online: boolean
  /** Beside the name (the relay's New mark). */
  nameMark?: ReactNode
  /** At the row's end: a check on the current Crew, or a state word. */
  end?: ReactNode
  /** A sibling item sharing the row after it (the relay's pin). */
  after?: ReactNode
}) {
  const type = kind ? crewTypeOf(kind) : null
  return (
    <div className="flex items-center">
      <DropdownMenuItem className="flex-1 min-w-0" {...item}>
        <span
          className={`w-1.5 h-1.5 rounded-full shrink-0 ${online ? 'bg-[var(--ok)]' : 'bg-[var(--muted)]'}`}
          aria-hidden
        />
        <span className="flex flex-col min-w-0 flex-1">
          <span className="flex items-center gap-1.5 min-w-0">
            <span className="truncate">{name}</span>
            {nameMark}
          </span>
          <span id={statusId} className="truncate text-[12px] text-muted">
            {type?.Icon && <type.Icon className="lucide-inline mr-1" aria-hidden data-testid="relay-crew-type-icon" data-type={type.key} />}
            {type ? `${type.label} · ${status}` : status}
          </span>
        </span>
        {end}
      </DropdownMenuItem>
      {after}
    </div>
  )
}
