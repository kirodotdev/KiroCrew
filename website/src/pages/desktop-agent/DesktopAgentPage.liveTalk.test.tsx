/** The panel while a voice talks by itself: the icon, what is shown on request, cards of its tasks. */
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { bridge, endDesktopAgentPageCase, field, fx, mount, panel, ready, resetDesktopAgentPageCase, shortcut, SLOT, state, type } from '../../test/desktopAgentPageSetup'
import { installLiveVoiceFakes, reply, said, speaker, speech, task, VoiceSocket } from '../../test/liveVoiceFakes'
import { api, ApiError } from '../../api/client'
import { DESKTOP_AGENT_STATE_QUERY_KEY } from '../../api/desktopAgentStateQuery'
import { appendSlotMessage, clearQuestionCard, resolveApprovalRow, setQuestionCard, setQuestionNotice } from '../../store/chatSlice'
import { createTestStore } from '../../test/helpers'
import { permissionRowTarget } from '../../types/approvalTarget'
import { talkLook } from './liveTalkLook'
import { setDuplexPicked } from '../../lib/duplexVoice'
import type { LiveTask } from '../../lib/liveConversation'
import { SESSION_IDLE_MS } from './handsFree'
import { INPUT_MODE_STORAGE_KEY } from './useDesktopAgentPanel'

vi.mock('../../hooks/mic', async importOriginal => ({ ...await importOriginal<typeof import('../../hooks/mic')>(), createLevelMeter: () => () => {} }))
vi.mock('../../lib/duplexVoice', async importOriginal => {
  const real = await importOriginal<typeof import('../../lib/duplexVoice')>()
  return { ...real, setDuplexPicked: vi.fn(real.setDuplexPicked) }
})
const stt = vi.hoisted(() => ({ fails: (_message: string, _code?: string) => {} }))
vi.mock('../../hooks/useStreamingStt', () => ({
  useStreamingStt: ({ onError }: { onError: typeof stt.fails }) => { stt.fails = onError; return ({ start: async ({ socket }: { socket: () => unknown }) => { socket(); return true }, cancel: () => {}, recording: false }) },
}))

const ws = () => VoiceSocket.all.find(s => s.url.includes('converse=1'))!
const ring = () => screen.queryByTestId('desktop-agent-ring')?.getAttribute('data-ring')
const mark = () => screen.queryByTestId('desktop-agent-icon-mark')?.getAttribute('data-mark') ?? 'none'
const mood = () => screen.getByTestId('desktop-agent-ghost').getAttribute('data-mood')
const get = (...frames: Record<string, unknown>[]) => act(async () => { ws().get(...frames) })

/** Opens the conversation, which nobody hears yet. What it returns moves the panel's own run. */
async function opening(store = createTestStore()) {
  const at = (run: Parameters<typeof state>[0], more = {}) => state(run, { duplex_voice: 'amazon-nova-sonic', voice_converses: true, ...more })
  const { queryClient } = mount(at('idle'), store)
  await ready()
  await waitFor(() => expect(bridge.onShortcut).toHaveBeenCalled())
  await act(async () => { shortcut() })
  await waitFor(() => expect(ws()).toBeDefined())
  return (run: Parameters<typeof state>[0], more = {}) => act(async () => { queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, at(run, more)) })
}
async function talking(store = createTestStore()) {
  const moves = await opening(store)
  await get({ type: 'ready' })
  return moves
}

beforeEach(() => {
  resetDesktopAgentPageCase()
  installLiveVoiceFakes()
  vi.spyOn(api, 'chatSlotDetail').mockResolvedValue({ messages: [] } as never)
  vi.spyOn(api, 'chatSlotPage').mockResolvedValue({ messages: [] } as never)
})
afterEach(() => {
  vi.useRealTimers()
  endDesktopAgentPageCase()
  vi.unstubAllGlobals()
})

it('says that it connects until the gateway listens, however long the sign-in takes, and the shortcut ends the wait', async () => {
  localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'voice')
  fx.attends = false
  await opening()
  await waitFor(() => expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent('Connecting'))
  await waitFor(() => expect([ring(), mark()]).toEqual(['working', 'mic']))
  await get({ type: 'ready' })
  await waitFor(() => expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent('Listening'))
  expect(ring()).toBe('listening')
  await act(async () => { shortcut() })
  await act(async () => { shortcut() })
  await waitFor(() => expect(ring()).toBe('working'))
  await act(async () => { shortcut() })
  expect(ring()).not.toBe('working')
})

