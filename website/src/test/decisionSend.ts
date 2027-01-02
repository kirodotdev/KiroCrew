import { act, within } from '@testing-library/react'
import { RowMotion } from '../decisionCards/tray/rowMotion'

/** The row of the tray on the page: the last one a card opened in. */
const row: RowMotion[] = []
const go = RowMotion.prototype.go
RowMotion.prototype.go = function (...a) { row[0] = this; return go.apply(this, a) }

/** Waits, on the browser's own frames, until no card of the tray moves: an answer counts only on a card that stands. */
export async function rowStands(): Promise<void> {
  const moves = () => document.querySelector('[data-testid=decision-icon-flight]') !== null || !!row[0]?.busy
  // By the clock, not by a number of frames: jsdom's can come faster than a screen's.
  const until = performance.now() + 3000
  while (moves() && performance.now() < until) await act(() => new Promise<void>(r => { requestAnimationFrame(() => r()) }))
  if (moves()) throw new Error('the row of cards still moves')
}

/** Send on the open decision card *face*, found by its words: the picked answer's name, or "Send" while none is picked. A card with nothing to pick has its answer on the button itself. */
export function sendIn(face: HTMLElement): HTMLElement {
  const own = face.querySelector<HTMLElement>('[data-decision-send]')
  if (own && within(face).queryAllByRole('radio').length === 0) return own
  const picked = within(face).queryByRole('radio', { checked: true })
  const name = picked ? within(picked).getByTestId('decision-answer-name').textContent! : 'Send'
  return within(face).getByRole('button', { name })
}
