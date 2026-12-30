/**
 * "+ Add a wake-up": the kinds this chat can still add. The caller passes only what is
 * possible now (a chat holds one goal loop or one pull request watch), and renders nothing
 * when that is none.
 */
import { useId } from 'react'
import { GitPullRequest, Goal, Plus } from 'lucide-react'
import { Btn } from '../ui'
import { DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from '../ui/dropdown-menu'
import { WakeupsMenu } from './WakeupsSurface'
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
  const idBase = useId()
  if (items.length === 0) return null
  return (
    <WakeupsMenu modal={false}>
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
          const hinted = item.kind === 'pull_request_watch'
          return (
            <DropdownMenuItem
              key={item.kind}
              onSelect={item.onSelect}
              className="items-start"
              {...(hinted ? { 'aria-labelledby': `${idBase}-name`, 'aria-describedby': `${idBase}-hint` } : {})}
            >
              <Icon size={14} className="mt-0.5 shrink-0" aria-hidden />
              {hinted ? (
                /* The kind's name is the product's term for it; the line says what it does. */
                <span className="flex min-w-0 flex-col">
                  <span id={`${idBase}-name`}>{i18nT(ITEM_KEY[item.kind])}</span>
                  <span id={`${idBase}-hint`} className="max-w-[16rem] whitespace-normal text-[11px] text-muted">
                    {i18nT('components.wakeupsList.kind_pull_request_watch_hint')}
                  </span>
                </span>
              ) : i18nT(ITEM_KEY[item.kind])}
            </DropdownMenuItem>
          )
        })}
      </DropdownMenuContent>
    </WakeupsMenu>
  )
}
