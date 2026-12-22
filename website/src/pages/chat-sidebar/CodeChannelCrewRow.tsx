/** The folded Slack code channel crew's three marks on its conductor's session
 *  row (`codeChannelCrew.ts` derives what they say): the status line that
 *  speaks for the hidden workers, the fold toggle with their count, and the
 *  most pressing thing a folded worker wants. `SessionRow` places them; their
 *  markup lives here so the row file stays one readable unit. */
import { CircleCheck, Loader2, TriangleAlert } from 'lucide-react'
import { i18nT } from '../../i18n/t'
import { attentionGlyph } from '../../lib/attentionIcon'
import { DisclosureChevron } from './chrome'
import type { CodeChannelCrewView, CrewAttention, CrewState } from './codeChannelCrew'
import { CodeChannelBadge } from '../../components/CodeChannelBadge'
import type { CodeChannelInfo } from '../../types'
import type { CSSProperties, ReactNode } from 'react'

/** The conductor's status line for its folded crew: the state's glyph and word
 *  from `codeChannelCrewMark`, then the detail (the aggregate's label) in muted
 *  ink. `lineCls` and `iconPx` are the row's own status-line class and glyph
 *  size, so this line matches the lines around it. */
export function CodeChannelCrewLine({ state: st, lineCls, iconPx }: { state: CrewState; lineCls: string; iconPx: number }) {
  const { label, glyph, ink } = codeChannelCrewMark(st, iconPx)
  // A waiting crew's tooltip counts its waiting workers; the others repeat the word.
  const tip = st.key === 'needs_you' ? i18nT('pages.chatSidebar.code_channel_crew_waiting_title', { count: st.count }) : label
  return (
    <div className={lineCls} title={st.detail ? `${tip} · ${st.detail}` : tip} data-testid="code-channel-crew-state" data-crew-state={st.key}>
      {glyph}
      <span className="truncate"><span {...ink}>{label}</span>{st.detail ? <span className="text-muted"> · {st.detail}</span> : null}</span>
    </div>
  )
}

/** Each crew state's glyph and word, read by the status line above and, as one
 *  title-line mark, by a title-only card. `ink` is the word's class and style. */
export function codeChannelCrewMark(st: CrewState, iconPx: number): { label: string; glyph: ReactNode; ink: { className: string; style?: CSSProperties } } {
  if (st.key === 'needs_you') {
    // A worker's tool approval reads as its own row reads it.
    return { label: i18nT(st.approval ? 'pages.chatSidebar.needs_approval' : 'pages.chatSidebar.code_channel_crew_waiting'), glyph: attentionGlyph('approval', iconPx), ink: { className: 'font-medium', style: { color: 'var(--warn)' } } }
  }
  if (st.key === 'interrupted' || st.key === 'stuck') {
    return { label: i18nT(st.key === 'stuck' ? 'pages.chatSidebar.code_channel_crew_stuck' : 'pages.chatSidebar.code_channel_crew_interrupted', { count: st.count }), glyph: <TriangleAlert size={iconPx} className="shrink-0 text-danger" aria-hidden />, ink: { className: 'font-medium text-danger' } }
  }
  if (st.key === 'done') {
    const label = st.total != null && st.total > 0
      ? i18nT('pages.chatSidebar.code_channel_crew_done', { count: st.count, total: st.total })
      : i18nT('pages.chatSidebar.code_channel_crew_done_plain')
    return { label, glyph: <CircleCheck size={iconPx} className="shrink-0 text-ok" aria-hidden />, ink: { className: 'font-medium text-ok' } }
  }
  return { label: i18nT('pages.chatSidebar.crew_attention_working', { count: st.count }), glyph: <Loader2 size={iconPx} className="shrink-0 text-accent animate-spin motion-reduce:animate-none" aria-hidden />, ink: { className: 'font-medium text-accent' } }
}

