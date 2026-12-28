import { describe, it, expect, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { SubmitBar } from '../components/ArtifactSubmitBar'

describe('SubmitBar draft guard', () => {
  it('reports dirty state for an unsent overall instruction and clears on discardSignal', () => {
    const onDraftDirtyChange = vi.fn()
    const { rerender } = render(
      <SubmitBar
        count={1}
        submitting={false}
        onSubmit={vi.fn()}
        onDraftDirtyChange={onDraftDirtyChange}
        discardSignal={0}
      />,
    )
    expect(onDraftDirtyChange).toHaveBeenLastCalledWith(false)

    fireEvent.click(screen.getByRole('button', { name: /instruction/i }))
    const box = screen.getByRole('textbox')
    fireEvent.change(box, { target: { value: 'Please tighten the summary' } })
    expect(onDraftDirtyChange).toHaveBeenLastCalledWith(true)

    rerender(
      <SubmitBar
        count={1}
        submitting={false}
        onSubmit={vi.fn()}
        onDraftDirtyChange={onDraftDirtyChange}
        discardSignal={1}
      />,
    )
    expect(screen.queryByRole('textbox')).toBeNull()
    expect(onDraftDirtyChange).toHaveBeenLastCalledWith(false)
  })
})
