import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, act } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { CommentList, type InlineComment } from '../components/CommentOverlay'
import { IS_MAC, SHORTCUTS_ENABLED_EVENT, SHORTCUTS_ENABLED_KEY } from '../hooks/useKeyboardShortcuts'
import { isSubmitCommentsChord, SUBMIT_COMMENTS_PRESS_EVENT } from '../components/submitCommentsShortcut'
import { elementOnScreen } from '../hooks/paneVisibility'
import { Slider } from '../components/ui'
import '../i18n'

// happy-dom has no layout, so the submit chord's hit test of its list is
// stubbed: on screen, unless a test draws something over the list.
vi.mock('../hooks/paneVisibility', async importOriginal => ({ ...(await importOriginal<typeof import('../hooks/paneVisibility')>()), elementOnScreen: vi.fn(() => true) }))

// ⌘↩ / Ctrl+Enter is the keyboard twin of the pending list's Submit All. The
// list listens on the document, so the chord works from wherever the focus
// rests after a comment was added, and must leave the key to every field and
// control that already answers it.

const COMMENTS: InlineComment[] = [
  { id: 'c1', anchor: 'first paragraph', text: 'tighten this' },
  { id: 'c2', anchor: 'second paragraph', text: 'add a citation' },
]

const mod = IS_MAC ? { metaKey: true } : { ctrlKey: true }
const CAPS = IS_MAC ? '\u2318\u23ce' : 'Ctrl+Enter'

function renderList(props: Partial<React.ComponentProps<typeof CommentList>> = {}, container?: HTMLElement) {
  const onSubmitAll = vi.fn()
  const view = render(
    <CommentList comments={COMMENTS} onEdit={vi.fn()} onRemove={vi.fn()} onSubmitAll={onSubmitAll} enableExtraPrompt shortcut {...props} />,
    container ? { container } : undefined,
  )
  return { onSubmitAll, ...view }
}

/** True when a listener claimed the keystroke. */
function press(target: EventTarget = document.body, init: KeyboardEventInit = {}): boolean {
  let claimed = false
  act(() => {
    claimed = !target.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', code: 'Enter', cancelable: true, bubbles: true, composed: true, ...mod, ...init }))
  })
  return claimed
}

function outside<K extends keyof HTMLElementTagNameMap>(tag: K, attrs: Record<string, string> = {}): HTMLElementTagNameMap[K] {
  const el = document.createElement(tag)
  for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v)
  document.body.appendChild(el)
  return el
}

const submitButton = () => screen.getByText(/Submit All/).closest('button')!

beforeEach(() => {
  vi.mocked(elementOnScreen).mockReturnValue(true)
  vi.useFakeTimers()
  localStorage.clear()
  document.body.replaceChildren()
})
afterEach(() => { vi.useRealTimers() })

