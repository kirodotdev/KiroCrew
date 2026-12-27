/** The panel's voice session with a duplex provider: the session takes the picked one as it opens and ends with it. */
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { act, screen, waitFor } from '@testing-library/react'
import { bridge, endDesktopAgentPageCase, field, fx, mount, panelHidden, ready, resetDesktopAgentPageCase, shortcut, state } from '../../test/desktopAgentPageSetup'
import { api } from '../../api/client'
import { DESKTOP_AGENT_STATE_QUERY_KEY } from '../../api/desktopAgentStateQuery'
import { streamErrorMessage } from '../../lib/sttProviders'
import { beginVoiceSession, endVoiceSession, setDuplexPicked, voiceSessionSocket } from '../../lib/duplexVoice'

const opened: { url: string; onclose: (() => void) | null; onmessage: ((ev: { data: string }) => void) | null; close: () => void; closed: boolean }[] = []

beforeEach(() => {
  resetDesktopAgentPageCase()
  opened.length = 0
  vi.stubGlobal('WebSocket', class {
    onclose: (() => void) | null = null
    onmessage: ((ev: { data: string }) => void) | null = null
    constructor(public url: string) { opened.push(this) }
    closed = false
    close() { this.closed = true }
  })
})

afterEach(() => {
  endDesktopAgentPageCase()
  act(() => { setDuplexPicked(''); beginVoiceSession(); endVoiceSession() })
  vi.unstubAllGlobals()
})

async function listen(duplex_voice: string) {
  mount(state('idle', { duplex_voice }))
  await ready()
  await waitFor(() => expect(bridge.onShortcut).toHaveBeenCalled())
  act(() => shortcut())
  await waitFor(() => expect(fx.startVoice).toHaveBeenCalled())
  voiceSessionSocket('ws://crew.test/api/ws/stt?endpoint=vad')
  return opened[0]
}

it.each([
  ['duplex_off', 'Listening stopped'],
  ['duplex_provider_changed', 'Listening stopped'],
  ['duplex_max_duration', 'Live conversation stopped. Start listening again to use the speech-to-text in Settings → Voice.'],
])('%s: the listening ends and says %s, no failure, and the words stay as a draft', async (code, says) => {
  const longest = code === 'duplex_max_duration'
  const socket = await listen('acme')
  expect(socket.url).toBe('ws://crew.test/api/computer-use/desktop-agent/voice?provider=acme')
  act(() => fx.host?.setInput('Kiro, open'))
  const read = vi.mocked(api.getDesktopAgentState)
  await act(async () => {}) // the shortcut's own summon has read it
  read.mockClear()
  act(() => socket.onmessage?.({ data: JSON.stringify({ type: 'error', code }) }))
  const notice = await screen.findByTestId(longest ? 'desktop-agent-live-voice-stopped' : 'desktop-agent-listening-ended')
  expect(notice).toHaveTextContent(says)
  expect(notice).toHaveAttribute('role', longest ? 'status' : 'alert')
  // An end the owner made: the choice may be another now, so it is read again.
  expect(read).toHaveBeenCalledTimes(longest ? 0 : 1)
  expect(screen.queryByText('Voice failed')).toBeNull()
  expect(fx.stopVoice).toHaveBeenCalled()
  expect(field().value).toBe('Kiro, open')
  expect(opened).toHaveLength(1)
})

it.each([['idle'], ['running']] as const)('a provider that failed (the run %s): the panel opens on the error, with the words in the field', async run => {
  const { queryClient } = mount(state('idle', { duplex_voice: 'acme' }))
  await ready()
  act(() => shortcut())
  await waitFor(() => expect(fx.startVoice).toHaveBeenCalled())
  act(() => fx.host?.setInput('Kiro, open'))
  act(() => { queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state(run, { duplex_voice: 'acme' })) })
  act(() => {
    fx.voiceError = streamErrorMessage('duplex_failed')
    fx.setRecording?.(false)
  })
  // Awaited: the panel fades in as it opens.
  await waitFor(() => expect(screen.getByText('Live conversation failed. Start listening again to use the speech-to-text in Settings → Voice.')).toBeVisible())
  expect(field().value).toBe('Kiro, open')
  expect(screen.queryByTestId('desktop-agent-listening-ended')).toBeNull()
})

