import { ChevronDown } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { cn } from '../../lib/utils'
import { RosterPart } from './RosterPart'
import type { RosterGroup } from './teamGroups'

/**
 * One team's header in the full roster: its name and the fold arrow.
 *
 * The row is the team's OPEN gesture (it shows the team view in the main pane)
 * and the arrow is the fold, a sibling button over the row's right padding: a
 * button inside a button is invalid HTML and breaks keyboard activation. A
 * heading that opens is not what a reader expects, so on hover and on keyboard
 * focus the row says "Open team", and its accessible name always does. The
 * count comes with it; where nothing hovers the count always stands there. The
 * "No team" group has no team behind it: its whole row is the fold. The compact
 * list draws no header (`RosterPart`).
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
  const arrow = (
    <ChevronDown
      size={13}
      className={cn('transition-transform duration-150 motion-reduce:transition-none', collapsed && '-rotate-90')}
      aria-hidden="true"
    />
  )
  const body = (
    <>
      <span className="min-w-0 truncate">{name}</span>
      <span className="hidden group-hover/row:inline group-has-[:focus-visible]/row:inline [@media(hover:none)]:inline shrink-0 text-[11px] font-normal tabular-nums" data-testid="team-group-count">{count}</span>
    </>
  )
  const row = 'w-full h-7 flex items-center gap-2 pl-2.5 pr-8 rounded-lg text-left text-[12px] text-muted hover:text-text bg-transparent border-none cursor-pointer select-none focus-visible:-outline-offset-2'
  return (
    <RosterPart of="full" as="li" compact={compact} clock={clock} data-testid="team-group" data-team={group.id}>
      <div className="group/row relative mt-1">
        {group.team ? (
          <button
            type="button"
            onClick={onOpen}
            aria-current={selected ? 'true' : undefined}
            aria-label={t('pages.membersPage.team_open_named', { name })}
            className={cn(row, selected && 'text-text-strong font-semibold')}
            data-testid="team-group-header"
            data-team={group.id}
          >
            {body}
            {!selected && (
              <span className="hidden group-hover/row:inline group-has-[:focus-visible]/row:inline [@media(hover:none)]:hidden ml-auto shrink-0 text-[11px] text-accent" data-testid="team-group-open">
                {t('pages.membersPage.team_open')}
              </span>
            )}
          </button>
        ) : (
          <button
            type="button"
            onClick={onToggle}
            aria-expanded={!collapsed}
            aria-label={foldLabel}
            className={row}
            data-testid="team-group-header"
            data-team={group.id}
          >
            {body}
            <span className="absolute right-2.5 pointer-events-none">{arrow}</span>
          </button>
        )}
        {/* 24x24 over the row's right padding, like the Bot rows' star: a touch
            beside the arrow must fold the group, not open the team. */}
        {group.team && (
          <button
            type="button"
            onClick={onToggle}
            aria-expanded={!collapsed}
            aria-label={foldLabel}
            title={foldLabel}
            className="absolute right-1 top-1/2 -translate-y-1/2 flex items-center justify-center w-6 h-6 rounded text-muted hover:text-text hover:bg-bg-hover bg-transparent border-none cursor-pointer"
            data-testid="team-group-toggle"
            data-team={group.id}
          >
            {arrow}
          </button>
        )}
      </div>
    </RosterPart>
  )
}
