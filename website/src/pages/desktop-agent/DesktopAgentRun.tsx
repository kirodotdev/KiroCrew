/**
 * What the desktop agent's panel shows of a run, on the pill beside its icon.
 *
 * - `RunLabel`: while nobody attends to the panel, the icon has one quiet line beside it:
 *   what the run does ("Working in Notes"), or that it waits for the person.
 * - `RunHead`: once they do, the first row of the run's card. Live, it holds Stop, the
 *   status words and Pause or Resume. After it, the outcome's glyph and the whole reply,
 *   which scrolls in its own box, or how the run ended. The field is the card's last row.
 * Neither lists the run's steps: they are in the chat on the dashboard.
 */
import type { PointerEvent as ReactPointerEvent } from 'react'
import MarkdownRenderer from '../../components/MarkdownRenderer'
import { edgeAttrs, edgeMask } from '../../components/chat-input/CuedScrollBox'
import { useScrollEdgesY } from '../../hooks/useScrollEdges'
import type { DesktopAgentPanel } from './useDesktopAgentPanel'
import type { DesktopAgentFeed } from './desktopAgentSteps'
import type { OrbSlot } from './orbRuling'
import { PauseControl, SlotGlyph, StopButton } from './DesktopAgentSlot'
import { HideButton } from './DesktopAgentHide'
import { actAs } from './desktopAgentActs'

/** The one line beside the icon of a live run. A press on it is one on the icon. */
export function RunLabel({ words, onOpen }: { words: string; onOpen: () => void }) {
  return (
    // The icon is the button for the keyboard and a screen reader, and the status line says the words.
    <div
      aria-hidden="true"
      className="flex h-(--da-row) max-w-[min(300px,var(--da-room-w,300px))] cursor-pointer items-center px-4"
      onPointerUp={(e: ReactPointerEvent) => { if (e.button === 0) onOpen() }}
      {...actAs('open')}
      data-testid="desktop-agent-run-label"
    >
      <span className="min-w-0 truncate text-[14px] text-muted">{words}</span>
    </div>
  )
}

/** The run's reply, all of it, read from its start: a long one scrolls. The page's own
 *  region says it to a screen reader, whatever is on screen. */
function Reply({ feed, slot }: { feed: DesktopAgentFeed; slot: string }) {
  const [box, edges, , content] = useScrollEdgesY<HTMLDivElement>()
  return (
    <div ref={box} className={`max-h-45 min-w-0 flex-1 overflow-y-auto py-3 text-[14px] leading-5 text-text ${edgeMask(edges)}`} {...edgeAttrs(edges)} data-testid="desktop-agent-reply">
      <div ref={content}>
        <MarkdownRenderer content={feed.reply} streaming={feed.streaming} softBreaks slotKey={slot || undefined} />
      </div>
    </div>
  )
}

export interface RunHeadProps {
  panel: DesktopAgentPanel
  /** The run on this card is over, and its reply is the one to show. */
  answer: boolean
  /** How it ended, as a glyph. */
  glyph: OrbSlot
  /** The status words, or how the run ended. */
  words: string
  /** The status line says *words* too. */
  said: boolean
  stopping: boolean
}

export function RunHead({ panel, answer, glyph, words, said, stopping }: RunHeadProps) {
  const { live, feed, slot } = panel
  const now = <span className={`flex min-h-(--da-row) min-w-0 flex-1 items-center text-[14px] leading-5 ${live ? 'text-text' : 'py-2.5 text-text-strong'}`} aria-hidden={said || undefined} data-testid="desktop-agent-now"><span className={live ? 'truncate' : ''}>{words}</span></span>
  return (
    // Live, Pause and Hide go under Stop and the words where not all of it fits in one row.
    <div className={`flex min-h-(--da-row) shrink-0 items-start gap-x-2 pr-1.5 pl-2 ${live ? 'flex-wrap justify-end' : ''}`} data-testid="desktop-agent-run-row">
      {live
        ? <span className="flex min-w-0 flex-auto gap-2"><span className="flex h-(--da-row) shrink-0 items-center"><StopButton panel={panel} busy={stopping} /></span>{now}</span>
        : <><span className="flex h-(--da-row) shrink-0 items-center"><SlotGlyph slot={glyph} /></span>{answer ? <Reply feed={feed} slot={slot ?? ''} /> : now}</>}
      <span className="flex h-(--da-row) shrink-0 items-center gap-0.5">
        <PauseControl panel={panel} />
        <HideButton panel={panel} />
      </span>
    </div>
  )
}