it('a line under the row says in plain sight that it connects, until the gateway listens', async () => {
  await opening()
  expect(await screen.findByTestId('desktop-agent-connecting')).toHaveTextContent('Connecting')
  await get({ type: 'ready' })
  await waitFor(() => expect(screen.queryByTestId('desktop-agent-connecting')).toBeNull())
  expect(screen.getByRole('button', { name: 'Stop listening' })).toBeInTheDocument()
})

it.each(['open', 'the icon alone'])('a screen reader is told that it connects also beside a run, which keeps the status line: %s', async face => {
  localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'voice')
  fx.attends = face === 'open'
  const run = await opening()
  const [status, note] = ['status', 'note-said'].map(line => screen.getByTestId(`desktop-agent-${line}`))
  await waitFor(() => expect([status.textContent, note.textContent]).toEqual(['Connecting', '']))
  await run('running')
  await waitFor(() => expect(note).toHaveTextContent('Connecting'))
  expect(status).not.toHaveTextContent('Connecting')
  expect(Boolean(screen.queryByTestId('desktop-agent-connecting'))).toBe(fx.attends)
  await get({ type: 'ready' })
  await waitFor(() => expect(note).toBeEmptyDOMElement())
})

it('the shortcut opens it and closes it, and no words go to the chat', async () => {
  await talking()
  expect(fx.startVoice).not.toHaveBeenCalled()
  await get({ type: 'final', text: 'Fix the link' })
  await act(async () => { shortcut() })
  expect(ring()).not.toBe('listening')
  expect(fx.sendTurn).not.toHaveBeenCalled()
})

it('while a task works the icon says so and keeps the microphone, which is still open', async () => {
  localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'voice')
  fx.attends = false
  await talking()
  await waitFor(() => expect([ring(), mark()]).toEqual(['listening', 'mic']))
  await get({ type: 'tasks', tasks: [task('running')] })
  await waitFor(() => expect([ring(), mark()]).toEqual(['working', 'mic']))
})

it('the icon says who speaks, then what goes on', async () => {
  await talking()
  expect(ring()).toBe('listening')
  await get({ type: 'tasks', tasks: [task('running')] })
  expect([ring(), mood()]).toEqual(['working', 'working'])
  await get(reply('1', 'It works on that.'), speech('1', 'a'), said('1'))
  expect([ring(), mood()]).toEqual(['speaking', 'speaking'])
  const stop = () => [screen.getByTestId('desktop-agent-stop-name').textContent, screen.getByTestId('desktop-agent-stop-listening').querySelector('svg')?.dataset.desktopAgentGlyph]
  expect(stop()).toEqual(['Stop talking', 'speaker'])
  await act(async () => { speaker.all() })
  expect(stop()).toEqual(['Stop listening', 'circle-stop'])
  await get({ type: 'tasks', tasks: [task('permission')] })
  expect([ring(), mood()]).toEqual(['attention', 'waiting'])
})

it('a run that waits for the person looks like it, though the voice has its task at work', async () => {
  const to = await talking()
  await get({ type: 'tasks', tasks: [task('running')] })
  await to('running', { run: { state: 'running', reason: '', target_app: 'Notes', waits_in: 'Notes' } })
  await waitFor(() => expect(ring()).toBe('waiting'))
  expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent('Waiting while you use Notes')
  await to('running')
  await waitFor(() => expect(ring()).toBe('working'))
})

it('a screen reader is told of a state only once the voice has ended', async () => {
  await talking()
  const status = screen.getByTestId('desktop-agent-status')
  expect(status).toHaveTextContent('Listening')
  await get(reply('1', 'It is done.'), speech('1', 'a'), said('1'), { type: 'tasks', tasks: [task('running')] })
  expect(status).toHaveTextContent('Listening')
  await act(async () => { speaker.all() })
  await waitFor(() => expect(status).toHaveTextContent('Working'))
})

