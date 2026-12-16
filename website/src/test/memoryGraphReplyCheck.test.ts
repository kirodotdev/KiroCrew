/**
 * Every reply of the graph's routes is checked by one function (`checkReply`),
 * which answers whether its rows are of the drawn picture's build and which other
 * build a page named, for the one place that marks Refresh due. A consumer that
 * compares a reply's layout itself is how a gap opens at one site and not another,
 * so this guard is pinned at the source level: outside `graphPicture.ts` and
 * `nodeCache.ts`, the overview pages compare builds only at the sites below, each
 * between two pictures (the one drawn and the one held now), never a reply.
 */
import { describe, expect, it } from 'vitest'

const SOURCES = import.meta.glob<string>('../pages/overview/**/*.{ts,tsx}', { query: '?raw', import: 'default', eager: true })
const HOME = new Set(['../pages/overview/memoryGraph/graphPicture.ts', '../pages/overview/memoryGraph/nodeCache.ts'])
const PICTURE_COMPARES: Record<string, string[]> = {
  '../pages/overview/MemoryGraphTab.tsx': [
    'sameBuild(drawnLayoutRef.current, layoutRef.current)',
    'sameBuild(was, overview?.layout)',
    'sameBuild(layoutRef.current, drawnLayout)',
  ],
  '../pages/overview/memoryGraph/useGraphPicture.ts': ['layoutBuild(old.picture.layout)', 'layoutBuild(picture.layout)'],
  '../pages/overview/memoryGraph/useNewPicture.ts': ['sameBuild(was.picture.layout, picture.layout)'],
}

describe('the one check every graph reply passes through', () => {
  it('reads the overview pages it guards', () => {
    for (const path of [...HOME, ...Object.keys(PICTURE_COMPARES)]) expect(SOURCES[path], path).toBeTruthy()
  })

  it('leaves no build comparison outside the check but those between two pictures', () => {
    const found: Record<string, string[]> = {}
    for (const [path, src] of Object.entries(SOURCES)) {
      if (HOME.has(path)) continue
      const calls = src.match(/\b(?:sameBuild|layoutBuild)\([^)]*\)/g)
      if (calls) found[path] = calls
    }
    expect(found).toEqual(PICTURE_COMPARES)
  })
})
