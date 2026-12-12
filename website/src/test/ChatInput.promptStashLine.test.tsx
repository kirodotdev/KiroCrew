/**
 * The status line's count ("1 draft stashed") is the way back to the drafts it
 * counts: pressing it does what Cmd/Ctrl+S does in an empty input, so a person
 * who never sees the tooltip (a phone, or no hover) can still get a draft back.
 */
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useState } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import ChatInput from '../components/ChatInput'
import { addStashEntry, loadPromptStash, makeStashEntry } from '../utils/promptStash'
import { SlotProvider } from '../providers/SlotContext'
import { renderWithProviders } from './helpers'

function Host({ initial = '', disabled = false, pendingFiles = [] as string[] }: { initial?: string; disabled?: boolean; pendingFiles?: string[] }) {
  const [value, setValue] = useState(initial)
  return (
    <SlotProvider slotId="chat-1">
      <ChatInput value={value} onChange={setValue} onSend={vi.fn()} disabled={disabled} pendingFiles={pendingFiles} promptStash />
    </SlotProvider>
  )
}

const seed = (...texts: string[]) => texts.forEach((text, i) => {
  expect(addStashEntry('chat-1', makeStashEntry(text, [], i + 1))).toBe(true)
})
const storedTexts = () => loadPromptStash('chat-1').map(e => e.text)

beforeEach(() => {
  localStorage.clear()
})

describe('ChatInput prompt stash count button', () => {
  it('puts the draft back in the input when "1 draft stashed" is clicked', async () => {
    seed('kept draft')
    renderWithProviders(<Host />)
    fireEvent.click(await screen.findByTestId('prompt-stash-count'))
    await waitFor(() => expect(screen.getByRole('textbox')).toHaveValue('kept draft'), { timeout: 500 })
    expect(storedTexts()).toEqual(['kept draft'])
  })

  it('brings the one stashed draft back when the count is clicked', async () => {
    seed('kept draft')
    renderWithProviders(<Host />)
    const input = screen.getByRole('textbox')
    const count = await screen.findByRole('button', { name: /^1 draft stashed\W+Restore stashed draft$/ })
    expect(count).toHaveAttribute('title', expect.stringContaining('Ctrl+S'))
    // Underlined at rest: a phone has no hover to show it can be pressed.
    expect(count.className.split(/\s+/)).toContain('underline')
    fireEvent.click(count)
    await waitFor(() => expect(input).toHaveValue('kept draft'))
    expect(input).toHaveFocus()
    expect(screen.queryByTestId('prompt-stash-count')).toBeNull()
    expect(screen.getByTestId('prompt-stash-notice')).toHaveTextContent('Stashed draft restored.')
  })

  it('restores from the keyboard: Tab to the count, then Enter or Space', async () => {
    const user = userEvent.setup()
    seed('by enter')
    renderWithProviders(<Host />)
    const input = screen.getByRole('textbox')
    const count = await screen.findByRole('button', { name: /1 draft stashed/ })
    act(() => { count.focus() })
    await user.keyboard('{Enter}')
    await waitFor(() => expect(input).toHaveValue('by enter'))

    act(() => { fireEvent.change(input, { target: { value: '' } }) })
    const again = await screen.findByRole('button', { name: /1 draft stashed/ })
    act(() => { again.focus() })
    await user.keyboard(' ')
    await waitFor(() => expect(input).toHaveValue('by enter'))
  })

  it('opens the list of drafts when two or more are stashed', async () => {
    seed('older', 'newer')
    renderWithProviders(<Host />)
    const input = screen.getByRole('textbox')
    fireEvent.click(await screen.findByRole('button', { name: /2 drafts stashed/ }))
    const list = await screen.findByRole('listbox')
    expect(list).toHaveFocus()
    expect(screen.getAllByRole('option').map(o => o.textContent)).toEqual(['newer', 'older'])
    fireEvent.click(screen.getAllByRole('option')[1])
    await waitFor(() => expect(input).toHaveValue('older'))
    expect(screen.getByTestId('prompt-stash-count')).toHaveTextContent('1 draft stashed')
  })

  it('keeps a draft already in the input and says to stash or send it first', async () => {
    seed('stashed one')
    renderWithProviders(<Host initial="typing now" />)
    const input = screen.getByRole('textbox')
    fireEvent.click(await screen.findByRole('button', { name: /1 draft stashed/ }))
    expect(screen.getByTestId('prompt-stash-notice')).toHaveTextContent('Stash or send your draft first.')
    expect(input).toHaveValue('typing now')
    expect(storedTexts()).toEqual(['stashed one'])
    expect(screen.queryByRole('listbox')).toBeNull()
  })

  it('refuses over attachments and leaves the stash alone', async () => {
    seed('kept')
    renderWithProviders(<Host pendingFiles={['/tmp/a.png']} />)
    fireEvent.click(await screen.findByRole('button', { name: /1 draft stashed/ }))
    expect(screen.getByRole('textbox')).toHaveValue('')
    expect(storedTexts()).toEqual(['kept'])
    expect(screen.getByTestId('prompt-stash-notice')).toHaveTextContent('Remove attachments to stash or restore.')
  })

  it('ignores a press while the input is read-only', async () => {
    seed('kept')
    renderWithProviders(<Host disabled />)
    const count = await screen.findByRole('button', { name: /1 draft stashed/ })
    expect(count).toHaveAttribute('aria-disabled', 'true')
    fireEvent.click(count)
    expect(screen.getByRole('textbox')).toHaveValue('')
    expect(storedTexts()).toEqual(['kept'])
  })
})