it('a screen reader hears of the next card as a new one, once the voice has ended, also with the same words', async () => {
  fx.approval = { approvalLabel: 'Run command' }
  const store = createTestStore()
  await talking(store)
  const waits = (approval_id: string) => act(() => {
    store.dispatch(appendSlotMessage({ slot: 'chat-7', message: { role: 'permission', content: 'Run command', cls: '', meta: { approval_id, mid: approval_id, tool_input: 'rm notes.txt' } } as never }))
  })
  waits('r1')
  await get({ type: 'tasks', tasks: [task('permission')] })
  const first = await waitFor(() => {
    const told = screen.getByTestId('desktop-agent-card-said').firstChild
    expect(told).not.toBeNull()
    return told
  })
  await get(reply('1', 'It waits for you.'), speech('1', 'a'), said('1'))
  act(() => { store.dispatch(resolveApprovalRow({ target: permissionRowTarget({ approval_id: 'r1', mid: 'r1' }, 'chat-7')!, decision: 'allow' })) })
  waits('r2')
  await waitFor(() => expect(screen.getByTestId('desktop-agent-card-state')).toBeInTheDocument())
  expect(screen.getByTestId('desktop-agent-card-said').firstChild).toBe(first)
  await act(async () => { speaker.all() })
  await waitFor(() => expect(screen.getByTestId('desktop-agent-card-said').firstChild).not.toBe(first))
  expect(screen.getByTestId('desktop-agent-card-said')).toHaveTextContent('Run command')
})

it('a warning on a card and an answer that failed are no alerts while the voice speaks', async () => {
  fx.approval = { approvalNotice: 'failed', approvalNoticeKind: 'error', approvalLabel: 'Run command', approvalDenyRule: 'rm -rf .*', approvalDenyFamily: 'wipe', approvalDenyCommand: 'rm -rf old' }
  const store = createTestStore()
  await talking(store)
  await get(reply('1', 'It waits for you.'), speech('1', 'a'), said('1'))
  act(() => {
    store.dispatch(appendSlotMessage({ slot: 'chat-7', message: { role: 'permission', content: 'Run command', cls: '', meta: { approval_id: 'r1', tool_input: 'rm -rf old' } } as never }))
  })
  await get({ type: 'tasks', tasks: [task('permission')] })
  const warning = await screen.findByTestId('deny-override-warning')
  const failed = screen.getByTestId('desktop-agent-approval-error')
  for (const told of [warning, failed]) expect(told).not.toHaveAttribute('role')
  await act(async () => { speaker.all() })
  await waitFor(() => { for (const told of [warning, failed]) expect(told).toHaveAttribute('role', 'alert') })
})

it("the panel's own run keeps its Stop under the card of a task, and not as that card's", async () => {
  const store = createTestStore()
  await (await talking(store))('running')
  act(() => {
    store.dispatch(appendSlotMessage({ slot: 'chat-7', message: { role: 'permission', content: 'Run command', cls: '', meta: { approval_id: 'r1', tool_input: 'rm notes.txt' } } as never }))
  })
  await get({ type: 'tasks', tasks: [task('permission')] })
  const own = await screen.findByTestId('desktop-agent-own-run')
  expect(own).toHaveTextContent('Working in Calculator')
  expect(own).toContainElement(screen.getByTestId('desktop-agent-stop'))
  expect(screen.getByTestId('desktop-agent-approval-head')).toHaveTextContent('Needs your OK')
  // The icon's ring follows the microphone here too, so no level bars stand beside Stop listening.
  expect(within(screen.getByTestId('desktop-agent-voice-bar')).getByTestId('desktop-agent-stop-listening')).toBeVisible()
  expect(screen.queryByTestId('desktop-agent-bars')).toBeNull()
})

it.each([['running', true], ['paused', false]] as const)('with nobody there and the run of the panel %s, it listens on: %s', async (run, listens) => {
  await (await talking())(run)
  vi.useFakeTimers()
  await get({ type: 'final', text: 'Fix the link' })
  await act(async () => { vi.advanceTimersByTime(SESSION_IDLE_MS + 1) })
  const sent = ws().sent.length
  await act(async () => { ws().get(reply('1', 'Still here.'), speech('1', 'a')) })
  expect(ws().sent.length > sent).toBe(listens)
})

it('ends a dictation that is open when it is picked: nothing more goes to the chat', async () => {
  const dictates = { duplex_voice: 'amazon-nova-sonic', voice_converses: false }
  const { queryClient } = mount(state('idle', dictates))
  await ready()
  await waitFor(() => expect(bridge.onShortcut).toHaveBeenCalled())
  await act(async () => { shortcut() })
  await waitFor(() => expect(ring()).toBe('listening'))
  await act(async () => { queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('idle', { ...dictates, voice_converses: true })) })
  await waitFor(() => expect(ring()).not.toBe('listening'))
  expect(fx.sendTurn).not.toHaveBeenCalled()
})

