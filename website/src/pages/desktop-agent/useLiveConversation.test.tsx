/** The live conversation in the hands-free session's place: how it opens, how it ends and what it says then. */
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { act } from '@testing-library/react'
import { installLiveVoiceFakes, reply, speaker, speech, task, VoiceSocket } from '../../test/liveVoiceFakes'
import { renderHookWithProviders } from '../../test/helpers'
import { i18nT } from '../../i18n/t'
import { DOUBLE_ESCAPE_MS, LATE_WORDS_MS, SESSION_IDLE_MS } from './handsFree'
import type { HandsFreeSession } from './useHandsFreeSession'
import { HEARING_HOLD_MS, KEEP_SAID_MS, useLiveConversation, type LiveConversationInputs } from './useLiveConversation'

type SttOpts = { onError: (message: string, code?: string) => void; onLevel: (level: number) => void }
const stt = vi.hoisted(() => ({ opts: null as unknown, starts: true, recording: false, cancel: vi.fn(), start: vi.fn() }))
vi.mock('../../hooks/mic', () => ({ createLevelMeter: () => () => {} }))
vi.mock('../../hooks/useStreamingStt', () => ({
  useStreamingStt: (opts: unknown) => {
    stt.opts = opts
    return { start: stt.start, cancel: stt.cancel, recording: stt.recording }
  },
}))
const opts = () => stt.opts as SttOpts

const typed = {
  open: false, isOpen: () => false, openSession: vi.fn(), close: vi.fn(), handBack: vi.fn(() => true), escape: vi.fn(() => false), level: 0.3, hearing: false, pulse: 0,
} as unknown as HandsFreeSession
const onOff = vi.fn()
const ws = () => VoiceSocket.all[0]

function mount(inputs: Partial<LiveConversationInputs> = {}) {
  let now: LiveConversationInputs = { provider: 'amazon-nova-sonic', forgotten: 0, consent: 0, available: true, busy: false, onOff, ...inputs }
  const view = renderHookWithProviders(() => useLiveConversation(typed, now))
  return { ...view, talk: () => view.result.current, set: (next: Partial<LiveConversationInputs>) => { now = { ...now, ...next }; view.rerender() } }
}
async function opened(inputs?: Partial<LiveConversationInputs>) {
  const view = mount(inputs)
  await act(async () => { view.talk().openSession() })
  act(() => ws().get({ type: 'ready' }))
  return view
}

beforeEach(() => {
  vi.useFakeTimers()
  installLiveVoiceFakes()
  vi.clearAllMocks()
  stt.start.mockImplementation(async ({ socket }: { socket: () => unknown }) => { if (stt.starts) socket(); return stt.starts })
  stt.starts = true
  stt.recording = false
})
afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

it('leaves the hands-free session as it is until the owner chose the voice that talks', async () => {
  const view = mount({ provider: '' })
  await act(async () => { view.talk().openSession() })
  expect(typed.openSession).toHaveBeenCalledTimes(1)
  expect(VoiceSocket.all).toEqual([])
  expect(view.talk()).toMatchObject({ open: false, talk: null, said: null, level: 0.3 })
  view.talk().close({ keepField: true })
  expect(typed.close).toHaveBeenCalledWith({ keepField: true })
})

it('starts with the number seen at the press, also when another account is confirmed while the microphone opens', async () => {
  let open = () => {}
  stt.start.mockImplementation(({ socket }: { socket: () => unknown }) => new Promise<boolean>(resolve => { open = () => { socket(); resolve(true) } }))
  const view = mount({ consent: 7 })
  await act(async () => { view.talk().openSession() })
  view.set({ consent: 8 })
  await act(async () => { open() })
  expect(VoiceSocket.all.map(s => new URL(s.url).searchParams.get('consent'))).toEqual(['7'])
})

it.each(['the microphone', 'the gateway'])('connects until the gateway listens and the microphone is on: %s is last', async last => {
  const steps = { 'the microphone': () => { stt.recording = true; view.set({}) }, 'the gateway': () => act(() => ws().get({ type: 'ready' })) }
  const view = mount()
  expect(view.talk().connecting).toBe(false)
  await act(async () => { view.talk().openSession() })
  expect(view.talk().connecting).toBe(true)
  for (const [name, step] of Object.entries(steps)) if (name !== last) step()
  expect(view.talk().connecting).toBe(true)
  steps[last as keyof typeof steps]()
  expect(view.talk().connecting).toBe(false)
})

