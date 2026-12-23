import { beforeEach, describe, it, expect, vi } from 'vitest'
import { allowLabel, asNamed, coversIrreversible, sessionAllowLabel } from './sessionAllow'

const pane = vi.hoisted(() => ({ relayed: false }))
vi.mock('../../lib/basePath', async (original) => ({ ...await original<typeof import('../../lib/basePath')>(), isRelayedPane: () => pane.relayed }))
beforeEach(() => { pane.relayed = false })

describe('sessionAllowLabel', () => {
  it.each([
    ['aws ec2', 'Allow for this session: all aws ec2 commands'],
    ['aws ec2\naws s3', 'Allow for this session: all aws ec2 commands and all aws s3 commands'],
    ['aws ec2\nlimit:its rule to ask', 'Allow for this session: all aws ec2 commands and its rule to ask'],
    ['1\nlimit:its rule to ask', 'Allow for this session: its rule to ask'],
    ['1', 'Allow for this session'],
  ])('names every scope of %j', (sent, label) => {
    expect(sessionAllowLabel(sent)).toBe(label)
    expect(allowLabel(sent)).toBe(label)
  })

  // Any other value covers this one call: no field, or one a stored row holds in another shape.
  it.each([undefined, null, '', 1, true, {}])('is empty for %s, and the button then says Allow once', (sent) => {
    expect(sessionAllowLabel(sent)).toBe('')
    expect(allowLabel(sent)).toBe('Allow once')
  })

  it.each([
    ['aws ec2', true], ['1\naws ec2', true], ['1\nlimit:its rule to ask', false], ['rule', false], ['', false], [undefined, false],
  ])('says whether %j covers commands that cannot be undone', (sent, risky) => {
    expect(coversIrreversible(sent)).toBe(risky)
  })

  it('decides for the session only a request whose button named what a yes covers', () => {
    const target = { origin: 'native' as const, id: 'r1', slot: 's1', mid: 'm1' }
    expect(asNamed(target, 'aws ec2')).toEqual({ ...target, scope: 'session' })
    expect(asNamed(target, undefined)).toBe(target)
  })

  it('names no session in a relayed pane, whose yes covers one call', () => {
    pane.relayed = true
    const target = { origin: 'native' as const, id: 'r1', slot: 's1', mid: 'm1' }
    expect(allowLabel('aws ec2')).toBe('Allow once')
    expect(asNamed(target, 'aws ec2')).toBe(target)
    // One call that cannot be undone is still one that cannot be undone.
    expect(coversIrreversible('aws ec2')).toBe(true)
  })

  it('shows the command as sent, never as a placeholder to fill', () => {
    expect(sessionAllowLabel('gcloud {{productName}}')).toBe('Allow for this session: all gcloud {{productName}} commands')
  })
})