it.each([
  ['the voice that talks', [true, 7], [false, 7]],
  ['dictation', [false, 7], [true, 7]],
  ['one AWS account', [true, 7], [true, 8]],
] as [string, [boolean, number], [boolean, number]][])('a press for %s starts no other one, picked while macOS answers for the microphone', async (_name, was, now) => {
  const at = ([voice_converses, voice_consent]: [boolean, number]) => state('idle', { duplex_voice: 'amazon-nova-sonic', voice_converses, voice_consent })
  let answer: (status: 'granted') => void = () => {}
  bridge.getMicStatus.mockImplementation(() => new Promise(resolve => { answer = resolve }))
  const { queryClient } = mount(at(was))
  await ready()
  await waitFor(() => expect(bridge.onShortcut).toHaveBeenCalled())
  await act(async () => { shortcut() })
  act(() => { queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, at(now)) })
  await waitFor(() => expect(setDuplexPicked).toHaveBeenLastCalledWith('amazon-nova-sonic', true, ...now))
  await act(async () => { answer('granted') })
  expect(fx.startVoice).not.toHaveBeenCalled()
  expect(ws()).toBeUndefined()
  // The next press goes by the choice that stands.
  await act(async () => { shortcut() })
  await act(async () => { answer('granted') })
  if (now[0]) await waitFor(() => expect(ws().url).toContain(`consent=${now[1]}`))
  else await waitFor(() => expect(fx.startVoice).toHaveBeenCalled())
})

it('a press goes on while macOS answers for the microphone, also when what was said is forgotten meanwhile', async () => {
  const at = (voice_forgotten: number) => state('idle', { duplex_voice: 'amazon-nova-sonic', voice_converses: true, voice_consent: 7, voice_forgotten })
  let answer: (status: 'granted') => void = () => {}
  bridge.getMicStatus.mockImplementation(() => new Promise(resolve => { answer = resolve }))
  const { queryClient } = mount(at(1))
  await ready()
  await waitFor(() => expect(bridge.onShortcut).toHaveBeenCalled())
  await act(async () => { shortcut() })
  act(() => { queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, at(2)) })
  await act(async () => { answer('granted') })
  await waitFor(() => expect(ws().url).toContain('consent=7'))
})

it('a task whose chat went to another conversation opens nothing, and reads as closed', async () => {
  vi.spyOn(api, 'chatSlotPage').mockRejectedValue(new ApiError(404, 'slot not found'))
  await talking()
  await get({ type: 'tasks', tasks: [task('finished')] })
  await act(async () => { fireEvent.click(screen.getByTestId('live-talk-task')) })
  expect(api.chatSlotPage).toHaveBeenCalledWith('chat-7', 1, undefined, 'its-chat')
  expect(fx.forwardToMain).not.toHaveBeenCalled()
  expect(screen.getByTestId('live-talk-task')).toHaveAttribute('data-state', 'closed')
  expect(screen.getByTestId('live-talk-task')).toBeDisabled()
})

it('the cross says that it ends the conversation, and does', async () => {
  await talking()
  await get({ type: 'final', text: 'Fix the link' })
  const cross = screen.getByTestId('desktop-agent-hide')
  expect(cross).toHaveAccessibleName('End conversation')
  expect(cross).toHaveAccessibleDescription(/^End the conversation and hide\./)
  await act(async () => { fireEvent.click(cross) })
  await get(reply('1', 'Still here.'), speech('1', 'a'))
  expect(speaker.playing).toEqual([])
  expect(screen.getByTestId('desktop-agent-hide')).toHaveAccessibleName('Hide Ask Kiro Crew')
})

it("Speak replies is for the chat's replies: turned off, the voice speaks on", async () => {
  const { queryClient } = mount(state('idle', { duplex_voice: 'amazon-nova-sonic', voice_converses: true, speak_replies: true }), createTestStore())
  await ready()
  await waitFor(() => expect(bridge.onShortcut).toHaveBeenCalled())
  await act(async () => { shortcut() })
  await waitFor(() => expect(ws()).toBeDefined())
  await get({ type: 'ready' }, reply('1', 'It works on that.'), speech('1', 'a'))
  fx.stopSpeaking.mockClear()
  // A run beside it, to see that the page took the State.
  await act(async () => { queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('running', { duplex_voice: 'amazon-nova-sonic', voice_converses: true, speak_replies: false })) })
  await waitFor(() => expect(panel()).toHaveAttribute('data-live', 'true'))
  expect(fx.stopSpeaking).not.toHaveBeenCalled()
})

