/**
 * When the desktop agent's panel gives the keyboard back to the window the person was in
 * (`useKeysBack`): once a run has no use for it here, never while something here can be
 * typed in or a key is down, and never what the person began meanwhile. And what a click on
 * the panel is after that: a click as any other while nothing was pressed anywhere since,
 * else the one that only brings the keys, as with no count of the presses.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, renderHook } from '@testing-library/react'
import { api } from '../../api/client'
import { COUNT_WAIT_MS, useKeysBack, type KeysBackInputs } from './useKeysBack'

const giveKeys = vi.fn()
const letGo = vi.fn()
let pressed = 7
/** What the gateway says of the presses. */
let count: () => Promise<number | null>
let windowHasKeys = true
const CARD: KeysBackInputs = { works: true, cardUp: true, words: false, sent: 0, attention: { attended: true, held: false, letGo }, giveKeys }
const FREE: KeysBackInputs = { ...CARD, cardUp: false }
const IDLE: KeysBackInputs = { ...FREE, works: false }
/** Words in the field of a run, which holds the panel. */
const HELD: KeysBackInputs = { ...FREE, words: true, attention: { ...FREE.attention, held: true } }
const field = document.createElement('input')

/** Mounts it and lets the count be answered. */
async function mount(first: KeysBackInputs) {
  const view = renderHook((props: KeysBackInputs) => useKeysBack(props), { initialProps: first })
  await settle()
  return {
    set: async (next: KeysBackInputs) => { view.rerender(next); await settle() },
    click: () => view.result.current.keysStillHere,
    lend: () => view.result.current.lendKeys(),
  }
}
const settle = () => act(async () => { await vi.advanceTimersByTimeAsync(0) })
const click = (detail = 1) => fireEvent.click(document.body, { detail })
const keyDown = (key = 'Enter') => fireEvent.keyDown(document.body, { key, code: key })
const keyUp = (key = 'Enter') => fireEvent.keyUp(document.body, { key, code: key })

beforeEach(() => {
  vi.useFakeTimers()
  giveKeys.mockReset()
  letGo.mockReset()
  pressed = 7
  count = async () => pressed
  windowHasKeys = true
  document.body.append(field)
  vi.spyOn(document, 'hasFocus').mockImplementation(() => windowHasKeys)
  vi.spyOn(api, 'desktopAgentPresses').mockImplementation(() => count())
})
afterEach(() => {
  field.remove()
  vi.useRealTimers()
  vi.restoreAllMocks()
})