it('opens one conversation, however often it is pressed, and says what it hears by the levels', async () => {
  const view = await opened()
  await act(async () => { view.talk().openSession() })
  expect(VoiceSocket.all).toHaveLength(1)
  expect(typed.openSession).not.toHaveBeenCalled()
  expect(view.talk()).toMatchObject({ open: true, hearing: false })
  act(() => opts().onLevel(0.5))
  expect(view.talk()).toMatchObject({ hearing: true, level: 0.5 })
  // A breath between two words is no end of it.
  act(() => opts().onLevel(0))
  expect(view.talk().hearing).toBe(true)
  act(() => { vi.advanceTimersByTime(HEARING_HOLD_MS) })
  expect(view.talk().hearing).toBe(false)
  // Words of a request that did not go are the panel's to put back.
  expect(view.talk().handBack('words')).toBe(false)
})

it('stops the voice alone on Stop talking', async () => {
  const view = await opened()
  await act(async () => { ws().get(reply('1', 'A long story.'), speech('1', 'a')) })
  expect(view.talk().talk?.speaking).toBe(true)
  act(() => { window.dispatchEvent(new Event('voice-stop')) })
  expect(speaker.playing).toEqual([])
  expect(view.talk()).toMatchObject({ open: true, talk: { speaking: false } })
})

it('closes on two Escapes in a row and not on one', async () => {
  const view = await opened()
  act(() => { expect(view.talk().escape()).toBe(true) })
  act(() => { vi.advanceTimersByTime(DOUBLE_ESCAPE_MS + 1) })
  act(() => { view.talk().escape() })
  expect(view.talk().open).toBe(true)
  act(() => { view.talk().escape() })
  expect(view.talk().open).toBe(false)
  expect(stt.cancel).toHaveBeenCalled()
})

it('closes after a while with no sign of anybody, but not while a task works', async () => {
  const view = await opened()
  act(() => ws().get({ type: 'tasks', tasks: [task('running')] }))
  act(() => { vi.advanceTimersByTime(3 * SESSION_IDLE_MS) })
  expect(view.talk().open).toBe(true)
  act(() => ws().get({ type: 'tasks', tasks: [task('finished')] }))
  act(() => { vi.advanceTimersByTime(SESSION_IDLE_MS - 1) })
  expect(view.talk().open).toBe(true)
  act(() => { vi.advanceTimersByTime(1) })
  expect(view.talk().open).toBe(false)
  expect(view.talk().error).toBe('')
})

it('waits for a sentence in progress before it closes, and not for a steady noise', async () => {
  const view = await opened()
  const sounds = (ms: number) => {
    for (let at = 0; at < ms; at += 1_000) {
      act(() => { opts().onLevel(0.5); opts().onLevel(0); vi.advanceTimersByTime(1_000) })
    }
  }
  act(() => { vi.advanceTimersByTime(SESSION_IDLE_MS - 1_000) })
  sounds(3 * LATE_WORDS_MS)
  expect(view.talk().open).toBe(true)
  // Its words are a sign of somebody.
  act(() => ws().get({ type: 'final', text: 'Fix the link' }))
  act(() => { vi.advanceTimersByTime(SESSION_IDLE_MS - 1) })
  expect(view.talk().open).toBe(true)
  sounds(SESSION_IDLE_MS + 2 * LATE_WORDS_MS)
  expect(view.talk().open).toBe(false)
})

const GOOD_MORNING = { type: 'final', text: 'Good morning' }

it('keeps what was said to read until the gateway forgets it, also when a try to go on failed', async () => {
  const view = await opened()
  act(() => ws().get(GOOD_MORNING))
  act(() => view.talk().close())
  expect(view.talk().talk).toBeNull()
  expect(view.talk().said?.lines).toHaveLength(1)
  await act(async () => { view.talk().openSession() })
  act(() => opts().onError('', 'duplex_no_answer'))
  expect(view.talk().said?.lines).toHaveLength(1)
  view.set({ forgotten: 1 })
  expect(view.talk()).toMatchObject({ said: null, errorCode: 'duplex_no_answer' })
})

