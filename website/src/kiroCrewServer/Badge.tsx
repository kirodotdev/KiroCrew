/**
 * The portal's status label: the dashboard's `Badge` set in the body font.
 *
 * The dashboard's own `Badge` uses the code font, which suits a model id or a
 * command; the portal's labels are words ("Running", "Defaults", "Fixed size"),
 * and in the code font they read as identifiers and wrap early on a phone.
 */
import type { ComponentProps } from 'react'
import { twMerge } from 'tailwind-merge'
import { Badge as DashboardBadge } from '../components/ui'

export function Badge({ className, ...rest }: ComponentProps<typeof DashboardBadge>) {
  return <DashboardBadge {...rest} className={twMerge('!font-body', className)} />
}
