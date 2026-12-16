import { describe, expect, it } from 'vitest'
import type { Notification } from '../types'
import { refusalOf } from './ScheduleDenyRules'

const note = (job: string, rule: string, command: unknown, id = 'cron_deny_refused_offer', about?: unknown): Notification => ({
  ts: `${job}-${rule}-${String(command)}`,
  title: 'Cron job was refused',
  body: '',
  deny_job: job,
  actions: [{ id: 'deny_allow_once', label: 'Allow once and rerun now', url: `/schedule?job=${job}&denyRule=${encodeURIComponent(rule)}` }],
  i18n: { id, params: { command: command as string, ...(about === undefined ? {} : { about: about as string }) } },
} as unknown as Notification)

describe('refusalOf', () => {
  it('names the command from the newest note for that job and rule', () => {
    const notes = [note('j1', 'r1', 'old'), note('j2', 'r1', 'other job'), note('j1', 'r2', 'other rule'), note('j1', 'r1', 'new')]
    expect(refusalOf(notes, 'j1', 'r1')).toEqual({ command: 'new', about: '' })
  })

  it('returns null when no offering note names it, or the stored params are not a string', () => {
    expect(refusalOf([note('j1', 'r1', 'x', 'cron_deny_refused')], 'j1', 'r1')).toBeNull()
    expect(refusalOf([note('j1', 'r1', 42)], 'j1', 'r1')).toBeNull()
    expect(refusalOf([], 'j1', 'r1')).toBeNull()
  })

  it('matches a rule whose text needs encoding in the link', () => {
    expect(refusalOf([note('j1', 'a b&c', 'cmd')], 'j1', 'a b&c')).toEqual({ command: 'cmd', about: '' })
  })

  it('carries what the rule guards against, and drops a value that is not text', () => {
    expect(refusalOf([note('j1', 'r1', 'cmd', 'cron_deny_refused_offer', 'Deletes infrastructure')], 'j1', 'r1')).toEqual({ command: 'cmd', about: 'Deletes infrastructure' })
    expect(refusalOf([note('j1', 'r1', 'cmd', 'cron_deny_refused_offer', 7)], 'j1', 'r1')).toEqual({ command: 'cmd', about: '' })
  })
})
