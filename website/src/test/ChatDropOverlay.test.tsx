import { act, createEvent, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { useState } from 'react'
import { createPortal } from 'react-dom'
import { describe, expect, it, vi } from 'vitest'

import { AdoptPaneHost, useKeptPaneHost } from '../components/AdoptPaneHost'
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
    <div data-testid="drop-target" data-active={String(active)} {...dropTargetProps}>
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
  const [sidebarShown, setSidebarShown] = useState(true)
  const { active, dropTargetProps } = useChatFileDrop(onDrop, { cancelOnEscape })
  return (
    <>
      <EscapeBelow onEscape={onEscape} />
      <div data-testid="drop-target" data-active={String(active)} {...dropTargetProps}>
        {rowShown && <div data-testid="nested-child" />}
        <button type="button" onClick={() => setRowShown(false)}>remove row</button>
        {/* eslint-disable-next-line jsx-a11y/no-static-element-interactions -- test harness drop target only */}
        <div
          data-testid="composer"
          onDragOver={(event) => event.preventDefault()}
          onDrop={(event) => { event.preventDefault(); event.stopPropagation() }}
        />
        <ChatDropOverlay active={active} />
      </div>
      {sidebarShown && (
        // eslint-disable-next-line jsx-a11y/no-static-element-interactions -- test harness drop target only
        <div
          data-testid="sidebar"
          onDragOver={(event) => event.preventDefault()}
          onDrop={(event) => { event.preventDefault(); event.stopPropagation() }}
        />
      )}
      <button type="button" onClick={() => setSidebarShown(false)}>remove sidebar</button>
    </>
  )
}

/** A drop target rendered into a kept pane host, as the side panel's Files
 *  tab is: when the surface lets go of the host, the row leaves the page
 *  inside React's portal container. */
function KeptHostHarness({ onDrop }: { onDrop: (dataTransfer: DataTransfer) => void }) {
  const host = useKeptPaneHost()
  const [surfaceShown, setSurfaceShown] = useState(true)
  const { active, dropTargetProps } = useChatFileDrop(onDrop)
  return (
    <>
      {surfaceShown && <AdoptPaneHost host={host} />}
      <button type="button" onClick={() => setSurfaceShown(false)}>surface leaves</button>
      {host && createPortal(
        <div data-testid="kept-target" data-active={String(active)} {...dropTargetProps}>
          <div data-testid="kept-row" />
        </div>,
        host,
      )}
    </>
  )
}

/** A pane drop target inside another one, whose row can unmount mid-drag. */
function NestedTargetsHarness({ onInnerDrop, onOuterDrop }: {
  onInnerDrop: (dataTransfer: DataTransfer) => void
  onOuterDrop: (dataTransfer: DataTransfer) => void
}) {
  const [rowShown, setRowShown] = useState(true)
  const outer = useChatFileDrop(onOuterDrop)
  const inner = useChatFileDrop(onInnerDrop)
  return (
    <div data-testid="outer-target" data-active={String(outer.active)} {...outer.dropTargetProps}>
      <div data-testid="drop-target" data-active={String(inner.active)} {...inner.dropTargetProps}>
        {rowShown && <div data-testid="nested-child" />}
        <button type="button" onClick={() => setRowShown(false)}>remove row</button>
      </div>
    </div>
  )
}

/** A pane that swaps its drop target element mid-drag, as a keyed pane
 *  remounts when its chat re-renders. */
function RemountingPaneHarness() {
  const [paneKey, setPaneKey] = useState(0)
  const { active, dropTargetProps } = useChatFileDrop(() => {})
  return (
    <>
      <div key={paneKey} data-testid="drop-target" data-active={String(active)} {...dropTargetProps}>
        <ChatDropOverlay active={active} />
      </div>
      <button type="button" onClick={() => setPaneKey((key) => key + 1)}>remount pane</button>
      <div data-testid="sidebar" />
    </>
  )
}

/** A pane that portals a layer to <body>, as OverlayPortal renders its menus:
 *  outside the pane's DOM, inside its React tree. */
