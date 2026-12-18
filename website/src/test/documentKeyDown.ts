import { act } from '@testing-library/react'

/**
 * A keydown dispatched on `document` inside act(), returned so the test can read
 * `defaultPrevented`. A document-level shortcut handler sets state while it runs, so
 * a bare `document.dispatchEvent` lands that update outside act(). `claimed` marks
 * the event handled before dispatch, as a capture handler that owns the chord would.
 */
export function documentKeyDown(init: KeyboardEventInit, { claimed = false } = {}): KeyboardEvent {
  const evt = new KeyboardEvent('keydown', { cancelable: true, bubbles: true, ...init })
  if (claimed) evt.preventDefault()
  act(() => { document.dispatchEvent(evt) })
  return evt
}
