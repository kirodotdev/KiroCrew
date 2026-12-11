import { describe, it, expect } from 'vitest'
import { compareRecentlyUpdated, updatedAtMs } from './updatedOrder'

const row = (displayName: string, updatedAt?: string) => ({ displayName, updatedAt })
const order = (rows: ReturnType<typeof row>[]) => [...rows].sort(compareRecentlyUpdated).map(r => r.displayName)

describe('updatedAtMs', () => {
  it('parses the catalog spelling', () => {
    expect(updatedAtMs({ updatedAt: '2026-10-27T21:33:03Z' })).toBe(Date.UTC(2026, 9, 27, 21, 33, 3))
  })
  it.each([undefined, '', 'not a date', '2026-13-45T00:00:00Z'])('treats %j as undated', v => {
    expect(updatedAtMs({ updatedAt: v })).toBeNull()
  })
  it('treats a non-string as undated', () => {
    expect(updatedAtMs({ updatedAt: 5 as unknown as string })).toBeNull()
  })
})

describe('compareRecentlyUpdated', () => {
  it('lists the newest first', () => {
    expect(order([
      row('Old', '2026-01-01T00:00:00Z'),
      row('New', '2026-11-01T00:00:00Z'),
      row('Mid', '2026-06-01T00:00:00Z'),
    ])).toEqual(['New', 'Mid', 'Old'])
  })
  it('lists undated rows last, by name', () => {
    expect(order([
      row('Zed'),
      row('Dated', '2020-01-01T00:00:00Z'),
      row('Alpha'),
    ])).toEqual(['Dated', 'Alpha', 'Zed'])
  })
  it('counts an invalid date as undated', () => {
    expect(order([
      row('Bad', 'garbage'),
      row('Good', '2020-01-01T00:00:00Z'),
    ])).toEqual(['Good', 'Bad'])
  })
  it('breaks a tie by name', () => {
    const t = '2026-05-05T05:05:05Z'
    expect(order([row('Beta', t), row('Alpha', t)])).toEqual(['Alpha', 'Beta'])
  })
})