it('a failed read of the permissions is no alert while the voice speaks', async () => {
  window.computerUseGrantAPI = { state: vi.fn().mockRejectedValue(new Error('no')), ask: vi.fn(), openSettings: vi.fn() } as never
  try {
    await talking()
    await get(reply('1', 'It works on that.'), speech('1', 'a'), said('1'))
    const failed = await screen.findByTestId('permissions-read-error')
    expect(failed).not.toHaveAttribute('role')
    await act(async () => { speaker.all() })
    await waitFor(() => expect(failed).toHaveAttribute('role', 'alert'))
  } finally {
    delete window.computerUseGrantAPI
  }
})

it('a request of the panel that waits is told once the voice has spoken', async () => {
  const run = await talking()
  await get(reply('1', 'It works on that.'), speech('1', 'a'), said('1'))
  await run('running', { waiting: 1 })
  const waits = await screen.findByTestId('desktop-agent-waiting')
  expect(waits).not.toHaveAttribute('role')
  await act(async () => { speaker.all() })
  await waitFor(() => expect(waits).toHaveAttribute('role', 'status'))
})

it('typing in the field ends it, and the field keeps the words', async () => {
  await (await talking())('running')
  await get({ type: 'final', text: 'Fix the link' })
  type('No, wait')
  await get(reply('1', 'Still here.'), speech('1', 'a'))
  expect(ws().sent).toEqual([])
  expect(speaker.playing).toEqual([])
  expect(field().value).toBe('No, wait')
})

it('a connection lost while a run of the panel goes on has its Retry beside the line', async () => {
  await (await talking())('running')
  await act(async () => { stt.fails('lost', 'duplex_failed') })
  expect(screen.getByTestId('desktop-agent-voice-error')).toBeInTheDocument()
  fireEvent.click(screen.getByTestId('desktop-agent-voice-retry'))
  await waitFor(() => expect(VoiceSocket.all.filter(s => s.url.includes('converse=1'))).toHaveLength(2))
  expect(screen.queryByTestId('desktop-agent-voice-error')).toBeNull()
})

it("a card's page and a note under it are told after the voice", async () => {
  const store = createTestStore()
  await talking(store)
  await get(reply('1', 'It asks you two things.'), speech('1', 'a'), said('1'))
  act(() => {
    store.dispatch(setQuestionCard({ slot: SLOT, ask_id: 'q1', questions: ['Which note?', 'Which folder?'].map(question => ({ question, options: [{ label: 'One' }, { label: 'Two' }] })) } as never))
    store.dispatch(setQuestionNotice({ slot: SLOT, message: 'Your answer is back.' }))
  })
  fireEvent.click(await screen.findByRole('button', { name: 'Next question' }))
  const page = () => screen.getByTestId('compact-question-head').querySelector('[aria-live] > .sr-only')
  expect(screen.getByTestId('compact-question-text')).toHaveTextContent('Which folder?')
  expect(page()).toHaveTextContent('Which note?')
  expect(screen.getByTestId('pending-question-notice')).not.toHaveAttribute('role')
  await act(async () => { speaker.all() })
  await waitFor(() => expect(page()).toHaveTextContent('Which folder?'))
  expect(screen.getByTestId('pending-question-notice')).toHaveAttribute('role', 'status')
})

it("a failed answer to a task's step is no alert while the voice speaks", async () => {
  const store = createTestStore()
  vi.spyOn(api, 'answerQuestion').mockRejectedValue(new ApiError(500, 'busy'))
  await talking(store)
  act(() => {
    store.dispatch(setQuestionCard({ slot: 'chat-7', ask_id: 'q2', questions: [{ question: 'Run a script on this page?', options: [{ label: 'Allow' }, { label: 'Deny' }], choicesOnly: true }] } as never))
  })
  await get({ type: 'tasks', tasks: [task('permission')] }, reply('1', 'It waits for you.'), speech('1', 'a'), said('1'))
  fireEvent.click(await screen.findByRole('button', { name: 'Allow' }))
  fireEvent.click(screen.getByTestId('compact-question-submit'))
  const failed = await screen.findByTestId('pending-question-error')
  expect(failed).not.toHaveAttribute('role')
  await act(async () => { speaker.all() })
  await waitFor(() => expect(failed).toHaveAttribute('role', 'alert'))
})