/** The fold for a code channel's workers (folder view only): a chevron and
 *  their count, beside the channel's mark. Its events stop at the button, so a
 *  press never selects or drags the row. */
export function CodeChannelCrewToggle({ workers, expanded, countHidden, onToggle }: { workers: number; expanded: boolean; countHidden?: boolean; onToggle: () => void }) {
  const label = i18nT(expanded ? 'pages.chatSidebar.code_channel_crew_hide' : 'pages.chatSidebar.code_channel_crew_show', { count: workers })
  return (
    <button
      type="button"
      className="inline-flex shrink-0 items-center gap-0.5 rounded-sm px-0.5 text-muted hover:text-text bg-transparent border-none cursor-pointer tabular-nums focus-ring"
      onMouseDown={e => e.stopPropagation()}
      onPointerDown={e => e.stopPropagation()}
      onClick={e => { e.stopPropagation(); onToggle() }}
      onAuxClick={e => e.stopPropagation()}
      aria-expanded={expanded}
      aria-label={label}
      title={label}
      data-testid="code-channel-crew-toggle"
    >
      <DisclosureChevron open={expanded} size={10} />
      {!countHidden && <span aria-hidden="true">{workers}</span>}
    </button>
  )
}

/** The most pressing thing a folded worker wants: an owed decision (shield), an
 *  interrupted turn (warning triangle), or an unread result (a small ok-coloured
 *  dot, named as an unread row's dot is). Each kind has the shape the crew line
 *  draws for that state, so the kind never rests on colour alone. */
export function CodeChannelCrewAttentionMark({ attention, interrupted, iconPx }: { attention: CrewAttention; interrupted: number; iconPx: number }) {
  const label = attention === 'needs_you'
    ? i18nT('pages.chatSidebar.code_channel_crew_waiting')
    : attention === 'interrupted'
      ? i18nT('pages.chatSidebar.code_channel_crew_interrupted', { count: Math.max(1, interrupted) })
      : i18nT('pages.chatSidebar.agent_finished_your_turn')
  const testProps = { role: 'img', 'aria-label': label, title: label, 'data-testid': 'code-channel-crew-attention', 'data-crew-attention': attention }
  if (attention === 'needs_you') {
    return <span className="inline-flex shrink-0" {...testProps}>{attentionGlyph('approval', iconPx)}</span>
  }
  if (attention === 'interrupted') {
    return <span className="inline-flex shrink-0" {...testProps}><TriangleAlert size={iconPx} className="shrink-0 text-danger" aria-hidden /></span>
  }
  return <span className="w-1.5 h-1.5 rounded-full shrink-0" style={{ background: 'var(--ok)' }} {...testProps} />
}


/** A code-channel session's marks in its row's meta line: the channel badge
 *  (the Slack mark, a link to the channel in a fixed box that never shrinks,
 *  its name in the link's accessible name and tooltip, plus an archived or
 *  finished state in words), then, on a conductor in the folder view, the fold
 *  for its workers and a folded worker's most pressing want, so folding never
 *  hides it. An unread want is skipped while the row shows its own unread dot,
 *  so the row never shows two. Renders nothing for any other session. */
export function CodeChannelRowMarks({ info, crew, isUnread, iconPx, onToggle }: {
  info?: CodeChannelInfo
  crew?: CodeChannelCrewView | null
  isUnread: boolean
  iconPx: number
  onToggle: () => void
}) {
  return (
    <>
      {info && <CodeChannelBadge info={info} variant="row" />}
      {crew && crew.workers > 0 && <CodeChannelCrewToggle workers={crew.workers} expanded={crew.expanded} countHidden={crew.countHidden} onToggle={onToggle} />}
      {crew?.attention && !(crew.attention === 'unread' && isUnread) && <CodeChannelCrewAttentionMark attention={crew.attention} interrupted={crew.interrupted} iconPx={iconPx} />}
    </>
  )
}
