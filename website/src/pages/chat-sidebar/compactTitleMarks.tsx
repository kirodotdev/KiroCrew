/** A title-only session card's title-line marks. Title-only cards hide the
 *  agent, metadata and secondary lines, so a session that needs the person, or
 *  a crew that works, keeps one mark after its title, with the glyph and label
 *  the full card's line already uses. `SessionRow` places them. */
import type { ReactNode } from 'react'
import { Bot, ExternalLink, EyeOff, Goal, Hand, MessageCircleQuestionMark, Moon, Pause, Pin, TriangleAlert, VenetianMask, Zap } from 'lucide-react'
import MonitorRadar from '../../components/MonitorRadar'
import { attentionGlyph } from '../../lib/attentionIcon'
import { i18nT } from '../../i18n/t'
import type { CrewWorkFacts } from '../../types'
import { useCrewRootAttention } from '../../components/crew/useCrewRootAttention'
import { codeChannelCrewMark } from './CodeChannelCrewRow'
import type { CrewState } from './codeChannelCrew'

export interface CompactMark { key: string; label: string; glyph: ReactNode }

/** The row's ONE title-line mark for its winning row state (never a new stacked
 *  line). Order: the row's own states first, in resolver order, because they
 *  describe this session; then a collapsed conductor's hidden-subtree ask; then
 *  unread last, because an owed answer anywhere in the subtree matters more than
 *  a result waiting to be read. Live work keeps the live dot; a stalled goal
 *  loop swaps the dot for its static danger glyph; every other branch leaves the
 *  title bare. `label` is the winning branch's sentence (`rowStateTitle`), so
 *  the mark says what the full card says; `interrupted`, `code_channel_crew`,
 *  the subtree ask and unread bring their own words. A Conductor mode root's
 *  crew ask is `CompactCrewMarks`'. */
export function compactAttentionMark(a: {
  key: string | undefined; label: string; crewState: CrewState | null | undefined; iconPx: number
  /** The interrupted line's words (`useInterruptedRowLabel`), so a sign-in error still says to sign in first. */
  interruptedLabel: string; goalLoop: boolean; goalLoopStalled: boolean
  monitorBlocked: boolean; subtreeNeedsYou: boolean; unread: boolean
}): CompactMark | null {
  const px = a.iconPx
  if (a.key === 'code_channel_crew' && a.crewState) {
    const { label, glyph } = codeChannelCrewMark(a.crewState, px)
    return { key: 'code_channel_crew', label, glyph }
  }
  if (a.key === 'pending_approval') return { key: a.key, label: a.label, glyph: attentionGlyph('approval', px) }
  if (a.key === 'subagent_awaiting') return { key: a.key, label: a.label, glyph: <Bot size={px} className="shrink-0" style={{ color: 'var(--warn)' }} aria-hidden /> }
  if (a.key === 'needs_input') return { key: a.key, label: a.label, glyph: attentionGlyph('question', px) }
  if (a.key === 'loop_waiting') {
    return {
      key: a.key,
      label: a.label,
      glyph: a.goalLoop ? <Goal size={px} className="shrink-0" style={{ color: 'var(--warn)' }} aria-hidden /> : <MonitorRadar actionRunning={false} className="text-warn" />,
    }
  }
  if (a.key === 'goal_loop' && a.goalLoopStalled) return { key: 'goal_loop_stalled', label: a.label, glyph: <Goal size={px} className="shrink-0 text-danger" aria-hidden /> }
  if (a.key === 'interrupted') return { key: a.key, label: a.interruptedLabel, glyph: <TriangleAlert size={px} className="shrink-0 text-danger" aria-hidden /> }
  if (a.key === 'structured_monitor_passive' && a.monitorBlocked) return { key: a.key, label: a.label, glyph: <MonitorRadar actionRunning={false} className="text-warn" /> }
  if (a.key === 'crew_running') return { key: a.key, label: a.label, glyph: <MonitorRadar actionRunning={false} className="text-accent" /> }
  if (a.subtreeNeedsYou) return { key: 'subtree_needs_you', label: i18nT('pages.chatSidebar.needs_your_answer'), glyph: <MessageCircleQuestionMark size={px} className="shrink-0 text-accent" aria-hidden /> }
  if (a.unread) return { key: 'unread', label: i18nT('pages.chatSidebar.agent_finished_your_turn'), glyph: <span className="w-2 h-2 rounded-full shrink-0" style={{ background: 'var(--ok)' }} /> }
  return null
}

export function CompactMarkView({ mark }: { mark: CompactMark }) {
  return (
    <span className="inline-flex shrink-0 items-center" role="img" aria-label={mark.label} title={mark.label} data-testid="session-compact-attention" data-state={mark.key}>
      {mark.glyph}
    </span>
  )
}

