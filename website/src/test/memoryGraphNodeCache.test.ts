import { describe, expect, it } from 'vitest'
import type { GraphNodeRow } from '../api/client/memory'
import { GRID, NodeCache, gridStep, sameBuild, tilesFor } from '../pages/overview/memoryGraph/nodeCache'

const rows = (prefix: string, n: number, from = 0): GraphNodeRow[] =>
  Array.from({ length: n }, (_, i) => ({ id: `${prefix}${from + i}`, kind: 'fact', x: i, y: 0, cluster: 0, weight: 1, label: '', ref: '', record: { kind: 'fact', id: `${prefix}${from + i}` } }) as unknown as GraphNodeRow)

describe('the memory graph node cache', () => {
  it('cuts the layout into a fixed grid and lists the tiles a box covers', () => {
    expect(gridStep([0, 0, 400, 100])).toBe(400 / GRID)
    expect(gridStep([5, 5, 5, 5])).toBeGreaterThan(0)
    expect(tilesFor([0, 0, 150, 50], 100).map(t => t.key)).toEqual(['100:0:0', '100:1:0'])
    expect(tilesFor([-10, -10, 10, 10], 100).map(t => t.box)).toEqual([[-100, -100, 0, 0], [-100, 0, 0, 100], [0, -100, 100, 0], [0, 0, 100, 100]])
  })

  it('reads a tile once, and keeps every tile of a store of 92,060 rows', () => {
    const cache = new NodeCache()
    cache.add('a', rows('n', 3))
    const version = cache.version
    // A tile already held is not read again.
    cache.add('a', rows('other', 5))
    expect(cache.version).toBe(version)
    expect(cache.size).toBe(3)
    // Tile b shares n2 with tile a; sixteen tiles of a large store all stay.
    cache.add('b', [...rows('n', 1, 2), ...rows('b', 5752)])
    for (let i = 0; i < 14; i++) cache.add(`t${i}`, rows(`t${i}-`, 6022))
    expect(cache.size).toBe(3 + 5752 + 14 * 6022)
    expect(cache.has('a') && cache.has('b') && cache.has('t0')).toBe(true)
    cache.clear()
    expect(cache.size).toBe(0)
    expect(cache.has('b')).toBe(false)
  })
})

