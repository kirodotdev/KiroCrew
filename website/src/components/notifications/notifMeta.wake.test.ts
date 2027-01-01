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
    expect(title).toBe('Open “Rent” to continue')
    expect(body).toBe(`“Pay the rent” was due ${fmtDateTime(DUE * 1000)}. The agent will start on it when you open the chat.`)
  })

  it('leaves out what it does not know', () => {
    expect(noteText(note('wake_waits', { due: DUE, text: 'x' })).title).toBe('Open the chat to continue')
    expect(noteText(note('wake_waits_named_event', { due: DUE, chat: 'Rent' })).body).toBe(`This chat was due to continue ${fmtDateTime(DUE * 1000)}. The agent will start when you open it.`)
  })

  it('promises nothing for a deleted chat', () => {
    const { title, body } = noteText(note('wake_chat_deleted', { due: DUE, text: 'Pay the rent' }))
    expect(title).toBe('Canceled because its chat was deleted')
    expect(body).toBe(`“Pay the rent” was due ${fmtDateTime(DUE * 1000)}. If you still need this, ask in another chat.`)
  })

  it('says that the Bot is deleted, not its chat', () => {
    const { title, body } = noteText(note('wake_bot_deleted', { due: DUE, text: 'Pay the rent' }))
    expect(title).toBe('Canceled because its bot was deleted')
    expect(body).toBe(`“Pay the rent” was due ${fmtDateTime(DUE * 1000)}. If you still need this, ask another bot.`)
  })
})
