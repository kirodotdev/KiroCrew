import { expect, it } from 'vitest'
import { mergeTreeMatches } from '../lib/treeSearchMatches'

it('lists a file once when git and the walk spell its name in different Unicode forms', () => {
  const composed = 'docs/\u00dcbersicht.md'
  const stored = composed.normalize('NFD')
  const rows = (server: string[], tree: string[], typed = '\u00fcbersicht') =>
    mergeTreeMatches(server.map(path => ({ path, name: path.split('/').pop()! })), '/p', { root: '/p', paths: tree }, typed, 9).map(row => row.path)
  expect(rows([`/p/${stored}`], [composed])).toEqual([`/p/${stored}`])
  // A file that only the tree has is found by either form too.
  expect(rows([], [stored])).toEqual([`/p/${stored}`])
  expect(rows([], [composed], 'u\u0308bersicht')).toEqual([`/p/${composed}`])
  // Two rows of the tree itself are two files, as Linux can hold both.
  expect(rows([], [composed, stored])).toEqual([`/p/${composed}`, `/p/${stored}`])
  // J and a caron have a single character in lower case only.
  expect(rows([], ['J\u030cournal.md'], 'j\u030cournal')).toEqual(['/p/J\u030cournal.md'])
})
