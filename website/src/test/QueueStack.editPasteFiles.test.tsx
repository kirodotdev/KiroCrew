import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent, createEvent } from '@testing-library/react'
import QueueStack from '../components/QueueStack'
import type { ChatMessage } from '../types'

/**
 * A queued message's edit carries text only (the queue edit has no upload
 * route), so a file pasted into the inline editor cannot attach. The editor
 * must say so instead of doing nothing, and keep the typed edit.
 */

const REFUSED = "Files can't be added to a queued message, so the pasted file was not added. To send it, paste it in the message box."

function queued(content: string, queueId = 'q1'): ChatMessage {
  return { role: 'queued', content, cls: 'msg msg-queued', ts: '', meta: { queueId } } as ChatMessage
}

function openEditor() {
  fireEvent.click(screen.getByLabelText('Edit queued message'))
  return screen.getByRole('textbox', { name: 'Edit queued message' }) as HTMLTextAreaElement
}

function fileClipboard(names: string[], text?: string) {
  const files = names.map(name => new File(['px'], name, { type: 'image/png' }))
  return {
    types: [...(files.length ? ['Files'] : []), ...(text === undefined ? [] : ['text/plain'])],
    items: files.map(file => ({ kind: 'file', type: file.type, getAsFile: () => file })),
    getData: (kind: string) => (kind.startsWith('text') && text !== undefined ? text : ''),
  }
}

function paste(target: HTMLElement, clipboardData: ReturnType<typeof fileClipboard>) {
  const event = createEvent.paste(target, { clipboardData })
  fireEvent(target, event)
  return event
}

describe('QueueStack editor: a pasted file', () => {
  it('says a pasted image was not added and keeps the editor open on the typed words', () => {
    const onEdit = vi.fn()
    render(<QueueStack messages={[queued('fix the build')]} onCancel={() => {}} onEdit={onEdit} />)
    const input = openEditor()
    fireEvent.change(input, { target: { value: 'fix the build now' } })
    expect(screen.queryByTestId('queue-edit-paste-files-refused')).toBeNull()
    const event = paste(input, fileClipboard(['screenshot.png']))
    expect(event.defaultPrevented).toBe(true)
    expect(screen.getByTestId('queue-edit-paste-files-refused')).toHaveTextContent(REFUSED)
    expect(screen.getByRole('textbox', { name: 'Edit queued message' })).toHaveValue('fix the build now')
    expect(onEdit).not.toHaveBeenCalled()
  })

  it('shows one notice for several pasted images', () => {
    render(<QueueStack messages={[queued('fix the build')]} onCancel={() => {}} onEdit={vi.fn()} />)
    const input = openEditor()
    paste(input, fileClipboard(['a.png', 'b.png', 'c.png']))
    expect(screen.getAllByTestId('queue-edit-paste-files-refused')).toHaveLength(1)
  })

  it('can be dismissed, and opening the editor again starts without it', () => {
    render(<QueueStack messages={[queued('fix the build')]} onCancel={() => {}} onEdit={vi.fn()} />)
    let input = openEditor()
    paste(input, fileClipboard(['screenshot.png']))
    const dismiss = screen.getByRole('button', { name: 'Dismiss' })
    // The press must not take focus: the editor's blur would commit and close it.
    expect(fireEvent.mouseDown(dismiss)).toBe(false)
    fireEvent.mouseUp(dismiss)
    fireEvent.click(dismiss)
    expect(screen.queryByTestId('queue-edit-paste-files-refused')).toBeNull()
    paste(input, fileClipboard(['screenshot.png']))
    fireEvent.keyDown(input, { key: 'Escape' })
    input = openEditor()
    expect(screen.queryByTestId('queue-edit-paste-files-refused')).toBeNull()
  })

  it('goes with the card it was pasted on, so a later queued message never shows it', () => {
    const onEdit = vi.fn()
    const { rerender } = render(<QueueStack messages={[queued('fix the build')]} onCancel={() => {}} onEdit={onEdit} />)
    const input = openEditor()
    paste(input, fileClipboard(['screenshot.png']))
    fireEvent.blur(input)
    expect(screen.getByTestId('queue-edit-paste-files-refused')).toBeInTheDocument()
    rerender(<QueueStack messages={[]} onCancel={() => {}} onEdit={onEdit} />)
    expect(screen.queryByTestId('queue-edit-paste-files-refused')).toBeNull()
    rerender(<QueueStack messages={[queued('a new message', 'q2')]} onCancel={() => {}} onEdit={onEdit} />)
    expect(screen.queryByTestId('queue-edit-paste-files-refused')).toBeNull()
  })

  it('leaves with its card while other cards stay queued', () => {
    const onEdit = vi.fn()
    const { rerender } = render(<QueueStack messages={[queued('fix the build')]} onCancel={() => {}} onEdit={onEdit} />)
    paste(openEditor(), fileClipboard(['screenshot.png']))
    rerender(<QueueStack messages={[queued('fix the build'), queued('then the docs', 'q2')]} onCancel={() => {}} onEdit={onEdit} />)
    expect(screen.getByTestId('queue-edit-paste-files-refused')).toBeInTheDocument()
    rerender(<QueueStack messages={[queued('then the docs', 'q2')]} onCancel={() => {}} onEdit={onEdit} />)
    expect(screen.queryByTestId('queue-edit-paste-files-refused')).toBeNull()
  })

  it('leaves a clipboard with no file and no plain text to the browser', () => {
    render(<QueueStack messages={[queued('fix the build')]} onCancel={() => {}} onEdit={vi.fn()} />)
    const input = openEditor()
    const event = paste(input, { types: ['text/html'], items: [], getData: () => '' })
    expect(event.defaultPrevented).toBe(false)
    expect(screen.queryByTestId('queue-edit-paste-files-refused')).toBeNull()
  })

  it('leaves a text paste to the textarea', () => {
    render(<QueueStack messages={[queued('fix the build')]} onCancel={() => {}} onEdit={vi.fn()} />)
    const input = openEditor()
    const event = paste(input, fileClipboard([], 'more words'))
    expect(event.defaultPrevented).toBe(false)
    expect(screen.queryByTestId('queue-edit-paste-files-refused')).toBeNull()
  })

  it('lets the text win when the clipboard holds text and an image, as the composer does', () => {
    render(<QueueStack messages={[queued('fix the build')]} onCancel={() => {}} onEdit={vi.fn()} />)
    const input = openEditor()
    const event = paste(input, fileClipboard(['render.png'], 'copied cell'))
    expect(event.defaultPrevented).toBe(false)
    expect(screen.queryByTestId('queue-edit-paste-files-refused')).toBeNull()
  })

  it('leaves a file dropped on the editor to the chat pane, which attaches it to the message box', () => {
    const paneDrop = vi.fn()
    const { container } = render(<QueueStack messages={[queued('fix the build')]} onCancel={() => {}} onEdit={vi.fn()} />)
    container.addEventListener('drop', paneDrop)
    const input = openEditor()
    const file = new File(['px'], 'screenshot.png', { type: 'image/png' })
    fireEvent.drop(input, { dataTransfer: { types: ['Files'], files: [file], items: [{ kind: 'file', type: file.type, getAsFile: () => file }] } })
    expect(paneDrop).toHaveBeenCalledTimes(1)
    expect(screen.queryByTestId('queue-edit-paste-files-refused')).toBeNull()
  })
})
