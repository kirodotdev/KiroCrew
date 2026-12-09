import { act, createEvent, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { useState } from 'react'
import { describe, expect, it, vi } from 'vitest'

import ChatDropOverlay, { useChatFileDrop } from '../components/ChatDropOverlay'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../hooks/useEscapeLayer'

function fileTransfer(): DataTransfer {
  const file = new File(['hello'], 'hello.txt', { type: 'text/plain' })
  return {
    types: ['Files'],
    items: [{ kind: 'file', type: file.type, getAsFile: () => file }],
    files: [file],
    dropEffect: 'none',
  } as unknown as DataTransfer
}

function internalTransfer(): DataTransfer {
  return {
    types: ['application/x-kiro-session'],
    items: [],
    files: [],
    dropEffect: 'none',
  } as unknown as DataTransfer
}

function explorerDragTransfer(): DataTransfer {
  return {
    types: ['Files'],
    items: [],
    files: [],
    dropEffect: 'none',
  } as unknown as DataTransfer
}

function Harness({ onDrop }: { onDrop: (dataTransfer: DataTransfer) => void }) {
  const { active, dropTargetProps } = useChatFileDrop(onDrop)
  return (
    <div data-testid="drop-target" {...dropTargetProps}>
      <div data-testid="nested-child" />
      <ChatDropOverlay active={active} />
    </div>
  )
}

/** A layer open before the drag, as a list menu registers one. */
function EscapeBelow({ onEscape }: { onEscape: () => void }) {
  useEscapeLayer(true, () => { onEscape(); return 'take' }, ESCAPE_PRIORITY.menu)
  return null
}

/** A pane whose row can unmount mid-drag, as a transcript row re-renders. */
function UnmountingRowHarness({ onEscape = () => {}, onDrop = () => {}, cancelOnEscape }: {
  onEscape?: () => void
  onDrop?: (dataTransfer: DataTransfer) => void
  cancelOnEscape?: boolean
}) {
  const [rowShown, setRowShown] = useState(true)
  const { active, dropTargetProps } = useChatFileDrop(onDrop, { cancelOnEscape })
  return (
    <>
      <EscapeBelow onEscape={onEscape} />
      <div data-testid="drop-target" {...dropTargetProps}>
        {rowShown && <div data-testid="nested-child" />}
        <button type="button" onClick={() => setRowShown(false)}>remove row</button>
        <ChatDropOverlay active={active} />
      </div>
      {/* eslint-disable-next-line jsx-a11y/no-static-element-interactions -- test harness drop target only */}
      <div
        data-testid="sidebar"
        onDragOver={(event) => event.preventDefault()}
        onDrop={(event) => { event.preventDefault(); event.stopPropagation() }}
      />
    </>
  )
}

/** The events Chromium delivers when the row under a file drag is removed and
 *  the drag then leaves the pane: no dragleave for the removed row. */
function dragAcrossRemovedRow() {
  const dataTransfer = fileTransfer()
  fireEvent.dragEnter(screen.getByTestId('nested-child'), { dataTransfer })
  fireEvent.click(screen.getByRole('button', { name: 'remove row' }))
  const target = screen.getByTestId('drop-target')
  const sidebar = screen.getByTestId('sidebar')
  fireEvent.dragEnter(target, { dataTransfer })
  fireEvent.dragEnter(sidebar, { dataTransfer })
  dragLeave(target, sidebar)
  fireEvent.dragOver(sidebar, { dataTransfer })
}

/** jsdom has no DragEvent, so the related target is set on the event itself. */
function dragLeave(element: Element, relatedTarget: Element | null) {
  const event = createEvent.dragLeave(element, { dataTransfer: fileTransfer() })
  Object.defineProperty(event, 'relatedTarget', { value: relatedTarget })
  fireEvent(element, event)
}

/** The drag leaves the window, or is cancelled: a leave with no related
 *  target and no dragenter before it in the same step. */
const dragOutOfWindow = (element: Element) => dragLeave(element, null)

/** One step of a crossing inside the page as WebKit builds send it: the
 *  dragenter on the new element, then a dragleave with no related target on
 *  the old one. The dragover comes in a later step. */
function crossAsWebKit(from: Element, to: Element) {
  fireEvent.dragEnter(to, { dataTransfer: fileTransfer() })
  dragLeave(from, null)
}

/** Ends the current browser step, so the next events arrive in a new task. */
const settle = () => act(() => new Promise<void>((resolve) => { window.setTimeout(resolve, 0) }))

const movePointer = (buttons: number) =>
  act(() => { window.dispatchEvent(new MouseEvent('pointermove', { buttons })) })

const pressEscape = () =>
  act(() => { fireEvent.keyDown(document.body, { key: 'Escape' }) })

describe('ChatDropOverlay', () => {
  it('ends a drag whose row unmounted once it leaves the window', async () => {
    const onEscape = vi.fn()
    render(<UnmountingRowHarness onEscape={onEscape} />)
    dragAcrossRemovedRow()
    expect(screen.getByTestId('chat-drop-overlay')).toBeInTheDocument()
    await settle()

    dragOutOfWindow(screen.getByTestId('sidebar'))
    await settle()
    await waitFor(() => expect(screen.queryByTestId('chat-drop-overlay')).not.toBeInTheDocument())
    pressEscape()
    expect(onEscape).toHaveBeenCalledTimes(1)
  })

  it('ends a drag whose row unmounted once another target takes the drop', async () => {
    const onEscape = vi.fn()
    render(<UnmountingRowHarness onEscape={onEscape} />)
    dragAcrossRemovedRow()

    fireEvent.drop(screen.getByTestId('sidebar'), { dataTransfer: fileTransfer() })
    await settle()
    await waitFor(() => expect(screen.queryByTestId('chat-drop-overlay')).not.toBeInTheDocument())
    pressEscape()
    expect(onEscape).toHaveBeenCalledTimes(1)
  })

  it('keeps the drag across WebKit crossings whose leaves carry no related target', async () => {
    const onEscape = vi.fn()
    const onDrop = vi.fn()
    render(<UnmountingRowHarness onEscape={onEscape} onDrop={onDrop} />)
    const target = screen.getByTestId('drop-target')
    const child = screen.getByTestId('nested-child')
    fireEvent.dragEnter(target, { dataTransfer: fileTransfer() })
    await settle()

    crossAsWebKit(target, child)
    await settle()
    fireEvent.dragOver(child, { dataTransfer: fileTransfer() })
    await settle()
    crossAsWebKit(child, target)
    await settle()
    pressEscape()
    expect(onEscape).not.toHaveBeenCalled()
  })

  it('keeps an Escape-cancelled drag cancelled across a WebKit crossing', async () => {
    const onDrop = vi.fn()
    render(<Harness onDrop={onDrop} />)
    const target = screen.getByTestId('drop-target')
    const child = screen.getByTestId('nested-child')
    const dataTransfer = fileTransfer()
    fireEvent.dragEnter(target, { dataTransfer })
    pressEscape()
    await settle()

    crossAsWebKit(target, child)
    await settle()
    fireEvent.dragOver(child, { dataTransfer })
    expect(dataTransfer.dropEffect).toBe('none')
    fireEvent.drop(child, { dataTransfer })
    expect(onDrop).not.toHaveBeenCalled()
  })

  it('keeps an active drag when another pointer moves with no button held', async () => {
    const onEscape = vi.fn()
    render(<UnmountingRowHarness onEscape={onEscape} />)
    fireEvent.dragEnter(screen.getByTestId('drop-target'), { dataTransfer: fileTransfer() })

    movePointer(0)
    await settle()
    pressEscape()
    expect(onEscape).not.toHaveBeenCalled()
  })

  it('keeps an Escape-cancelled drag cancelled when another pointer moves', () => {
    const onDrop = vi.fn()
    render(<Harness onDrop={onDrop} />)
    const target = screen.getByTestId('drop-target')
    const dataTransfer = fileTransfer()
    fireEvent.dragEnter(target, { dataTransfer })
    pressEscape()

    movePointer(0)
    fireEvent.dragOver(target, { dataTransfer })
    expect(dataTransfer.dropEffect).toBe('none')
    fireEvent.drop(target, { dataTransfer })
    expect(onDrop).not.toHaveBeenCalled()
  })

  it('accepts the next drag after an Escape-cancelled drag lost its row and left the window', async () => {
    const onDrop = vi.fn()
    render(<UnmountingRowHarness onDrop={onDrop} />)
    fireEvent.dragEnter(screen.getByTestId('nested-child'), { dataTransfer: fileTransfer() })
    pressEscape()
    fireEvent.click(screen.getByRole('button', { name: 'remove row' }))
    fireEvent.dragEnter(screen.getByTestId('drop-target'), { dataTransfer: fileTransfer() })
    await settle()
    dragOutOfWindow(screen.getByTestId('drop-target'))
    await settle()

    const target = screen.getByTestId('drop-target')
    fireEvent.dragEnter(target, { dataTransfer: fileTransfer() })
    await waitFor(() => expect(screen.getByTestId('chat-drop-overlay')).toBeInTheDocument())
    fireEvent.drop(target, { dataTransfer: fileTransfer() })
    expect(onDrop).toHaveBeenCalledTimes(1)
  })

  it('holds no Escape layer for a host that draws no overlay', () => {
    const onEscape = vi.fn()
    render(<UnmountingRowHarness onEscape={onEscape} cancelOnEscape={false} />)
    fireEvent.dragEnter(screen.getByTestId('drop-target'), { dataTransfer: fileTransfer() })

    pressEscape()
    expect(onEscape).toHaveBeenCalledTimes(1)
  })

  it('covers the pane for file drags without flickering across nested children', async () => {
    render(<Harness onDrop={vi.fn()} />)
    const target = screen.getByTestId('drop-target')
    const child = screen.getByTestId('nested-child')
    const dataTransfer = fileTransfer()

    fireEvent.dragEnter(target, { dataTransfer })
    expect(screen.getByTestId('chat-drop-overlay')).toHaveClass('pointer-events-none')
    expect(screen.getByText('Drop to attach')).toBeInTheDocument()

    fireEvent.dragEnter(child, { dataTransfer })
    fireEvent.dragLeave(child, { dataTransfer })
    expect(screen.getByTestId('chat-drop-overlay')).toBeInTheDocument()

    fireEvent.dragLeave(target, { dataTransfer })
    await waitFor(() => expect(screen.queryByTestId('chat-drop-overlay')).not.toBeInTheDocument())
  })

  it('dispatches one drop through the shared handler', () => {
    const onDrop = vi.fn()
    render(<Harness onDrop={onDrop} />)
    const target = screen.getByTestId('drop-target')
    const dataTransfer = fileTransfer()

    fireEvent.dragEnter(target, { dataTransfer })
    fireEvent.dragOver(target, { dataTransfer })
    fireEvent.drop(target, { dataTransfer })

    expect(onDrop).toHaveBeenCalledTimes(1)
    expect(onDrop.mock.calls[0][0].items[0].getAsFile()?.name).toBe('hello.txt')
  })

  it('clears a drag whose nested target disappears before dragleave', async () => {
    render(<Harness onDrop={vi.fn()} />)
    const dataTransfer = fileTransfer()

    fireEvent.dragEnter(screen.getByTestId('nested-child'), { dataTransfer })
    expect(screen.getByTestId('chat-drop-overlay')).toBeInTheDocument()

    fireEvent.dragEnd(window, { dataTransfer })
    await waitFor(() => expect(screen.queryByTestId('chat-drop-overlay')).not.toBeInTheDocument())
  })

  it('activates for a Windows Explorer drag before file items are exposed', () => {
    render(<Harness onDrop={vi.fn()} />)
    fireEvent.dragEnter(screen.getByTestId('drop-target'), {
      dataTransfer: explorerDragTransfer(),
    })

    expect(screen.getByTestId('chat-drop-overlay')).toBeInTheDocument()
  })

  it('ignores internal drags used by the session grid', () => {
    const onDrop = vi.fn()
    render(<Harness onDrop={onDrop} />)
    const target = screen.getByTestId('drop-target')
    const dataTransfer = internalTransfer()

    fireEvent.dragEnter(target, { dataTransfer })
    fireEvent.dragOver(target, { dataTransfer })
    fireEvent.drop(target, { dataTransfer })

    expect(screen.queryByTestId('chat-drop-overlay')).not.toBeInTheDocument()
    expect(onDrop).not.toHaveBeenCalled()
  })

  it('lets Escape cancel the current drag until it leaves or drops', async () => {
    const onDrop = vi.fn()
    render(<Harness onDrop={onDrop} />)
    const target = screen.getByTestId('drop-target')
    const dataTransfer = fileTransfer()

    fireEvent.dragEnter(target, { dataTransfer })
    fireEvent.keyDown(document.body, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByTestId('chat-drop-overlay')).not.toBeInTheDocument())

    fireEvent.dragOver(target, { dataTransfer })
    expect(screen.queryByTestId('chat-drop-overlay')).not.toBeInTheDocument()
    expect(dataTransfer.dropEffect).toBe('none')
    fireEvent.drop(target, { dataTransfer })
    expect(onDrop).not.toHaveBeenCalled()
  })
})
