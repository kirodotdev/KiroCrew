/**
 * The desktop agent's State as the dashboard keeps it: what a read or a
 * `desktop_agent_state` frame must look like to replace the cached one.
 */
import { describe, expect, it } from 'vitest'
import { QueryClient } from '@tanstack/react-query'
import { DESKTOP_AGENT_STATE_QUERY_KEY, readDesktopAgentState } from '../../api/desktopAgentStateQuery'
import { handleDesktopAgentStateFrame } from './desktopAgentState'

const STATE = {
  available: true,
  reason: '',
  screenshots: false,
  speak_replies: true,
  preview: true,
  slot: 'desktop-1',
  session_key: 'session-1',
  run: { state: 'running', reason: '', target_app: 'Calculator' },
}

describe('readDesktopAgentState', () => {
  it('reads a whole State', () => {
    expect(readDesktopAgentState(STATE)).toEqual(STATE)
  })

  it('keeps that helpers of the run still work, and a run ended because nobody could tell', () => {
    const helped = { ...STATE, run: { ...STATE.run, helpers: true } }
    expect(readDesktopAgentState(helped)).toEqual(helped)
    expect(readDesktopAgentState({ ...STATE, run: { ...STATE.run, helpers: 'yes' } })).toEqual(STATE)
    expect(readDesktopAgentState({ ...STATE, run: { state: 'idle', reason: 'activity_unreadable' } })?.run.reason).toBe('activity_unreadable')
  })

  it.each(['waiting', 'cleared'])('keeps how many requests are %s, and nothing with none', key => {
    expect(readDesktopAgentState({ ...STATE, [key]: 2 })).toEqual({ ...STATE, [key]: 2 })
    expect(readDesktopAgentState({ ...STATE, [key]: 0 })).toEqual(STATE)
    expect(readDesktopAgentState({ ...STATE, [key]: '2' })).toEqual(STATE)
  })

  it('keeps the app a step waits in, and drops a pause reason of an older gateway', () => {
    const waits = { ...STATE, run: { ...STATE.run, waits_in: 'Notes' } }
    expect(readDesktopAgentState(waits)).toEqual(waits)
    expect(readDesktopAgentState({ ...STATE, run: { ...STATE.run, waits_in: 1 } })).toEqual(STATE)
    expect(readDesktopAgentState({ ...STATE, run: { state: 'paused', reason: 'takeover' } })?.run.reason).toBe('')
  })

  it('drops a value without a boolean available or a known run state', () => {
    expect(readDesktopAgentState(null)).toBeNull()
    expect(readDesktopAgentState([])).toBeNull()
    expect(readDesktopAgentState({ ...STATE, available: 'yes' })).toBeNull()
    expect(readDesktopAgentState({ ...STATE, run: null })).toBeNull()
    expect(readDesktopAgentState({ ...STATE, run: { state: 'exploded' } })).toBeNull()
  })

  it('counts only a literal true for the switches and blanks an unknown reason', () => {
    expect(readDesktopAgentState({ ...STATE, voice_consent: 7, voice_forgotten: 3 })).toMatchObject({ voice_consent: 7, voice_forgotten: 3 })
    const read = readDesktopAgentState({ ...STATE, screenshots: 'true', speak_replies: 1, preview: 'true', run: { state: 'stopped', reason: 'mystery' } })
    expect(read?.screenshots).toBe(false)
    expect(read?.speak_replies).toBe(false)
    expect(read?.preview).toBe(false)
    expect(read?.run).toEqual({ state: 'stopped', reason: '', target_app: '' })
  })
})

describe('handleDesktopAgentStateFrame', () => {
  it('caches the State the frame carries as its data', () => {
    const qc = new QueryClient()
    handleDesktopAgentStateFrame(qc, STATE)
    expect(qc.getQueryData(DESKTOP_AGENT_STATE_QUERY_KEY)).toEqual(STATE)
  })

  it('reads the State as the data itself, never a State nested under it', () => {
    const qc = new QueryClient()
    handleDesktopAgentStateFrame(qc, { state: STATE })
    expect(qc.getQueryData(DESKTOP_AGENT_STATE_QUERY_KEY)).toBeUndefined()
  })

  it('keeps the last state when a frame is unreadable', () => {
    const qc = new QueryClient()
    qc.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, STATE)
    handleDesktopAgentStateFrame(qc, { available: true })
    handleDesktopAgentStateFrame(qc, null)
    expect(qc.getQueryData(DESKTOP_AGENT_STATE_QUERY_KEY)).toEqual(STATE)
  })
})