/** The session-state markers a title-only card would lose with its agent and
 *  metadata lines: popped out, incognito or temporary, process released and
 *  pinned, each with the full card's glyph and label, in the full card's
 *  order. `SessionRow` puts them last on the title line. Their own clipping
 *  group shrinks far ahead of its siblings (`shrink-[1000]`), so on a short
 *  line it gives up its width before a shrinkable earlier mark (the
 *  runs-elsewhere chip) does, and every earlier mark keeps its place. Its
 *  negative left margin cancels the line's gap before it, and its first mark
 *  carries that gap inside the clip, so a fully clipped group takes no width. */
export function CompactSessionStateMarks({ out, memoryMode, released, pinned, iconPx }: {
  out: boolean; memoryMode: string | undefined; released: boolean; pinned: boolean; iconPx: number
}) {
  const marks = [
    out && { id: 'popped-out', label: i18nT('pages.chatSidebar.popped_out_to_a_separate_window'), glyph: <ExternalLink size={iconPx} className="shrink-0 text-accent" aria-hidden /> },
    memoryMode === 'incognito' && { id: 'incognito', label: i18nT('pages.chatSidebar.incognito_no_memory_writes'), glyph: <EyeOff size={iconPx} className="shrink-0 text-muted" aria-hidden /> },
    memoryMode === 'temporary' && { id: 'temporary', label: i18nT('pages.chatSidebar.temporary_no_memory_reads_or_writes'), glyph: <VenetianMask size={iconPx} className="shrink-0 text-aim" aria-hidden /> },
    released && { id: 'released', label: i18nT('pages.chatSidebar.process_released'), glyph: <Moon size={iconPx} className="shrink-0 text-muted" aria-hidden /> },
    pinned && { id: 'pinned', label: i18nT('pages.chatSidebar.pinned'), glyph: <Pin size={iconPx} className="shrink-0 text-accent" aria-hidden /> },
  ]
  if (!marks.some(Boolean)) return null
  return (
    <span className="inline-flex min-w-0 shrink-[1000] overflow-x-clip items-center gap-1.5 -ml-1.5 [&>:first-child]:ml-1.5" data-testid="session-compact-state-marks">
      {marks.map(m => m && (
        <span key={m.id} className="inline-flex shrink-0 items-center" data-testid={`session-row-${m.id}`} role="img" aria-label={m.label} title={m.label}>
          {m.glyph}
        </span>
      ))}
    </span>
  )
}

/** A Conductor mode root's title-line marks: the live dot while a crew member works,
 *  the bolt (the hidden agent line names the mode), Paused, and ONE attention
 *  mark. The crew's ask is the count the full card's summary line says
 *  (`useCrewRootAttention`), so a remote worker's approval or a ledger item on the
 *  person shows here too. It gives way only to a state the root itself owes
 *  (`ownOwed`), as on the full card; any other row mark gives way to it. A
 *  crew member works when a local row runs or the worker list (remote workers
 *  included) counts one working. A failed list read shows no counts here: the
 *  card mounts the full card's crew line under the title for it
 *  (`CrewRootSummaryLine` `failedOnly`), so its notice and hand-off show at rest.
 *  On a short line the bolt and Paused are clipped first, so the attention mark
 *  stays whole. */
export function CompactCrewMarks({ root, work, own, ownOwed, working, rowDot, dotCls, iconPx }: {
  root: string; work: CrewWorkFacts | null | undefined; own: CompactMark | null; ownOwed: boolean
  /** A local crew member's row runs. */
  working: boolean
  /** The row already lights its own live dot. */
  rowDot: boolean; dotCls: string; iconPx: number
}) {
  const { paused, failed, needsYou, running: listedRunning } = useCrewRootAttention(root, work)
  const mark = own && ownOwed ? own : !failed && needsYou > 0
    ? { key: 'crew_needs_you', label: i18nT('components.crewMode.conductor_mode_row_count_needs_you', { count: needsYou }), glyph: <Hand size={iconPx} className="shrink-0 crew-tone-warn" aria-hidden /> }
    : own
  const pausedLabel = i18nT('components.crewMode.conductor_mode_paused')
  return (
    <>
      {!rowDot && !failed && (working || listedRunning > 0) && !paused && !mark && (
        <span className={dotCls} role="img" aria-label={i18nT('pages.chatSidebar.running_marker')} title={i18nT('pages.chatSidebar.running_marker')} data-testid="session-live-dot" />
      )}
      <span className="inline-flex min-w-0 overflow-x-clip items-center gap-1.5">
        <span className="inline-flex shrink-0 items-center" data-testid="session-compact-crew" role="img" aria-label={i18nT('components.crewMode.eyebrow')} title={i18nT('components.crewMode.eyebrow')}>
          <Zap size={iconPx} className="shrink-0 conductor-mode-accent" aria-hidden />
        </span>
        {paused && (
          <span className="inline-flex shrink-0 items-center crew-tone-paused" data-testid="session-compact-crew-paused" role="img" aria-label={pausedLabel} title={pausedLabel}>
            <Pause size={iconPx} className="shrink-0" aria-hidden />
          </span>
        )}
      </span>
      {mark && <CompactMarkView mark={mark} />}
    </>
  )
}