describe('useKeysBack: the panel gives the keys back', () => {
  it('once the card is gone', async () => {
    const { set } = await mount(CARD)
    expect(giveKeys).not.toHaveBeenCalled()
    await set(FREE)
    expect(giveKeys).toHaveBeenCalledTimes(1)
  })

  it('and as the person leaves the panel', async () => {
    const { set } = await mount(FREE)
    giveKeys.mockClear()
    await set({ ...FREE, attention: { ...FREE.attention, attended: false } })
    expect(giveKeys).toHaveBeenCalledTimes(1)
  })

  it.each<[string, KeysBackInputs]>([
    ['the field has words', { ...FREE, words: true }],
    ['the person holds the panel', { ...FREE, attention: { ...FREE.attention, held: true } }],
    ['no run goes on', IDLE],
    ['another card came', CARD],
  ])('not while %s', async (_what, next) => {
    const { set } = await mount(CARD)
    await set(next)
    expect(giveKeys).not.toHaveBeenCalled()
  })

  it('not without the keys', async () => {
    windowHasKeys = false
    await mount(FREE)
    expect(giveKeys).not.toHaveBeenCalled()
  })

  it('lets go of a panel the person held once they answered with a click, not with a key, nor with words in the field', async () => {
    const held = { ...CARD, attention: { ...CARD.attention, held: true } }
    const { set } = await mount(held)
    keyDown()
    click(0)
    await set({ ...held, cardUp: false })
    expect(letGo).not.toHaveBeenCalled()
    await set(held)
    click()
    await set({ ...held, cardUp: false, words: true })
    expect(letGo).not.toHaveBeenCalled()
    await set(held)
    click()
    await set({ ...held, cardUp: false })
    expect(letGo).toHaveBeenCalledTimes(1)
  })

  it.each<[string, () => void]>([
    ['Enter', () => { fireEvent.keyDown(field, { key: 'Enter', code: 'Enter' }) }],
    ['a click on Send', () => click()],
    ['a click on Send, and then one on a button', () => { click(); click() }],
    ['a click on Send, after which the page itself gave the field the focus', () => { click(); fireEvent.focusIn(field) }],
  ])('lets go of the field once what it held was sent by %s', async (_what, sends) => {
    const { set } = await mount(HELD)
    fireEvent.keyDown(field, { key: 'a', code: 'KeyA' })
    sends()
    await set({ ...HELD, words: false })
    expect(letGo).not.toHaveBeenCalled()
    await set({ ...HELD, words: false, sent: 1 })
    expect(letGo).toHaveBeenCalledTimes(1)
  })

  it.each<[string, () => void, Partial<KeysBackInputs>]>([
    ['the person typed in it again and took that back', () => { fireEvent.keyDown(field, { key: 'Backspace', code: 'Backspace' }) }, {}],
    ['the person clicked it again', () => { fireEvent.click(field, { detail: 1 }) }, {}],
    ['the person went back to it with Tab', () => { keyDown('Tab'); fireEvent.focusIn(field) }, {}],
    ['it has the next words', () => {}, { words: true }],
    ['nothing runs and nothing waits', () => {}, { works: false }],
  ])('keeps the field when %s before the send was through', async (_what, meanwhile, next) => {
    const { set } = await mount(HELD)
    fireEvent.keyDown(field, { key: 'Enter', code: 'Enter' })
    await set({ ...HELD, words: false })
    meanwhile()
    await set({ ...HELD, words: false, sent: 1, ...next })
    expect(letGo).not.toHaveBeenCalled()
  })

  it('once an answer typed for the card was sent, also when the card goes after that', async () => {
    const { set } = await mount({ ...CARD, words: true })
    fireEvent.keyDown(field, { key: 'Enter', code: 'Enter' })
    fireEvent.keyUp(field, { key: 'Enter', code: 'Enter' })
    await set({ ...CARD, sent: 1 })
    await set({ ...FREE, sent: 1 })
    expect(giveKeys).toHaveBeenCalledTimes(1)
  })

  it('not once a key or a screen reader answered the card, until the person leaves the panel', async () => {
    const { set } = await mount(CARD)
    for (const answers of [() => { keyDown(); keyUp() }, () => { click(0) }]) {
      await set(CARD)
      answers()
      await set(FREE)
      expect(giveKeys).not.toHaveBeenCalled()
    }
    await set({ ...FREE, attention: { ...FREE.attention, attended: false } })
    expect(giveKeys).toHaveBeenCalledTimes(1)
  })

  it('waits for a key that is down, whose repeats would go to the other window', async () => {
    const { set } = await mount(IDLE)
    keyDown()
    await set(FREE)
    expect(giveKeys).not.toHaveBeenCalled()
    keyUp()
    await settle()
    expect(giveKeys).toHaveBeenCalledTimes(1)
  })

  it('waits for the last of the keys, and for none whose end macOS does not tell', async () => {
    const { set } = await mount(IDLE)
    keyDown('CapsLock')
    keyDown('Shift')
    keyDown('Meta')
    keyDown('v')
    await set(FREE)
    keyUp('Meta')
    await settle()
    expect(giveKeys).not.toHaveBeenCalled()
    keyUp('Shift')
    await settle()
    expect(giveKeys).toHaveBeenCalledTimes(1)
  })

  it('keeps them once the person began to type while the presses were counted', async () => {
    let answer = (_count: number) => {}
    count = () => new Promise(resolve => { answer = resolve })
    const { set } = await mount(CARD)
    await set(FREE)
    await set({ ...FREE, words: true })
    answer(7)
    await settle()
    expect(giveKeys).not.toHaveBeenCalled()
  })

  it('waits for the count no longer than COUNT_WAIT_MS', async () => {
    count = () => new Promise(() => {})
    const { click: comes } = await mount(FREE)
    await act(async () => { await vi.advanceTimersByTimeAsync(COUNT_WAIT_MS - 1) })
    expect(giveKeys).not.toHaveBeenCalled()
    await act(async () => { await vi.advanceTimersByTimeAsync(1) })
    expect(giveKeys).toHaveBeenCalledTimes(1)
    expect(comes()()).toBeNull()
  })

  it('does nothing in an app that predates it', async () => {
    await mount({ ...FREE, giveKeys: undefined })
    expect(api.desktopAgentPresses).not.toHaveBeenCalled()
  })
})

