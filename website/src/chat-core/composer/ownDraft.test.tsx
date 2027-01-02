import { createRef, useState } from 'react'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import ChatInput from '../../components/ChatInput'
import { SlotProvider } from '../../providers/SlotContext'
import { editField } from '../../test/editField'
import { renderWithProviders } from '../../test/helpers'
import { stubStripHeights } from '../../test/stripHeights'
import { Composer, type ComposerHandle } from './Composer'

const OPEN = 'open localhost:5173'
const OPTION = 'open localhost:1'

/** A composer as a page mounts it, driven by what reaches it: `by` is an edit in the field with the
 *  browser's own name for what made it, `page` is a set by the page. */
function composer(name = 'Message input') {
  const handle = createRef<ComposerHandle>()
  let set: (text: string) => void = () => {}
  function Field({ chat }: { chat: string }) {
    const [text, setText] = useState('')
    set = setText
    return (
      <SlotProvider slotId={chat}>
        <Composer ref={handle} slotKey={chat} value={text} onChange={setText} capabilities={{ voice: false }}>
          <ChatInput value={text} onChange={setText} onSend={() => {}} connected inputAriaLabel={name} sendOnEnter="enter-ctrl-newline" />
        </Composer>
      </SlotProvider>
    )
  }
  const el = () => screen.getByLabelText(name) as HTMLTextAreaElement
  return {
    Field,
    el,
    by(how: string, text: string) { editField(el(), text, how); return this },
    types(text: string) { return this.by('insertText', text) },
    clears() { return this.by('deleteContentBackward', '') },
    page(text: string) { act(() => set(text)); return this },
    key(key: string, mods: KeyboardEventInit = {}) { fireEvent.keyDown(el(), { key, ...mods }); return this },
    typed: () => handle.current!.ownText(el().value),
  }
}
type One = ReturnType<typeof composer>

function mount() {
  const one = composer()
  return { one, ...renderWithProviders(<one.Field chat="chat-1" />) }
}

beforeEach(() => { stubStripHeights(); localStorage.clear() })
afterEach(() => {
  vi.unstubAllGlobals()
  delete (document as { execCommand?: unknown }).execCommand
})

it.each<[string, (c: One) => One]>([
  ['typed', c => c.types('open').types(OPEN)],
  ['pasted', c => c.by('insertFromPaste', OPEN)],
  ['dropped, corrected and cut', c => c.by('insertFromDrop', 'opne localhost:5173 now').by('insertReplacementText', `${OPEN} now`).by('deleteByCut', OPEN)],
  ['composed', c => c.by('insertCompositionText', 'da').by('insertCompositionText', '打开 localhost:5173')],
  ['with a line break of the send key\'s other half', c => c.types('open').key('Enter', { ctrlKey: true }).types('open\nlocalhost:5173')],
  ['with a list line the composer began', c => c.types('- open').key('Enter', { ctrlKey: true }).types('- open\n- localhost:5173')],
  ['in a field that held the page\'s text before', c => c.page(OPTION).clears().types(OPEN)],
  ['in a field the page emptied', c => c.page(OPTION).page('').types(OPEN)],
])('a draft is the person\'s own: %s', (_how, write) => {
  const { one } = mount()
  write(one)
  expect(one.el().value).toContain('localhost:5173')
  expect(one.typed()).toBe(one.el().value)
})

it.each<[string, (c: One) => One]>([
  ['the page wrote it', c => c.page(OPTION)],
  ['the person went on after it', c => c.page('localhost:1').types('localhost:12')],
  ['the page added to what they wrote', c => c.types('open').page(OPTION)],
  ['they typed the rest of an address', c => c.types('open').page('open localhost:').types(OPTION)],
  ['they took a part of it out', c => c.page(`${OPTION} now`).by('deleteByCut', OPTION)],
  ['they typed over all of it', c => c.page(OPTION).types('localhost:12')],
  ['the page put their own words back', c => c.types(OPTION).page('').page(OPTION)],
  ['an undo brought it back', c => c.page(OPTION).clears().by('historyUndo', OPTION)],
  ['they went on after an undo brought it back', c => c.page(OPTION).clears().by('historyUndo', OPTION).types(`${OPTION}2`)],
  ['a redo brought it back', c => c.types(OPTION).by('historyUndo', '').by('historyRedo', OPTION)],
  ['the composer\'s own undo brought it back', c => c.page(OPTION).clears().key('z', { ctrlKey: true })],
  ['a script wrote into the field', c => { fireEvent.change(c.el(), { target: { value: OPTION } }); return c }],
])('a draft is not the person\'s own: %s', (_how, write) => {
  const { one } = mount()
  write(one)
  expect(one.el().value).toContain('localhost:1')
  expect(one.typed()).toBeUndefined()
  expect(one.clears().types(OPEN).typed()).toBe(OPEN)
})

it('a prompt the optimizer rewrote is not, though it went in as typing does', async () => {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => ({ ok: true, json: async () => (String(url).includes('/api/optimizer/optimize') ? { changed: true, optimized: OPTION } : []) })))
  const { one } = mount()
  const insert = vi.fn((_command: string, _ui: boolean, text: string) => { editField(one.el(), text); return true })
  Object.defineProperty(document, 'execCommand', { value: insert, configurable: true })
  one.types(OPEN).key('Enter', { ctrlKey: true, shiftKey: true })
  await waitFor(() => expect(one.el().value).toBe(OPTION))
  expect(insert).toHaveBeenCalledOnce()
  expect(one.typed()).toBeUndefined()
})

it('each field answers for itself, also two of one chat', () => {
  const [left, right] = [composer('left'), composer('right')]
  const both = (rightShown: boolean) => <><left.Field chat="chat-1" />{rightShown && <right.Field chat="chat-1" />}</>
  const { rerender } = renderWithProviders(both(true))
  left.page(OPEN)
  right.types(OPEN)
  expect(left.typed()).toBeUndefined()
  expect(right.typed()).toBe(OPEN)
  left.clears().types(OPEN)
  rerender(both(false))
  expect(left.typed()).toBe(OPEN)
})

it('a field that shows another chat, or is made again, starts anew with what it shows', () => {
  const { one, rerender, unmount } = mount()
  one.types(OPEN)
  // The other chat's draft has the same words, so the text does not change.
  rerender(<one.Field chat="chat-2" />)
  expect(one.el().value).toBe(OPEN)
  expect(one.typed()).toBeUndefined()
  unmount()
  renderWithProviders(<one.Field chat="chat-2" />)
  expect(one.page(OPEN).typed()).toBeUndefined()
})