it('forgets it by its own clock where the gateway cannot be heard, and a try to go on is no new end', async () => {
  const view = await opened()
  act(() => ws().get(GOOD_MORNING))
  act(() => opts().onError('', 'duplex_failed'))
  act(() => { vi.advanceTimersByTime(KEEP_SAID_MS / 2) })
  await act(async () => { view.talk().openSession() })
  act(() => opts().onError('', 'duplex_failed'))
  // The next try has no answer yet.
  await act(async () => { view.talk().openSession() })
  act(() => { vi.advanceTimersByTime(SESSION_IDLE_MS - 1) })
  expect(view.talk().said?.lines).toHaveLength(1)
  act(() => { vi.advanceTimersByTime(1) })
  expect(view.talk().said?.lines ?? []).toEqual([])
})

it('keeps it while a conversation that goes on from it is open', async () => {
  const view = await opened()
  act(() => ws().get(GOOD_MORNING))
  act(() => view.talk().close())
  await act(async () => { view.talk().openSession() })
  act(() => VoiceSocket.all[1].get({ type: 'ready', resumes: true }, { type: 'tasks', tasks: [task('running')] }))
  act(() => { vi.advanceTimersByTime(2 * KEEP_SAID_MS) })
  expect(view.talk().talk?.lines).toHaveLength(1)
})

it('forgets it with the gateway also while the voice still speaks', async () => {
  const view = await opened()
  await act(async () => { ws().get(GOOD_MORNING, reply('1', 'Good morning.'), speech('1', 'a')) })
  view.set({ forgotten: 1 })
  act(() => opts().onError('', 'duplex_failed'))
  expect(view.talk().said?.lines ?? []).toEqual([])
})

it('shows no task as at work on a new try until the gateway tells of it', async () => {
  const view = await opened()
  act(() => ws().get(GOOD_MORNING, { type: 'tasks', tasks: [task('running')] }))
  expect(view.talk()).toMatchObject({ told: true, talk: { tasks: [{ id: 'task 1' }] } })
  act(() => opts().onError('', 'duplex_failed'))
  await act(async () => { view.talk().openSession() })
  // The link to its chat stays.
  expect(view.talk()).toMatchObject({ told: false, talk: { tasks: [] }, said: { tasks: [{ id: 'task 1' }] } })
  act(() => VoiceSocket.all[1].get({ type: 'ready', resumes: true }, { type: 'tasks', tasks: [task('finished')] }))
  expect(view.talk()).toMatchObject({ told: true, talk: { tasks: [{ state: 'finished' }] } })
})

it('goes on under what was said after a connection that was lost', async () => {
  const view = await opened()
  act(() => ws().get(GOOD_MORNING, reply('1', 'Good morning.', { sound: false })))
  act(() => opts().onError('', 'duplex_failed'))
  await act(async () => { view.talk().openSession() })
  act(() => VoiceSocket.all[1].get({ type: 'ready', resumes: true }, { type: 'final', text: 'Fix the link' }))
  expect(view.talk().talk?.lines.map(line => line.text)).toEqual(['Good morning', 'Good morning.', 'Fix the link'])
})

it.each([
  ['the owner turns it off', () => opts().onError('', 'duplex_off'), {}],
  ['another provider is chosen', () => {}, { provider: 'acme' }],
  ['what it needs goes off', () => {}, { available: false }],
])('forgets what was said when %s, as the gateway does', async (_why, ends, next) => {
  const view = await opened()
  // The voice speaks: what of it is dropped at the end does not bring the words back.
  await act(async () => { ws().get(GOOD_MORNING, reply('1', 'Good morning.'), speech('1', 'a')) })
  act(ends)
  view.set(next)
  if (view.talk().open) act(() => opts().onError('', 'duplex_provider_changed'))
  expect(view.talk()).toMatchObject({ open: false, said: null, error: '' })
})

