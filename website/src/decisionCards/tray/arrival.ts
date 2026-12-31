/**
 * What a new card asks before it opens by itself (`DecisionTray`): whether it did so already in this
 * browser, and whether a phone's keyboard or a finger is still on its way off the page.
 */
import type { DecisionCard } from '../../api/decisionCards'

/** One coming of a card: a card asked again comes again. */
export const comingOf = (c: DecisionCard) => `${c.card_id}:${c.created_at ?? ''}`

export const TRAY_OPENED_KEY = 'kirocrew.decisionTray.opened.v1'
/** As many as are remembered: far more than wait at once. */
const REMEMBERED = 200

function openedList(): string[] {
  try {
    const v: unknown = JSON.parse(localStorage.getItem(TRAY_OPENED_KEY) ?? '[]')
    return Array.isArray(v) ? v.filter((k): k is string => typeof k === 'string') : []
  } catch { return [] }
}

/** Those of *keys* no tab of this browser has shown its owner yet. */
export function notOpenedYet(keys: Iterable<string>): Set<string> {
  const was = new Set(openedList())
  return new Set([...keys].filter(k => !was.has(k)))
}

/**
 * The owner has these before them in this tab: no other tab opens for them later.
 * shortcut: two windows side by side that hear of a card in the same moment may both open, until one of them can hold the card for both.
 */
export function noteOpened(keys: Iterable<string>): void {
  const more = [...notOpenedYet(keys)]
  if (!more.length) return
  try { localStorage.setItem(TRAY_OPENED_KEY, JSON.stringify([...openedList(), ...more].slice(-REMEMBERED))) } catch { /* kept nowhere: each tab goes by itself */ }
}

/** A phone's page is still once nothing moved it for this long: its keyboard has gone, and a tap meant for the page has landed. */
export const PAGE_STILL_MS = 500

/** Whether a phone's page is still: no finger on it, and neither one nor the keyboard moved a moment ago. */
export class PageStill {
  private moved = -Infinity
  private finger = false
  private heard: AbortController | null = null

  start(): void {
    this.stop()
    const signal = (this.heard = new AbortController()).signal, how = { capture: true, passive: true, signal }
    const move = () => { this.moved = performance.now() }
    const touch = (e: TouchEvent) => {
      this.finger = e.touches.length > 0
      move()
      // A row that leaves the page under the finger is told of its lift alone, not the page.
      if (e.type === 'touchstart') for (const type of ['touchend', 'touchcancel'] as const) e.target?.addEventListener(type, touch as EventListener, how)
    }
    for (const type of ['touchstart', 'touchend', 'touchcancel'] as const) document.addEventListener(type, touch, how)
    // The keyboard is told of late: from the cursor leaving a field it may still be there.
    document.addEventListener('focusout', move, how)
    window.addEventListener('resize', move, { signal })
    window.visualViewport?.addEventListener('resize', move, { signal })
  }

  stop(): void {
    this.heard?.abort()
    this.heard = null
    this.finger = false
  }

  get now(): boolean { return !this.finger && performance.now() - this.moved >= PAGE_STILL_MS }
}
