/**
 * "+ Add a wake-up": the kinds this chat can still add. The caller passes only what is
 * possible now (a chat holds one goal loop or one pull request watch), and renders nothing
 * when that is none.
 */
import { GitPullRequest, Goal, Plus } from 'lucide-react'
import { Btn } from '../ui'
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from '../ui/dropdown-menu'
import { i18nT } from '../../i18n/t'

export type AddWakeupKind = 'goal_loop' | 'pull_request_watch'

export interface AddWakeupItem {
  kind: AddWakeupKind
  onSelect: () => void
}

const ITEM_ICON = { goal_loop: Goal, pull_request_watch: GitPullRequest } as const
const ITEM_KEY = {
  goal_loop: 'components.wakeupsList.kind_goal_loop',
  pull_request_watch: 'components.wakeupsList.kind_pull_request_watch',
} as const

/** `accent` under the list, where adding is a main action; `quiet` under today's editor. */
export default function AddWakeupMenu({ items, tone = 'quiet' }: { items: AddWakeupItem[]; tone?: 'quiet' | 'accent' }) {
  if (items.length === 0) return null
  return (
    <DropdownMenu modal={false}>
      <DropdownMenuTrigger asChild>
        <Btn
          type="button"
          data-testid="add-wakeup"
          className={`gap-1 border-none bg-transparent p-0 text-[11px] hover:bg-transparent ${tone === 'accent' ? 'text-accent hover:underline' : 'text-muted hover:text-text'}`}
        >
          <Plus size={12} aria-hidden /> {i18nT('components.wakeupsList.add')}
        </Btn>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start" side="top">
        {items.map(item => {
          const Icon = ITEM_ICON[item.kind]
          return (
            <DropdownMenuItem key={item.kind} onSelect={item.onSelect}>
              <Icon size={14} aria-hidden /> {i18nT(ITEM_KEY[item.kind])}
            </DropdownMenuItem>
          )
        })}
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