it.each([
  ['turned off', { provider: '' }],
  ['another one', { provider: 'acme' }],
])('ends at once when the voice is %s, before the gateway says so: nothing more is heard or shown', async (_what, next) => {
  const view = await opened()
  await act(async () => { ws().get(GOOD_MORNING, reply('1', 'Good morning.'), speech('1', 'a')) })
  view.set(next)
  expect(speaker.playing).toEqual([])
  expect(stt.cancel).toHaveBeenCalled()
  expect(onOff).toHaveBeenCalledTimes(1)
  await act(async () => { ws().get(reply('2', 'And how are you?'), speech('2', 'b')) })
  expect(speaker.playing).toEqual([])
  expect(view.talk()).toMatchObject({ open: false, said: null })
})

it('starts nothing when another way to talk was picked while its microphone was asked for', async () => {
  let wanted = () => true
  stt.start.mockImplementation((asks: { wanted: () => boolean }) => { wanted = asks.wanted; return new Promise(() => {}) })
  const view = mount()
  await act(async () => { view.talk().openSession() })
  expect(wanted()).toBe(true)
  view.set({ provider: '' })
  view.set({ provider: 'amazon-nova-sonic' })
  expect(wanted()).toBe(false)
  expect(view.talk().open).toBe(false)
})

it('goes on while the gateway only forgot what was said before it', async () => {
  const view = await opened()
  view.set({ forgotten: 1 })
  expect(view.talk().open).toBe(true)
  expect(onOff).not.toHaveBeenCalled()
})

it.each([
  ['duplex_not_ready', 'desktopAgent.panel.live_voice_not_ready'],
  ['duplex_account_waits', 'desktopAgent.panel.live_voice_account_waits'],
  ['duplex_no_permission', 'desktopAgent.panel.live_voice_no_permission'],
  ['duplex_too_many', 'desktopAgent.talk.too_many'],
  ['duplex_moved', 'desktopAgent.talk.moved'],
  ['duplex_max_duration', 'desktopAgent.talk.longest'],
  ['duplex_no_answer', 'desktopAgent.talk.lost'],
  ['duplex_failed', 'desktopAgent.talk.lost'],
])('says what to do for %s, and the next try clears it', async (code, key) => {
  const view = await opened()
  act(() => opts().onError('advisory English', code))
  expect(view.talk()).toMatchObject({ open: false, error: i18nT(key), errorCode: code })
  await act(async () => { view.talk().openSession() })
  expect(view.talk()).toMatchObject({ open: true, error: '', errorCode: '' })
  expect(VoiceSocket.all).toHaveLength(2)
})

it('tells a lost connection from a microphone that failed', async () => {
  const view = await opened()
  act(() => opts().onError('The microphone was unplugged.'))
  expect(view.talk().error).toBe('The microphone was unplugged.')
  await act(async () => { view.talk().openSession() })
  VoiceSocket.all[1].readyState = VoiceSocket.CLOSED
  act(() => opts().onError('Connection lost'))
  expect(view.talk().error).toBe(i18nT('desktopAgent.talk.lost'))
  // The next one has no connection yet: the one before says nothing about it.
  stt.start.mockImplementation(() => new Promise(() => {}))
  await act(async () => { view.talk().openSession() })
  act(() => opts().onError('The microphone is not allowed.'))
  expect(view.talk().error).toBe('The microphone is not allowed.')
})

it('takes its error away once the owner chose to dictate', async () => {
  const view = await opened()
  act(() => opts().onError('', 'duplex_no_answer'))
  view.set({ provider: '' })
  expect(view.talk()).toMatchObject({ error: '', errorCode: '' })
})

it.each(['duplex_off', 'duplex_provider_changed'])('%s is the doing of the owner and no failure', async code => {
  const view = await opened()
  act(() => opts().onError('', code))
  expect(view.talk()).toMatchObject({ open: false, error: '' })
  expect(onOff).toHaveBeenCalledTimes(1)
})

it('ends when what it needs goes off, and does not open without it', async () => {
  const view = await opened()
  view.set({ available: false })
  expect(view.talk().open).toBe(false)
  expect(onOff).toHaveBeenCalledTimes(1)
  await act(async () => { view.talk().openSession() })
  expect(VoiceSocket.all).toHaveLength(1)
})

it('is closed again when its microphone does not start', async () => {
  stt.starts = false
  const view = mount()
  await act(async () => { view.talk().openSession() })
  expect(view.talk().open).toBe(false)
})