it('after the end a task that was not over shows no state, since nobody tells of it', async () => {
  await talking()
  await get({ type: 'final', text: 'Fix the link' }, { type: 'tasks', tasks: [task('running'), task('finished', { id: 'task 2', slot: 'chat-8', name: 'Read it.' })] })
  expect(screen.getByRole('button', { name: 'Open Fix the link.: Working' })).toBeInTheDocument()
  await act(async () => { shortcut() })
  expect(screen.getByRole('button', { name: 'Fix the link.' })).toHaveAttribute('data-state', 'unknown')
  expect(screen.getByRole('button', { name: 'Open Read it.: Done' })).toBeInTheDocument()
})

it('shows what was said on a press, and a task opens its chat in the main window', async () => {
  await talking()
  expect(screen.queryByTestId('live-talk')).toBeNull()
  await get({ type: 'final', text: 'Fix the link' }, reply('1', 'I started that.', { sound: false }), { type: 'tasks', tasks: [task('finished')] })
  expect(screen.queryByTestId('live-talk-lines')).toBeNull()
  fireEvent.click(screen.getByTestId('live-talk-toggle'))
  expect(screen.getByTestId('live-talk-lines')).toHaveTextContent('YouFix the linkKiro CrewI started that.')
  fireEvent.click(screen.getByRole('button', { name: 'Open Fix the link.: Done' }))
  await waitFor(() => expect(fx.forwardToMain).toHaveBeenCalledWith({ path: '/chat', slotKey: 'chat-7', slotIdentity: 'its-chat', leaveSplit: true }))
})

it('says what was not pressed and is left to the person while the voice speaks, and after it', async () => {
  const run = await talking()
  const line = 'Press Send in Mail yourself. It was not pressed.'
  await get({ type: 'final', text: 'Send it', begins: true }, { type: 'left', what: 'Send', app: 'Mail' }, reply('1', 'Send is yours to press.'), speech('1', 'a'), said('1'))
  expect(screen.getByTestId('live-talk-left')).toHaveTextContent(line)
  await act(async () => { speaker.all() })
  expect(screen.getAllByText(line, { ignore: '.sr-only' })).toHaveLength(1)
  expect([ring(), mood()]).toEqual(['attention', 'waiting'])
  await waitFor(() => expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent(line))
  // Also in the row of the voice's own step, and only once.
  await run('running')
  expect(screen.getAllByText(line, { ignore: '.sr-only' })).toHaveLength(1)
  await run('idle')
  await get({ type: 'final', text: 'Open the calendar', begins: true })
  expect(screen.queryByText(line)).toBeNull()
})

it('says it beside the icon too, with nobody pointing at it, also under a sound of the room', async () => {
  fx.attends = false
  await talking()
  expect(screen.queryByTestId('desktop-agent-run-label')).toBeNull()
  await get({ type: 'final', text: 'Send it', begins: true }, { type: 'left', what: 'Send', app: 'Mail' }, reply('1', 'Send is yours to press.'), speech('1', 'a'), said('1'))
  const line = () => screen.getByTestId('desktop-agent-run-label')
  expect(line()).toHaveTextContent('Press Send in Mail yourself. It was not pressed.')
  await act(async () => { speaker.all() })
  expect(line()).toHaveTextContent('Press Send in Mail yourself. It was not pressed.')
  expect(talkLook({ lines: [], tasks: [], speaking: false, left: 'Send' }, true, false)).toMatchObject({ ring: 'hearing', status: 'desktopAgent.talk.left' })
  await get({ type: 'final', text: 'Open the calendar', begins: true })
  expect(screen.queryByTestId('desktop-agent-run-label')).toBeNull()
})

it('says that the wish is paused and not finished while the voice says "Done.", and long after its run is over', async () => {
  const run = await talking()
  const line = 'Paused in TextEdit, not finished. Say "go on" to finish.'
  await get({ type: 'final', text: 'Write the list', begins: true }, { type: 'left', what: 'TextEdit', paused: true }, reply('1', 'Done.'), speech('1', 'a'), said('1'))
  expect(screen.getByTestId('live-talk-paused')).toHaveTextContent(line)
  await act(async () => { speaker.all() })
  await run('idle')
  expect(screen.getAllByText(line, { ignore: '.sr-only' })).toHaveLength(1)
  expect([ring(), mood()]).toEqual(['paused', 'paused'])
  await waitFor(() => expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent(line))
  await get({ type: 'final', text: 'Go on', begins: true })
  expect(screen.queryByText(line)).toBeNull()
})

