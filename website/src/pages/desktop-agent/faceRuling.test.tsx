/**
 * The one ruling for what the rows of the desktop agent's panel say and hold
 * (`faceRuling.ts`), over every cell of its table: the row's place by the voice, the
 * words in the field, a run that is over, a pause and words on their way. Each cell
 * keeps the promises the ruling makes, and the request's row draws the buttons it names.
 */
import { afterEach, describe, expect, it } from 'vitest'
import { cleanup, render } from '@testing-library/react'
import { FieldRow } from './DesktopAgentFieldRow'
import { faceRow, type FaceState } from './faceRuling'
import type { DesktopAgentPanel } from './useDesktopAgentPanel'

afterEach(cleanup)

const YES_NO = [false, true]
const CELLS: FaceState[] = (['pill', 'opened', 'card'] as const).flatMap(face =>
  YES_NO.flatMap(listening => YES_NO.flatMap(speaking => YES_NO.flatMap(words => YES_NO.flatMap(over => YES_NO.flatMap(paused => YES_NO.flatMap(wordsWait => YES_NO.flatMap(failed => YES_NO.map(talks => (
    { face, listening, speaking, words, over, paused, wordsWait, failed, talks }
  ))))))))))
const name = (s: FaceState) => [s.face, ...Object.entries(s).filter(([, on]) => on === true).map(([key]) => key)].join(', ')
const count = (list: readonly string[], one: string) => list.filter(b => b === one).length

describe('what every row keeps', () => {
  it('covers every place and state', () => expect(CELLS).toHaveLength(3 * 2 ** 8))

  it.each(CELLS.map(s => [name(s), s] as const))('%s', (_name, s) => {
    const row = faceRow(s)
    const on = s.listening || s.speaking
    if (s.face === 'card') expect(row !== null).toBe(on)
    const buttons = row?.buttons ?? []
    // A voice that is on has its own stop, once.
    expect(count(buttons, 'voice-stop')).toBe(on ? 1 : 0)
    expect(buttons.length).toBeLessThanOrEqual(2)
    // Send and New share a place, and a send goes once.
    if (buttons.includes('send')) expect([s.words, s.wordsWait, buttons.includes('new')]).toEqual([true, false, false])
    if (buttons.includes('new')) expect([s.over, s.words]).toEqual([true, false])
    // The icon's ring follows the microphone on every face but a card's, whose ring says that it waits.
    if (s.face !== 'card' || s.talks) expect(row?.bars ?? false).toBe(false)
    if (row?.bars) expect([s.listening, s.speaking]).toEqual([true, false])
    // The words of a field that shows are never without their Send.
    if (row?.line === 'field' && s.words && !s.wordsWait) expect(buttons).toContain('send')
    // The foot of a run's card is the field, whatever the voice does.
    if (s.face === 'opened') expect(row?.line).toBe('field')
  })
})

describe('the request\'s row draws what it names', () => {
  const DRAWN = { 'voice-stop': 'desktop-agent-stop-listening', send: 'desktop-agent-send', new: 'desktop-agent-new' }
  const panelOf = (s: FaceState) => ({
    live: s.paused, stoppable: s.paused, run: s.paused ? 'paused' : 'idle', stopping: false, sending: false, wordsWait: s.wordsWait, text: s.words ? 'open Notes' : '', mode: 'voice',
    listening: s.listening, speaking: s.speaking, voiceNeedsSettings: false, feed: { steps: s.over ? [{}] : [], reply: '' }, fieldRef: () => {},
    voice: {}, handsFree: { level: 0 },
  }) as unknown as DesktopAgentPanel

  it.each(CELLS.filter(s => s.face !== 'card' && !s.talks && !(s.over && s.paused)).map(s => [name(s), s] as const))('%s', (_name, s) => {
    const shown = render(<FieldRow panel={panelOf(s)} foot={s.face === 'opened'} failed={s.failed} />)
    const row = faceRow(s)
    for (const [button, id] of Object.entries(DRAWN)) expect(shown.queryAllByTestId(id)).toHaveLength(count(row?.buttons ?? [], button))
    // The other input is one press away, unless the voice's stop has its place or words are on their way.
    const typeInstead = shown.queryByTestId('desktop-agent-mode') ?? shown.queryByTestId('desktop-agent-type-instead')
    expect(typeInstead !== null).toBe(row?.line === 'heard' || row?.line === 'failed' ? row.line === 'failed' || !s.wordsWait : row?.line === 'field' && !row.buttons.includes('voice-stop') && !s.wordsWait)
    // The foot's row leaves the way to hide the panel to the run's head row.
    expect(shown.queryAllByTestId('desktop-agent-hide').length).toBe(s.face === 'opened' || s.paused ? 0 : 1)
  })
})
