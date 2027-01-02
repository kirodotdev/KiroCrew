import { describe, it, expect, vi } from 'vitest'
import { render, fireEvent, screen, waitFor } from '@testing-library/react'
import '../i18n/all'

import MarkdownRenderer from '../components/MarkdownRenderer'
import { WorkflowRunLinkCtx } from '../components/markdown/contexts'

const RUN = 'wf_80c2030b6116f322'

function renderWith(content: string, onRunOpen = vi.fn()) {
  render(
    <WorkflowRunLinkCtx.Provider value={{ runs: new Map([[RUN, 'build-and-verify-run-12']]), onRunOpen }}>
      <MarkdownRenderer content={content} />
    </WorkflowRunLinkCtx.Provider>,
  )
  return onRunOpen
}

describe('workflow run chip', () => {
  it("names a backticked run id by the run's name and opens the run on a click", () => {
    // Given: a reply naming a run of this chat by its id
    const onRunOpen = renderWith(`The build-and-verify workflow is running as \`${RUN}\`.`)
    // When: the person clicks the chip
    const chip = screen.getByRole('button', { name: 'Open build-and-verify-run-12 in the Workflows panel' })
    expect(chip).toHaveTextContent('build-and-verify-run-12')
    expect(chip).not.toHaveTextContent(RUN)
    fireEvent.click(chip)
    // Then: the run opens; the id rides in the chip's description, not its text
    expect(onRunOpen).toHaveBeenCalledWith(RUN)
    expect(chip).toHaveAttribute('data-chip-action', 'navigate')
  })

  it('copies the id on Ctrl/Cmd+click instead of opening the run', async () => {
    // Given: the same chip, and a clipboard that takes the write
    const writeText = vi.fn(async () => {})
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })
    const onRunOpen = renderWith(`Running as \`${RUN}\`.`)
    // When: the person Ctrl+clicks it
    fireEvent.click(screen.getByRole('button', { name: /Open build-and-verify-run-12/ }), { ctrlKey: true })
    // Then: the id is copied and nothing opens
    await waitFor(() => expect(writeText).toHaveBeenCalledWith(RUN))
    expect(onRunOpen).not.toHaveBeenCalled()
  })

  it('keeps an id the chat cannot open a copy chip', () => {
    // Given: a reply naming a run the host does not list
    renderWith('Running as `wf_0000000000000000`.')
    // When / Then: it stays the plain copy chip that shows the id
    const chip = screen.getByText('wf_0000000000000000')
    expect(chip).toHaveAttribute('data-chip-action', 'copy')
  })
})
