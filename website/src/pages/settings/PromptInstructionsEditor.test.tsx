import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { PromptInstructionsEditor, type PromptInstructionsEditorProps } from './PromptInstructionsEditor'

const leaveGuard = vi.hoisted(() => vi.fn())
vi.mock('../../components/SidePanelLayout', () => ({ useSidePanelLeaveGuard: leaveGuard }))

const DEFAULT_TEXT = '## Rules\n1. Keep the intent.'
const FRAMING = 'FIXED FRAMING\n\n'
const LABEL = 'Instructions'
/** How long the editor keeps Saved up after a save. */
const SAVED_NOTE_MS = 6000

function editor(props: Pick<PromptInstructionsEditorProps, 'value' | 'onSave'> & { busy?: boolean }) {
  return (
    <PromptInstructionsEditor
      label={LABEL}
      defaultText={DEFAULT_TEXT}
      buildPreview={instructions => FRAMING + instructions}
      maxLength={4000}
      {...props}
    />
  )
}

function renderEditor(value = '', onSave = vi.fn((_: string) => Promise.resolve())) {
  const view = render(editor({ value, onSave }))
  const rerender = (next: string, busy = false) => view.rerender(editor({ value: next, onSave, busy }))
  return { onSave, rerender, box: screen.getByLabelText(LABEL) as HTMLTextAreaElement }
}

const saveButton = () => screen.getByRole('button', { name: 'Save' })
const fillButton = () => screen.getByRole('button', { name: 'Fill with default text' })
const savedMark = () => screen.queryByText('Saved')
const preview = () => screen.getByText((_, el) => el?.tagName === 'PRE')

