import { describe, it, expect } from 'vitest'
import { composerSendSlot, stopControlPresses, type StopControlKind } from '../components/chat-input/stopControl'

/* `composerSendSlot` is the one value the composer's Stop control and the
   user's stop key both read. One case per kind, plus the slots that draw no
   stop control. */

const base: Parameters<typeof composerSendSlot>[0] = {
  busyMode: 'split', isRunning: true, stopState: 'idle', compacting: false, composerHasDraft: false, uploadsRunning: false,
  isQueued: false, stopDeclinedArmed: false, killingEscaped: false, hasStop: true, canSteer: true, terminalActive: false,
}
const slot = (over: Partial<typeof base>) => composerSendSlot({ ...base, ...over })

describe('composerSendSlot', () => {
  it.each<[string, Partial<typeof base>, ReturnType<typeof composerSendSlot>]>([
    ['the armed Stop while a reply runs', {}, { slot: 'busy', stop: 'stop' }],
    ['the armed Stop after a declined press', { stopDeclinedArmed: true }, { slot: 'busy', stop: 'declined-force' }],
    ['the spinner while the stop is queued', { isQueued: true }, { slot: 'busy', stop: 'stopping' }],
    ['the force stop while a soft cancel hangs', { stopState: 'soft_pending' }, { slot: 'busy', stop: 'force-stop' }],
    ['the disabled spinner of a running force kill', { stopState: 'killing' }, { slot: 'busy', stop: 'killing' }],
    ['the force reset once the kill stalls', { stopState: 'killing', killingEscaped: true }, { slot: 'busy', stop: 'force-reset' }],
    ['the force reset even after the reply ended', { isRunning: false, stopState: 'killing', killingEscaped: true }, { slot: 'busy', stop: 'force-reset' }],
    ['no stop control while no reply runs', { isRunning: false }, { slot: 'idle', stop: 'none' }],
    ['steer/queue, not Stop, over a typed draft', { composerHasDraft: true }, { slot: 'busy', stop: 'none' }],
    ['steer/queue, not Stop, while an upload runs', { uploadsRunning: true }, { slot: 'busy', stop: 'none' }],
    ['the disabled send when the host has no Stop', { hasStop: false }, { slot: 'busy', stop: 'none' }],
    ['the compaction indicator, never a Stop', { isRunning: false, compacting: true }, { slot: 'compacting', stop: 'none' }],
    ['a live reply\'s Stop beside a compaction', { compacting: true }, { slot: 'busy', stop: 'stop' }],
    ['the armed Stop in a terminal draft (no steer/queue there)', { terminalActive: true, composerHasDraft: true }, { slot: 'busy', stop: 'stop' }],
    ['responsive: the armed Stop over an empty box', { busyMode: 'responsive' }, { slot: 'responsive', stop: 'stop' }],
    ['responsive: plain Send over a typed draft', { busyMode: 'responsive', composerHasDraft: true }, { slot: 'idle', stop: 'none' }],
    ['responsive: the force stop survives a typed draft', { busyMode: 'responsive', composerHasDraft: true, stopState: 'soft_pending' }, { slot: 'responsive', stop: 'force-stop' }],
    ['responsive: nothing without a Stop', { busyMode: 'responsive', hasStop: false }, { slot: 'idle', stop: 'none' }],
  ])('%s', (_name, over, want) => {
    expect(slot(over)).toEqual(want)
  })
})

describe('stopControlPresses', () => {
  it.each<[StopControlKind, boolean]>([
    ['none', false], ['stop', true], ['declined-force', true], ['stopping', true],
    ['force-stop', true], ['killing', false], ['force-reset', true],
  ])('%s -> %s', (kind, presses) => {
    expect(stopControlPresses(kind)).toBe(presses)
  })
})