it.each([['once the State names who listens', false], ['not when the person stopped meanwhile', true]])('a start before the first State opens %s', async (_case, stops) => {
  let answer: (value: unknown) => void = () => {}
  mount(new Promise(resolve => { answer = resolve }) as never)
  await waitFor(() => expect(bridge.onShortcut).toHaveBeenCalled())
  act(() => shortcut())
  await act(async () => {})
  expect(fx.startVoice).not.toHaveBeenCalled()
  if (stops) act(() => panelHidden())
  await act(async () => { answer(state('idle', { duplex_voice: 'acme' })) })
  if (stops) {
    await ready()
    expect(bridge.getMicStatus).not.toHaveBeenCalled() // a start asks for it first
    return
  }
  await waitFor(() => expect(fx.startVoice).toHaveBeenCalled())
  voiceSessionSocket('ws://crew.test/api/ws/stt?endpoint=vad')
  expect(opened[0].url).toContain('provider=acme')
})

it.each([false, true])('a start before the speech settings are there waits for them too (stopped meanwhile: %s)', async stops => {
  fx.sttKnown = false
  mount(state('idle', { duplex_voice: 'acme' }))
  await ready()
  act(() => shortcut())
  await act(async () => {})
  expect(bridge.getMicStatus).not.toHaveBeenCalled()
  if (stops) act(() => panelHidden())
  fx.sttKnown = true
  act(() => fx.host?.setInput('a')) // any render that has them
  if (stops) {
    await ready()
    expect(bridge.getMicStatus).not.toHaveBeenCalled()
  } else await waitFor(() => expect(fx.startVoice).toHaveBeenCalled())
})

it('Computer Use off, told by the State first: the socket closes at once, and the words stay', async () => {
  const { queryClient } = mount(state('idle', { duplex_voice: 'acme' }))
  await ready()
  act(() => shortcut())
  await waitFor(() => expect(fx.startVoice).toHaveBeenCalled())
  voiceSessionSocket('ws://crew.test/api/ws/stt?endpoint=vad')
  act(() => fx.host?.setInput('Kiro, open'))
  act(() => { queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('idle', { duplex_voice: 'acme', available: false })) })
  await waitFor(() => expect(opened[0].closed).toBe(true))
  expect(field().value).toBe('Kiro, open')
})

it.each([true, false])('a choice nobody can read (streaming %s): nothing records, and the panel says that listening stopped', async streaming => {
  fx.streaming = streaming
  mount(state('idle', { voice_input: false }))
  await ready()
  act(() => shortcut())
  await waitFor(() => expect(screen.getByTestId('desktop-agent-listening-ended')).toBeVisible())
  expect(fx.startVoice).not.toHaveBeenCalled()
})

it('an older gateway that does not say whether voice input is on lets the shortcut open a session', async () => {
  mount(state('idle'))
  await ready()
  await waitFor(() => expect(bridge.onShortcut).toHaveBeenCalled())
  act(() => shortcut())
  await waitFor(() => expect(fx.startVoice).toHaveBeenCalledWith(expect.objectContaining({ duplex: true })))
})

it('takes the session\'s provider only while Computer Use is on', async () => {
  mount(state('idle', { duplex_voice: 'acme', available: false }))
  await ready()
  beginVoiceSession()
  voiceSessionSocket('ws://crew.test/api/ws/stt?endpoint=vad')
  expect(opened[0].url).toContain('/api/ws/stt')
})

it('with none picked the session is today\'s', async () => {
  expect((await listen('')).url).toBe('ws://crew.test/api/ws/stt?endpoint=vad')
})