describe('the memory graph node cache across a store change', () => {
  it('keeps stale tiles drawn, re-reads them, and replaces each tile whole when its read lands', () => {
    const cache = new NodeCache()
    cache.add('a', rows('n', 3))
    cache.add('b', rows('b', 2))
    cache.markStale()
    expect(cache.has('a') && cache.has('b')).toBe(true)
    expect(cache.fresh('a') || cache.fresh('b')).toBe(false)
    expect(cache.size).toBe(5)
    // Tile a comes back without n2 and with n3 (placed). n2 may have moved to tile b,
    // still to be read again: it stays drawn at its last place until b lands.
    cache.add('a', [...rows('n', 2), ...rows('n', 1, 3)])
    expect(cache.fresh('a')).toBe(true)
    expect(cache.get('n2')?.id).toBe('n2')
    expect(cache.get('n3')?.id).toBe('n3')
    // Tile b comes back without it too: no tile holds n2, so it is gone once the
    // tiles the view needs are all read again.
    cache.add('b', rows('b', 2))
    expect(cache.retain(new Set(['a', 'b']))).toBe(true)
    expect(cache.get('n2')).toBeUndefined()
    expect(cache.size).toBe(5)
    // A fresh tile is not replaced by a second read.
    cache.add('a', rows('other', 1))
    expect(cache.get('other0')).toBeUndefined()
  })

  it('keeps a row that moved to a tile never read yet drawn until that tile is read', () => {
    const cache = new NodeCache()
    // Tile b's first read failed: it is not cached, so nothing marks it stale.
    cache.add('a', rows('n', 2))
    cache.markStale()
    // Tile a comes back without n1 (it moved into b): every cached tile is fresh now.
    cache.add('a', rows('n', 1))
    expect(cache.get('n1')?.id).toBe('n1')
    // The view needs b too, which no read has brought: n1 stays.
    expect(cache.retain(new Set(['a', 'b']))).toBe(false)
    expect(cache.get('n1')?.id).toBe('n1')
    const moved = { ...rows('n', 1, 1)[0], x: 99 }
    cache.add('b', [moved])
    cache.retain(new Set(['a', 'b']))
    expect(cache.get('n1')?.x).toBe(99)
  })

  it('leaves a tile stale when its read started before the store changed', () => {
    const cache = new NodeCache()
    const startedAt = cache.epoch
    cache.markStale()
    cache.add('a', rows('n', 1), startedAt)
    expect(cache.has('a')).toBe(true)
    expect(cache.fresh('a')).toBe(false)
    cache.add('a', rows('n', 1))
    expect(cache.fresh('a')).toBe(true)
  })

  it('keeps a newer read of a row that moved tiles when an older read of its old tile lands after it', () => {
    const cache = new NodeCache()
    cache.add('a', rows('n', 2))
    const startedAt = cache.epoch
    cache.markStale()
    // The read of the new tile started after the store change and lands first.
    const moved = { ...rows('n', 1, 1)[0], x: 99 }
    cache.add('b', [moved])
    // A read of the old tile that started before the change lands later, still with n1.
    cache.add('a', rows('n', 2), startedAt)
    expect(cache.get('n1')?.x).toBe(99)
    // That old read keeps its tile stale, so the tile is read again.
    expect(cache.fresh('a')).toBe(false)
  })

  it('keeps a row that moved tiles drawn when its old tile is read again before its new one', () => {
    const cache = new NodeCache()
    cache.add('a', rows('n', 2))
    cache.add('b', rows('b', 1))
    cache.markStale()
    const moved = { ...rows('n', 1, 1)[0], x: 99 }
    // The old tile lands first, without n1; it is still drawn, at its old place.
    cache.add('a', rows('n', 1))
    expect(cache.get('n1')?.x).toBe(1)
    // Its new tile lands: n1 is drawn there.
    cache.add('b', [...rows('b', 1), moved])
    expect(cache.get('n1')?.x).toBe(99)
    expect(cache.size).toBe(3)
  })

  it('takes a forgotten memory out of every tile at once, and out of a read that started before the forget', () => {
    const cache = new NodeCache()
    cache.add('a', rows('n', 3))
    cache.add('b', rows('n', 2))
    const startedAt = cache.epoch
    cache.forget('n1')
    expect(cache.get('n1')).toBeUndefined()
    expect(cache.all().map(r => r.id).sort()).toEqual(['n0', 'n2'])
    // A read that was in flight during the forget still carries the row.
    cache.markStale()
    cache.add('a', rows('n', 3), startedAt)
    expect(cache.get('n1')).toBeUndefined()
    // A read that started after the next store change is the server's answer.
    cache.add('b', rows('n', 2))
    expect(cache.get('n1')?.id).toBe('n1')
  })

  it('takes many forgotten memories out of every tile in one pass', () => {
    const cache = new NodeCache()
    cache.add('a', rows('n', 4))
    cache.add('b', rows('n', 3))
    const before = cache.version
    cache.forgetAll(['n0', 'n2', 'gone'])
    expect(cache.all().map(r => r.id).sort()).toEqual(['n1', 'n3'])
    expect(cache.version).toBe(before + 1)
    // Each one stays out of a read that started before the forget.
    cache.add('c', rows('n', 3), cache.epoch - 1)
    expect(cache.all().map(r => r.id).sort()).toEqual(['n1', 'n3'])
  })

  it('keeps every tile until the needed ones are all read again, then drops the rest and the rows only they held', () => {
    const cache = new NodeCache()
    cache.add('fact|whole', rows('n', 1))
    cache.add('all|whole', rows('n', 3))
    cache.markStale()
    // Not yet: the needed tile is still stale.
    expect(cache.retain(new Set(['all|whole']))).toBe(false)
    expect(cache.size).toBe(3)
    // Read again without n2: n2 is kept while a stale tile is left, then goes with it.
    cache.add('all|whole', rows('n', 2))
    expect(cache.get('n2')?.id).toBe('n2')
    expect(cache.retain(new Set(['all|whole']))).toBe(true)
    expect(cache.has('fact|whole')).toBe(false)
    expect(cache.all().map(r => r.id).sort()).toEqual(['n0', 'n1'])
    expect(cache.tileCount).toBe(1)
  })

  it('keeps a tile of another filter that was read since the last store change', () => {
    const cache = new NodeCache()
    cache.add('all|whole', rows('n', 3))
    cache.add('fact|whole', rows('n', 1))
    // No store change between the two reads: going back to All reads nothing.
    expect(cache.retain(new Set(['fact|whole']))).toBe(false)
    expect(cache.fresh('all|whole')).toBe(true)
    expect(cache.tileCount).toBe(2)
  })

  it('names one build for every placement of it', () => {
    expect(sameBuild('1796284740.9979916.5', '1796284740.9979916.31')).toBe(true)
    expect(sameBuild('1796284740.9979916.5', '1796290000.12.5')).toBe(false)
    expect(sameBuild('1796284740.9979916.5', 'changed')).toBe(false)
    expect(sameBuild('L1', 'L2')).toBe(false)
    expect(sameBuild(undefined, undefined)).toBe(true)
    expect(sameBuild('L1', undefined)).toBe(false)
  })
})
