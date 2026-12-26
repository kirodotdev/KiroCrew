/**
 * The owner action card's yes says "once" only for an action that happens once: a yes
 * whose effect lasts (an attached host, how every new pod signs in) reads "Allow".
 */
import { describe, expect, it } from 'vitest'
import type { Card } from '../api/cards'
import { specFor } from './cardRegistry'

const card = (kind: string, facts: Record<string, unknown> = {}) =>
  ({ kind: 'owner.action', params: { kind, facts } }) as unknown as Card

describe('owner.action primary label', () => {
  const spec = specFor('owner.action')!

  it('reads "Allow" for a yes whose effect lasts', () => {
    expect(spec.primary(card('pod_sign_in.set_mode', { mode: 'api_key' }))).toBe('Allow')
    expect(spec.primary(card('pod_sign_in.set_key'))).toBe('Allow')
    expect(spec.primary(card('host.attach'))).toBe('Allow')
  })

  it('keeps "Allow once" for a one-off action', () => {
    expect(spec.primary(card('gateway.restart'))).toBe('Allow once')
    expect(spec.primary(card('host.detach'))).toBe('Allow once')
    expect(spec.primary(card('main.pull_build'))).toBe('Allow once')
  })
})
