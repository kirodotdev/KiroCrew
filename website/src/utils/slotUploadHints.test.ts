import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  MAX_HELD, clearSlotUploadHints, forgetSlotUploadHint, holdSlotUploadHint, onSlotUploadHintHeld, takeSlotUploadHint,
} from './slotUploadHints'

afterEach(() => { clearSlotUploadHints() })

const file = new File(['x'], 'big.zip', { type: 'application/zip' })
const hint = (message: string) => ({ message, offer: { files: [file], target: 'a' } })

describe('held upload hints', () => {
  it('gives back the hint and its Upload anyway once', () => {
    holdSlotUploadHint('a', hint('too large'))
    expect(takeSlotUploadHint('a')).toEqual({ message: 'too large', offer: { files: [file], target: 'a' } })
    expect(takeSlotUploadHint('a')).toBeUndefined()
  })

  it('tells a listener which chat a hint was held for', () => {
    const heard = vi.fn()
    const stop = onSlotUploadHintHeld(heard)
    holdSlotUploadHint('a', hint('too large'))
    stop()
    holdSlotUploadHint('b', hint('too large'))
    expect(heard.mock.calls).toEqual([['a']])
  })

  it('drops a closed chat', () => {
    holdSlotUploadHint('a', hint('too large'))
    forgetSlotUploadHint('a')
    expect(takeSlotUploadHint('a')).toBeUndefined()
  })

  it('keeps only the newest entries, a re-held chat counting as new', () => {
    for (let i = 0; i <= MAX_HELD; i++) holdSlotUploadHint(`s${i}`, hint(`m${i}`))
    // s0 was the oldest when the table went one past the cap.
    expect(takeSlotUploadHint('s0')).toBeUndefined()
    holdSlotUploadHint('s1', hint('again'))
    holdSlotUploadHint('extra', hint('x'))
    // s1 was refreshed, so s2 is now the oldest and goes.
    expect(takeSlotUploadHint('s2')).toBeUndefined()
    expect(takeSlotUploadHint('s1')?.message).toBe('again')
    expect(takeSlotUploadHint(`s${MAX_HELD}`)?.message).toBe(`m${MAX_HELD}`)
  })
})