it('says beside the icon too that it is paused, with nobody pointing at it', async () => {
  fx.attends = false
  await talking()
  await get({ type: 'final', text: 'Write the list', begins: true }, { type: 'left', what: 'TextEdit', paused: true }, reply('1', 'Done.'), speech('1', 'a'), said('1'))
  await act(async () => { speaker.all() })
  expect(screen.getByTestId('desktop-agent-run-label')).toHaveTextContent('Paused in TextEdit, not finished. Say "go on" to finish.')
  await get({ type: 'final', text: 'Go on', begins: true })
  expect(screen.queryByTestId('desktop-agent-run-label')).toBeNull()
})

it('of two tasks pressed one after the other the last one opens, also when the first is found later', async () => {
  let found = () => {}
  vi.spyOn(api, 'chatSlotPage').mockImplementationOnce(() => new Promise(done => { found = () => done({ messages: [] } as never) }))
  await talking()
  await get({ type: 'tasks', tasks: [task('finished'), task('finished', { id: 'task 2', slot: 'chat-8', name: 'Read it.' })] })
  fireEvent.click(screen.getByRole('button', { name: 'Open Fix the link.: Done' }))
  fireEvent.click(screen.getByRole('button', { name: 'Open Read it.: Done' }))
  await waitFor(() => expect(fx.forwardToMain).toHaveBeenCalledTimes(1))
  await act(async () => { found() })
  expect(fx.forwardToMain.mock.calls.map(([intent]) => (intent as { slotKey: string }).slotKey)).toEqual(['chat-8'])
})

it('a press still counts as an earlier one after the panel folded to its icon meanwhile', async () => {
  localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'voice')
  let found = () => {}
  vi.spyOn(api, 'chatSlotPage').mockImplementationOnce(() => new Promise(done => { found = () => done({ messages: [] } as never) }))
  await talking()
  const tasks = { type: 'tasks', tasks: [task('finished'), task('finished', { id: 'task 2', slot: 'chat-8', name: 'Read it.' })] }
  await get(tasks)
  fireEvent.click(screen.getByRole('button', { name: 'Open Fix the link.: Done' }))
  fx.attends = false
  await get(tasks)
  await waitFor(() => expect(screen.queryByTestId('live-talk')).toBeNull())
  fx.attends = true
  await get(tasks)
  fireEvent.click(await screen.findByRole('button', { name: 'Open Read it.: Done' }))
  await waitFor(() => expect(fx.forwardToMain).toHaveBeenCalledTimes(1))
  await act(async () => { found() })
  expect(fx.forwardToMain).toHaveBeenCalledTimes(1)
})

it("shows a task's own approval card, and lets it go once it is answered", async () => {
  const store = createTestStore()
  await talking(store)
  act(() => {
    store.dispatch(appendSlotMessage({ slot: 'chat-7', message: { role: 'permission', content: 'Run command', cls: '', meta: { approval_id: 'r1', tool_input: 'rm notes.txt' } } as never }))
  })
  expect(screen.queryByTestId('desktop-agent-card-state')).toBeNull()
  await get({ type: 'final', text: 'Fix the link' })
  fireEvent.click(screen.getByTestId('live-talk-toggle'))
  expect(screen.getByTestId('live-talk-lines')).toBeInTheDocument()
  await get({ type: 'tasks', tasks: [task('permission')] })
  expect(await screen.findByTestId('desktop-agent-card-state')).toHaveTextContent('Needs your OK')
  // The room is the card's: its request and its buttons.
  expect(screen.getByTestId('live-talk-task')).toBeInTheDocument()
  expect(screen.queryByTestId('live-talk-lines')).toBeNull()
  await get({ type: 'tasks', tasks: [task('running')] })
  await waitFor(() => expect(screen.queryByTestId('desktop-agent-card-state')).toBeNull())
})

