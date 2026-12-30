import { type RefObject, useEffect, useRef, useState } from 'react'

import type { ChatSection } from '../../hooks/useChatNavigation'
import { i18nT } from '../../i18n/t'
import { isTranscriptRow } from './usePinnedPrompt'
import { readingPosition, registerTurnStepper, turnStepTarget, type MountedRow } from './turnStep'

export interface UseTurnStepperOptions {
  /** True while the single-chat transcript is on screen and is the session the keyboard acts on. */
  active: boolean
  /** The transcript's turns in order — the same list the turn minimap draws. */
  turns: readonly ChatSection[]
  /** True when `turns` is in the top-down screen order (newest block first), so the announced position is the turn's chronological rank and still counts from the oldest turn. */
  newestFirst?: boolean
  /** True while older history is not loaded yet, so positions count loaded turns only. */
  windowed: boolean
  /** The transcript scroll container. Rows inside it carry `data-display-index`. */
  scrollerRef: RefObject<HTMLElement | null>
  /** Distance below the scroller's top edge at which a jump lands a row (usePinnedPrompt's `pinnedJumpChrome`). */
  landingInset: () => number
  /** The pinned-prompt jump: glide the transcript to a turn's prompt. */
  jump: (displayIdx: number) => void
  /** The jump owner's step flash (`useJumpMark`'s `markStep`): the landed prompt's row flashes the ring a pinned-message jump draws. */
  flash?: (ts: string) => void
}

/**
 * The 1-based number a turn list shows for each turn, by its index in screen
 * order. The oldest turn is turn 1 in both layouts. A chronological list
 * numbers by position. The top-down screen order (`newestFirst`) is not one run
 * by age in either direction: blocks go newest first, and a steer or parked
 * send follows its prompt inside its block. So each turn there takes its rank
 * by message index. Single-sourced here for the stepper's announcement and
 * every number the turn minimap shows.
 */
export function turnNumbers(turns: readonly ChatSection[], newestFirst = false): number[] {
  const numbers = turns.map((_, index) => index + 1)
  if (!newestFirst) return numbers
  const byAge = turns.map((_, index) => index).sort((a, b) => turns[a].msgIdx - turns[b].msgIdx)
  byAge.forEach((index, rank) => { numbers[index] = rank + 1 })
  return numbers
}

function mountedRows(scroller: HTMLElement): MountedRow[] {
  const rows: MountedRow[] = []
  for (const node of scroller.querySelectorAll('[data-display-index]')) {
    if (!isTranscriptRow(node, scroller)) continue
    const idx = parseInt(node.getAttribute('data-display-index') || '', 10)
    if (Number.isFinite(idx)) rows.push({ idx, top: node.getBoundingClientRect().top })
  }
  return rows
}

/**
 * Alt+↑ / Alt+↓ for the chat page's transcript: register the stepper the global
 * shortcut handler calls (see turnStep), and return the sentence a polite live
 * region should speak for the turn a step landed on.
 *
 * A step is the pinned-prompt jump aimed at the previous or next turn, so it
 * lands where clicking the banner lands. Where it starts from:
 *
 * - The turn the last step landed on, for as long as nothing else happens. The
 *   screen alone cannot say which turn that is: a jump near the end of the
 *   transcript stops at the bottom with several prompts below the reading line,
 *   a prompt sent straight after another lands on the head of that pair, and a
 *   key held down fires again before the glide arrives. Any pointer, wheel or
 *   touch input, or any other key, forgets it.
 * - Otherwise the reading line: the first row at or below the line a jump lands
 *   rows on. Inside a long reply, Alt+↑ therefore goes to that reply's prompt
 *   first, as the banner does.
 *
 * The landed prompt flashes the transcript's jump highlight, so a sighted reader
 * sees where the step went even when the transcript could not scroll (the last
 * prompts of a chat all fit on screen). The jump owner (`useJumpMark`) holds that
 * flash and its expiry, so a step replaces an earlier jump's mark instead of
 * sitting beside it.
 *
 * The keystroke is claimed whenever the transcript has turns, including a step
 * past either end that has nowhere to go, so a Mac browser does not scroll a
 * page for it instead.
 */
export function useTurnStepper({ active, turns, newestFirst = false, windowed, scrollerRef, landingInset, jump, flash }: UseTurnStepperOptions): string {
  const [announcement, setAnnouncement] = useState('')
  // Read at keypress: registering once per activation keeps the stepper off the
  // per-token rebuild of `turns` while a reply streams.
  const latest = useRef({ turns, newestFirst, windowed, landingInset, jump, flash })
  latest.current = { turns, newestFirst, windowed, landingInset, jump, flash }
  // `ChatSection.id` of the turn the last step landed on. By id, not display
  // index, so older history loading in above it does not move the reference.
  const landedRef = useRef<string | null>(null)

  useEffect(() => {
    if (!active) return
    const forget = () => { landedRef.current = null }
    const onKeyDown = (e: KeyboardEvent) => {
      // A modifier on its own (location left/right) starts the next chord rather
      // than ending the run of steps, and the step chord itself continues it.
      if (e.location === 1 || e.location === 2) return
      if (e.altKey && (e.code === 'ArrowUp' || e.code === 'ArrowDown')) return
      forget()
    }
    const passiveCapture = { capture: true, passive: true } as const
    document.addEventListener('keydown', onKeyDown, true)
    document.addEventListener('pointerdown', forget, true)
    document.addEventListener('wheel', forget, passiveCapture)
    document.addEventListener('touchstart', forget, passiveCapture)
    const unregister = registerTurnStepper((dir) => {
      const { turns: list, newestFirst: reversed, windowed: partial, landingInset: inset, jump: go, flash: highlight } = latest.current
      const scroller = scrollerRef.current
      if (!scroller || list.length === 0) return false
      const stops = list.map(turn => turn.displayIdx)
      const landed = landedRef.current === null ? -1 : list.findIndex(turn => turn.id === landedRef.current)
      let at: number
      let onStop: boolean
      if (landed >= 0) {
        at = list[landed].displayIdx
        onStop = true
      } else {
        const position = readingPosition(mountedRows(scroller), scroller.getBoundingClientRect().top + inset())
        if (!position) return true
        at = position.at
        onStop = position.onLine
      }
      const target = turnStepTarget(stops, at, onStop, dir)
      if (target < 0) return true
      const n = stops.indexOf(target)
      const turn = list[n]
      landedRef.current = turn.id
      go(turn.displayIdx)
      if (highlight && turn.ts) highlight(turn.ts)
      setAnnouncement(i18nT('pages.chatPage.turn_minimap_active', {
        position: i18nT(partial ? 'pages.chatPage.turn_minimap_meta_position_windowed' : 'pages.chatPage.turn_minimap_meta_position', { n: turnNumbers(list, reversed)[n], count: list.length }),
        prompt: turn.label,
      }))
      return true
    })
    return () => {
      unregister()
      document.removeEventListener('keydown', onKeyDown, true)
      document.removeEventListener('pointerdown', forget, true)
      document.removeEventListener('wheel', forget, passiveCapture)
      document.removeEventListener('touchstart', forget, passiveCapture)
      forget()
      setAnnouncement('')
    }
  }, [active, scrollerRef])

  return announcement
}
