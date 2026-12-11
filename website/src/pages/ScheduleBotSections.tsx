import { Fragment, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { ChevronRight, User } from 'lucide-react'
import { CrewMemberMark } from '../components/CrewMemberMark'
import type { MemberRosterRow } from '../api/client'
import { crewDisplayName } from '../components/AgentSelector'
import CrewAvatar from '../components/CrewAvatar'
import type { CronJob } from '../types'
import { i18nT } from '../i18n/t'
import { compareText } from '../i18n/format'

/** The roster row a job's `member_id` names. Creation stores the durable id
 *  (`bind_cron_memory`), which is the roster row's `slug` (`member_slug`), so the
 *  match is on the slug alone, as `wakesCrew` does. A slug two rows share (a
 *  legacy name-derived slug can equal another Bot's id) names nobody, as the
 *  roster itself treats it, rather than whichever row comes first. */
export function crewmateForJob(memberId: string | undefined, roster: MemberRosterRow[]): MemberRosterRow | undefined {
  if (!memberId) return undefined
  const bySlug = roster.filter(r => r.slug === memberId)
  return bySlug.length === 1 ? bySlug[0] : undefined
}

/** A Bot job's owner as text: the display name, or the raw id when no roster
 *  row resolves. */
export function crewmateLabel(memberId: string, roster: MemberRosterRow[]): string {
  const row = crewmateForJob(memberId, roster)
  return row ? crewDisplayName(row) : memberId
}

interface BotGroup<T extends CronJob = CronJob> { key: string; row: MemberRosterRow | undefined; jobs: T[] }

/** Bot jobs grouped one group per Bot, in the order the list is sorted within
 *  each group, groups ordered by the name their header shows. A job whose Bot
 *  does not resolve groups under its raw `member_id`. */
export function groupJobsByBot<T extends CronJob>(jobs: T[], roster: MemberRosterRow[]): BotGroup<T>[] {
  const byKey = new Map<string, BotGroup<T>>()
  for (const j of jobs) {
    if (!j.member_id) continue
    const row = crewmateForJob(j.member_id, roster)
    const group = byKey.get(j.member_id) ?? { key: j.member_id, row, jobs: [] }
    group.jobs.push(j)
    byKey.set(j.member_id, group)
  }
  const label = (g: BotGroup<T>) => (g.row ? crewDisplayName(g.row) : g.key)
  return [...byKey.values()].sort((a, b) => compareText(label(a), label(b)))
}

// These header rows are plain <tr>/<td>, not the ui/ TableRow and TableCell:
// they are not data rows, so they take neither the row hover nor the cell
// padding the primitives own, and restyling those primitives here would fight
// them class by class.
function SectionRow({ label, count, colSpan, bots }: { label: string; count: number; colSpan: number; bots?: boolean }) {
  return (
    // eslint-disable-next-line jsx-a11y/control-has-associated-label -- the row's text is the section label in the spans below, deeper than the rule's default search depth
    <tr data-testid={bots ? 'schedule-section-bots' : 'schedule-section-yours'}>
      <td colSpan={colSpan} className="whitespace-nowrap align-middle px-2.5 pt-4 pb-1.5">
        <div className="flex items-center gap-2">
          {/* The Bots page's own nav mark, so the section reads as that page's. */}
          <span className="text-accent inline-flex" aria-hidden="true">
            {bots ? <CrewMemberMark size={14} /> : <User size={14} className="shrink-0" />}
          </span>
          <span className="text-[12px] font-medium uppercase tracking-[.04em] text-muted">{label}</span>
          <span className="text-[12px] text-muted">{count}</span>
        </div>
      </td>
    </tr>
  )
}

/** One Bot's header: face, name, job count, and a link to its Bot page. With no
 *  roster row (still loading, or the Bot is gone) the raw id shows and nothing
 *  links. */
function BotGroupRow({ group, colSpan, collapsed, onToggle }: { group: BotGroup; colSpan: number; collapsed: boolean; onToggle: () => void }) {
  const name = group.row ? crewDisplayName(group.row) : group.key
  return (
    // eslint-disable-next-line jsx-a11y/control-has-associated-label -- the row's controls are the toggle button (aria-label) and the Open bot link (its text), deeper than the rule's default search depth
    <tr className="border-b border-border bg-bg-elevated/50" data-testid="schedule-bot-group">
      <td colSpan={colSpan} className="whitespace-nowrap align-middle px-2.5 py-1.5">
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={onToggle}
            aria-expanded={!collapsed}
            aria-label={collapsed ? i18nT('pages.schedulePage.cronFolders.expand_folder', { name }) : i18nT('pages.schedulePage.cronFolders.collapse_folder', { name })}
            className="flex items-center gap-1.5 bg-transparent border-none cursor-pointer p-0 text-text hover:text-accent transition-colors"
          >
            <ChevronRight size={14} className={`transition-transform ${collapsed ? '' : 'rotate-90'}`} />
            <CrewAvatar seed={group.row?.name || group.key} avatar={group.row?.avatar} size={20} className="shrink-0" />
            <span className="text-sm font-medium">{name}</span>
          </button>
          <span className="text-[12px] text-muted">{i18nT('pages.schedulePage.cronFolders.job_count', { count: group.jobs.length })}</span>
          {group.row && (
            <Link
              to={`/members?member=${encodeURIComponent(group.row.name)}`}
              className="ml-auto text-[12px] text-muted hover:text-text underline decoration-dotted underline-offset-2"
            >
              {i18nT('pages.schedulePage.open_bot')}
            </Link>
          )}
        </div>
      </td>
    </tr>
  )
}

/**
 * The jobs table body split by owner: the user's own jobs (folders as before)
 * above one group per Bot. The two section headers show only when both
 * sections have rows, so a user with no Bot jobs sees the plain folder list.
 * `renderJobs` renders a list of jobs in the folder grammar; Bot groups pass no
 * folders, so they render as plain rows under their own header.
 */
export default function ScheduleBotSections<T extends CronJob>({ jobs, roster, colSpan, filterActive, collapsed, onToggleCollapse, renderJobs }: {
  jobs: T[]
  roster: MemberRosterRow[]
  colSpan: number
  /** A search or filter is on: collapse is bypassed, as for folders. */
  filterActive: boolean
  /** Collapsed Bot groups by `member_id`. The page owns it, so its select-all
   *  skips exactly the rows a collapsed group hides. */
  collapsed: ReadonlySet<string>
  onToggleCollapse: (memberId: string) => void
  renderJobs: (list: T[], withFolders: boolean) => ReactNode
}) {
  const own = jobs.filter(j => !j.member_id)
  const botJobs = jobs.filter(j => !!j.member_id)
  if (botJobs.length === 0) return <>{renderJobs(own, true)}</>
  const both = own.length > 0
  return (
    <>
      {both && <SectionRow label={i18nT('pages.schedulePage.section_yours')} count={own.length} colSpan={colSpan} />}
      {renderJobs(own, true)}
      {both && <SectionRow label={i18nT('pages.schedulePage.section_bots')} count={botJobs.length} colSpan={colSpan} bots />}
      {groupJobsByBot(botJobs, roster).map(group => {
        const isCollapsed = !filterActive && collapsed.has(group.key)
        return (
          <Fragment key={`bot-${group.key}`}>
            <BotGroupRow group={group} colSpan={colSpan} collapsed={isCollapsed} onToggle={() => onToggleCollapse(group.key)} />
            {!isCollapsed && renderJobs(group.jobs, false)}
          </Fragment>
        )
      })}
    </>
  )
}
