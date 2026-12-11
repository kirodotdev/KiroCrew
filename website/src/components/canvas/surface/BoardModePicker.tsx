/**
 * The empty state a board shows when its conductor is first opened, before the
 * board is a surface: three cards, one per board mode, each with a small picture
 * of what that mode draws. Picking a card sets the mode and offers starter
 * prompts; a starter prompt is sent to the conductor. Typing in the conductor's
 * own input, or "Skip", closes it and leaves the mode as it is.
 *
 * POC: the copy is English only, not yet in the i18n catalog.
 */

import { useState, type ReactNode } from 'react'
import { X } from 'lucide-react'
import type { BoardMode } from '../canvasModel'
import { FLOAT_SHADOW } from '../canvasPaint'
import { BoardModeIcon } from '../BoardModeChip'

interface ModeCard {
  mode: BoardMode
  name: string
  tag: string
  desc: string
  grows: string
  starters: readonly string[]
  picture: ReactNode
}

const box = (x: number, y: number, w: number, h: number, fill: string, opacity = 0.35) => (
  <rect x={x} y={y} width={w} height={h} rx={3} fill={fill} opacity={opacity} />
)

const THINKING_PICTURE = (
  <svg viewBox="0 0 200 104" width="100%" height="100%" aria-hidden>
    <rect x={10} y={8} width={70} height={6} rx={3} fill="var(--text-strong)" opacity={0.7} />
    {[10, 104].map((x, i) => (
      <g key={x}>
        <rect x={x} y={22} width={86} height={74} rx={6} fill="var(--bg-elevated)" stroke="var(--border)" />
        <text x={x + 6} y={33} fontSize={7} fill="var(--muted-strong)">{i ? '2 · What changes' : '1 · How it starts'}</text>
        {box(x + 6, 40, 20, 12, i ? 'var(--accent)' : 'var(--info)')}
        {box(x + 34, 40, 20, 12, i ? 'var(--info)' : 'var(--ok)')}
        {!i && box(x + 62, 40, 18, 12, 'var(--warn)', 0.4)}
        <path d={i ? `M${x + 26} 46h8` : `M${x + 26} 46h8M${x + 54} 46h8`} stroke="var(--muted)" />
        <rect x={x + 6} y={60} width={74} height={30} rx={3} fill="var(--card)" stroke="var(--border)" />
        <rect x={x + 10} y={65} width={40} height={3} fill="var(--muted)" />
        <rect x={x + 10} y={72} width={60} height={2} fill="var(--border-strong)" />
        <rect x={x + 10} y={78} width={50} height={2} fill="var(--border-strong)" />
      </g>
    ))}
  </svg>
)

const DIAGRAM_PICTURE = (
  <svg viewBox="0 0 200 104" width="100%" height="100%" aria-hidden>
    <rect x={8} y={8} width={138} height={88} rx={6} fill="var(--bg-elevated)" stroke="var(--border-strong)" />
    <rect x={16} y={20} width={56} height={68} rx={5} fill="none" stroke="var(--border)" strokeDasharray="3 2" />
    <rect x={80} y={20} width={58} height={68} rx={5} fill="none" stroke="var(--border)" strokeDasharray="3 2" />
    {box(22, 28, 44, 12, 'var(--info)')}
    {box(22, 50, 44, 12, 'var(--accent)')}
    {box(22, 70, 44, 12, 'var(--ok)')}
    {box(87, 28, 44, 12, 'var(--warn)', 0.4)}
    <rect x={87} y={56} width={44} height={14} rx={7} fill="var(--danger)" opacity={0.3} />
    <path d="M44 40v10M44 62v8M66 34h21M66 56l21 6" stroke="var(--muted)" fill="none" />
    {[8, 32, 56, 80].map(y => (
      <g key={y}>
        <rect x={152} y={y} width={40} height={y === 80 ? 16 : 20} rx={3} fill="var(--card)" stroke="var(--border)" />
        <rect x={156} y={y + 5} width={22} height={2} fill="var(--muted)" />
      </g>
    ))}
  </svg>
)

const WHITEBOARD_PICTURE = (
  <svg viewBox="0 0 200 104" width="100%" height="100%" aria-hidden>
    <rect x={10} y={10} width={84} height={84} rx={6} fill="var(--bg-elevated)" stroke="var(--border)" />
    <rect x={106} y={10} width={84} height={84} rx={6} fill="var(--bg-elevated)" stroke="var(--border)" />
    <g opacity={0.55}>
      <rect x={18} y={22} width={30} height={26} fill="var(--warn)" transform="rotate(-3 33 35)" />
      <rect x={54} y={24} width={30} height={26} fill="var(--warn)" transform="rotate(2 69 37)" />
      <rect x={20} y={56} width={30} height={26} fill="var(--ok)" transform="rotate(2 35 69)" />
      <rect x={114} y={22} width={30} height={26} fill="var(--accent)" />
      <rect x={150} y={26} width={30} height={26} fill="var(--danger)" transform="rotate(-4 165 39)" />
      <rect x={130} y={58} width={30} height={26} fill="var(--info)" transform="rotate(3 145 71)" />
    </g>
    <g opacity={0.4}>
      <rect x={58} y={60} width={22} height={18} fill="var(--warn)" transform="rotate(6 69 69)" />
      <rect x={164} y={64} width={20} height={17} fill="var(--accent)" transform="rotate(-7 174 72)" />
    </g>
  </svg>
)

