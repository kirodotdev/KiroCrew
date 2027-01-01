/** The conversation with a voice that talks by itself: what is heard, in which order, and what is not. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { BROKEN, installLiveVoiceFakes, LATE, machine, reply, said, speaker, speech, task, VoiceSocket } from '../test/liveVoiceFakes'
import { __resetClientSpeechForTests } from './clientSpeech'
import { HOLD_AFTER_MS, HOLD_MS, LiveConversation, MAX_FALSE_HOLDS, PLAYING_AGAIN_MS, READER_IDLE_MS, READER_REST_MS, READER_START_MS, readTasks, scriptLanguage, type LiveTalk } from './liveConversation'

vi.mock('../hooks/mic', () => ({ createLevelMeter: () => () => {} }))

let talk: LiveTalk
let live: LiveConversation
let ws: VoiceSocket
const flush = () => vi.advanceTimersByTimeAsync(0)
const readers = () => VoiceSocket.all.slice(1)
const lines = () => talk.lines.map(l => `${l.who}: ${l.text}${l.cut ? ' (cut)' : ''}`)
const playing = () => ws.sent.filter(f => f.type === 'playing').map(f => f.on)
const chinese = (id: string, text: string) => reply(id, text, { sound: false, spoken: text })

beforeEach(() => {
  vi.useFakeTimers()
  __resetClientSpeechForTests()
  installLiveVoiceFakes()
  live = new LiveConversation('amazon-nova-sonic', { onReady: () => {}, onTalk: t => { talk = t }, onSign: () => {}, onLevel: () => {} }, undefined, 7)
  live.socket()
  ws = VoiceSocket.all[0]
})
afterEach(() => {
  live.close()
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

describe('its own voice', () => {
  it('asks for the conversation, and plays each sentence as its sound comes', async () => {
    expect(ws.url).toMatch(/^ws:.*\/api\/computer-use\/desktop-agent\/voice\?provider=amazon-nova-sonic&converse=1&consent=7$/)
    ws.get({ type: 'final', text: 'Fix the link' }, { type: 'final', text: 'on the start page.' }, reply('1', 'I started that.'))
    await flush()
    expect(talk.speaking).toBe(true)
    ws.get(speech('1', 'a'), speech('1', 'b'), said('1'), reply('2', 'Anything else?'), speech('2', 'c'), said('2'))
    await flush()
    expect(speaker.playing.map(p => p.of)).toEqual(['a', 'b', 'c'])
    expect(talk.speaking).toBe(true)
    speaker.all()
    await flush()
    expect(talk.speaking).toBe(false)
    expect(lines()).toEqual(['person: Fix the link on the start page.', 'voice: I started that.', 'voice: Anything else?'])
    expect(playing()).toEqual([true, true, false])
  })

  it('is cut at once when the person speaks over it, and says which sentence was not heard whole', async () => {
    ws.get(reply('1', 'One.'), speech('1', 'a'), said('1'), reply('2', 'Two.'), speech('2', 'b'), speech('2', 'c'))
    await flush()
    speaker.next()
    ws.get(said('2', 'interrupted'))
    await flush()
    expect(speaker.playing).toEqual([])
    expect(talk.speaking).toBe(false)
    expect(lines()).toEqual(['voice: One.', 'voice: Two. (cut)'])
    ws.get(speech('2', 'late'))
    await flush()
    expect(speaker.playing).toEqual([])
    // The next sentence is heard.
    ws.get(reply('3', 'Yes?'), speech('3', 'd'))
    await flush()
    expect(speaker.playing.map(p => p.of)).toEqual(['d'])
  })

  it('stops on the button, which tells the gateway, and only while there is something to stop', async () => {
    live.hush()
    expect(ws.sent).toEqual([])
    ws.get(reply('1', 'One.'), speech('1', 'a'))
    await flush()
    live.hush()
    expect(ws.sent.map(f => f.type)).toEqual(['playing', 'interrupt', 'playing'])
    expect(speaker.playing).toEqual([])
  })

  it('shows and does not play what was on its way when it was stopped, until the gateway says that it knows', async () => {
    ws.get(reply('1', 'One.'), speech('1', 'a'))
    await flush()
    live.hush()
    ws.get(reply('2', 'Two.'), speech('2', 'b'), chinese('3', '三。'))
    await flush()
    expect(speaker.playing).toEqual([])
    expect(readers()).toEqual([])
    expect(talk.speaking).toBe(false)
    expect(lines()).toEqual(['voice: One. (cut)', 'voice: Two. (cut)', 'voice: 三。 (cut)'])
    // The person spoke at the same moment: that is told too, and does not answer the press.
    ws.get(said('3', 'interrupted'), reply('4', 'Four.'), speech('4', 'd'))
    await flush()
    expect(speaker.playing).toEqual([])
    ws.get({ ...said('4', 'interrupted'), asked: true }, reply('5', 'Five.'), speech('5', 'e'))
    await flush()
    expect(speaker.playing.map(p => p.of)).toEqual(['e'])
  })

  it('shows a sentence the redaction changed and lets nobody read it', async () => {
    ws.get(reply('1', 'Your token is ***.', { sound: false }))
    await flush()
    expect(lines()).toEqual(['voice: Your token is ***.'])
    expect(talk.speaking).toBe(false)
    expect(readers()).toEqual([])
    expect(machine.said).toEqual([])
  })
})

it('says again that it plays while one sentence takes long, and not after it', async () => {
  ws.get(reply('1', 'A long one.'), speech('1', 'a'), said('1'))
  await flush()
  await vi.advanceTimersByTimeAsync(3 * PLAYING_AGAIN_MS)
  expect(playing()).toEqual([true, true, true, true])
  speaker.all()
  await vi.advanceTimersByTimeAsync(2 * PLAYING_AGAIN_MS)
  expect(playing()).toEqual([true, true, true, true, false])
  ws.get(reply('2', 'Another.'), speech('2', 'b'), said('2', 'interrupted'))
  await vi.advanceTimersByTimeAsync(2 * PLAYING_AGAIN_MS)
  expect(playing().slice(5)).toEqual([true, false])
})

describe('sound that cannot be played', () => {
  it("is read by the computer's own voice, in its place", async () => {
    ws.get(reply('1', '**One.**', { spoken: 'One.' }), speech('1', BROKEN), said('1'), reply('2', 'Two.'), speech('2', 'b'), said('2'))
    await flush()
    expect(machine.said.map(s => s.text)).toEqual(['One.'])
    expect(speaker.playing).toEqual([])
    machine.end()
    await flush()
    expect(speaker.playing.map(p => p.of)).toEqual(['b'])
    ws.get(reply('3', 'Three.'), speech('3', 'c'), said('3'))
    await flush()
    expect(speaker.playing.map(p => p.of)).toEqual(['b', 'c'])
    speaker.all()
    await flush()
    expect(talk.speaking).toBe(false)
    expect(lines()).toEqual(['voice: **One.**', 'voice: Two.', 'voice: Three.'])
  })

  it('ends a sentence that was heard in part: no more of it plays, and the next one does', async () => {
    ws.get(reply('1', 'One, and more.'), speech('1', 'a'))
    await flush()
    ws.get(speech('1', BROKEN))
    await flush()
    ws.get(speech('1', 'more'), said('1'), reply('2', 'Two.'), speech('2', 'b'), said('2'))
    await flush()
    expect(speaker.playing.map(p => p.of)).toEqual(['b'])
    expect(machine.said).toEqual([])
    expect(lines()).toEqual(['voice: One, and more. (cut)', 'voice: Two.'])
  })

  it('has a sentence read that fails while the voice is held: nobody heard any of it', async () => {
    ws.get(reply('1', 'One.'))
    await flush()
    live.personSounds(true)
    await vi.advanceTimersByTimeAsync(HOLD_AFTER_MS)
    ws.get(speech('1', 'a'), speech('1', BROKEN), said('1'))
    await vi.advanceTimersByTimeAsync(HOLD_MS)
    expect(machine.said.map(s => s.text)).toEqual(['One.'])
    expect(lines()).toEqual(['voice: One.'])
  })

  it('is read before the sentence after it, also when that one has a reader', async () => {
    ws.get(reply('1', 'One.'), speech('1', BROKEN), said('1'), chinese('2', '二。'))
    await flush()
    expect(machine.said.map(s => s.text)).toEqual(['One.'])
    expect(readers()).toEqual([])
    machine.end()
    await flush()
    readers()[0].get({ type: 'ready' }, speech('2', 'er'), said('2'))
    await flush()
    expect(speaker.playing.map(p => p.of)).toEqual(['er'])
  })

  it('is read before the next one, also when its sound came from the reader', async () => {
    ws.get(chinese('1', '一。'), chinese('2', '二。'))
    const [reader] = readers()
    reader.get({ type: 'ready' }, speech('1', BROKEN), said('1'))
    await flush()
    expect(machine.said.map(s => s.text)).toEqual(['一。'])
    expect(reader.sent.filter(f => f.type === 'say')).toHaveLength(1)
    machine.end()
    await flush()
    expect(reader.sent.filter(f => f.type === 'say')).toHaveLength(2)
  })

  it('leaves a sentence that was heard in part, which the transcript says', async () => {
    ws.get(reply('1', 'One.'), speech('1', 'a'), said('1'), reply('2', 'Two.'), speech('2', 'b'))
    await flush()
    speaker.next()
    ws.get(speech('2', BROKEN), said('2'))
    await flush()
    expect(machine.said).toEqual([])
    expect(talk.speaking).toBe(false)
    expect(lines()).toEqual(['voice: One.', 'voice: Two. (cut)'])
  })

  it('is not said to be heard where the computer has no voice either', async () => {
    vi.stubGlobal('speechSynthesis', undefined)
    ws.get(reply('1', 'One.'), speech('1', BROKEN), said('1'))
    await flush()
    expect(talk.speaking).toBe(false)
    expect(lines()).toEqual(['voice: One. (cut)'])
  })
})

describe('the first sound of the person', () => {
  const talks = async (id: string) => { ws.get(reply(id, 'A long story.'), speech(id, 'a')); await flush() }
  const sound = async (ms = HOLD_AFTER_MS) => { live.personSounds(true); await vi.advanceTimersByTimeAsync(ms) }

  it('holds the voice before the gateway tells of it, and what it said is dropped then', async () => {
    await talks('1')
    // The meter tells of each new level of one sound.
    await sound(HOLD_AFTER_MS / 2)
    await sound(HOLD_AFTER_MS / 2 - 1)
    expect(speaker.held).toBe(false)
    await vi.advanceTimersByTimeAsync(1)
    expect(speaker.held).toBe(true)
    await vi.advanceTimersByTimeAsync(HOLD_MS / 2)
    ws.get(said('1', 'interrupted'))
    await flush()
    expect(speaker.playing).toEqual([])
    expect(speaker.held).toBe(false)
    // The next answer is heard.
    await talks('2')
    expect(speaker.playing).toHaveLength(1)
  })

  it('that was none lets the voice go on where it was, and a click does not hold it', async () => {
    await talks('1')
    await sound(HOLD_AFTER_MS / 2)
    expect(speaker.gain.value).toBeLessThan(0.5)
    live.personSounds(false)
    expect(speaker.gain.value).toBe(1)
    await vi.advanceTimersByTimeAsync(HOLD_AFTER_MS)
    expect(speaker.held).toBe(false)
    await sound()
    live.personSounds(false)
    expect(speaker.held).toBe(true)
    await vi.advanceTimersByTimeAsync(HOLD_MS)
    expect(speaker.held).toBe(false)
    expect(speaker.playing).toHaveLength(1)
    expect(talk.speaking).toBe(true)
  })

  it('holds nothing any more where the microphone hears the voice itself', async () => {
    await talks('1')
    for (let n = 0; n < MAX_FALSE_HOLDS; n += 1) await sound(HOLD_AFTER_MS + HOLD_MS)
    await sound()
    expect(speaker.held).toBe(false)
    // Speech the service hears stops it all the same.
    ws.get(said('1', 'interrupted'))
    await flush()
    expect(speaker.playing).toEqual([])
    // And the next reply starts anew.
    await talks('2')
    live.personSounds(false)
    await sound()
    expect(speaker.held).toBe(true)
  })

  it('does nothing while the voice says nothing', async () => {
    await sound()
    expect(speaker.held).toBe(false)
  })
})

describe('a language it cannot speak', () => {
  it('is read by the read-only session, opened only once it is needed', async () => {
    ws.get({ type: 'final', text: 'Good morning' }, reply('1', 'Hello.'), speech('1', 'a'), said('1'))
    await flush()
    expect(readers()).toEqual([])
    ws.get({ type: 'final', text: '早上好' })
    expect(readers()).toHaveLength(1)
    const [reader] = readers()
    expect(reader.url).toMatch(/voice\?provider=amazon-nova-sonic&consent=7$/)
    reader.get({ type: 'ready' })
    ws.get(chinese('2', '早上好。'))
    await flush()
    expect(reader.sent).toEqual([{ type: 'say', id: '2', text: '早上好。' }])
    reader.get({ ...speech('2', 'zao'), words: '早上好' }, said('2'))
    await flush()
    speaker.all()
    await flush()
    expect(speaker.heard).toEqual(['a', 'zao'])
    expect(talk.speaking).toBe(false)
    expect(machine.said).toEqual([])
  })

  it('opens no reader for a language the voice speaks itself', async () => {
    ws.get({ type: 'final', text: 'おはよう、世界' }, { type: 'final', text: '안녕' })
    await flush()
    expect(readers()).toEqual([])
  })

  it('sends quiet meanwhile, and lets the connection go when nothing is left to read', async () => {
    ws.get(chinese('1', '好。'))
    const [reader] = readers()
    reader.get({ type: 'ready' }, speech('1', 'hao'), said('1'))
    await vi.advanceTimersByTimeAsync(1_000)
    expect(reader.sound).toBeGreaterThan(5)
    speaker.all()
    await vi.advanceTimersByTimeAsync(READER_IDLE_MS)
    expect(reader.readyState).toBe(VoiceSocket.CLOSED)
    // It is there again for the next one.
    ws.get(chinese('2', '再见。'))
    await flush()
    expect(readers()).toHaveLength(2)
  })

  it("is read by the computer's own voice when the check of the words said no, after what plays", async () => {
    ws.get(chinese('1', '一。'), chinese('2', '二。'))
    const [reader] = readers()
    reader.get({ type: 'ready' }, speech('1', 'yi'), said('1'))
    await flush()
    reader.get(said('2', 'fallback'))
    await flush()
    expect(machine.said).toEqual([])
    speaker.all()
    await flush()
    expect(machine.said).toEqual([{ text: '二。', lang: 'zh-CN' }])
    expect(talk.speaking).toBe(true)
    machine.end()
    await flush()
    expect(talk.speaking).toBe(false)
  })

  it("is read by the computer's own voice when the reader does not start, and no start is tried for a while", async () => {
    ws.get(chinese('1', '一。'))
    await vi.advanceTimersByTimeAsync(READER_START_MS)
    expect(machine.said.map(s => s.text)).toEqual(['一。'])
    machine.end()
    ws.get(chinese('2', '二。'))
    await flush()
    expect(readers()).toHaveLength(1)
    expect(machine.said.map(s => s.text)).toEqual(['一。', '二。'])
    machine.end()
    await vi.advanceTimersByTimeAsync(READER_REST_MS)
    ws.get(chinese('3', '三。'))
    await flush()
    expect(readers()).toHaveLength(2)
  })

  it('is not read a second time when the connection broke in the middle of it', async () => {
    ws.get(chinese('1', '一二三。'))
    const [reader] = readers()
    reader.get({ type: 'ready' }, speech('1', 'yi'))
    reader.close()
    await flush()
    speaker.all()
    await flush()
    expect(machine.said).toEqual([])
    expect(talk.speaking).toBe(false)
    expect(lines()).toEqual(['voice: 一二三。 (cut)'])
  })

  it("is read as the gateway made it fit to be, by the computer's own voice too when no reader starts", async () => {
    ws.get(reply('1', '看[这里](https://example.com/a)。', { sound: false, spoken: '看这里。' }))
    await vi.advanceTimersByTimeAsync(READER_START_MS)
    expect(machine.said).toEqual([{ text: '看这里。', lang: 'zh-CN' }])
    expect(lines()).toEqual(['voice: 看[这里](https://example.com/a)。'])
  })

  it('goes on after a computer voice that never says that it ended', async () => {
    ws.get(chinese('1', '一。'))
    readers()[0].get({ type: 'ready' }, said('1', 'fallback'))
    ws.get(reply('2', 'Two.'), speech('2', 'b'), said('2'))
    await flush()
    expect(speaker.playing).toEqual([])
    await vi.advanceTimersByTimeAsync(10_000)
    expect(speaker.playing.map(p => p.of)).toEqual(['b'])
    // Nor does it speak later, and nobody says that it was heard.
    expect(window.speechSynthesis.cancel).toHaveBeenCalled()
    expect(lines()).toEqual(['voice: 一。 (cut)', 'voice: Two.'])
  })

  it("does not begin in the computer's own voice while the person makes a sound", async () => {
    ws.get(chinese('1', '一。'))
    readers()[0].get({ type: 'ready' })
    live.personSounds(true)
    await vi.advanceTimersByTimeAsync(HOLD_AFTER_MS)
    readers()[0].get(said('1', 'fallback'))
    await vi.advanceTimersByTimeAsync(HOLD_MS - 1)
    expect(machine.said).toEqual([])
    await vi.advanceTimersByTimeAsync(1)
    expect(machine.said.map(s => s.text)).toEqual(['一。'])
  })

  it('stops with an interruption, the reader and the computer voice too', async () => {
    ws.get(chinese('1', '一。'), chinese('2', '二。'))
    const [reader] = readers()
    reader.get({ type: 'ready' })
    ws.get(said('2', 'interrupted'))
    await flush()
    expect(reader.sent.at(-1)).toEqual({ type: 'interrupt' })
    expect(talk.speaking).toBe(false)
    expect(machine.said).toEqual([])
    expect(lines()).toEqual(['voice: 一。 (cut)', 'voice: 二。 (cut)'])
  })
})

describe('tells the gateway which of its sentences was played to the end', () => {
  const heard = () => ws.sent.filter(f => f.type === 'heard').map(f => f.id)
  const card = (id: string) => ws.get(reply(id, 'Task 1 wants to run the tests. Say go ahead to allow it.', { sound: false, spoken: 'Task 1 wants to run the tests. Say go ahead to allow it.', confirm: true }))

  it('once the last of its sound was heard, and before it says that it plays no more', async () => {
    card('1')
    readers()[0].get({ type: 'ready' }, speech('1', 'a'), speech('1', 'b'), said('1'))
    await flush()
    speaker.next()
    await flush()
    expect(heard()).toEqual([])
    speaker.next()
    await flush()
    expect(heard()).toEqual(['1'])
    expect(ws.sent.slice(-2).map(f => f.type)).toEqual(['heard', 'playing'])
  })

  it('not in a gap before the last piece of its sound is ready', async () => {
    card('1')
    readers()[0].get({ type: 'ready' }, speech('1', 'a'), speech('1', LATE), said('1'))
    await flush()
    speaker.next()
    await flush()
    expect(heard()).toEqual([])
    speaker.ready()
    await flush()
    expect(speaker.playing.map(p => p.of)).toEqual([LATE])
    speaker.next()
    await flush()
    expect(heard()).toEqual(['1'])
  })

  it('as the next one begins, and never for the voice of the model', async () => {
    card('1')
    ws.get(reply('2', 'Two.'), speech('2', 'c'), said('2'))
    readers()[0].get({ type: 'ready' }, speech('1', 'a'), said('1'))
    await flush()
    expect(heard()).toEqual([])
    speaker.next()
    await flush()
    expect(heard()).toEqual(['1'])
    speaker.all()
    await flush()
    expect(heard()).toEqual(['1'])
  })

  it('not when they spoke over it, or its sound was cut or never came', async () => {
    card('1')
    const [reader] = readers()
    reader.get({ type: 'ready' }, speech('1', 'a'), said('1'))
    await flush()
    ws.get(said('1', 'interrupted'))
    await flush()
    card('2')
    reader.get(speech('2', 'a'), said('2', 'failed'))
    await flush()
    speaker.all()
    await flush()
    card('3')
    reader.get(said('3'))
    await flush()
    expect(talk.speaking).toBe(false)
    expect(heard()).toEqual([])
  })

  it('not when a later piece of its sound failed, and from the computer voice when the first did', async () => {
    card('1')
    const [reader] = readers()
    reader.get({ type: 'ready' }, speech('1', 'a'), speech('1', BROKEN), said('1'))
    await flush()
    expect(talk.speaking).toBe(false)
    expect(machine.said).toEqual([])
    expect(heard()).toEqual([])
    card('2')
    reader.get(speech('2', BROKEN), said('2'))
    await flush()
    expect(heard()).toEqual([])
    machine.end()
    await flush()
    expect(heard()).toEqual(['2'])
  })

  it('not when its sound never came and the next one is heard', async () => {
    card('1')
    ws.get(reply('2', 'Two.'), speech('2', 'c'), said('2'))
    readers()[0].get({ type: 'ready' }, said('1'))
    await flush()
    expect(speaker.playing.map(p => p.of)).toEqual(['c'])
    speaker.all()
    await flush()
    expect(heard()).toEqual([])
  })

  it('only when it was asked to', async () => {
    ws.get(chinese('1', '一。'))
    readers()[0].get({ type: 'ready' }, speech('1', 'a'), said('1'))
    await flush()
    speaker.all()
    await flush()
    expect(talk.speaking).toBe(false)
    expect(heard()).toEqual([])
  })

  it('from the computer voice only when that read all of it', async () => {
    card('1')
    readers()[0].get({ type: 'ready' }, said('1', 'fallback'))
    await flush()
    machine.end()
    await flush()
    expect(heard()).toEqual(['1'])
    card('2')
    readers()[0].get(said('2', 'fallback'))
    await flush()
    machine.fail()
    await flush()
    card('3')
    readers()[0].get(said('3', 'fallback'))
    await flush()
    await vi.advanceTimersByTimeAsync(60_000)
    expect(talk.speaking).toBe(false)
    expect(heard()).toEqual(['1'])
  })
})

it('forgets the words of a sentence that is told once more', () => {
  ws.get({ type: 'final', text: 'Fix the' }, { type: 'again', keep: '' }, { type: 'final', text: 'Fix the link' })
  expect(lines()).toEqual(['person: Fix the link'])
  ws.get({ type: 'final', text: 'on the' }, { type: 'again', keep: 'Fix the link' }, { type: 'final', text: 'on the start page' })
  expect(lines()).toEqual(['person: Fix the link on the start page'])
  // News met their words: the voice spoke since, and another session hears the sentence again.
  ws.get(reply('1', 'The translation is done.', { sound: false }), { type: 'again', keep: '' }, { type: 'final', text: 'Fix the link' })
  expect(lines()).toEqual(['voice: The translation is done.', 'person: Fix the link'])
})

it('takes back only the last wish, also when the voice said nothing between two', () => {
  ws.get({ type: 'final', text: 'Stop talking', begins: true }, { type: 'final', text: 'fix the', begins: true })
  expect(lines()).toEqual(['person: Stop talking', 'person: fix the'])
  ws.get({ type: 'again', keep: '' }, { type: 'final', text: 'fix the link', begins: true })
  expect(lines()).toEqual(['person: Stop talking', 'person: fix the link'])
})

it('does not bring back what the gateway forgot as it closes', async () => {
  ws.get({ type: 'final', text: 'Good morning' }, reply('1', 'Good morning.'), speech('1', 'a'), { type: 'tasks', tasks: [task('running')] })
  await flush()
  live.forget()
  live.close()
  expect(talk).toEqual({ lines: [], tasks: [], speaking: false })
})

it('goes on from what was said before as long as the gateway remembers it, and hears of the tasks anew', () => {
  const before: LiveTalk = { lines: [{ id: 4, who: 'voice', text: 'Good morning.' }], tasks: [task('running')], speaking: false }
  const next = (resumes: boolean) => {
    const conversation = new LiveConversation('amazon-nova-sonic', { onReady: () => {}, onTalk: t => { talk = t }, onSign: () => {}, onLevel: () => {} }, before)
    conversation.socket()
    VoiceSocket.all.at(-1)!.get({ type: 'ready', resumes }, { type: 'final', text: 'Fix the link' })
    conversation.close()
    return { lines: talk.lines, tasks: talk.tasks }
  }
  expect(next(true)).toEqual({ lines: [...before.lines, { id: 5, who: 'person', text: 'Fix the link' }], tasks: [] })
  expect(next(false)).toEqual({ lines: [{ id: 5, who: 'person', text: 'Fix the link' }], tasks: [] })
})

it('keeps what was left to the person whatever the voice says, until their next wish', () => {
  ws.get({ type: 'ready' }, { type: 'final', text: 'Send it', begins: true }, { type: 'left', what: 'Send', app: 'Mail' }, reply('1', 'Send is yours to press.', { sound: false }))
  expect(talk).toMatchObject({ left: 'Send', leftIn: 'Mail' })
  ws.get({ type: 'ready', resumes: true }, { type: 'final', text: 'to Dana' })
  expect(talk.left).toBe('Send')
  ws.get({ type: 'final', text: 'Open the calendar', begins: true })
  expect(talk.left).toBeUndefined()
  ws.get({ type: 'left', what: 'Pay now' }, { type: 'ready', resumes: false })
  expect(talk.left).toBeUndefined()
})

it('keeps the app of a wish that the person paused until their next one, also when the voice says that it is done', () => {
  ws.get({ type: 'ready' }, { type: 'final', text: 'Write the list', begins: true }, { type: 'left', what: 'TextEdit', paused: true }, reply('1', 'Done.', { sound: false }))
  expect(talk).toMatchObject({ paused: 'TextEdit' })
  expect(talk.left).toBeUndefined()
  ws.get({ type: 'ready', resumes: true }, { type: 'final', text: 'and tea' })
  expect(talk.paused).toBe('TextEdit')
  ws.get({ type: 'final', text: 'Go on', begins: true })
  expect(talk.paused).toBeUndefined()
  ws.get({ type: 'left', what: 'TextEdit', paused: true }, { type: 'ready', resumes: false })
  expect(talk.paused).toBeUndefined()
})

it('keeps the words from before a lost connection when a sentence after it is told once more', () => {
  const before: LiveTalk = { lines: [{ id: 0, who: 'person', text: 'Good morning' }], tasks: [], speaking: false }
  const conversation = new LiveConversation('amazon-nova-sonic', { onReady: () => {}, onTalk: t => { talk = t }, onSign: () => {}, onLevel: () => {} }, before)
  conversation.socket()
  const next = VoiceSocket.all.at(-1)!
  next.get({ type: 'ready', resumes: true }, { type: 'final', text: 'Fix the' }, { type: 'again', keep: '' }, { type: 'final', text: 'Fix the link' })
  expect(lines()).toEqual(['person: Good morning', 'person: Fix the link'])
  next.get({ type: 'again', keep: '' })
  next.get({ type: 'again', keep: '' })
  expect(lines()).toEqual(['person: Good morning'])
  conversation.close()
})

it('keeps the tasks as they are told and drops a row that is none', () => {
  ws.get({ type: 'tasks', tasks: [task('running'), task('exploded'), null, { id: 'task 3' }] })
  expect(talk.tasks).toEqual([task('running')])
  expect(readTasks('nothing')).toEqual([])
  expect(readTasks([{ ...task('running'), identity: undefined }])).toEqual([])
})

it('leaves nothing open and nothing playing once it is closed', async () => {
  ws.get(chinese('1', '一。'), reply('2', 'Two.'), speech('2', 'b'))
  readers()[0].get({ type: 'ready' }, speech('1', 'yi'))
  await flush()
  live.close()
  await flush()
  expect(readers()[0].readyState).toBe(VoiceSocket.CLOSED)
  expect(speaker.playing).toEqual([])
  ws.get(reply('3', 'Three.'), speech('3', 'c'))
  await flush()
  expect(speaker.playing).toEqual([])
})

it.each([['早上好', 'zh-CN'], ['おはよう、世界', 'ja-JP'], ['안녕', 'ko-KR'], ['Good morning', '']])('names the language of %s by its script', (text, language) => {
  expect(scriptLanguage(text)).toBe(language)
})
