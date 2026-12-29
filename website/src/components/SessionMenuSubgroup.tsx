import type { ReactNode } from 'react'
import { ChevronRight, type LucideIcon } from 'lucide-react'
import { DropdownMenuSub, DropdownMenuSubContent, DropdownMenuSubTrigger } from './ui/dropdown-menu'
import { ContextMenuSub, ContextMenuSubContent, ContextMenuSubTrigger } from './ui/context-menu'

/**
 * One second-level menu in the session menu: a labelled row that opens a
 * flyout holding related rows (the mute toggles, the copy actions, export and
 * import). It owns no state; its children are the same items the top level
 * would render, built with the hosting family's `Item`.
 *
 * Renders nothing when every child is falsy, so a group whose rows all
 * self-hide leaves no empty flyout behind.
 */
export default function SessionMenuSubgroup({ variant, icon: Icon, label, testId, children }: {
  variant: 'dropdown' | 'context'
  icon: LucideIcon
  label: string
  testId: string
  children: ReactNode[]
}) {
  if (!children.some(Boolean)) return null
  const Sub = variant === 'context' ? ContextMenuSub : DropdownMenuSub
  const SubTrigger = variant === 'context' ? ContextMenuSubTrigger : DropdownMenuSubTrigger
  const SubContent = variant === 'context' ? ContextMenuSubContent : DropdownMenuSubContent
  return (
    <Sub>
      <SubTrigger data-testid={testId}>
        <Icon size={13} className="shrink-0 text-muted" />
        <span className="flex-1">{label}</span>
        <ChevronRight size={12} className="text-muted" />
      </SubTrigger>
      <SubContent className="min-w-[220px]">
        {children}
      </SubContent>
    </Sub>
  )
}