describe('useKeysBack: the click that brings the keys again', () => {
  it('is a click as any other when it is the only press since the panel gave them back', async () => {
    const { click: comes } = await mount(FREE)
    pressed = 8
    await expect(comes()()).resolves.toBe(true)
  })

  it('is one too when a busy computer counts late', async () => {
    count = () => new Promise(resolve => { setTimeout(() => resolve(pressed), 500) })
    const { click: comes } = await mount(FREE)
    await act(async () => { await vi.advanceTimersByTimeAsync(500) })
    expect(giveKeys).toHaveBeenCalledTimes(1)
    pressed = 8
    const goes = comes()()
    await act(async () => { await vi.advanceTimersByTimeAsync(500) })
    await expect(goes).resolves.toBe(true)
  })

  it.each<[string, () => void]>([
    ['the person clicked or typed elsewhere', () => { pressed = 9 }],
    ['the count can not be read', () => { count = async () => null }],
    ['the gateway does not answer', () => { count = async () => { throw new Error('gone') } }],
    ['the count began anew', () => { pressed = 1 }],
  ])('only brings the keys when %s', async (_what, meanwhile) => {
    const { click: comes } = await mount(FREE)
    meanwhile()
    await expect(comes()()).resolves.toBe(false)
  })

  it('only brings the keys when the person took them away, and once they were back', async () => {
    const { click: comes, set } = await mount(CARD)
    expect(comes()()).toBeNull()
    await set(FREE)
    pressed = 8
    await expect(comes()()).resolves.toBe(true)
    pressed = 9
    expect(comes()()).toBeNull()
  })
})

describe('useKeysBack: keys on loan to one press', () => {
  it.each([['with a card up', CARD], ['with words in the field', HELD]])('go back as it ends, %s, and the next click is as any other', async (_what, run) => {
    const { click: comes, lend } = await mount(run)
    const giveBack = lend()
    await settle()
    expect(giveKeys).not.toHaveBeenCalled()
    giveBack(0)
    expect(giveKeys).toHaveBeenCalledTimes(1)
    pressed = 8
    await expect(comes()()).resolves.toBe(true)
  })

  it('the count holds what the person pressed here meanwhile, and nothing pressed elsewhere', async () => {
    const { click: comes, lend } = await mount(CARD)
    const giveBack = lend()
    await settle()
    giveBack(1)
    pressed = 9
    await expect(comes()()).resolves.toBe(true)
    const again = lend()
    await settle()
    again(1)
    pressed = 12
    await expect(comes()()).resolves.toBe(false)
  })

  it('a count that is not here as the press ends is none', async () => {
    let answer = (_count: number) => {}
    const { click: comes, lend } = await mount(CARD)
    count = () => new Promise(resolve => { answer = resolve })
    const giveBack = lend()
    giveBack(0)
    expect(giveKeys).toHaveBeenCalledTimes(1)
    answer(7)
    await settle()
    expect(comes()()).toBeNull()
  })

  it('go back with no count while no run works', async () => {
    const { click: comes, lend } = await mount(IDLE)
    const giveBack = lend()
    await settle()
    giveBack(0)
    expect(giveKeys).toHaveBeenCalledTimes(1)
    expect(api.desktopAgentPresses).not.toHaveBeenCalled()
    expect(comes()()).toBeNull()
  })
})
