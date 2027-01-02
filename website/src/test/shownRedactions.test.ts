import { describe, expect, it } from 'vitest'
import { parseGrill } from '../app-sdk/protocol/grillMarker'
import { extractSteeringAcks } from '../app-sdk/protocol/steering'
import { shownRedactions } from '../utils/shownRedactions'

const TAG = '[REDACTED: credential]'
const ENCODED = '[REDACTED: encoded credential]'
const record = (ordinal: number) => ({ ordinal, reveal_id: `value ${ordinal}` })
const note = (text: string) => `[STEERING steer-1a: ${text}]`
const read = (text: string) => extractSteeringAcks(text, { hidePartial: true }).cleaned

/** Which stored value each tag of the shown text stands for. */
function values(content: string, records: unknown) {
  const drawn = shownRedactions(content, records, read) as ReturnType<typeof record>[]
  return Array.from({ length: read(content).split('[REDACTED: ').length - 1 }, (_, i) =>
    drawn.find(r => r.ordinal === i)?.reveal_id)
}

describe('shownRedactions', () => {
  it.each([
    ['one in the note', `${note(TAG)} ${TAG}`, ['value 1']],
    ['two in the note', `${TAG} ${note(`${TAG} and ${ENCODED}`)} ${TAG}`, ['value 0', 'value 3']],
    ['two notes', `${note(TAG)} ${ENCODED} ${note(TAG)} ${TAG}`, ['value 1', 'value 3']],
    ['side by side, before a number', `${note(TAG)}${TAG}${TAG}7`, ['value 1', 'value 2']],
    ['a note without one', `${note('ok')} ${TAG} ${ENCODED}`, ['value 0', 'value 1']],
    ['a note still arriving', `${TAG} [STEERING steer-1a: put ${TAG}`, ['value 0']],
  ])('gives each tag that stays its own record: %s', (_, content, own) => {
    expect(values(content, [0, 1, 2, 3].map(record))).toEqual(own)
  })

  it('leaves a tag without a record without one', () => {
    expect(values(`${note(TAG)} ${TAG} ${TAG}`, [record(0), record(2)])).toEqual([undefined, 'value 2'])
  })

  it('drops the record of a tag in a card whose question is as long as it may be', () => {
    const q = `${TAG} `.padEnd(200, 'x')
    const content = `[GRILL: ${JSON.stringify({ q, must: '', skip: '', who: [{ name: 'A', stance: 'yes' }, { name: 'B', stance: 'no' }], minutes: 5 })}]\n${TAG}`
    const readCard = (text: string) => parseGrill(text).text
    expect(readCard(content)).toBe(TAG)
    expect(shownRedactions(content, [record(0), record(1)], readCard)).toEqual([{ ordinal: 0, reveal_id: 'value 1' }])
  })

  it('gives no record to a text that spells a number as the numbered tags do', () => {
    expect(shownRedactions(`${note(TAG)} [REDACTED: 0000000000]`, [record(0)], read)).toEqual([])
  })

  it('hands the same list on when no tag was cut, and what is no list as it came', () => {
    const records = [record(0)]
    expect(shownRedactions(`${TAG} ${note('ok')}`, records, read)).toBe(records)
    expect(shownRedactions(note(TAG), undefined, read)).toBeUndefined()
    expect(shownRedactions(note(TAG), [null, 'x', record(0)], read)).toEqual([])
  })
})
