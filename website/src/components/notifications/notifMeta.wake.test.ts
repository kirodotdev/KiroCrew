import { describe, expect, it } from 'vitest'
import type { Notification } from '../../types'
import { fmtDateTime } from '../../i18n/format'
import { noteText } from './notifMeta'

const DUE = 1_798_488_000
const note = (id: string, params: Record<string, unknown>): Notification => ({
  ts: '1', title: 't', body: 'b', i18n: { id, params },
} as unknown as Notification)

describe('a note about a wake-up nobody could take', () => {
  it('names the chat, the reminder and the time in the reader\'s zone', () => {
    const { title, body } = noteText(note('wake_waits_named', { due: DUE, text: 'Pay the rent', chat: 'Rent' }))
    expect(title).toBe('Wake-up waiting in “Rent”')
    expect(body).toBe(`“Pay the rent” was due ${fmtDateTime(DUE * 1000)}. It comes when you open the chat.`)
  })

  it('leaves out what it does not know', () => {
    expect(noteText(note('wake_waits', { due: DUE, text: 'x' })).title).toBe('Wake-up waiting in a closed chat')
    expect(noteText(note('wake_waits_named_event', { due: DUE, chat: 'Rent' })).body).toBe(`It was due ${fmtDateTime(DUE * 1000)}. It comes when you open the chat.`)
  })

  it('promises nothing for a deleted chat', () => {
    const { title, body } = noteText(note('wake_chat_deleted', { due: DUE, text: 'Pay the rent' }))
    expect(title).toBe('Wake-up of a deleted chat')
    expect(body).toContain('cannot come')
  })

  it('says that the Bot is deleted, not its chat', () => {
    const { title, body } = noteText(note('wake_bot_deleted', { due: DUE, text: 'Pay the rent' }))
    expect(title).toBe('Wake-up of a deleted Bot')
    expect(body).toBe(`“Pay the rent” was due ${fmtDateTime(DUE * 1000)}. Its Bot is deleted, so it cannot come.`)
  })
})