const CARDS: readonly ModeCard[] = [
  {
    mode: 'thinking',
    name: 'Thinking',
    tag: 'walk-through',
    desc: 'Explains something step by step: numbered sections, each a small figure and a page of notes.',
    grows: 'Each question adds a new section.',
    starters: ['Explain how our deploy pipeline works', 'Walk me through the auth flow', 'Research GPU supply, with sources'],
    picture: THINKING_PICTURE,
  },
  {
    mode: 'diagram',
    name: 'Work',
    tag: 'living board',
    desc: "One board for a piece of work, kept up to date: a system map, a process, an event plan. Ask for changes and it's edited in place.",
    grows: 'Each question changes the same board.',
    starters: ['Map our system: web, API, auth, orders, queue', 'Draw the approval flow for expense claims', 'Plan our launch party, six weeks out'],
    picture: DIAGRAM_PICTURE,
  },
  {
    mode: 'whiteboard',
    name: 'Whiteboard',
    tag: 'scratchpad',
    desc: "Get messy ideas out of your head. Ramble in chat and they land as notes, grouped as they pile up.",
    grows: "Each message adds notes. Nothing has to be tidy.",
    starters: ["Here's everything on my mind this week", 'Jot down my half-formed ideas for the launch', 'I have a feature idea, help me get it down'],
    picture: WHITEBOARD_PICTURE,
  },
]

interface Props {
  /** The board's mode now, so a board already in a mode opens with its card picked. */
  current?: BoardMode
  onPick: (mode: BoardMode) => void
  onStart: (mode: BoardMode, prompt: string) => void
  onSkip: () => void
}

export default function BoardModePicker({ current, onPick, onStart, onSkip }: Props) {
  const [picked, setPicked] = useState<BoardMode | null>(current && current !== 'whiteboard' ? current : null)
  const card = CARDS.find(c => c.mode === picked)
  return (
    <div data-testid="board-mode-picker" role="dialog" aria-label="What kind of board is this?"
      onPointerDown={e => e.stopPropagation()} onWheel={e => e.stopPropagation()} onKeyDown={e => e.stopPropagation()}
      className="pointer-events-auto relative w-[min(760px,calc(100%-32px))] rounded-2xl border border-border bg-bg-elevated p-6 text-center text-text"
      style={{ boxShadow: FLOAT_SHADOW }}>
      <button type="button" onClick={onSkip} aria-label="Close" title="Close"
        className="absolute right-3 top-3 flex h-7 w-7 items-center justify-center rounded-lg text-muted hover:bg-bg-hover hover:text-text">
        <X size={14} />
      </button>
      <h2 className="m-0 text-[20px] font-semibold text-text-strong">What kind of board is this?</h2>
      <p className="mb-5 mt-1 text-[13px] text-muted">It sets how I draw. You can switch later from the right-click menu.</p>
      <div className="grid grid-cols-3 gap-3.5 text-left">
        {CARDS.map(c => (
          <button key={c.mode} type="button" data-testid={`board-mode-${c.mode}`} aria-pressed={picked === c.mode}
            onClick={() => { setPicked(c.mode); onPick(c.mode) }}
            className={`rounded-[14px] border-[1.5px] bg-card p-3 text-left text-text transition hover:-translate-y-0.5 ${picked === c.mode ? 'border-accent ring-[3px] ring-accent-subtle' : 'border-border hover:border-border-strong'}`}>
            <div className="mb-2.5 h-[104px] overflow-hidden rounded-[9px] border border-border bg-bg">{c.picture}</div>
            <div className="flex items-center justify-between text-[14px] font-semibold">
              <span className="flex items-center gap-1.5"><BoardModeIcon mode={c.mode} size={16} />{c.name}</span>
              <span className="rounded-full border border-border px-[7px] py-px text-[10px] font-semibold text-muted">{c.tag}</span>
            </div>
            <div className="mt-1 text-[12px] leading-[1.45] text-muted-strong">{c.desc}</div>
            <div className="mt-2 text-[11px] text-muted">{c.grows}</div>
          </button>
        ))}
      </div>
      <div className="mt-[18px] min-h-[64px]">
        {card ? (
          <>
            <div className="text-[11px] text-muted">Start with one of these, or type your own below:</div>
            <div className="mt-2 flex flex-wrap justify-center gap-2">
              {card.starters.map(p => (
                <button key={p} type="button" onClick={() => onStart(card.mode, p)}
                  className="rounded-full border border-border bg-card px-[11px] py-[5px] text-[12px] text-text hover:bg-bg-hover">
                  {p}
                </button>
              ))}
            </div>
          </>
        ) : (
          <div className="text-[11px] text-muted">
            Pick one to see ways to start, or{' '}
            <button type="button" onClick={onSkip} className="underline hover:text-text">skip it</button> and type below: the board stays a whiteboard.
          </div>
        )}
      </div>
    </div>
  )
}
