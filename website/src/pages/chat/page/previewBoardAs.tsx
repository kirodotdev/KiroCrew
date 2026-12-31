/**
 * Preview-only: which container type the Sessions board is drawn as.
 *
 * Inert unless the preview panel sets `<html data-pv-board-as="work|page|board">`;
 * the shipped app never sets it, so `mode` is null and nothing changes. Board view
 * itself is still the sidebar's own (tag columns on); every rule in
 * ../../../styles/preview-board-as.css also requires the column strip to be on screen.
 *
 *  - work:  the board replaces the chat as the one white box; opening a card shows
 *           that chat in its place, with "Board" to go back.
 *  - page:  the board is a flat page right of the rail; each column is a white card.
 *  - board: a new type. Flat canvas; each column is its own list container; opening
 *           a card docks the chat beside the board (the board keeps scrolling).
 */
import { useCallback, useEffect, useState } from 'react'
import { ArrowLeft, X } from 'lucide-react'
import '../../../styles/preview-board-as.css'

export type BoardAs = 'work' | 'page' | 'board'
export type BoardView = 'board' | 'chat' | 'split'

function read(): BoardAs | null {
  const v = document.documentElement.dataset.pvBoardAs
  return v === 'work' || v === 'page' || v === 'board' ? v : null
}

export function usePreviewBoardAs() {
  const [mode, setMode] = useState<BoardAs | null>(read)
  const [chatOpen, setChatOpen] = useState(false)
  useEffect(() => {
    const on = () => { setMode(read()); setChatOpen(false) }
    window.addEventListener('pv:options', on)
    return () => window.removeEventListener('pv:options', on)
  }, [])
  const view: BoardView | undefined = mode ? (chatOpen ? (mode === 'board' ? 'split' : 'chat') : 'board') : undefined
  const open = useCallback(() => setChatOpen(true), [])
  const back = useCallback(() => setChatOpen(false), [])
  return { mode, view, open, back }
}

/** The way back from an opened card: a slim row on top of the chat box. Shown by CSS only while the board is on. */
export function BoardBackBar({ view, onBack }: { view: BoardView | undefined; onBack: () => void }) {
  if (view !== 'chat' && view !== 'split') return null
  return (
    <div data-pv-board-back="" className="shrink-0 flex items-center gap-2 px-3 h-9 border-b border-border text-[12px] text-muted">
      {view === 'chat' ? (
        <button type="button" onClick={onBack} className="inline-flex items-center gap-1.5 bg-transparent border-none cursor-pointer text-muted hover:text-text p-1 rounded-md hover:bg-bg-hover">
          <ArrowLeft size={14} aria-hidden="true" /><span>Board</span>
        </button>
      ) : (
        <>
          <span className="flex-1">Opened from the board</span>
          <button type="button" onClick={onBack} aria-label="Close and widen the board" className="inline-flex items-center bg-transparent border-none cursor-pointer text-muted hover:text-text p-1 rounded-md hover:bg-bg-hover">
            <X size={14} aria-hidden="true" />
          </button>
        </>
      )}
    </div>
  )
}
