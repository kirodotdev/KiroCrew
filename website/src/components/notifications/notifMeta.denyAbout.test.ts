import { describe, expect, it } from 'vitest'
import type { Notification } from '../../types'
import { noteText } from './notifMeta'

const note = (id: string, params: Record<string, unknown>): Notification => ({
  ts: '1', title: 't', body: 'b', i18n: { id, params },
} as unknown as Notification)

describe('a cron refusal note', () => {
  it('says what its rule guards against when the gateway sent it', () => {
    const { body } = noteText(note('cron_deny_refused_offer', { rule: 'r1', command: 'cmd', about: 'Deletes infrastructure' }))
    expect(body).toContain('Deletes infrastructure')
    expect(body).toContain('r1')
    const floor = noteText(note('cron_deny_refused', { rule: 'r2', command: 'cmd', about: 'Wipes the disk' }))
    expect(floor.body).toContain('Wipes the disk')
  })

  it('reads as before with no description, or one that is not text', () => {
    const plain = noteText(note('cron_deny_refused_offer', { rule: 'r1', command: 'cmd' }))
    expect(plain.body).not.toContain('{{about}}')
    expect(noteText(note('cron_deny_refused_offer', { rule: 'r1', command: 'cmd', about: 7 })).body).toBe(plain.body)
  })
})
