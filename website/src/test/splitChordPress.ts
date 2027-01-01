import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { expect } from 'vitest'

/** Presses the split chord once the page answers it.
 *
 *  The chord does nothing until the page has read that Split View is on, and a press
 *  before that is lost: no later wait brings the split back. The page shows its own
 *  "Enter split view" button from the same read (or the split itself, once open), so
 *  that is what the press waits for. */
export async function pressSplitChord(): Promise<void> {
  await waitFor(() => expect(
    screen.queryByLabelText('Enter split view') ?? screen.queryByLabelText('Return to split view') ?? document.querySelector('[data-split-slot]') ?? screen.queryAllByRole('button', { name: 'Split right' })[0],
  ).toBeTruthy())
  await act(async () => { fireEvent.keyDown(document, { key: 'd', ctrlKey: true }) })
}