it("shows the card of a task's browser step, which comes as a question, and no other question of a task", async () => {
  const store = createTestStore()
  const answer = vi.spyOn(api, 'answerQuestion').mockRejectedValue(new ApiError(404, 'gone'))
  await talking(store)
  const ask = (ask_id: string, choicesOnly?: boolean) => act(() => {
    store.dispatch(setQuestionCard({ slot: 'chat-7', ask_id, questions: [{ question: 'Run a script on this page?', options: [{ label: 'Allow' }, { label: 'Deny' }], choicesOnly }] } as never))
  })
  ask('q1')
  await get({ type: 'tasks', tasks: [task('question')] })
  expect(screen.queryByTestId('desktop-agent-card-state')).toBeNull()
  ask('q2', true)
  await get({ type: 'tasks', tasks: [task('permission')] })
  expect(await screen.findByTestId('desktop-agent-card-state')).toHaveTextContent('Needs your OK')
  fireEvent.click(screen.getByRole('button', { name: 'Allow' }))
  fireEvent.click(screen.getByTestId('compact-question-submit'))
  expect(answer).toHaveBeenCalledWith('q2', { 'Run a script on this page?': 'Allow' })
  // Too late: the card goes, and the panel's own chat gets no word of it.
  await waitFor(() => expect(screen.queryByTestId('desktop-agent-card-state')).toBeNull())
  expect(screen.queryByDisplayValue('Allow')).toBeNull()
  const gone = () => screen.getByTestId('desktop-agent-step-gone')
  expect(gone()).toHaveTextContent('Fix the link. · Expired. The agent moved on.')
  // The next card does not take it away; the person does.
  ask('q3', true)
  expect(await screen.findByTestId('desktop-agent-card-state')).toHaveTextContent('Needs your OK')
  fireEvent.click(within(gone()).getByRole('button', { name: /dismiss/i }))
  expect(screen.queryByTestId('desktop-agent-step-gone')).toBeNull()
  // Also when the step's end takes the card before its answer is refused.
  let refuse = (_: Error) => {}
  answer.mockImplementationOnce(() => new Promise((_done, no) => { refuse = no }))
  fireEvent.click(screen.getByRole('button', { name: 'Allow' }))
  fireEvent.click(screen.getByTestId('compact-question-submit'))
  act(() => { store.dispatch(clearQuestionCard({ slot: 'chat-7', ask_id: 'q3' })) })
  await act(async () => refuse(new ApiError(404, 'gone')))
  expect(gone()).toHaveTextContent('Fix the link. · Expired. The agent moved on.')
})

it('names the task whose step it was, and says so when only the answer did not get there', async () => {
  const store = createTestStore()
  let refuse = (_: Error) => {}
  vi.spyOn(api, 'answerQuestion').mockImplementation(() => new Promise((_done, no) => { refuse = no }))
  await talking(store)
  const ask = (ask_id: string) => act(() => {
    store.dispatch(setQuestionCard({ slot: 'chat-7', ask_id, questions: [{ question: 'Run a script on this page?', options: [{ label: 'Allow' }, { label: 'Deny' }], choicesOnly: true }] } as never))
  })
  ask('q1')
  // The chat had another conversation before, which was a task too.
  await get({ type: 'tasks', tasks: [task('finished', { id: 'task 0', identity: 'before', name: 'Read it.' }), task('permission')] })
  fireEvent.click(await screen.findByRole('button', { name: 'Allow' }))
  fireEvent.click(screen.getByTestId('compact-question-submit'))
  // The next question takes the card's place while the answer is on its way: the first one still waits.
  ask('q2')
  await act(async () => refuse(new ApiError(503, 'busy')))
  expect(screen.getByTestId('desktop-agent-step-gone')).toHaveTextContent('Fix the link. · Couldn’t send your answer, and the agent is still waiting. Send it again.')
})

it("keeps the panel's own question before the card of a task", async () => {
  const store = createTestStore()
  await talking(store)
  const ask = (slot: string, question: string) => act(() => {
    store.dispatch(setQuestionCard({ slot, ask_id: slot, questions: [{ question, options: [{ label: 'Yes' }, { label: 'No' }] }] } as never))
  })
  act(() => {
    store.dispatch(appendSlotMessage({ slot: 'chat-7', message: { role: 'permission', content: 'Run command', cls: '', meta: { approval_id: 'r1', tool_input: 'rm notes.txt' } } as never }))
  })
  await get({ type: 'tasks', tasks: [task('permission')] })
  expect(await screen.findByTestId('desktop-agent-card-state')).toHaveTextContent('Needs your OK')
  ask(SLOT, 'Which folder?')
  expect(await screen.findByRole('button', { name: 'Yes' })).toBeInTheDocument()
})

it('looks like the panel itself with nobody speaking and nothing at work, and leaves the words to a run of its own', () => {
  const talk = { lines: [], tasks: [task('finished') as LiveTask], speaking: false }
  expect(talkLook(null, true, false)).toBeNull()
  expect(talkLook(talk, false, false)).toBeNull()
  expect(talkLook({ ...talk, speaking: true }, true, false)?.ring).toBe('speaking')
  expect(talkLook({ ...talk, speaking: true }, false, true)).toMatchObject({ ring: 'speaking', status: null })
  expect(talkLook(talk, true, false)?.ring).toBe('hearing')
})