describe('CommentList Submit All chord', () => {
  it('submits the batch once from a keystroke that starts outside any field', () => {
    const { onSubmitAll } = renderList()
    expect(press()).toBe(true)
    expect(onSubmitAll).toHaveBeenCalledTimes(1)
    expect(onSubmitAll).toHaveBeenCalledWith(undefined)
  })

  it('names the chord in a line under the pending count, with no pointer needed', () => {
    renderList()
    const count = screen.getByText('2 comments pending')
    const hint = screen.getByText(`${CAPS} to send`)
    expect(count.compareDocumentPosition(hint) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(hint.parentElement).toBe(count.parentElement?.parentElement)
  })

  it('sends the open overall instruction when the key starts on the page', () => {
    const { onSubmitAll } = renderList()
    fireEvent.click(screen.getByRole('button', { name: 'Add overall instruction' }))
    fireEvent.change(screen.getByLabelText('Overall instruction'), { target: { value: 'keep the tone friendly' } })
    expect(press()).toBe(true)
    expect(onSubmitAll).toHaveBeenCalledTimes(1)
    expect(onSubmitAll).toHaveBeenCalledWith('keep the tone friendly')
  })

  it('names the chord to assistive technology, and shows no tooltip that repeats the line', () => {
    renderList()
    expect(submitButton()).toHaveAttribute('aria-keyshortcuts', IS_MAC ? 'Meta+Enter' : 'Control+Enter')
    expect(submitButton()).not.toHaveAttribute('title')
    expect(submitButton()).not.toHaveAttribute('aria-describedby')
    fireEvent.mouseEnter(submitButton())
    fireEvent.mouseEnter(submitButton().parentElement as HTMLElement)
    act(() => { vi.advanceTimersByTime(2000) })
    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it('sends the open overall instruction, from inside its own box', () => {
    const { onSubmitAll } = renderList()
    fireEvent.click(screen.getByRole('button', { name: 'Add overall instruction' }))
    const box = screen.getByLabelText('Overall instruction')
    fireEvent.change(box, { target: { value: 'make it shorter' } })
    expect(press(box)).toBe(true)
    expect(onSubmitAll).toHaveBeenCalledWith('make it shorter')
    expect(screen.queryByLabelText('Overall instruction')).toBeNull()
  })

  it('keeps Submit All focused while busy and retries an undelivered send with Enter', async () => {
    vi.useRealTimers()
    const user = userEvent.setup()
    const onSubmitAll = vi.fn()
    const props = { comments: COMMENTS, onEdit: vi.fn(), onRemove: vi.fn(), onSubmitAll, shortcut: true }
    const { rerender } = renderList(props)
    const button = submitButton()
    button.focus()
    await user.keyboard('{Enter}')
    expect(onSubmitAll).toHaveBeenCalledTimes(1)

    rerender(<CommentList {...props} submitting />)
    expect(button).toHaveFocus()
    expect(button).not.toBeDisabled()
    expect(button).toHaveAttribute('aria-busy', 'true')
    expect(button).toHaveAttribute('aria-disabled', 'true')
    expect(button).not.toHaveAttribute('aria-keyshortcuts')
    expect(screen.queryByText(`${CAPS} to send`)).toBeNull()
    await user.keyboard('{Enter} ')
    await user.click(button)
    expect(press(button)).toBe(true)
    expect(press()).toBe(true)
    expect(onSubmitAll).toHaveBeenCalledTimes(1)

    rerender(<CommentList {...props} submitting={false} />)
    expect(submitButton()).toBe(button)
    expect(button).toHaveFocus()
    expect(button).not.toHaveAttribute('aria-busy')
    expect(button).toHaveAttribute('aria-disabled', 'false')
    await user.keyboard('{Enter}')
    expect(onSubmitAll).toHaveBeenCalledTimes(2)

    rerender(<CommentList {...props} submitting connected={false} />)
    expect(button).toBeDisabled()
    expect(button).toHaveAttribute('title', 'Gateway offline — reconnect to submit comments')
    expect(press()).toBe(true)
    fireEvent.click(button)
    expect(onSubmitAll).toHaveBeenCalledTimes(2)
  })

  it('keeps an instruction through an in-flight send and restores the shortcut without remounting', () => {
    const onSubmitAll = vi.fn()
    const props = { comments: COMMENTS, onEdit: vi.fn(), onRemove: vi.fn(), onSubmitAll, enableExtraPrompt: true, shortcut: true }
    const { rerender } = renderList(props)
    const button = submitButton()
    fireEvent.click(screen.getByRole('button', { name: 'Add overall instruction' }))
    const box = screen.getByLabelText('Overall instruction')
    fireEvent.change(box, { target: { value: 'keep this instruction' } })

    rerender(<CommentList {...props} submitting />)
    expect(button).toHaveAttribute('aria-disabled', 'true')
    expect(button).not.toHaveAttribute('aria-keyshortcuts')
    expect(screen.queryByText(`${CAPS} to send`)).toBeNull()
    expect(press(box)).toBe(true)
    expect(press()).toBe(true)
    fireEvent.click(button)
    expect(onSubmitAll).not.toHaveBeenCalled()
    expect(box).toHaveValue('keep this instruction')
    expect(screen.getByLabelText('Overall instruction')).toBe(box)

    rerender(<CommentList {...props} submitting={false} />)
    expect(submitButton()).toBe(button)
    expect(button).toBeEnabled()
    expect(button).toHaveAttribute('aria-keyshortcuts', IS_MAC ? 'Meta+Enter' : 'Control+Enter')
    expect(screen.getByText(`${CAPS} to send`)).toBeInTheDocument()
    expect(press(box)).toBe(true)
    expect(onSubmitAll).toHaveBeenCalledExactlyOnceWith('keep this instruction')
  })

  it('stays silent for a list that is not the one on screen', () => {
    const { onSubmitAll } = renderList({ shortcut: false })
    expect(press()).toBe(false)
    expect(onSubmitAll).not.toHaveBeenCalled()
    expect(submitButton()).not.toHaveAttribute('aria-describedby')
    expect(submitButton()).not.toHaveAttribute('aria-keyshortcuts')
    expect(screen.queryByText(/to send$/)).toBeNull()
  })

  it('a Submit All something is drawn over is not pressed, from the page or from inside the list, and is once uncovered', () => {
    const { onSubmitAll } = renderList()
    fireEvent.click(screen.getByRole('button', { name: 'Add overall instruction' }))
    fireEvent.change(screen.getByLabelText('Overall instruction'), { target: { value: 'be brief' } })
    vi.mocked(elementOnScreen).mockReturnValue(false)
    try {
      expect(press()).toBe(false)
      expect(press(outside('div'))).toBe(false)
      expect(press(screen.getByLabelText('Overall instruction'))).toBe(false)
      // Claimed and not sent: Firefox would press the focused button on this chord by itself.
      expect(press(submitButton())).toBe(true)
      expect(onSubmitAll).not.toHaveBeenCalled()
      expect(vi.mocked(elementOnScreen)).toHaveBeenLastCalledWith(submitButton())
    } finally {
      vi.mocked(elementOnScreen).mockReturnValue(true)
    }
    expect(press()).toBe(true)
    expect(onSubmitAll).toHaveBeenCalledExactlyOnceWith('be brief')
  })

  it('leaves the key to a text field, a comment row edit included', () => {
    const { onSubmitAll } = renderList()
    expect(press(outside('textarea'))).toBe(false)
    expect(press(outside('input'))).toBe(false)
    // An editable region with no role and no native tag is a field all the same.
    const editable = outside('div')
    Object.defineProperty(editable, 'isContentEditable', { value: true })
    expect(press(editable)).toBe(false)
    fireEvent.click(screen.getAllByLabelText('Edit')[0])
    const rowEdit = screen.getByDisplayValue('tighten this')
    press(rowEdit)
    expect(onSubmitAll).not.toHaveBeenCalled()
  })

  // The comment box swallows an Enter it cannot use (`preventDefault`, no
  // line break typed) and adds a draft on one it can.
  function commentBox(value: string): HTMLTextAreaElement {
    const box = outside('div', { 'data-comment-box': '' })
    const input = document.createElement('textarea')
    input.value = value
    input.addEventListener('keydown', e => e.preventDefault())
    box.appendChild(input)
    return input
  }

  it('takes the key from a comment box with nothing typed', () => {
    const { onSubmitAll } = renderList()
    press(commentBox('  '))
    expect(onSubmitAll).toHaveBeenCalledTimes(1)
  })

  it('presses Submit All with the focus first, announces the press, and fakes no pointer or mouse event', () => {
    const { onSubmitAll } = renderList()
    const seen: string[] = []
    const note = (e: Event) => { seen.push(e.type === 'focusin' ? 'focus' : e.type) }
    const types = [SUBMIT_COMMENTS_PRESS_EVENT, 'pointerdown', 'mousedown', 'focusin', 'pointerup', 'mouseup', 'click']
    const box = commentBox('')
    box.focus()
    for (const type of types) document.addEventListener(type, note)
    try {
      press(box)
    } finally {
      for (const type of types) document.removeEventListener(type, note)
    }
    expect(seen).toEqual([SUBMIT_COMMENTS_PRESS_EVENT, 'focus', 'click'])
    expect(submitButton()).toHaveFocus()
    expect(onSubmitAll).toHaveBeenCalledTimes(1)
  })

  it('a held chord on the focused Submit All is claimed and sends nothing more', () => {
    const { onSubmitAll } = renderList()
    expect(press(submitButton())).toBe(true)
    expect(onSubmitAll).toHaveBeenCalledTimes(1)
    // Firefox would press the focused button again on each repeat by itself.
    expect(press(submitButton(), { repeat: true })).toBe(true)
    expect(press(submitButton(), { repeat: true })).toBe(true)
    expect(onSubmitAll).toHaveBeenCalledTimes(1)
    // A repeat anywhere else is not this list's key.
    expect(press(document.body, { repeat: true })).toBe(false)
  })

  describe('an instruction that was not sent', () => {
    // The kept instruction lives for the page's lifetime: one document per test.
    let KEY = ''
    let documents = 0
    beforeEach(() => { KEY = `local:chat-a:tab-1:/tmp/notes-${++documents}.md` })
    function pendingSend(props: Partial<React.ComponentProps<typeof CommentList>> = {}) {
      let settle!: (delivered: boolean) => void
      const delivery = new Promise<boolean>(resolve => { settle = resolve })
      const view = renderList({ onSubmitAll: () => delivery, draftKey: KEY, ...props })
      fireEvent.click(screen.getByRole('button', { name: 'Add overall instruction' }))
      fireEvent.change(screen.getByLabelText('Overall instruction'), { target: { value: 'first instruction' } })
      fireEvent.click(submitButton())
      const refuse = () => act(async () => { settle(false); await delivery })
      return { ...view, refuse }
    }

    it('comes back in the list that replaced the one that sent it (full screen)', async () => {
      const { unmount, refuse } = pendingSend()
      unmount()
      renderList({ draftKey: KEY })
      expect(screen.queryByLabelText('Overall instruction')).toBeNull()
      await refuse()
      expect(screen.getByLabelText('Overall instruction')).toHaveValue('first instruction')
    })

    it('waits for the next list when none is on screen', async () => {
      const { unmount, refuse } = pendingSend()
      unmount()
      await refuse()
      renderList({ draftKey: KEY })
      expect(screen.getByLabelText('Overall instruction')).toHaveValue('first instruction')
    })

    it('does not come back to another document', async () => {
      const { unmount, refuse } = pendingSend()
      unmount()
      renderList({ draftKey: 'local:chat-a:tab-1:/tmp/other.md' })
      await refuse()
      expect(screen.queryByLabelText('Overall instruction')).toBeNull()
    })

    it('stays out after the user typed a new one and closed the box', async () => {
      const { refuse } = pendingSend()
      const toggle = screen.getByRole('button', { name: 'Add overall instruction' })
      fireEvent.click(toggle)
      fireEvent.change(screen.getByLabelText('Overall instruction'), { target: { value: 'replacement' } })
      fireEvent.click(toggle)
      await refuse()
      expect(screen.queryByLabelText('Overall instruction')).toBeNull()
    })

    it('stays out of a box the user opened again and left empty', async () => {
      const { refuse } = pendingSend()
      fireEvent.click(screen.getByRole('button', { name: 'Add overall instruction' }))
      await refuse()
      expect(screen.getByLabelText('Overall instruction')).toHaveValue('')
    })

    it('stays out when the comments it was sent with are gone', async () => {
      const { rerender, refuse } = pendingSend()
      const props = { onEdit: vi.fn(), onRemove: vi.fn(), onSubmitAll: vi.fn(), enableExtraPrompt: true, shortcut: true, draftKey: KEY }
      rerender(<CommentList {...props} comments={[]} />)
      await refuse()
      rerender(<CommentList {...props} comments={[{ id: 'c9', anchor: 'third paragraph', text: 'unrelated' }]} />)
      expect(screen.queryByLabelText('Overall instruction')).toBeNull()
    })

    const listProps = () => ({ onEdit: vi.fn(), onRemove: vi.fn(), onSubmitAll: vi.fn(), enableExtraPrompt: true, shortcut: true, draftKey: KEY })
    const OTHER: InlineComment[] = [{ id: 'c9', anchor: 'third paragraph', text: 'unrelated' }]

    it('goes with the last comment it was sent with, and does not join the next batch', async () => {
      const { rerender, refuse } = pendingSend()
      await refuse()
      expect(screen.getByLabelText('Overall instruction')).toHaveValue('first instruction')
      rerender(<CommentList {...listProps()} comments={[]} />)
      rerender(<CommentList {...listProps()} comments={OTHER} />)
      expect(screen.queryByLabelText('Overall instruction')).toBeNull()
    })

    it('still goes with its comments after the user closed and reopened the box without editing it', async () => {
      const { rerender, refuse } = pendingSend()
      await refuse()
      const toggle = () => fireEvent.click(screen.getByRole('button', { name: 'Add overall instruction' }))
      toggle()
      rerender(<CommentList {...listProps()} comments={OTHER} />)
      toggle()
      expect(screen.getByLabelText('Overall instruction')).toHaveValue('')
    })

    it('stays, once the user has edited it, as any typed instruction does', async () => {
      const { rerender, refuse } = pendingSend()
      await refuse()
      fireEvent.change(screen.getByLabelText('Overall instruction'), { target: { value: 'first instruction, reworded' } })
      rerender(<CommentList {...listProps()} comments={OTHER} />)
      expect(screen.getByLabelText('Overall instruction')).toHaveValue('first instruction, reworded')
    })

    it('waiting for the next list, is dropped when that list has none of its comments', async () => {
      const { unmount, refuse } = pendingSend()
      unmount()
      await refuse()
      renderList({ draftKey: KEY, comments: OTHER })
      expect(screen.queryByLabelText('Overall instruction')).toBeNull()
    })

    it('keeps its comments across a switch of list, so it still goes with them', async () => {
      const { unmount, refuse } = pendingSend()
      await refuse()
      unmount()
      const { rerender } = renderList({ draftKey: KEY })
      expect(screen.getByLabelText('Overall instruction')).toHaveValue('first instruction')
      rerender(<CommentList {...listProps()} comments={OTHER} />)
      expect(screen.queryByLabelText('Overall instruction')).toBeNull()
    })

    it('is not kept by a list with no document key once that list is gone', async () => {
      const { unmount, refuse } = pendingSend({ draftKey: undefined })
      unmount()
      await refuse()
      renderList()
      expect(screen.queryByLabelText('Overall instruction')).toBeNull()
    })
  })

  it('moves the focus from the instruction box to Submit All, where Enter retries a refused send', () => {
    renderList({ onSubmitAll: vi.fn(() => false) })
    fireEvent.click(screen.getByRole('button', { name: 'Add overall instruction' }))
    const instruction = screen.getByLabelText('Overall instruction')
    fireEvent.change(instruction, { target: { value: 'be brief' } })
    instruction.focus()
    press(instruction)
    expect(submitButton()).toHaveFocus()
  })

  it('leaves the focus alone while Submit All cannot act', () => {
    const props = { comments: COMMENTS, onEdit: vi.fn(), onRemove: vi.fn(), onSubmitAll: vi.fn(), enableExtraPrompt: true, shortcut: true }
    const { rerender } = renderList(props)
    fireEvent.click(screen.getByRole('button', { name: 'Add overall instruction' }))
    const instruction = screen.getByLabelText('Overall instruction')
    instruction.focus()
    rerender(<CommentList {...props} submitting />)
    expect(press(instruction)).toBe(true)
    expect(instruction).toHaveFocus()
    rerender(<CommentList {...props} connected={false} />)
    expect(press(instruction)).toBe(true)
    expect(instruction).toHaveFocus()
    expect(props.onSubmitAll).not.toHaveBeenCalled()
  })

  it.each(['false', 'resolved false', 'rejection', 'throw'])('hands the instruction back when the send answers %s, without taking the focus from Submit All', async outcome => {
    const onSubmitAll = vi.fn(() => {
      if (outcome === 'throw') throw new Error('not delivered')
      if (outcome === 'rejection') return Promise.reject(new Error('not delivered'))
      return outcome === 'resolved false' ? Promise.resolve(false) : false
    })
    renderList({ onSubmitAll })
    fireEvent.click(screen.getByRole('button', { name: 'Add overall instruction' }))
    const instruction = screen.getByLabelText('Overall instruction')
    fireEvent.change(instruction, { target: { value: 'keep this instruction' } })
    instruction.focus()
    await act(async () => { press(instruction) })
    expect(onSubmitAll).toHaveBeenCalledExactlyOnceWith('keep this instruction')
    expect(screen.getByLabelText('Overall instruction')).toHaveValue('keep this instruction')
    expect(submitButton()).toHaveFocus()
    await act(async () => { press(submitButton()) })
    expect(onSubmitAll).toHaveBeenLastCalledWith('keep this instruction')
  })

  it('a handed-back instruction does not replace one typed since', async () => {
    let deliver!: (value: boolean) => void
    const delivery = new Promise<boolean>(resolve => { deliver = resolve })
    renderList({ onSubmitAll: () => delivery })
    fireEvent.click(screen.getByRole('button', { name: 'Add overall instruction' }))
    fireEvent.change(screen.getByLabelText('Overall instruction'), { target: { value: 'first instruction' } })
    fireEvent.click(submitButton())
    expect(screen.queryByLabelText('Overall instruction')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Add overall instruction' }))
    fireEvent.change(screen.getByLabelText('Overall instruction'), { target: { value: 'next instruction' } })
    await act(async () => { deliver(false); await delivery })
    expect(screen.getByLabelText('Overall instruction')).toHaveValue('next instruction')
  })

  it('a delivered instruction is gone, and the toggle that reveals the box again focuses it', async () => {
    renderList({ onSubmitAll: () => Promise.resolve(true) })
    const toggle = screen.getByRole('button', { name: 'Add overall instruction' })
    fireEvent.click(toggle)
    fireEvent.change(screen.getByLabelText('Overall instruction'), { target: { value: 'sent once' } })
    await act(async () => { fireEvent.click(submitButton()) })
    expect(screen.queryByLabelText('Overall instruction')).toBeNull()
    fireEvent.click(toggle)
    expect(screen.getByLabelText('Overall instruction')).toHaveValue('')
    expect(screen.getByLabelText('Overall instruction')).toHaveFocus()
  })

  it('leaves the key to a comment box that holds a draft', () => {
    const { onSubmitAll } = renderList()
    press(commentBox('not added yet'))
    expect(onSubmitAll).not.toHaveBeenCalled()
  })

  it('leaves the key to a focused button, link, menu row, checkbox or switch', () => {
    const { onSubmitAll } = renderList()
    expect(press(outside('button'))).toBe(false)
    expect(press(outside('a', { href: '#x' }))).toBe(false)
    expect(press(outside('div', { role: 'menuitem' }))).toBe(false)
    expect(press(outside('div', { role: 'checkbox' }))).toBe(false)
    expect(press(outside('div', { role: 'switch' }))).toBe(false)
    expect(press(screen.getByRole('button', { name: 'Add overall instruction' }))).toBe(false)
    expect(onSubmitAll).not.toHaveBeenCalled()
  })

  describe.each(['slider', 'spinbutton', 'combobox', 'listbox', 'grid', 'tree', 'scrollbar', 'application', 'custom-widget'])('a %s widget', role => {
    it.each(['widget', 'descendant'])('keeps the key with focus on its %s', focus => {
      const { onSubmitAll } = renderList()
      const widget = outside('div', { role, tabindex: '0' })
      const target = focus === 'widget' ? widget : widget.appendChild(document.createElement('div'))
      target.tabIndex = 0
      target.focus()
      expect(target).toHaveFocus()
      expect(press(document.activeElement!)).toBe(false)
      expect(onSubmitAll).not.toHaveBeenCalled()
    })
  })

  it('leaves the key to the real shared slider', () => {
    const { onSubmitAll } = renderList()
    const onChange = vi.fn()
    render(<Slider value={80} onChange={onChange} aria-label="Auto-compact threshold" />)
    const slider = screen.getByRole('slider', { name: 'Auto-compact threshold' })
    slider.focus()
    expect(slider).toHaveFocus()
    expect(press(document.activeElement!)).toBe(false)
    expect(onChange).not.toHaveBeenCalled()
    expect(onSubmitAll).not.toHaveBeenCalled()
  })

  it.each([
    'dialog', 'alertdialog', 'region', 'group', 'tabpanel', 'document',
    'presentation', 'navigation', 'complementary', 'toolbar', 'list', 'listitem', 'status', 'note',
  ])('sends from a focused structural %s container', role => {
    const container = outside('div', { role, tabindex: '-1' })
    const { onSubmitAll } = renderList({}, container)
    container.focus()
    expect(container).toHaveFocus()
    expect(press(document.activeElement!)).toBe(true)
    expect(onSubmitAll).toHaveBeenCalledTimes(1)
  })

  it.each(['dialog', 'alertdialog', 'region dialog'])('leaves the key to a focused %s that is not modal and does not hold the list', role => {
    const { onSubmitAll } = renderList()
    // A shell popover (the folded readouts) takes the focus without `aria-modal`.
    const popover = outside('div', { role, tabindex: '-1' })
    popover.focus()
    expect(press(popover)).toBe(false)
    const inside = popover.appendChild(document.createElement('div'))
    inside.tabIndex = -1
    inside.focus()
    expect(press(inside)).toBe(false)
    expect(onSubmitAll).not.toHaveBeenCalled()
    // A plain region outside the list still hands the key over.
    const region = outside('div', { role: 'region', tabindex: '-1' })
    region.focus()
    expect(press(region)).toBe(true)
    expect(onSubmitAll).toHaveBeenCalledTimes(1)
  })

  it('sends from a focused container with no role', () => {
    const { onSubmitAll } = renderList()
    const container = outside('div', { tabindex: '-1' })
    container.focus()
    expect(container).toHaveFocus()
    expect(press(document.activeElement!)).toBe(true)
    expect(onSubmitAll).toHaveBeenCalledTimes(1)
  })

  it.each(['group', 'group custom-widget'])('does not let a structural %s role hide a widget', role => {
    const { onSubmitAll } = renderList()
    const widget = outside('div', { role: role === 'group' ? 'custom-widget' : 'region' })
    const target = widget.appendChild(document.createElement('div'))
    target.setAttribute('role', role)
    target.tabIndex = 0
    target.focus()
    expect(target).toHaveFocus()
    expect(press(document.activeElement!)).toBe(false)
    expect(onSubmitAll).not.toHaveBeenCalled()
  })

  it.each(['button', 'a', 'area', 'summary', 'details', 'input', 'select', 'textarea', 'audio', 'video', 'iframe', 'object', 'embed'] as const)('leaves the key to a native %s control', tag => {
    const { onSubmitAll } = renderList()
    const control = outside(tag, { tabindex: '0', href: '#x', controls: '' })
    control.focus()
    expect(control).toHaveFocus()
    expect(press(document.activeElement!)).toBe(false)
    expect(onSubmitAll).not.toHaveBeenCalled()
  })

  it('answers on its own Submit All button, which names the chord', () => {
    const { onSubmitAll } = renderList()
    expect(press(submitButton())).toBe(true)
    expect(onSubmitAll).toHaveBeenCalledTimes(1)
  })

  it('leaves the keyboard to a modal dialog that does not hold the list', () => {
    const { onSubmitAll } = renderList()
    const dialog = outside('div', { role: 'dialog', 'aria-modal': 'true' })
    expect(press(dialog)).toBe(false)
    expect(press()).toBe(false)
    expect(onSubmitAll).not.toHaveBeenCalled()
  })

  it.each(['empty comment', 'overall instruction'])('checks modal ownership before accepting an %s field', kind => {
    const root = outside('div')
    const instruction = document.createElement('textarea')
    root.appendChild(instruction)
    const dialog = outside('div', { role: 'dialog', 'aria-modal': 'true' })
    const field = kind === 'empty comment' ? commentBox('  ') : instruction
    if (kind === 'empty comment') dialog.appendChild(field.parentElement!)
    const event = new KeyboardEvent('keydown', { key: 'Enter', code: 'Enter', cancelable: true, bubbles: true, ...mod })
    field.dispatchEvent(event)
    const list = { root, submit: null, instruction }
    expect(isSubmitCommentsChord(event, { key: 'Enter', mod: true }, IS_MAC ? 'mac' : 'other', list)).toBe(false)
    dialog.appendChild(root)
    expect(isSubmitCommentsChord(event, { key: 'Enter', mod: true }, IS_MAC ? 'mac' : 'other', list)).toBe(true)
  })

  it('answers inside the modal that holds it (the full-screen file view)', () => {
    const dialog = outside('div', { role: 'dialog', 'aria-modal': 'true' })
    const { onSubmitAll } = renderList({}, dialog)
    expect(press(dialog)).toBe(true)
    expect(onSubmitAll).toHaveBeenCalledTimes(1)
  })

  it('ignores other Enter chords, a held key, a claimed key and an input method', () => {
    const { onSubmitAll } = renderList()
    expect(press(document.body, { ctrlKey: false, metaKey: false })).toBe(false)
    expect(press(document.body, { shiftKey: true })).toBe(false)
    expect(press(document.body, { altKey: true })).toBe(false)
    expect(press(document.body, { repeat: true })).toBe(false)
    expect(press(document.body, { isComposing: true })).toBe(false)
    // The keydown that commits a candidate arrives after the composition
    // ended and reports `isComposing` false.
    act(() => { document.dispatchEvent(new CompositionEvent('compositionstart')); document.dispatchEvent(new CompositionEvent('compositionend')) })
    expect(press()).toBe(false)
    act(() => { document.body.dispatchEvent(new FocusEvent('focusout', { bubbles: true })) })
    const claim = (e: Event) => e.preventDefault()
    document.body.addEventListener('keydown', claim)
    press()
    document.body.removeEventListener('keydown', claim)
    expect(onSubmitAll).not.toHaveBeenCalled()
  })

  it.each(['overall instruction', 'page'])('leaves an unlatched IME processing key alone on the %s', target => {
    const { onSubmitAll } = renderList()
    fireEvent.click(screen.getByRole('button', { name: 'Add overall instruction' }))
    const box = screen.getByLabelText('Overall instruction')
    fireEvent.change(box, { target: { value: 'keep this instruction' } })
    if (target === 'page') act(() => { box.blur() })
    expect(press(target === 'page' ? document.body : box, { keyCode: 229, isComposing: false })).toBe(false)
    expect(onSubmitAll).not.toHaveBeenCalled()
    expect(box).toHaveValue('keep this instruction')
    expect(press(target === 'page' ? document.body : box)).toBe(true)
    expect(onSubmitAll).toHaveBeenCalledWith('keep this instruction')
  })

  it('hides and restores every shortcut advertisement across an offline interval without remounting', () => {
    const { onSubmitAll, rerender } = renderList()
    const button = submitButton()
    const expectAdvertised = () => {
      expect(submitButton()).toHaveAttribute('aria-keyshortcuts', IS_MAC ? 'Meta+Enter' : 'Control+Enter')
      expect(screen.getByText(`${CAPS} to send`)).toBeInTheDocument()
    }
    expectAdvertised()
    const list = (connected: boolean) => <CommentList comments={COMMENTS} onEdit={vi.fn()} onRemove={vi.fn()} onSubmitAll={onSubmitAll} enableExtraPrompt shortcut connected={connected} />
    rerender(list(false))
    expect(submitButton()).toBeDisabled()
    expect(submitButton()).not.toHaveAttribute('aria-keyshortcuts')
    expect(submitButton()).not.toHaveAttribute('aria-describedby')
    expect(screen.queryByText(`${CAPS} to send`)).toBeNull()
    expect(press()).toBe(true)
    expect(onSubmitAll).not.toHaveBeenCalled()
    rerender(list(true))
    expect(submitButton()).toBe(button)
    expectAdvertised()
    expect(press()).toBe(true)
    expect(onSubmitAll).toHaveBeenCalledTimes(1)
  })

  it('claims the key and sends nothing while the gateway is offline', () => {
    const { onSubmitAll } = renderList({ connected: false })
    expect(press()).toBe(true)
    expect(onSubmitAll).not.toHaveBeenCalled()
    expect(submitButton()).toHaveAttribute('title', 'Gateway offline — reconnect to submit comments')
    expect(submitButton()).not.toHaveAttribute('aria-describedby')
    expect(screen.queryByText(/to send$/)).toBeNull()
  })

  it('goes quiet, and stops naming the chord, when shortcuts are turned off', () => {
    const { onSubmitAll } = renderList()
    act(() => {
      localStorage.setItem(SHORTCUTS_ENABLED_KEY, '0')
      window.dispatchEvent(new Event(SHORTCUTS_ENABLED_EVENT))
    })
    expect(press()).toBe(false)
    expect(onSubmitAll).not.toHaveBeenCalled()
    expect(submitButton()).not.toHaveAttribute('aria-describedby')
    expect(screen.queryByText(/^\S+ to send$/)).toBeNull()
  })

  it('has nothing to answer once the list is empty', () => {
    const { onSubmitAll } = renderList({ comments: [] })
    expect(press()).toBe(false)
    expect(onSubmitAll).not.toHaveBeenCalled()
  })
})
