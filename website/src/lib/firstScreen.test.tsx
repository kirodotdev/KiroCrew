import { act, cleanup, render } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { EarlyChat } from '../api/earlyChat'
import { __setFeaturePreviewLockKnownForTests } from '../utils/editionLocks'
import { SETUP_COMPLETE_KEY } from '../utils/setupComplete'
import AfterFirstScreen from '../components/AfterFirstScreen'
import {
  FIRST_CHAT_WAIT_MS, beginFirstScreen, firstScreenOver, noteFirstChatSettled, noteFirstScreenStatus,
  noteSocketSettled, onFirstScreenOver, useFirstChatShown,
} from './firstScreen'

type W = Window & { __mcFirstChat?: EarlyChat; __mcShortList?: Promise<Response> }
const page = window as W

/** A request `index.html` has out, answered by the test. */
function pending() {
  let answer!: (response: Response) => void
  let fail!: (error: unknown) => void
  const promise = new Promise<Response>((resolve, reject) => { answer = resolve; fail = reject })
  promise.catch(() => undefined)
  return { promise, answer, fail }
}
const reply = (status = 200, headers: Record<string, string> = {}) => new Response('{}', { status, headers })
const STARTING = { 'X-Crew-Start': '1' }
/** Lets the promise callbacks of an answer run. */
const settle = () => act(async () => { await Promise.resolve() })

let list: ReturnType<typeof pending>
let chat: ReturnType<typeof pending>

/** A load of the chat page by a browser that knows its chat. */
function load() {
  page.__mcShortList = list.promise
  page.__mcFirstChat = { key: 'chat-1', query: '', answer: chat.promise }
  beginFirstScreen()
}

beforeEach(() => {
  vi.useFakeTimers()
  localStorage.setItem(SETUP_COMPLETE_KEY, '1')
  __setFeaturePreviewLockKnownForTests(true)
  list = pending()
  chat = pending()
  window.history.replaceState(null, '', '/chat')
})
afterEach(() => {
  cleanup()
  vi.useRealTimers()
  vi.unstubAllGlobals()
  localStorage.clear()
  delete page.__mcShortList
  delete page.__mcFirstChat
  window.history.replaceState(null, '', '/')
})

describe('which loads have a first screen to wait for', () => {
  it('one that opens a chat it knows', () => {
    load()
    expect(firstScreenOver()).toBe(false)
  })

  it('no installed app that goes on to the page it showed last', () => {
    window.history.replaceState(null, '', '/members/ada')
    load()
    expect(firstScreenOver()).toBe(true)
  })

})

describe.each([
  ['a browser that remembers no chat', () => { page.__mcShortList = list.promise; beginFirstScreen() }],
  ['a browser that has not seen a finished setup', () => { localStorage.removeItem(SETUP_COMPLETE_KEY); load() }],
  ['a browser that still has to ask what it may show', () => { __setFeaturePreviewLockKnownForTests(false); load() }],
])('%s waits for the start of a gateway and for no chat', (_who, open) => {
  beforeEach(open)

  it('is over once the list says that the gateway is up', async () => {
    expect(firstScreenOver()).toBe(false)
    list.answer(reply())
    await settle()
    expect(firstScreenOver()).toBe(true)
  })

  it('is over when nobody answers', async () => {
    list.fail(new TypeError('Failed to fetch'))
    await settle()
    expect(firstScreenOver()).toBe(true)
  })

  it('is over when the list takes long', () => {
    vi.advanceTimersByTime(FIRST_CHAT_WAIT_MS)
    expect(firstScreenOver()).toBe(true)
  })

  it('is over with the socket of a gateway that was starting', async () => {
    list.answer(reply(200, STARTING))
    await settle()
    vi.advanceTimersByTime(10 * FIRST_CHAT_WAIT_MS)
    expect(firstScreenOver()).toBe(false)
    noteSocketSettled()
    expect(firstScreenOver()).toBe(true)
  })

  it('is over when the socket opened before that list came', async () => {
    noteSocketSettled()
    list.answer(reply(200, STARTING))
    await settle()
    expect(firstScreenOver()).toBe(true)
  })
})

