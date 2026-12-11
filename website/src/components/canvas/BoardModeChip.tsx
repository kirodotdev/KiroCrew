/**
 * The board's mode, shown just left of the zoom: a tiny picture of what the mode
 * draws and its name. Clicking it lists the three modes to switch between.
 *
 * The pictures use the board's own pastel swatches (`SWATCH_STYLE`), so they look
 * like the things drawn on it, the same in every theme.
 *
 * POC: the copy is English only, not yet in the i18n catalog.
 */

import { ChevronDown } from 'lucide-react'
import type { ReactNode } from 'react'
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from '../ui/dropdown-menu'
import { FLOAT_SHADOW } from './canvasPaint'
import { SWATCH_STYLE, type BoardMode, type Swatch } from './canvasModel'

const fill = (s: Swatch) => SWATCH_STYLE[s].fill
const edge = (s: Swatch) => SWATCH_STYLE[s].stroke
const INK = SWATCH_STYLE.white.ink

const note = (x: number, y: number, s: Swatch, turn: number) => (
  <rect x={x} y={y} width={6.2} height={6.2} rx={1} fill={fill(s)} stroke={edge(s)} strokeWidth={0.6}
    transform={`rotate(${turn} ${x + 3.1} ${y + 3.1})`} />
)

const PICTURES: Record<BoardMode, ReactNode> = {
  whiteboard: (
    <>
      {note(1.4, 1.8, 'cream', -6)}
      {note(8.4, 2.4, 'blush', 5)}
      {note(4.6, 8.4, 'mint', 3)}
    </>
  ),
  thinking: (
    <>
      {[1.5, 8.5].map((y, i) => (
        <g key={y}>
          <rect x={1.5} y={y} width={13} height={6} rx={1.5} fill={fill('sky')} stroke={edge('sky')} strokeWidth={0.6} />
          <text x={3.2} y={y + 4.6} fontSize={4.6} fontWeight={700} fill={INK}>{i + 1}</text>
          <rect x={6.8} y={y + 2.3} width={6} height={1.4} rx={0.7} fill={INK} opacity={0.55} />
        </g>
      ))}
    </>
  ),
  diagram: (
    <>
      <rect x={1} y={1} width={14} height={14} rx={2.5} fill="none" stroke={edge('smoke')} strokeWidth={0.8} strokeDasharray="2 1.3" />
      <path d="M7 5h2M5 6.5l2 3M11 6.5l-2 3" stroke={edge('silver')} strokeWidth={0.8} fill="none" />
      <rect x={3} y={3.5} width={4} height={3} rx={0.8} fill={fill('sky')} stroke={edge('sky')} strokeWidth={0.5} />
      <rect x={9} y={3.5} width={4} height={3} rx={0.8} fill={fill('peach')} stroke={edge('peach')} strokeWidth={0.5} />
      <rect x={6} y={9.5} width={4} height={3} rx={0.8} fill={fill('mint')} stroke={edge('mint')} strokeWidth={0.5} />
    </>
  ),
}

export function BoardModeIcon({ mode, size = 14 }: { mode: BoardMode; size?: number }) {
  return <svg viewBox="0 0 16 16" width={size} height={size} aria-hidden className="shrink-0">{PICTURES[mode]}</svg>
}

const MODES: ReadonlyArray<{ mode: BoardMode; name: string; line: string }> = [
  { mode: 'whiteboard', name: 'Whiteboard', line: 'Scratchpad of loose ideas' },
  { mode: 'thinking', name: 'Thinking', line: 'Walk-through, a section per question' },
  { mode: 'diagram', name: 'Work', line: 'One living board for a piece of work' },
]

interface Props {
  mode?: BoardMode
  /** Switches the board; without it the chip only shows the mode. */
  onPick?: (mode: BoardMode) => void
}

export default function BoardModeChip({ mode = 'whiteboard', onPick }: Props) {
  const now = MODES.find(m => m.mode === mode) ?? MODES[0]
  const face = (
    <span className="flex items-center gap-1.5 px-1.5 py-1 text-[12px]">
      <BoardModeIcon mode={now.mode} />
      {now.name}
      {onPick && <ChevronDown size={12} className="text-muted" aria-hidden />}
    </span>
  )
  const shell = 'flex items-center rounded-2xl bg-bg-elevated p-1.5 text-text'
  if (!onPick) {
    return <div data-testid="canvas-board-mode" className={shell} style={{ boxShadow: FLOAT_SHADOW }}>{face}</div>
  }
  return (
    <div data-testid="canvas-board-mode" className={shell} style={{ boxShadow: FLOAT_SHADOW }}>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <button type="button" aria-label={`Board mode: ${now.name}`} title="Board mode" className="rounded-lg hover:bg-bg-hover">
            {face}
          </button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" data-canvas-ui>
          {MODES.map(m => (
            <DropdownMenuItem key={m.mode} onSelect={() => onPick(m.mode)} data-testid={`canvas-board-mode-${m.mode}`}
              className={m.mode === mode ? 'bg-accent-subtle' : undefined}>
              <BoardModeIcon mode={m.mode} />
              <span className="flex flex-col">
                <span>{m.name}{m.mode === mode ? ' ✓' : ''}</span>
                <span className="text-[11px] text-muted">{m.line}</span>
              </span>
            </DropdownMenuItem>
          ))}
        </DropdownMenuContent>
      </DropdownMenu>
    </div>
  )
}
