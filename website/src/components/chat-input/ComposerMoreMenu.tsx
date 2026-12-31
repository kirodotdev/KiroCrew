import type { ReactNode } from 'react'
import { MoreHorizontal, Sparkles } from 'lucide-react'
import { DropdownMenu, DropdownMenuTrigger, DropdownMenuContent, DropdownMenuItem } from '../ui/dropdown-menu'
import { PromptStashMenuItems } from '../PromptStashBadge'
import type { PromptStashState } from '../../hooks/usePromptStash'
import type { useMenuOpensDialog } from '../../hooks/useMenuOpensDialog'
import { i18nT } from '../../i18n/t'

/** The composer's ⋯ overflow, on a host with no "+": the collapse, Optimize
 *  and the prompt-stash rows. The caller decides whether it mounts. */
export function ComposerMoreMenu({
  stashInOverflow, moreMenuLayer,
  collapseMenuRow, optimizeOffered, optimizeBlocked, optimizeUnlessLocked, optimizeRowLabel, optimizeRowTitle,
  promptStash, promptStashChord, touch, appActionItems,
}: {
  stashInOverflow: boolean
  moreMenuLayer: ReturnType<typeof useMenuOpensDialog>
  collapseMenuRow?: ReactNode
  /** Optimize lives here, not in "+" (the caller's `optimizeInOverflow`). */
  optimizeOffered: boolean
  optimizeBlocked: boolean
  optimizeUnlessLocked: () => void
  optimizeRowLabel: ReactNode
  optimizeRowTitle?: string
  promptStash: PromptStashState
  promptStashChord: string
  touch: boolean
  /** App composer actions (`ComposerActionMenuItems`), after the host's own rows. */
  appActionItems?: ReactNode
}) {
  return (
      /* The repo's own overflow mechanism, not a second spelling of it.
         `max-two-buttons-per-row` names the two files to copy for exactly
         this shape, and `DetailOverflowMenu.tsx` already answers the same
         rule the same way -- a labelled MoreHorizontal trigger holding
         "everything past the second control". This wrapper provides the
         top-side anchoring, viewport collision and outside-click natively.

         The TRIGGER stays enabled while an upload is in flight: the
         collapse must stay reachable mid-upload. */
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <button
            type="button"
            data-testid="composer-more-trigger"
            // Opens offline too: its rows are local (collapse, the prompt
            // stash), and Optimize is disabled without the gateway.
            data-offline-local=""
            className="w-8 h-8 rounded-lg flex items-center justify-center cursor-pointer transition-all bg-transparent border-none shrink-0 text-muted hover:text-text hover:bg-bg-hover data-[state=open]:text-text data-[state=open]:bg-bg-hover"
            aria-label={i18nT('components.chatInput.more_actions')}
            title={i18nT('components.chatInput.more_actions')}
          >
            <MoreHorizontal size={17} />
          </button>
        </DropdownMenuTrigger>
        <DropdownMenuContent side="top" align="start" onCloseAutoFocus={moreMenuLayer.onCloseAutoFocus}>
          {/* `DropdownMenuContent` takes no classes (shadcn/no-restyle), so the
              menu's width and extra inset sit on this plain wrapper. With the
              content's own `p-1` and border, the menu is 260px wide with the
              same 8px inset as before. */}
          <div className="w-[min(250px,calc(100vw-26px))] p-1">
          {collapseMenuRow && (
            <DropdownMenuItem asChild>
              {collapseMenuRow}
            </DropdownMenuItem>
          )}
          {appActionItems}
          {/* Optimize, as in the "+" menu (`plusOptimizeRow`). */}
          {optimizeOffered && (
            <DropdownMenuItem asChild disabled={optimizeBlocked} onSelect={() => optimizeUnlessLocked()}>
              <div data-testid="composer-more-optimize" title={optimizeRowTitle} className="w-full flex items-center gap-2.5 px-2 py-1.5 rounded-lg cursor-pointer text-left data-[disabled]:opacity-40 data-[disabled]:cursor-not-allowed">
                <Sparkles size={14} className="w-4 shrink-0 text-muted lucide-inline" />
                <div className="min-w-0 text-[12px] font-medium text-text">{optimizeRowLabel}</div>
              </div>
            </DropdownMenuItem>
          )}
          {/* Same rows as the "+" menu's, in this menu's own item
              component; Radix closes the menu on select, so no
              onPicked work is needed here. */}
          {stashInOverflow && (
            <PromptStashMenuItems
              host="dropdown"
              touch={touch}
              divider={!!collapseMenuRow || optimizeOffered}
              stash={promptStash}
              chordLabel={promptStashChord}
              onPicked={() => {}}
            />
          )}
          </div>
        </DropdownMenuContent>
      </DropdownMenu>
    
  )
}
