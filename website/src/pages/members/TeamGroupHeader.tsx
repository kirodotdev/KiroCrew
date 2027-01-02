import { ChevronDown, MoreHorizontal } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { cn } from '../../lib/utils'
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from '../../components/ui/dropdown-menu'
import { RosterPart } from './RosterPart'
import type { RosterGroup } from './teamGroups'

/**
 * One team's header in the full roster: its name and the fold arrow. The whole
 * row folds the group. Hovered or reached by keyboard it also shows the count
 * and "Open team", a button of its own that shows the team view in the main
 * pane; on a touch screen both are in the row's menu. "No team" has no team
 * behind it, so it only folds. The compact list draws no header
 * (`RosterPart`).
 */
export default function TeamGroupHeader({
  group, selected, collapsed, compact, clock, onOpen, onToggle,
}: {
  group: RosterGroup
  selected: boolean
  collapsed: boolean
  compact: boolean
  clock: string
  onOpen: () => void
  onToggle: () => void
}) {
  const { t } = useTranslation()
  const name = group.team ? group.team.name : t('pages.membersPage.team_none')
  const count = t('pages.membersPage.team_crewmate_count', { count: group.members.length })
  const foldLabel = t(collapsed ? 'pages.membersPage.team_expand' : 'pages.membersPage.team_collapse', { name })
  const openLabel = t('pages.membersPage.team_open_named', { name })
  return (
    <RosterPart of="full" as="li" compact={compact} clock={clock} data-testid="team-group" data-team={group.id}>
      <div className="group/row relative flex items-center gap-2 h-7 mt-1 pl-2.5 pr-8 text-[12px] text-muted select-none">
        {/* Its hit area is the whole row, the arrow included. */}
        <button
          /* focus-cue-ok: the ring is on the button's own ::after, which covers the whole row (`focus-visible:after:outline-accent`), not on the name alone. */
          type="button"
          onClick={onToggle}
          aria-expanded={!collapsed}
          aria-label={foldLabel}
          className={cn(
            'min-w-0 truncate text-left bg-transparent border-none p-0 cursor-pointer text-inherit after:absolute after:inset-0 after:rounded-lg focus-visible:outline-none focus-visible:after:outline-2 focus-visible:after:-outline-offset-2 focus-visible:after:outline-accent group-hover/row:text-text',
            selected && 'text-text-strong font-semibold',
          )}
          data-testid="team-group-header"
          data-team={group.id}
        >
          {name}
        </button>
        <span className="hidden group-hover/row:inline-flex group-has-[:focus-visible]/row:inline-flex [@media(hover:none)]:hidden shrink-0 text-[11px] tabular-nums">{count}</span>
        {group.team && !selected && (
          <button
            type="button"
            onClick={onOpen}
            aria-label={openLabel}
            className="hidden group-hover/row:inline-flex group-has-[:focus-visible]/row:inline-flex [@media(hover:none)]:hidden relative z-10 ml-auto shrink-0 rounded px-1 py-0.5 text-[11px] text-accent bg-transparent border-none cursor-pointer hover:underline focus-ring"
            data-testid="team-group-open"
          >
            {t('pages.membersPage.team_open')}
          </button>
        )}
        {group.team && !selected && (
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <button
                type="button"
                aria-label={openLabel}
                className="hidden [@media(hover:none)]:flex relative z-10 ml-auto w-8 h-7 shrink-0 items-center justify-center rounded-md text-muted bg-transparent border-none cursor-pointer"
                data-testid="team-group-menu"
              >
                <MoreHorizontal size={15} aria-hidden="true" />
              </button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              <DropdownMenuItem onSelect={onOpen}>
                <span className="flex-1">{t('pages.membersPage.team_open')}</span>
                <span className="text-muted text-[11px]">{count}</span>
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        )}
        <ChevronDown
          size={13}
          className={cn('absolute right-2.5 pointer-events-none transition-transform duration-150 motion-reduce:transition-none', collapsed && '-rotate-90')}
          aria-hidden="true"
        />
      </div>
    </RosterPart>
  )
}
