import { describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { SubmitBar, type SubmitVerdict } from '../components/ArtifactSubmitBar'

// The bar reports an unsent overall instruction to its host, which asks before
// it closes the bar's document. The report covers text the bar still holds and
// a sent instruction a refusal could still hand back.

const toggle = () => screen.getByRole('button', { name: 'Add overall instruction' })
const box = () => screen.getByLabelText('Overall instruction')

function deferred() {
  let resolve!: (v: SubmitVerdict) => void
  const promise = new Promise<SubmitVerdict>(r => { resolve = r })
  return { promise, resolve }
}

function typeInstruction(text: string) {
  fireEvent.click(toggle())
  fireEvent.change(box(), { target: { value: text } })
}

describe('SubmitBar draft report', () => {
  it('reports a typed instruction as unsent after its box is collapsed', () => {
    const onDraftDirtyChange = vi.fn()
    render(<SubmitBar count={1} submitting={false} onSubmit={vi.fn()} onDraftDirtyChange={onDraftDirtyChange} />)
    typeInstruction('keep it short')
    expect(onDraftDirtyChange).toHaveBeenLastCalledWith(true)
    fireEvent.click(toggle())
    expect(screen.queryByLabelText('Overall instruction')).toBeNull()
    expect(onDraftDirtyChange).toHaveBeenLastCalledWith(true)
  })

  it('a submit with the box collapsed sends no instruction and keeps its text', async () => {
    const onSubmit = vi.fn(() => true)
    const onDraftDirtyChange = vi.fn()
    render(<SubmitBar count={1} submitting={false} onSubmit={onSubmit} onDraftDirtyChange={onDraftDirtyChange} />)
    typeInstruction('keep it short')
    fireEvent.click(toggle())
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: /Submit/ })) })
    expect(onSubmit).toHaveBeenCalledWith(undefined)
    expect(onDraftDirtyChange).toHaveBeenLastCalledWith(true)
    fireEvent.click(toggle())
    expect(box()).toHaveValue('keep it short')
  })

  it('keeps a sent instruction unsent until its delivery succeeds', async () => {
    const onDraftDirtyChange = vi.fn()
    const send = deferred()
    render(<SubmitBar count={1} submitting={false} onSubmit={() => send.promise} onDraftDirtyChange={onDraftDirtyChange} />)
    typeInstruction('keep it short')
    fireEvent.click(screen.getByRole('button', { name: /Submit/ }))
    expect(screen.queryByLabelText('Overall instruction')).toBeNull()
    expect(onDraftDirtyChange).toHaveBeenLastCalledWith(true)
    await act(async () => { send.resolve(true); await send.promise })
    expect(onDraftDirtyChange).toHaveBeenLastCalledWith(false)
  })

  it('a refused send hands the instruction back and it stays unsent', async () => {
    const onDraftDirtyChange = vi.fn()
    const send = deferred()
    render(<SubmitBar count={1} submitting={false} onSubmit={() => send.promise} onDraftDirtyChange={onDraftDirtyChange} />)
    typeInstruction('keep it short')
    fireEvent.click(screen.getByRole('button', { name: /Submit/ }))
    expect(onDraftDirtyChange).toHaveBeenLastCalledWith(true)
    await act(async () => { send.resolve(false); await send.promise })
    expect(box()).toHaveValue('keep it short')
    expect(onDraftDirtyChange).toHaveBeenLastCalledWith(true)
    // Clean on mount, then unsent from the first keystroke on, with no gap.
    expect(onDraftDirtyChange.mock.calls).toEqual([[false], [true]])
  })

  it('clears a previous batch refusal when the pending count reaches zero', async () => {
    const onSubmit = vi.fn(() => false)
    const view = render(<SubmitBar count={1} submitting={false} onSubmit={onSubmit} />)
    typeInstruction('keep it short')
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: /Submit/ })) })
    expect(screen.getByText(/Couldn't send/)).toBeInTheDocument()

    view.rerender(<SubmitBar count={0} submitting={false} onSubmit={onSubmit} />)
    view.rerender(<SubmitBar count={1} submitting={false} onSubmit={onSubmit} />)
    expect(screen.queryByText(/Couldn't send/)).toBeNull()
    expect(box()).toHaveValue('keep it short')
  })

  it('a refusal that lands after the pending count reached zero sets no error', async () => {
    const send = deferred()
    const onSubmit = () => send.promise
    const view = render(<SubmitBar count={1} submitting={false} onSubmit={onSubmit} />)
    fireEvent.click(screen.getByRole('button', { name: /Submit/ }))
    view.rerender(<SubmitBar count={0} submitting={false} onSubmit={onSubmit} />)
    await act(async () => { send.resolve(false); await send.promise })
    view.rerender(<SubmitBar count={1} submitting={false} onSubmit={onSubmit} />)
    expect(screen.queryByText(/Couldn't send/)).toBeNull()
  })

  it('a discard clears a collapsed instruction and one waiting for its verdict', async () => {
    const onDraftDirtyChange = vi.fn()
    const send = deferred()
    const onSubmit = () => send.promise
    const view = render(<SubmitBar count={1} submitting={false} onSubmit={onSubmit} onDraftDirtyChange={onDraftDirtyChange} discardSignal={0} />)
    typeInstruction('first')
    fireEvent.click(screen.getByRole('button', { name: /Submit/ }))
    typeInstruction('second')
    fireEvent.click(toggle())
    expect(onDraftDirtyChange).toHaveBeenLastCalledWith(true)
    view.rerender(<SubmitBar count={1} submitting={false} onSubmit={onSubmit} onDraftDirtyChange={onDraftDirtyChange} discardSignal={1} />)
    expect(onDraftDirtyChange).toHaveBeenLastCalledWith(false)
    // A refusal after the discard hands nothing back.
    await act(async () => { send.resolve(false); await send.promise })
    expect(screen.queryByLabelText('Overall instruction')).toBeNull()
    expect(onDraftDirtyChange).toHaveBeenLastCalledWith(false)
  })
})