describe('with a gateway that is up', () => {
  beforeEach(async () => { load(); list.answer(reply()); await settle() })

  it('ends when the chat is on screen', () => {
    noteFirstChatSettled()
    expect(firstScreenOver()).toBe(true)
  })

  it('does not wait for the socket', () => {
    noteSocketSettled()
    expect(firstScreenOver()).toBe(false)
  })

  it('ends when the remembered chat is gone', async () => {
    chat.answer(reply(404))
    await settle()
    expect(firstScreenOver()).toBe(true)
  })

  it('goes on while the gateway rebuilds that chat', async () => {
    chat.answer(reply(409))
    await settle()
    expect(firstScreenOver()).toBe(false)
  })

  it('ends when nobody answers the chat', async () => {
    chat.fail(new TypeError('Failed to fetch'))
    await settle()
    expect(firstScreenOver()).toBe(true)
  })

  it('ends at a press or a key anywhere but the composer', () => {
    const composer = document.createElement('div')
    composer.setAttribute('data-composer-input', '')
    const text = composer.appendChild(document.createElement('p'))
    const other = document.createElement('button')
    document.body.replaceChildren(composer, other)
    text.dispatchEvent(new Event('pointerdown', { bubbles: true }))
    text.dispatchEvent(new Event('keydown', { bubbles: true }))
    expect(firstScreenOver()).toBe(false)
    other.dispatchEvent(new Event('pointerdown', { bubbles: true }))
    expect(firstScreenOver()).toBe(true)
    document.body.replaceChildren()
  })

  it('ends after a while when no event answers for the chat', () => {
    vi.advanceTimersByTime(FIRST_CHAT_WAIT_MS - 1)
    expect(firstScreenOver()).toBe(false)
    vi.advanceTimersByTime(1)
    expect(firstScreenOver()).toBe(true)
  })
})

describe('with a gateway that is still loading itself', () => {
  beforeEach(async () => { load(); list.answer(reply(200, STARTING)); await settle() })

  it('waits for the socket, whatever the chat, the clock or the person do', () => {
    noteFirstChatSettled()
    document.body.dispatchEvent(new Event('pointerdown', { bubbles: true }))
    vi.advanceTimersByTime(10 * FIRST_CHAT_WAIT_MS)
    expect(firstScreenOver()).toBe(false)
    noteSocketSettled()
    expect(firstScreenOver()).toBe(true)
  })

  it('then waits for a chat that is not on screen yet, for its own time', () => {
    vi.advanceTimersByTime(10 * FIRST_CHAT_WAIT_MS)
    noteSocketSettled()
    vi.advanceTimersByTime(FIRST_CHAT_WAIT_MS - 1)
    expect(firstScreenOver()).toBe(false)
    vi.advanceTimersByTime(1)
    expect(firstScreenOver()).toBe(true)
  })
})

describe('what ends it wherever it stands', () => {
  it.each([401, 403])('a list refused with %s', async (status) => {
    load()
    list.answer(reply(status))
    await settle()
    expect(firstScreenOver()).toBe(true)
  })

  it.each([401, 403])('another read refused with %s during the start', async (status) => {
    load()
    list.answer(reply(200, STARTING))
    await settle()
    noteFirstScreenStatus(200)
    expect(firstScreenOver()).toBe(false)
    noteFirstScreenStatus(status)
    expect(firstScreenOver()).toBe(true)
  })
})

it('a socket that settled before the list came leaves no start to wait for', async () => {
  load()
  noteSocketSettled()
  list.answer(reply(200, STARTING))
  await settle()
  vi.advanceTimersByTime(FIRST_CHAT_WAIT_MS)
  expect(firstScreenOver()).toBe(true)
})

it('tells its listeners once, and not one that has stopped', () => {
  const told = vi.fn()
  const stopped = vi.fn()
  const stop = onFirstScreenOver(told)
  onFirstScreenOver(stopped)()
  load()
  noteFirstChatSettled()
  noteFirstScreenStatus(401)
  expect(told).toHaveBeenCalledTimes(1)
  expect(stopped).not.toHaveBeenCalled()
  stop()
})

it('a pane counts as shown after its paint, not when it renders', () => {
  const frames: Array<() => void> = []
  vi.stubGlobal('requestAnimationFrame', (frame: () => void) => frames.push(frame))
  const Pane = ({ shown }: { shown: boolean }) => { useFirstChatShown(shown); return null }
  load()
  const view = render(<Pane shown={false} />)
  expect(frames).toEqual([])
  view.rerender(<Pane shown />)
  expect(firstScreenOver()).toBe(false)
  // The browser runs the frame's callbacks, paints, then runs the next task.
  act(() => { for (const frame of frames) frame() })
  expect(firstScreenOver()).toBe(false)
  act(() => { vi.advanceTimersByTime(0) })
  expect(firstScreenOver()).toBe(true)
})

it('mounts the later layers once it is over', () => {
  load()
  const view = render(<AfterFirstScreen><p>later</p></AfterFirstScreen>)
  expect(view.container.textContent).toBe('')
  act(() => noteFirstChatSettled())
  expect(view.container.textContent).toBe('later')
})