function PortalLayerHarness({ onDrop = () => {} }: { onDrop?: (dataTransfer: DataTransfer) => void }) {
  const { active, dropTargetProps } = useChatFileDrop(onDrop)
  return (
    <>
      <div data-testid="drop-target" data-active={String(active)} {...dropTargetProps}>
        <div data-testid="nested-child" />
        {createPortal(<div data-testid="portal-layer" />, document.body)}
        <ChatDropOverlay active={active} />
      </div>
      <div data-testid="sidebar" />
    </>
  )
}

/** The hook's own state; the overlay's exit animation keeps its node in the
 *  document for a moment after the hook turns it off. */
const dragActive = () => screen.getByTestId('drop-target').dataset.active === 'true'

/** Browsers stamp every event of one drag update with that update's time; the
 *  next update carries a later one unless clamping ties them. */
let stepTime = 0
const nextStep = () => { stepTime += 16 }

function fireDrag(
  kind: 'dragEnter' | 'dragOver' | 'dragLeave',
  element: Element,
  { relatedTarget, dataTransfer = fileTransfer() }: { relatedTarget?: Element | null; dataTransfer?: DataTransfer } = {},
) {
  const event = createEvent[kind](element, { dataTransfer })
  Object.defineProperty(event, 'timeStamp', { value: stepTime })
  // The test DOM has no DragEvent, so the related target is set on the event itself.
  if (relatedTarget !== undefined) Object.defineProperty(event, 'relatedTarget', { value: relatedTarget })
  fireEvent(element, event)
}

/** The events Chromium delivers when the row under a file drag is removed
 *  while the drag stays over the pane: no dragleave for the removed row. */
function dragAcrossRemovedRow() {
  nextStep()
  fireDrag('dragEnter', screen.getByTestId('nested-child'))
  fireEvent.click(screen.getByRole('button', { name: 'remove row' }))
  nextStep()
  const target = screen.getByTestId('drop-target')
  fireDrag('dragEnter', target)
  fireDrag('dragOver', target)
}

/** The drag enters the row, then the row unmounts with no update in between,
 *  so the browser still holds the detached row as the element under the drag. */
function dragOntoRowThenRemoveIt(): Element {
  const row = screen.getByTestId('nested-child')
  nextStep()
  fireDrag('dragEnter', row)
  fireDrag('dragOver', row)
  fireEvent.click(screen.getByRole('button', { name: 'remove row' }))
  expect(row.isConnected).toBe(false)
  return row
}

/** One step of a crossing inside the page as Blink sends it: the dragenter on
 *  the new element, then the dragleave on the old one naming the new one. */
function cross(from: Element, to: Element) {
  nextStep()
  fireDrag('dragEnter', to)
  fireDrag('dragLeave', from, { relatedTarget: to })
}

/** The drag leaves the window, or is cancelled: a leave with no related
 *  target, in a step of its own. */
function dragOutOfWindow(element: Element) {
  nextStep()
  fireDrag('dragLeave', element, { relatedTarget: null })
}

/** One step of a crossing inside the page as WebKit builds send it: the
 *  dragenter on the new element, then a dragleave with no related target on
 *  the old one. The dragover comes in a later step. */
