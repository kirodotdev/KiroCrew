import { describe, it, expect } from 'vitest'
import { chatColumnWidth, scaleContentWidth } from './contentWidth'

const TABLE = {
  compact: { messages: '800px', input: '816px' },
  comfortable: { messages: '84%', input: '85%' },
  full: { messages: '92%', input: '93%' },
}

describe('chatColumnWidth', () => {
  it.each(Object.keys(TABLE) as (keyof typeof TABLE)[])('fills the pane in the phone layout whatever the choice (%s)', (choice) => {
    expect(chatColumnWidth(TABLE[choice], choice, 20, true)).toEqual({ messages: '100%', input: '100%' })
  })

  it.each(Object.keys(TABLE) as (keyof typeof TABLE)[])('is the scaled Content Width choice off the phone layout (%s)', (choice) => {
    expect(chatColumnWidth(TABLE[choice], choice, 20, false)).toEqual(scaleContentWidth(TABLE[choice], choice, 20))
  })
})
