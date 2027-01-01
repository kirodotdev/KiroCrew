/**
 * How far up from the window's bottom the page is covered under a phone's open cards: past the chat's
 * input box, whatever its draft makes of its height, or past the line under the cards where there is none.
 */
import { chromeQueryAll } from '../../pages/chat/appChrome'

export function footHeight(line: number): number {
  let h = line
  // The chat's box, not one further up the page (a message being edited): its foot is near the window's.
  for (const el of chromeQueryAll<HTMLElement>(document, '.input-area')) {
    const r = el.getBoundingClientRect()
    if (r.height > 0 && r.bottom > window.innerHeight / 2) h = Math.max(h, window.innerHeight - r.top)
  }
  return Math.min(Math.ceil(h), window.innerHeight)
}
