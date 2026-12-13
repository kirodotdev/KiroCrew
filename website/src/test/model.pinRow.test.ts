import { describe, it, expect } from 'vitest'
import { displayModel, modelChipMarker, pinIsWithheld } from '../lib/model'

/** `pin_row` names the list row a chat's own pick is another spelling of (the backend's
 *  fold). With it, a pick stored as `kiro::claude-opus-4.6` reads exactly as the same
 *  pick spelled `claude-opus-4.6`; with no answer, nothing changes. */
const ROW = 'claude-opus-4.6'
const OTHER = 'kiro::' + ROW
const L = (...ids: string[]) => ids.map(name => ({ name }))
const LISTS: [string, { name: string }[]][] = [
  ['has the row', L(ROW, 'claude-sonnet-4.6', 'auto')],
  ['lacks it', L('claude-sonnet-4.6', 'auto')],
  ['empty', []],
]
const CASES = [true, false, null].flatMap(withheld =>
  [true, false].flatMap(degraded => LISTS.map(([name, list]) => [`withheld=${withheld} degraded=${degraded} list ${name}`, withheld, degraded, list] as const)))

const reads = (pick: string, list: { name: string }[], degraded: boolean, withheld: boolean | null, pinRow: string) => {
  const shown = displayModel(pick, list, degraded, withheld, 'claude-sonnet-4.6', pinRow)
  const pinOnly = displayModel(pick, list, degraded, withheld, '', pinRow)
  return [shown, pinOnly, pinIsWithheld(pick, pinOnly), modelChipMarker(pick, shown, pinOnly, 'claude-sonnet-4.6', false, '')]
}

describe('a pick in another spelling with its pin_row', () => {
  it.each(CASES)('%s', (_name, withheld, degraded, list) => {
    const asRow = reads(ROW, list, degraded, withheld, '')
    const other = reads(OTHER, list, degraded, withheld, ROW)
    if (list.some(m => m.name === ROW)) expect(other).toEqual(asRow)
    else expect(other).toEqual(reads(OTHER, list, degraded, withheld, ''))
  })

  it('names the row where it was auto before (the reported case)', () => {
    expect(displayModel(OTHER, L(ROW, 'auto'))).toBe('auto')
    expect(displayModel(OTHER, L(ROW, 'auto'), false, null, '', ROW)).toBe(ROW)
  })
})