describe('PromptInstructionsEditor', () => {
  it('shows the built-in text while nothing is saved', () => {
    const { box } = renderEditor()
    expect(box.value).toBe(DEFAULT_TEXT)
    expect(saveButton()).toBeDisabled()
    expect(fillButton()).toBeDisabled()
  })

  it('saves edited text as written', async () => {
    const { box, onSave } = renderEditor()
    fireEvent.change(box, { target: { value: 'One short paragraph.' } })
    await act(async () => { fireEvent.click(saveButton()) })
    expect(onSave).toHaveBeenCalledWith('One short paragraph.')
  })

  it.each([
    ['the built-in text', DEFAULT_TEXT],
    ['blank text', '  \n'],
  ])('saves %s as empty, so the built-in text keeps applying', async (_, text) => {
    const { box, onSave } = renderEditor('Custom rules.')
    fireEvent.change(box, { target: { value: text } })
    await act(async () => { fireEvent.click(saveButton()) })
    expect(onSave).toHaveBeenCalledWith('')
  })

  it('fills the box with the built-in text without saving, and Save then stores empty', async () => {
    const { box, onSave } = renderEditor('Custom rules.')
    fireEvent.click(fillButton())
    expect(box.value).toBe(DEFAULT_TEXT)
    expect(onSave).not.toHaveBeenCalled()
    await act(async () => { fireEvent.click(saveButton()) })
    expect(onSave).toHaveBeenCalledWith('')
  })

  it('keeps Fill with default text off while a save is in flight', () => {
    const { rerender } = renderEditor('Custom rules.')
    rerender('Custom rules.', true)
    expect(fillButton()).toBeDisabled()
  })

  it('makes the box read-only while a save is in flight', () => {
    const { box, rerender } = renderEditor('Old rules.')
    expect(box).not.toHaveAttribute('readonly')
    rerender('Old rules.', true)
    expect(box).toHaveAttribute('readonly')
  })

  it('follows saved values again once its own save succeeds', async () => {
    const { box, rerender } = renderEditor('Old rules.')
    fireEvent.change(box, { target: { value: 'Saved rules.' } })
    await act(async () => { fireEvent.click(saveButton()) })
    rerender('Saved rules.')
    expect(saveButton()).toBeDisabled()
    rerender('Rules from another window.')
    expect(box.value).toBe('Rules from another window.')
  })

  it('keeps the draft when its save fails', async () => {
    const { box, rerender } = renderEditor('Old rules.', vi.fn((_: string) => Promise.reject(new Error('refused'))))
    fireEvent.change(box, { target: { value: 'Draft rules.' } })
    await act(async () => { fireEvent.click(saveButton()) })
    rerender('Rules from another window.')
    expect(box.value).toBe('Draft rules.')
  })

  describe('Saved', () => {
    beforeEach(() => { vi.useFakeTimers() })
    afterEach(() => { vi.useRealTimers() })

    const saveText = async (box: HTMLTextAreaElement, text: string) => {
      fireEvent.change(box, { target: { value: text } })
      await act(async () => { fireEvent.click(saveButton()) })
    }
    const wait = (ms: number) => act(() => { vi.advanceTimersByTime(ms) })

    it('confirms a successful save, then goes away after a few seconds', async () => {
      const { box } = renderEditor('Old rules.')
      expect(savedMark()).toBeNull()
      await saveText(box, 'Saved rules.')
      expect(savedMark()).toBeInTheDocument()
      wait(SAVED_NOTE_MS - 1)
      expect(savedMark()).toBeInTheDocument()
      wait(1)
      expect(savedMark()).toBeNull()
    })

    it('goes away at the next edit, before its time is up', async () => {
      const { box } = renderEditor('Old rules.')
      await saveText(box, 'Saved rules.')
      fireEvent.change(box, { target: { value: 'More rules.' } })
      expect(savedMark()).toBeNull()
    })

    it('stays its full time after a second save', async () => {
      const { box } = renderEditor('Old rules.')
      await saveText(box, 'Saved rules.')
      wait(SAVED_NOTE_MS / 2)
      await act(async () => { fireEvent.click(saveButton()) })
      wait(SAVED_NOTE_MS - 1)
      expect(savedMark()).toBeInTheDocument()
      wait(1)
      expect(savedMark()).toBeNull()
    })

    it('goes away when the box is filled with the built-in text', async () => {
      const { box } = renderEditor('Old rules.')
      await saveText(box, 'Saved rules.')
      fireEvent.click(fillButton())
      expect(savedMark()).toBeNull()
    })

    it('does not confirm a save that fails', async () => {
      const { box } = renderEditor('Old rules.', vi.fn((_: string) => Promise.reject(new Error('refused'))))
      await saveText(box, 'Draft rules.')
      expect(savedMark()).toBeNull()
    })
  })

  it('saves trimmed text, so surrounding whitespace is no change', async () => {
    const { box, onSave, rerender } = renderEditor('Foo')
    fireEvent.change(box, { target: { value: 'Foo ' } })
    expect(saveButton()).toBeDisabled()
    fireEvent.change(box, { target: { value: 'Bar\n' } })
    await act(async () => { fireEvent.click(saveButton()) })
    expect(onSave).toHaveBeenCalledWith('Bar')
    rerender('Bar')
    expect(saveButton()).toBeDisabled()
  })

  it('saves the built-in text with surrounding whitespace as empty', async () => {
    const { box, onSave } = renderEditor('Custom rules.')
    fireEvent.change(box, { target: { value: `\n${DEFAULT_TEXT}  ` } })
    await act(async () => { fireEvent.click(saveButton()) })
    expect(onSave).toHaveBeenCalledWith('')
  })

  it('follows a new saved value while the box is unedited', () => {
    const { box, rerender } = renderEditor('Old rules.')
    rerender('Rules from another window.')
    expect(box.value).toBe('Rules from another window.')
  })

  it('shows its description between the label and the box', () => {
    render(
      <PromptInstructionsEditor
        label={LABEL}
        description="Keep it short."
        value=""
        defaultText={DEFAULT_TEXT}
        buildPreview={instructions => FRAMING + instructions}
        onSave={vi.fn()}
        maxLength={4000}
      />
    )
    const box = screen.getByLabelText(LABEL)
    expect(screen.getByText('Keep it short.').compareDocumentPosition(box) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('previews the fixed framing with the instructions in the box', () => {
    const { box } = renderEditor()
    expect(preview().textContent).toBe(FRAMING + DEFAULT_TEXT)
    fireEvent.change(box, { target: { value: 'One short paragraph.' } })
    expect(preview().textContent).toBe(FRAMING + 'One short paragraph.')
  })

  describe('leave guard', () => {
    const staked = () => leaveGuard.mock.calls.at(-1)?.[1]

    it('is not at stake while untouched', () => {
      renderEditor('Custom rules.')
      expect(staked()).toBe(false)
      expect(leaveGuard.mock.calls.at(-1)?.[0]()).toBe(true)
    })

    it('is at stake after typing, and Discard restores the saved text', async () => {
      const { box } = renderEditor('Custom rules.')
      fireEvent.change(box, { target: { value: 'Typed draft.' } })
      expect(staked()).toBe(true)
      let allowed = true
      act(() => { allowed = leaveGuard.mock.calls.at(-1)?.[0]() })
      expect(allowed).toBe(false)
      fireEvent.click(await screen.findByRole('button', { name: 'Discard changes' }))
      await waitFor(() => expect(box.value).toBe('Custom rules.'))
      expect(staked()).toBe(false)
    })

    it('finishes the leave through proceed once the user confirms Discard', async () => {
      const { box } = renderEditor('Custom rules.')
      fireEvent.change(box, { target: { value: 'Typed draft.' } })
      const proceed = vi.fn()
      let allowed = true
      act(() => { allowed = leaveGuard.mock.calls.at(-1)?.[0](proceed) })
      expect(allowed).toBe(false)
      expect(proceed).not.toHaveBeenCalled()
      fireEvent.click(await screen.findByRole('button', { name: 'Discard changes' }))
      await waitFor(() => expect(proceed).toHaveBeenCalledTimes(1))
    })

    it('keeps the draft and does not finish the leave when the user cancels', async () => {
      const { box } = renderEditor('Custom rules.')
      fireEvent.change(box, { target: { value: 'Typed draft.' } })
      const proceed = vi.fn()
      act(() => {
        leaveGuard.mock.calls.at(-1)?.[0](proceed)
      })
      fireEvent.click(await screen.findByRole('button', { name: 'Cancel' }))
      await waitFor(() => expect(screen.queryByRole('button', { name: 'Discard changes' })).toBeNull())
      expect(box.value).toBe('Typed draft.')
      expect(staked()).toBe(true)
      expect(proceed).not.toHaveBeenCalled()
    })

    it('ignores Discard while a save is in flight, so the draft being saved stays', async () => {
      const { box, rerender } = renderEditor('Custom rules.')
      fireEvent.change(box, { target: { value: 'Typed draft.' } })
      const proceed = vi.fn()
      act(() => {
        leaveGuard.mock.calls.at(-1)?.[0](proceed)
      })
      const discard = await screen.findByRole('button', { name: 'Discard changes' })
      act(() => {
        rerender('Custom rules.', true) // a save of the draft is in flight
      })
      fireEvent.click(discard)
      await waitFor(() => expect(screen.queryByRole('button', { name: 'Discard changes' })).toBeNull())
      expect(box.value).toBe('Typed draft.')
      expect(proceed).not.toHaveBeenCalled()
    })

    it('Discard restores a saved value published while the dialog was open', async () => {
      const { box, rerender } = renderEditor('A rules.')
      fireEvent.change(box, { target: { value: 'Typed draft.' } })
      act(() => {
        leaveGuard.mock.calls.at(-1)?.[0]()
      })
      act(() => {
        rerender('B rules.') // a save settles while the Discard dialog is open
      })
      const discard = await screen.findByRole('button', { name: 'Discard changes' })
      await act(async () => {
        fireEvent.click(discard)
      })
      expect(box.value).toBe('B rules.')
    })

    it('is no longer at stake once the save succeeds', async () => {
      const { box, rerender } = renderEditor('Custom rules.')
      fireEvent.change(box, { target: { value: 'Typed draft.' } })
      await act(async () => { fireEvent.click(saveButton()) })
      rerender('Typed draft.')
      expect(staked()).toBe(false)
    })
  })
})