/** Fork and Close on a title-only card's hover strip. `SessionRow` makes a
 *  title-only row the `sessionrow` size container, so the row's own width,
 *  indent included, decides: where its content box (the title line's width) is
 *  under 192px, a pointer card keeps only More options, whose menu lists both
 *  (and, on the open row, the one a guide step points at), and its marks get
 *  the width the hidden buttons took. From 192px up the line has more room for
 *  marks beside all three than the 180px minimum sidebar's row has beside one.
 *  In px, not rem: the buttons it guards are px-sized whatever the text-size
 *  tier, so the threshold must not move with the tier. */
export const COMPACT_WIDE_ACTION_CLS = '[@media(hover:hover)]:@max-[192px]/sessionrow:hidden'

/** A title-only card's title line: its marks AFTER the title element, never in
 *  it, because the row's double-click rename and the scroll peek both read
 *  `[data-session-title]`, which must hold only the title. After it, so every
 *  title still starts at the same x, as a full Conductor mode row's does
 *  (docs/decisions/2026-11-20-a-conductor-mode-row-wears-its-bolt-in-the-agent-name-slot.md).
 *  The title always keeps at least half the line, since it alone names the
 *  card; the marks get the rest and are clipped at the line's end, so the
 *  last ones give way first, a Conductor mode root's bolt and Paused before
 *  any (a left padding, not a margin, keeps a focused first mark's ring
 *  inside the clip). While the row's hover or focus actions
 *  show, the line ends before them (`pr-20` beside three buttons, `pr-7`
 *  beside the one a narrow pointer card keeps), so no mark is drawn under
 *  them. While a guide step forces the open row's actions on (`forced`, the
 *  action it points at), the line ends before them at rest too: `pr-20`, and
 *  under 192px `pr-14` beside More options and Fork or Close, `pr-7` beside
 *  More options. While a fork from the row is pending (`pending`), its strip
 *  stays on at rest too, so the line ends before it the same way: `pr-20`, and
 *  `pr-7` beside the More options a narrow pointer card keeps.
 *  All of this only where the row draws that absolute strip (`actions`). Off
 *  (a full card, or a rename in progress), it renders the title element alone,
 *  unless an app badge needs the same line. `leading` stays outside the title
 *  so it cannot trigger rename or enter the scroll peek's title text. */
export function CompactTitleRow({ on, actions, forced, pending = false, marks, leading, children }: { on: boolean; actions: boolean; forced: string | undefined; pending?: boolean; marks: ReactNode; leading?: ReactNode; children: ReactNode }) {
  if (!on) return leading
    ? <div className="flex items-center min-w-0 [&>[data-session-title]]:flex-1 [&>[data-session-title]]:min-w-0">{leading}{children}</div>
    : <>{children}</>
  return (
    <div className={'flex items-center min-w-0 [&>[data-session-title]]:flex-1 [&>[data-session-title]]:min-w-[50%]'
      + (actions && forced ? ' pr-20' + (forced === 'sessions.row-menu' ? ' [@media(hover:hover)]:@max-[192px]/sessionrow:pr-7' : ' [@media(hover:hover)]:@max-[192px]/sessionrow:pr-14') : '')
      + (actions && !forced && pending ? ' pr-20 [@media(hover:hover)]:@max-[192px]/sessionrow:pr-7' : '')
      + (actions && !forced && !pending ? ' group-hover:pr-20 group-focus-visible:pr-20 group-has-[:focus-visible]:pr-20'
      + ' @max-[192px]/sessionrow:group-hover:pr-7 [@media(hover:hover)]:@max-[192px]/sessionrow:group-focus-visible:pr-7 [@media(hover:hover)]:@max-[192px]/sessionrow:group-has-[:focus-visible]:pr-7' : '')}>
      {leading}
      {children}
      <span className="inline-flex min-w-0 overflow-x-clip items-center gap-1.5 pl-1.5" data-testid="session-compact-marks">{marks}</span>
    </div>
  )
}
