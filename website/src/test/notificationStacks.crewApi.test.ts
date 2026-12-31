/**
 * Every Crew API note stacks under its sender (`group_key` `crew-api:<grant id>`
 * or `crew-api:owner`), so an expanded stack's header must name the app the
 * owner consented to, not the raw grant id in `source`.
 */
import { describe, it, expect } from 'vitest'
import { stackLabelOf } from '../components/notifications/notificationStacks'
import type { Notification } from '../types'

const note = (over: Partial<Notification> = {}): Notification => ({
  kind: 'crew_api',
  ts: '2026-12-15T10:00:00Z',
  channel: 'system.crew_api',
  source: 'crew-api:grt_abc',
  title: 'Build done',
  body: 'All green',
  ...over,
})

describe('stackLabelOf on a Crew API note', () => {
  it('labels an app note with the app name', () => {
    expect(stackLabelOf(note({ crew_api_app: 'Notely' }))).toBe('Notely')
  })

  it("labels the owner's own note with the channel name", () => {
    expect(stackLabelOf(note({ source: 'crew-api:owner' }))).toBe('Apps through the Crew API')
  })

  it('keeps the source label on another channel that only claims an app in meta', () => {
    expect(stackLabelOf(note({ channel: 'notely.builds', source: 'app:x', crew_api_app: 'Kiro Crew' }))).toBe('app:x')
  })

  it('keeps the kind label on a system note', () => {
    expect(stackLabelOf(note({ kind: 'cron', channel: 'system.cron', source: 'system' }))).toBe('Cron Job')
  })
})
