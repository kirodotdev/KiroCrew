import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { PromptInstructionsEditor, type PromptInstructionsEditorProps } from './PromptInstructionsEditor'

const leaveGuard = vi.hoisted(() => vi.fn())
vi.mock('../../components/SidePanelLayout', () => ({ useSidePanelLeaveGuard: leaveGuard }))

const DEFAULT_TEXT = '## Rules\n1. Keep the intent.'
const FRAMING = 'FIXED FRAMING\n\n'
const LABEL = 'Instructions'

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
const resetButton = () => screen.getByRole('button', { name: 'Reset to default' })
const preview = () => screen.getByText((_, el) => el?.tagName === 'PRE')

describe('PromptInstructionsEditor', () => {
  it('shows the built-in text while nothing is saved', () => {
    const { box } = renderEditor()
    expect(box.value).toBe(DEFAULT_TEXT)
    expect(saveButton()).toBeDisabled()
    expect(resetButton()).toBeDisabled()
  })

  it('saves edited text as written', () => {
    const { box, onSave } = renderEditor()
    fireEvent.change(box, { target: { value: 'One short paragraph.' } })
    fireEvent.click(saveButton())
    expect(onSave).toHaveBeenCalledWith('One short paragraph.')
  })

  it.each([
    ['the built-in text', DEFAULT_TEXT],
    ['blank text', '  \n'],
  ])('saves %s as empty, so the built-in text keeps applying', (_, text) => {
    const { box, onSave } = renderEditor('Custom rules.')
    fireEvent.change(box, { target: { value: text } })
    fireEvent.click(saveButton())
    expect(onSave).toHaveBeenCalledWith('')
  })

  it('resets only the box, and Save then stores empty', () => {
    const { box, onSave } = renderEditor('Custom rules.')
    fireEvent.click(resetButton())
    expect(box.value).toBe(DEFAULT_TEXT)
    expect(onSave).not.toHaveBeenCalled()
    fireEvent.click(saveButton())
    expect(onSave).toHaveBeenCalledWith('')
  })

  it('keeps Reset off while a save is in flight', () => {
    const { rerender } = renderEditor('Custom rules.')
    rerender('Custom rules.', true)
    expect(resetButton()).toBeDisabled()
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

  it('saves the built-in text with surrounding whitespace as empty', () => {
    const { box, onSave } = renderEditor('Custom rules.')
    fireEvent.change(box, { target: { value: `\n${DEFAULT_TEXT}  ` } })
    fireEvent.click(saveButton())
    expect(onSave).toHaveBeenCalledWith('')
  })

  it('follows a new saved value while the box is unedited', () => {
    const { box, rerender } = renderEditor('Old rules.')
    rerender('Rules from another window.')
    expect(box.value).toBe('Rules from another window.')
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

    it('is no longer at stake once the save succeeds', async () => {
      const { box, rerender } = renderEditor('Custom rules.')
      fireEvent.change(box, { target: { value: 'Typed draft.' } })
      await act(async () => { fireEvent.click(saveButton()) })
      rerender('Typed draft.')
      expect(staked()).toBe(false)
    })
  })
})