function crossAsWebKit(from: Element, to: Element) {
  nextStep()
  fireDrag('dragEnter', to)
  fireDrag('dragLeave', from, { relatedTarget: null })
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

    dragOutOfWindow(screen.getByTestId('drop-target'))
    await settle()
    await waitFor(() => expect(screen.queryByTestId('chat-drop-overlay')).not.toBeInTheDocument())
    pressEscape()
    expect(onEscape).toHaveBeenCalledTimes(1)
  })

  it('ends a drag whose row unmounted once another target takes the drop', async () => {
    const onEscape = vi.fn()
    render(<UnmountingRowHarness onEscape={onEscape} />)
    dragAcrossRemovedRow()
    const composer = screen.getByTestId('composer')
    cross(screen.getByTestId('drop-target'), composer)

    fireEvent.drop(composer, { dataTransfer: fileTransfer() })
    await settle()
    await waitFor(() => expect(screen.queryByTestId('chat-drop-overlay')).not.toBeInTheDocument())
    pressEscape()
    expect(onEscape).toHaveBeenCalledTimes(1)
  })

  it('keeps the overlay while a drag that lost its row stays over the pane', async () => {
    render(<UnmountingRowHarness />)
    dragAcrossRemovedRow()
    await settle()

    nextStep()
    fireDrag('dragOver', screen.getByTestId('drop-target'))
    await settle()
    expect(dragActive()).toBe(true)
  })

  it('ends a drag whose row unmounted under it when the next update leaves the window', async () => {
    const onEscape = vi.fn()
    render(<UnmountingRowHarness onEscape={onEscape} />)
    const row = dragOntoRowThenRemoveIt()
    expect(dragActive()).toBe(true)

    // Blink sends the exit's dragleave to the row it still holds, now detached.
    dragOutOfWindow(row)
    await settle()
    expect(dragActive()).toBe(false)
    pressEscape()
    expect(onEscape).toHaveBeenCalledTimes(1)
  })

  it('keeps a drag whose row unmounted under it when the next update enters the pane', async () => {
    render(<UnmountingRowHarness />)
    const row = dragOntoRowThenRemoveIt()

    const composer = screen.getByTestId('composer')
    nextStep()
    fireDrag('dragEnter', composer)
    fireDrag('dragLeave', row, { relatedTarget: composer })
    fireDrag('dragOver', composer)
    await settle()
    expect(dragActive()).toBe(true)
  })

  it('ends a WebKit drag whose row unmounted under it when the next update enters the pane and then leaves', async () => {
    const onEscape = vi.fn()
    render(<UnmountingRowHarness onEscape={onEscape} />)
    const row = dragOntoRowThenRemoveIt()

    const composer = screen.getByTestId('composer')
    crossAsWebKit(row, composer)
    await settle()
    expect(dragActive()).toBe(true)
    dragOutOfWindow(composer)
    await settle()
    expect(dragActive()).toBe(false)
    pressEscape()
    expect(onEscape).toHaveBeenCalledTimes(1)
  })

  it('accepts a drop on the pane after the row under the drag unmounted', async () => {
    const onDrop = vi.fn()
    render(<UnmountingRowHarness onDrop={onDrop} />)
    dragOntoRowThenRemoveIt()

    nextStep()
    fireEvent.drop(screen.getByTestId('drop-target'), { dataTransfer: fileTransfer() })
    await settle()
    expect(onDrop).toHaveBeenCalledTimes(1)
    expect(dragActive()).toBe(false)
  })

  it('accepts the next drag after an Escape-cancelled drag lost the row under it and left the window', async () => {
    const onDrop = vi.fn()
    render(<UnmountingRowHarness onDrop={onDrop} />)
    const row = dragOntoRowThenRemoveIt()
    pressEscape()
    expect(dragActive()).toBe(false)

    dragOutOfWindow(row)
    await settle()
    nextStep()
    const target = screen.getByTestId('drop-target')
    fireDrag('dragEnter', target)
    fireDrag('dragOver', target)
    expect(dragActive()).toBe(true)
    fireEvent.drop(target, { dataTransfer: fileTransfer() })
    expect(onDrop).toHaveBeenCalledTimes(1)
  })

  it('attaches a file dropped with no drag update since the row under it unmounted', async () => {
    const onDrop = vi.fn()
    const onEscape = vi.fn()
    render(<UnmountingRowHarness onDrop={onDrop} onEscape={onEscape} />)
    const row = dragOntoRowThenRemoveIt()

    // Blink and WebKit send the drop to the row they still hold, now detached.
    const drop = createEvent.drop(row, { dataTransfer: fileTransfer() })
    fireEvent(row, drop)
    await settle()
    expect(onDrop).toHaveBeenCalledTimes(1)
    expect(onDrop.mock.calls[0][0].files[0].name).toBe('hello.txt')
    expect(drop.defaultPrevented).toBe(true)
    expect(dragActive()).toBe(false)
    pressEscape()
    expect(onEscape).toHaveBeenCalledTimes(1)
  })

  it('refuses an Escape-cancelled file dropped on the row that unmounted under it, then accepts the next drag', async () => {
    const onDrop = vi.fn()
    render(<UnmountingRowHarness onDrop={onDrop} />)
    const row = dragOntoRowThenRemoveIt()
    pressEscape()

    const drop = createEvent.drop(row, { dataTransfer: fileTransfer() })
    fireEvent(row, drop)
    await settle()
    expect(onDrop).not.toHaveBeenCalled()
    expect(drop.defaultPrevented).toBe(true)

    nextStep()
    const target = screen.getByTestId('drop-target')
    fireDrag('dragEnter', target)
    fireDrag('dragOver', target)
    expect(dragActive()).toBe(true)
    fireEvent.drop(target, { dataTransfer: fileTransfer() })
    expect(onDrop).toHaveBeenCalledTimes(1)
  })

  it('gives a drop on an unmounted row only to the innermost drop target that took the drag', async () => {
    const onInnerDrop = vi.fn()
    const onOuterDrop = vi.fn()
    render(<NestedTargetsHarness onInnerDrop={onInnerDrop} onOuterDrop={onOuterDrop} />)
    const row = dragOntoRowThenRemoveIt()

    fireEvent.drop(row, { dataTransfer: fileTransfer() })
    await settle()
    expect(onInnerDrop).toHaveBeenCalledTimes(1)
    expect(onOuterDrop).not.toHaveBeenCalled()
    expect(screen.getByTestId('outer-target').dataset.active).toBe('false')
    expect(screen.getByTestId('drop-target').dataset.active).toBe('false')
  })

  it('ends the drag without attaching a file dropped on an element outside the pane that unmounted', async () => {
    const onDrop = vi.fn()
    const onEscape = vi.fn()
    render(<UnmountingRowHarness onDrop={onDrop} onEscape={onEscape} />)
    nextStep()
    const target = screen.getByTestId('drop-target')
    fireDrag('dragEnter', target)
    fireDrag('dragOver', target)

    const sidebar = screen.getByTestId('sidebar')
    nextStep()
    fireDrag('dragEnter', sidebar, { relatedTarget: target })
    fireEvent.click(screen.getByRole('button', { name: 'remove sidebar' }))
    expect(sidebar.isConnected).toBe(false)
    const drop = createEvent.drop(sidebar, { dataTransfer: fileTransfer() })
    fireEvent(sidebar, drop)
    await settle()
    expect(onDrop).not.toHaveBeenCalled()
    expect(drop.defaultPrevented).toBe(false)
    expect(dragActive()).toBe(false)
    pressEscape()
    expect(onEscape).toHaveBeenCalledTimes(1)
  })

  it('attaches a file once when the row under the drag left the page with its kept host', async () => {
    const onDrop = vi.fn()
    render(<KeptHostHarness onDrop={onDrop} />)
    const row = screen.getByTestId('kept-row')
    nextStep()
    fireDrag('dragEnter', row)
    fireDrag('dragOver', row)
    fireEvent.click(screen.getByRole('button', { name: 'surface leaves' }))
    expect(row.isConnected).toBe(false)

    const drop = createEvent.drop(row, { dataTransfer: fileTransfer() })
    fireEvent(row, drop)
    await settle()
    expect(onDrop).toHaveBeenCalledTimes(1)
    expect(drop.defaultPrevented).toBe(true)
  })

  it('gives a file dropped on an unmounted row to the drop handler of the latest render', async () => {
    const firstOnDrop = vi.fn()
    const latestOnDrop = vi.fn()
    const { rerender } = render(<UnmountingRowHarness onDrop={firstOnDrop} />)
    const row = dragOntoRowThenRemoveIt()
    rerender(<UnmountingRowHarness onDrop={latestOnDrop} />)

    fireEvent(row, createEvent.drop(row, { dataTransfer: fileTransfer() }))
    await settle()
    expect(firstOnDrop).not.toHaveBeenCalled()
    expect(latestOnDrop).toHaveBeenCalledTimes(1)
  })

  it('leaves a non-file drop on an unmounted row alone', async () => {
    const onDrop = vi.fn()
    render(<UnmountingRowHarness onDrop={onDrop} />)
    const row = dragOntoRowThenRemoveIt()

    const drop = createEvent.drop(row, { dataTransfer: internalTransfer() })
    fireEvent(row, drop)
    await settle()
    expect(onDrop).not.toHaveBeenCalled()
    expect(drop.defaultPrevented).toBe(false)
  })

  it('ends a drag whose row unmounted under it when the window loses focus', async () => {
    const onEscape = vi.fn()
    render(<UnmountingRowHarness onEscape={onEscape} />)
    dragOntoRowThenRemoveIt()

    act(() => { window.dispatchEvent(new Event('blur')) })
    expect(dragActive()).toBe(false)
    pressEscape()
    expect(onEscape).toHaveBeenCalledTimes(1)
  })

  it('ends a drag whose row unmounted under it when the drag ends', async () => {
    const onEscape = vi.fn()
    render(<UnmountingRowHarness onEscape={onEscape} />)
    dragOntoRowThenRemoveIt()

    fireEvent.dragEnd(window, { dataTransfer: fileTransfer() })
    expect(dragActive()).toBe(false)
    pressEscape()
    expect(onEscape).toHaveBeenCalledTimes(1)
  })

  it('hides the overlay once a drag that lost its row moves off the pane', async () => {
    const onEscape = vi.fn()
    render(<UnmountingRowHarness onEscape={onEscape} />)
    dragAcrossRemovedRow()
    await settle()

    cross(screen.getByTestId('drop-target'), screen.getByTestId('sidebar'))
    await waitFor(() => expect(screen.queryByTestId('chat-drop-overlay')).not.toBeInTheDocument())
    pressEscape()
    expect(onEscape).toHaveBeenCalledTimes(1)
  })

  it('hides the overlay once a drag leaves a pane that remounted under it', async () => {
    render(<RemountingPaneHarness />)
    nextStep()
    fireDrag('dragEnter', screen.getByTestId('drop-target'))
    fireEvent.click(screen.getByRole('button', { name: 'remount pane' }))
    nextStep()
    fireDrag('dragEnter', screen.getByTestId('drop-target'))
    fireDrag('dragOver', screen.getByTestId('drop-target'))
    expect(screen.getByTestId('chat-drop-overlay')).toBeInTheDocument()
    await settle()

    cross(screen.getByTestId('drop-target'), screen.getByTestId('sidebar'))
    await waitFor(() => expect(screen.queryByTestId('chat-drop-overlay')).not.toBeInTheDocument())
  })

  it('ends a drag whose row unmounted when it leaves the window right behind a crossing', async () => {
    const onEscape = vi.fn()
    render(<UnmountingRowHarness onEscape={onEscape} />)
    dragAcrossRemovedRow()
    await settle()
    const target = screen.getByTestId('drop-target')
    const composer = screen.getByTestId('composer')

    cross(target, composer)
    dragOutOfWindow(composer)
    await waitFor(() => expect(screen.queryByTestId('chat-drop-overlay')).not.toBeInTheDocument())
    pressEscape()
    expect(onEscape).toHaveBeenCalledTimes(1)
  })

  it('ends a drag whose row unmounted when it leaves the window right behind a WebKit crossing', async () => {
    const onEscape = vi.fn()
    render(<UnmountingRowHarness onEscape={onEscape} />)
    dragAcrossRemovedRow()
    await settle()
    const target = screen.getByTestId('drop-target')
    const composer = screen.getByTestId('composer')

    crossAsWebKit(target, composer)
    dragOutOfWindow(composer)
    await waitFor(() => expect(screen.queryByTestId('chat-drop-overlay')).not.toBeInTheDocument())
    pressEscape()
    expect(onEscape).toHaveBeenCalledTimes(1)
  })

  it('keeps the drag while it crosses a layer the pane portals to the body', async () => {
    render(<PortalLayerHarness />)
    const target = screen.getByTestId('drop-target')
    const layer = screen.getByTestId('portal-layer')
    nextStep()
    fireDrag('dragEnter', target)
    await settle()

    cross(target, layer)
    nextStep()
    fireDrag('dragOver', layer)
    expect(dragActive()).toBe(true)
    cross(layer, target)
    expect(dragActive()).toBe(true)
    cross(target, screen.getByTestId('nested-child'))
    nextStep()
    fireDrag('dragOver', screen.getByTestId('nested-child'))
    expect(dragActive()).toBe(true)

    cross(screen.getByTestId('nested-child'), screen.getByTestId('sidebar'))
    nextStep()
    fireDrag('dragOver', screen.getByTestId('sidebar'))
    expect(dragActive()).toBe(false)
  })

  it('keeps an Escape-cancelled drag cancelled over a layer the pane portals to the body', async () => {
    const onDrop = vi.fn()
    render(<PortalLayerHarness onDrop={onDrop} />)
    const target = screen.getByTestId('drop-target')
    const layer = screen.getByTestId('portal-layer')
    const dataTransfer = fileTransfer()
    nextStep()
    fireDrag('dragEnter', target, { dataTransfer })
    pressEscape()
    await settle()

    cross(target, layer)
    nextStep()
    fireDrag('dragOver', layer, { dataTransfer })
    expect(dataTransfer.dropEffect).toBe('none')
    expect(dragActive()).toBe(false)
    fireEvent.drop(layer, { dataTransfer })
    expect(onDrop).not.toHaveBeenCalled()
  })

  it('ends a drag whose window exit shares a crossing\'s timeStamp', async () => {
    const onEscape = vi.fn()
    render(<UnmountingRowHarness onEscape={onEscape} />)
    dragAcrossRemovedRow()
    await settle()
    const target = screen.getByTestId('drop-target')
    const composer = screen.getByTestId('composer')

    cross(target, composer)
    // Browsers clamp timeStamp, so the exit can land in the crossing's bucket.
    fireDrag('dragLeave', composer, { relatedTarget: null })
    await waitFor(() => expect(screen.queryByTestId('chat-drop-overlay')).not.toBeInTheDocument())
    pressEscape()
    expect(onEscape).toHaveBeenCalledTimes(1)
  })

  it('keeps the drag across a WebKit crossing inside one shadow tree', async () => {
    const onDrop = vi.fn()
    render(<Harness onDrop={onDrop} />)
    const target = screen.getByTestId('drop-target')
    const host = screen.getByTestId('nested-child')
    const dataTransfer = fileTransfer()
    nextStep()
    fireDrag('dragEnter', target, { dataTransfer })
    cross(target, host)
    pressEscape()
    await settle()

    // The window sees both events of the crossing on the shadow host.
    nextStep()
    fireDrag('dragEnter', host, { dataTransfer })
    fireDrag('dragLeave', host, { relatedTarget: null, dataTransfer })
    fireDrag('dragOver', host, { dataTransfer })
    expect(dataTransfer.dropEffect).toBe('none')
    fireEvent.drop(host, { dataTransfer })
    expect(onDrop).not.toHaveBeenCalled()
  })

  it('ends a drag whose row unmounted when it leaves the window right behind an unheard crossing', async () => {
    const onEscape = vi.fn()
    render(<UnmountingRowHarness onEscape={onEscape} />)
    const row = screen.getByTestId('nested-child')
    nextStep()
    fireDrag('dragEnter', row)
    fireEvent.click(screen.getByRole('button', { name: 'remove row' }))
    await settle()

    // The crossing's dragleave goes to the removed row, and the exit lands in
    // the crossing's clamped timeStamp bucket.
    nextStep()
    const composer = screen.getByTestId('composer')
    fireDrag('dragEnter', composer, { relatedTarget: row })
    fireDrag('dragLeave', composer, { relatedTarget: null })
    await waitFor(() => expect(screen.queryByTestId('chat-drop-overlay')).not.toBeInTheDocument())
    pressEscape()
    expect(onEscape).toHaveBeenCalledTimes(1)
  })

  it('hides the overlay once a drag that lost its row goes straight onto another part of the window', async () => {
    render(<UnmountingRowHarness />)
    nextStep()
    fireDrag('dragEnter', screen.getByTestId('nested-child'))
    fireEvent.click(screen.getByRole('button', { name: 'remove row' }))
    await settle()

    // The crossing's dragleave goes to the removed row, so only the
    // dragover settles the outside dragenter.
    nextStep()
    fireDrag('dragEnter', screen.getByTestId('sidebar'))
    fireDrag('dragOver', screen.getByTestId('sidebar'))
    expect(dragActive()).toBe(false)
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

    nextStep()
    fireDrag('dragEnter', target, { dataTransfer })
    expect(screen.getByTestId('chat-drop-overlay')).toHaveClass('pointer-events-none')
    expect(screen.getByText('Drop to attach')).toBeInTheDocument()

    cross(target, child)
    expect(dragActive()).toBe(true)
    cross(child, target)
    expect(dragActive()).toBe(true)
    crossAsWebKit(target, child)
    expect(dragActive()).toBe(true)

    dragOutOfWindow(child)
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
