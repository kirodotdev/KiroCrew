import { describe, it, expect, vi } from 'vitest'
import { screen, fireEvent, waitFor } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import ChatInput from '../components/ChatInput'

/**
 * A host with no upload route (the crew chat window) must not swallow a pasted
 * file: the composer says the file was not attached.
 */

const LAZY_COMPOSER_MOUNT = { timeout: 5000 }

function imageClipboard() {
  const file = new File(['px'], 'screenshot.png', { type: 'image/png' })
  return {
    types: ['Files'],
    items: [{ kind: 'file', type: 'image/png', getAsFile: () => file }],
    getData: () => '',
  }
}

describe('ChatInput paste with no upload route', () => {
  it('says a pasted image was not attached in a chat with no upload route', () => {
    renderWithProviders(<ChatInput value="" onChange={vi.fn()} onSend={vi.fn()} />)
    expect(screen.queryByTestId('paste-files-refused')).toBeNull()
    fireEvent.paste(screen.getByRole('textbox'), { clipboardData: imageClipboard() })
    expect(screen.getByTestId('paste-files-refused')).toHaveTextContent("Files can't be attached in this chat, so the pasted file was not added.")
    // One solid row: the notice draws no box of its own inside it.
    expect(screen.getByTestId('paste-files-refused').parentElement).toHaveClass('bg-card')
    expect(screen.getByTestId('paste-files-refused').className).not.toMatch(/\bborder\b|\bbg-/)
  })

  it("points a crew session's paste at the crew's own dashboard, and the notice can be dismissed", () => {
    renderWithProviders(<ChatInput value="" onChange={vi.fn()} onSend={vi.fn()} sessionOnPeer />)
    fireEvent.paste(screen.getByRole('textbox'), { clipboardData: imageClipboard() })
    expect(screen.getByTestId('paste-files-refused')).toHaveTextContent("Files can't be attached in this window. To share the file, paste it on the crew's own dashboard.")
    fireEvent.click(screen.getByRole('button', { name: 'Dismiss' }))
    expect(screen.queryByTestId('paste-files-refused')).toBeNull()
  })

  it('leaves a text paste alone', () => {
    const onChange = vi.fn()
    renderWithProviders(<ChatInput value="" onChange={onChange} onSend={vi.fn()} sessionOnPeer />)
    fireEvent.paste(screen.getByRole('textbox'), {
      clipboardData: { types: ['text/plain'], items: [], getData: () => 'hello' },
    })
    expect(screen.queryByTestId('paste-files-refused')).toBeNull()
  })

  it('shows no notice when the host has an upload route', () => {
    const onUploadFiles = vi.fn()
    renderWithProviders(<ChatInput value="" onChange={vi.fn()} onSend={vi.fn()} onUploadFiles={onUploadFiles} />)
    fireEvent.paste(screen.getByRole('textbox'), { clipboardData: imageClipboard() })
    expect(onUploadFiles).toHaveBeenCalledTimes(1)
    expect(screen.queryByTestId('paste-files-refused')).toBeNull()
  })

  it('says the same in the rich composer', async () => {
    renderWithProviders(<ChatInput value="" onChange={vi.fn()} onSend={vi.fn()} sessionOnPeer lexicalComposer />)
    const editor = await screen.findByRole('textbox', undefined, LAZY_COMPOSER_MOUNT)
    await waitFor(() => expect(editor).toHaveAttribute('contenteditable', 'true'), LAZY_COMPOSER_MOUNT)
    const event = new Event('paste', { bubbles: true, cancelable: true }) as ClipboardEvent
    Object.defineProperty(event, 'clipboardData', { value: imageClipboard() })
    fireEvent(editor, event)
    expect(await screen.findByTestId('paste-files-refused')).toHaveTextContent("paste it on the crew's own dashboard")
    expect(event.defaultPrevented).toBe(true)
  })
})
