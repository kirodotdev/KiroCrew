import { act, createEvent, fireEvent, render, screen } from '@testing-library/react'
import { useState } from 'react'
import { describe, expect, it, vi } from 'vitest'

import { useChatFileDrop } from '../components/ChatDropOverlay'
import { usePreventFileDropNavigation } from './usePreventFileDropNavigation'

function transfer(types: string[]): DataTransfer {
  const file = new File(['hello'], 'hello.txt', { type: 'text/plain' })
  const carriesFile = types.includes('Files')
  return {
    types,
    items: carriesFile ? [{ kind: 'file', type: file.type, getAsFile: () => file }] : [],
    files: carriesFile ? [file] : [],
    dropEffect: 'none',
  } as unknown as DataTransfer
}

const fileTransfer = () => transfer(['Files'])
const internalTransfer = () => transfer(['application/x-kiro-session'])

/** A page with the guard, a sessions-sidebar row outside any drop target and
 *  a chat pane whose row can unmount, as ChatPage lays them out. */
function Page({ onPaneDrop = () => {} }: { onPaneDrop?: (dataTransfer: DataTransfer) => void }) {
  usePreventFileDropNavigation()
  const [sidebarRowShown, setSidebarRowShown] = useState(true)
  const [paneRowShown, setPaneRowShown] = useState(true)
  const { dropTargetProps } = useChatFileDrop(onPaneDrop)
  return (
    <div>
      <button type="button" onClick={() => setSidebarRowShown(false)}>remove sidebar row</button>
      <button type="button" onClick={() => setPaneRowShown(false)}>remove pane row</button>
      <nav>{sidebarRowShown && <div data-testid="sidebar-row" />}</nav>
      <div data-testid="pane" {...dropTargetProps}>
        {paneRowShown && <div data-testid="pane-row" />}
      </div>
    </div>
  )
}

function dispatch(type: 'dragEnter' | 'dragOver' | 'drop', target: Element, dataTransfer: DataTransfer): Event {
  const event = createEvent[type](target, { dataTransfer })
  fireEvent(target, event)
  return event
}

/** The drag enters the element, then it unmounts with no drag update in
 *  between, so Blink and WebKit still hold it as the element under the drag. */
function dragOntoThenRemove(testId: string, removeLabel: string, dataTransfer: DataTransfer): Element {
  const element = screen.getByTestId(testId)
  dispatch('dragEnter', element, dataTransfer)
  dispatch('dragOver', element, dataTransfer)
  fireEvent.click(screen.getByRole('button', { name: removeLabel }))
  expect(element.isConnected).toBe(false)
  return element
}

async function settle() {
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)) })
}

describe('usePreventFileDropNavigation', () => {
  it('cancels a file drag and drop anywhere on the page', () => {
    render(<Page />)
    const row = screen.getByTestId('sidebar-row')
    const over = dispatch('dragOver', row, fileTransfer())
    expect(over.defaultPrevented).toBe(true)
    const drop = dispatch('drop', row, fileTransfer())
    expect(drop.defaultPrevented).toBe(true)
  })

  it('cancels the dragenter of a file drag that crosses onto an element outside any drop target', () => {
    render(<Page />)
    const row = screen.getByTestId('sidebar-row')
    expect(dispatch('dragEnter', row, fileTransfer()).defaultPrevented).toBe(true)
    expect(dispatch('drop', row, fileTransfer()).defaultPrevented).toBe(true)
  })

  it('still attaches a file dropped on the drop target right after its dragenter, once', async () => {
    const onPaneDrop = vi.fn()
    render(<Page onPaneDrop={onPaneDrop} />)
    const row = screen.getByTestId('pane-row')
    expect(dispatch('dragEnter', row, fileTransfer()).defaultPrevented).toBe(true)
    expect(dispatch('drop', row, fileTransfer()).defaultPrevented).toBe(true)
    await settle()
    expect(onPaneDrop).toHaveBeenCalledTimes(1)
  })

  it('leaves an in-page drag that carries no files alone', () => {
    render(<Page />)
    const row = screen.getByTestId('sidebar-row')
    expect(dispatch('dragEnter', row, internalTransfer()).defaultPrevented).toBe(false)
    expect(dispatch('dragOver', row, internalTransfer()).defaultPrevented).toBe(false)
    expect(dispatch('drop', row, internalTransfer()).defaultPrevented).toBe(false)
  })

  it('leaves a file drag over a file input to the browser, which puts the file in the input', () => {
    render(<><Page /><input type="file" aria-label="pick a file" /></>)
    const input = screen.getByLabelText('pick a file')
    expect(dispatch('dragEnter', input, fileTransfer()).defaultPrevented).toBe(false)
    expect(dispatch('dragOver', input, fileTransfer()).defaultPrevented).toBe(false)
    expect(dispatch('drop', input, fileTransfer()).defaultPrevented).toBe(false)
  })

  it('cancels a file dropped on a sidebar row that unmounted under the drag', () => {
    render(<Page />)
    const row = dragOntoThenRemove('sidebar-row', 'remove sidebar row', fileTransfer())
    const drop = dispatch('drop', row, fileTransfer())
    expect(drop.defaultPrevented).toBe(true)
  })

  it('leaves a non-file drop on a sidebar row that unmounted under the drag alone', () => {
    render(<Page />)
    const row = dragOntoThenRemove('sidebar-row', 'remove sidebar row', internalTransfer())
    expect(dispatch('drop', row, internalTransfer()).defaultPrevented).toBe(false)
  })

  it('still attaches a file dropped on a pane row that unmounted under the drag, once', async () => {
    const onPaneDrop = vi.fn()
    render(<Page onPaneDrop={onPaneDrop} />)
    const row = dragOntoThenRemove('pane-row', 'remove pane row', fileTransfer())
    const drop = dispatch('drop', row, fileTransfer())
    await settle()
    expect(drop.defaultPrevented).toBe(true)
    expect(onPaneDrop).toHaveBeenCalledTimes(1)
  })

  it('stops listening on the last entered element once the page unmounts', () => {
    const { unmount } = render(<Page />)
    const row = dragOntoThenRemove('sidebar-row', 'remove sidebar row', fileTransfer())
    unmount()
    expect(dispatch('drop', row, fileTransfer()).defaultPrevented).toBe(false)
  })

  it('stops cancelling file drag events once the page unmounts', () => {
    const { unmount } = render(<Page />)
    const row = screen.getByTestId('sidebar-row')
    unmount()
    document.body.appendChild(row)
    expect(dispatch('dragEnter', row, fileTransfer()).defaultPrevented).toBe(false)
    expect(dispatch('dragOver', row, fileTransfer()).defaultPrevented).toBe(false)
    row.remove()
  })
})
