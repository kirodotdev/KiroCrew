import { describe, expect, it } from 'vitest'
import { applyTextareaListBackspace, writeTextareaEdit } from '../../components/chat-input/listContinuation'
import { isTypedInput, newOwnDraft, type OwnDraft } from './ownDraft'

/** One edit a browser reports, on top of what the field holds. */
function edit(own: OwnDraft, before: string, after: string, inputType = 'insertText') {
  own.edit(before, after, isTypedInput(new InputEvent('input', { inputType })))
}

const typed = (own: OwnDraft, text: string) => own.typedOf(text) !== undefined

describe('the typing record of a draft', () => {
  it('counts keys, an input method, a line break, a deletion and a short paste', () => {
    const own = newOwnDraft()
    let text = ''
    for (const [next, how] of [
      ['delete the ', 'insertText'], ['delete the old', 'insertCompositionText'], ['delete the old\n', 'insertLineBreak'],
      ['delete the old', 'deleteContentBackward'], ['delete the old folder', 'insertFromPaste'],
    ]) { edit(own, text, next, how); text = next }
    expect(typed(own, text)).toBe(true)
  })

  it('never counts another source, nor typing after it until the box is empty', () => {
    const own = newOwnDraft()
    edit(own, '', 'x', 'insertFromDrop'); edit(own, 'x', 'xy')
    expect(typed(own, 'xy')).toBe(false)
    edit(own, 'xy', '', 'deleteContentBackward'); edit(own, '', 'z')
    expect(typed(own, 'z')).toBe(true)
    own.shows('a card wrote this')
    edit(own, 'a card wrote this', 'a card wrote this!')
    expect(typed(own, 'a card wrote this!')).toBe(false)
  })

  it.each(['insertText', 'insertReplacementText', 'insertCompositionText', 'insertFromComposition'])(
    'does not count a long chunk from %s without a clipboard event', inputType => {
      const own = newOwnDraft()
      const chunk = 'x'.repeat(300)
      edit(own, '', chunk, inputType)
      expect(typed(own, chunk)).toBe(false)
    },
  )

  it('does not count a long paste over typed text that changes one word of it', () => {
    const own = newOwnDraft()
    const old = 'keep the folder '.repeat(20)
    for (let end = 1; end <= old.length; end++) edit(own, old.slice(0, end - 1), old.slice(0, end))
    const revised = old.replace('keep', 'read')
    edit(own, old, revised, 'insertReplacementText')
    expect(typed(own, revised)).toBe(true)
    const pasted = revised.replace('read', 'drop')
    own.pasted(pasted)
    edit(own, revised, pasted, 'insertFromPaste')
    expect(typed(own, pasted)).toBe(false)
  })

  it.each(['data', 'dataTransfer'])('checks the entire replacement reported in %s without a paste event', source => {
    const own = newOwnDraft()
    const before = 'first line\nkeep this folder\nlast line'
    for (let end = 1; end <= before.length; end++) edit(own, before.slice(0, end - 1), before.slice(0, end))
    expect(typed(own, before)).toBe(true)
    const after = before.replace('keep', 'sweep')
    const transfer = new DataTransfer()
    transfer.setData('text/plain', after)
    const event = new InputEvent('input', { inputType: 'insertText', ...(source === 'data' ? { data: after } : { dataTransfer: transfer }) })
    // happy-dom defaults missing data to '', whereas a browser can report null.
    if (source === 'dataTransfer') Object.defineProperty(event, 'data', { value: null })
    own.edit(before, after, isTypedInput(event))
    expect(typed(own, after)).toBe(false)
  })

  it('forgets a long paste that edited nothing once the draft is dropped', () => {
    const own = newOwnDraft()
    own.pasted('long line\n'.repeat(40))
    own.drop()
    edit(own, '', 'delete the old folder')
    expect(typed(own, 'delete the old folder')).toBe(true)
  })

  it('keeps a short paste that the paste handler writes a second time', () => {
    const own = newOwnDraft()
    own.pasted('the old folder\n')
    edit(own, '', 'the old folder')
    own.edit('the old folder', 'the old folder')
    expect(typed(own, 'the old folder')).toBe(true)
  })

  it('does not count a list Backspace, which renumbers the lines below', () => {
    const box = document.createElement('textarea')
    box.value = '1. \n2. archive logs'
    box.setSelectionRange(3, 3)
    let typing: boolean | undefined
    box.addEventListener('input', event => { typing = isTypedInput(event) })
    expect(applyTextareaListBackspace(box, [])).toBe(true)
    expect(typing).toBe(false)
  })

  it('does not count text the composer wrote as if it were typed', () => {
    const box = document.createElement('textarea')
    let typing: boolean | undefined
    box.addEventListener('input', event => { typing = isTypedInput(event) })
    writeTextareaEdit(box, '- one\n- ', 8)
    expect(typing).toBe(false)
  })
})
