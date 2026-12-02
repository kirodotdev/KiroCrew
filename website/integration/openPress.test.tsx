import { fireEvent, render, screen } from '@testing-library/react'
import { useState } from 'react'
import { createPortal } from 'react-dom'
import { existsSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it, vi } from 'vitest'
import openPressBaseline from './open-press-baseline.json'
import { releaseOpenPress } from './openPress'

// Self-tests for the open-press guard setup.ts runs after every test.

function SelectProbe({ onSelect }: { onSelect: () => void }) {
  return <textarea aria-label="probe" defaultValue="some text to select" onSelect={onSelect} />
}

const selectInside = (textarea: HTMLTextAreaElement) => {
  textarea.focus()
  textarea.setSelectionRange(2, 6)
  fireEvent.select(textarea)
}

describe('the open-press guard', () => {
  it('sees the press React sees: a lone mousedown makes React drop onSelect until the release', () => {
    const onSelect = vi.fn()
    render(<SelectProbe onSelect={onSelect} />)
    const textarea = screen.getByLabelText<HTMLTextAreaElement>('probe')
    fireEvent.mouseDown(textarea)
    selectInside(textarea)
    expect(onSelect).not.toHaveBeenCalled()

    expect(releaseOpenPress()).toEqual({ pressed: '<textarea>', firedAt: 'integration/openPress.test.tsx:27' })
    onSelect.mockClear()
    textarea.setSelectionRange(3, 7)
    fireEvent.select(textarea)
    expect(onSelect).toHaveBeenCalledTimes(1)
  })

  it('reports nothing once a mouseup, contextmenu or dragend ends the press', () => {
    render(<SelectProbe onSelect={vi.fn()} />)
    const textarea = screen.getByLabelText('probe')
    for (const end of [fireEvent.mouseUp, fireEvent.contextMenu, fireEvent.dragEnd]) {
      fireEvent.mouseDown(textarea)
      end(textarea)
      expect(releaseOpenPress()).toBeNull()
    }
  })

  it.each([
    ['the window', () => window],
    ['the document', () => document],
  ])('passes a release on %s on to React, as a browser sends it to the pressed element', (_where, releaseTarget) => {
    const onSelect = vi.fn()
    render(<SelectProbe onSelect={onSelect} />)
    const textarea = screen.getByLabelText<HTMLTextAreaElement>('probe')
    fireEvent.mouseDown(textarea)
    fireEvent.mouseUp(releaseTarget())
    expect(releaseOpenPress()).toBeNull()
    onSelect.mockClear()
    selectInside(textarea)
    expect(onSelect).toHaveBeenCalledTimes(1)
  })

  it('passes a release on an element the press removed on to React', () => {
    function RemovedOnPress() {
      const [pressed, setPressed] = useState(false)
      return pressed ? <SelectProbe onSelect={onSelect} /> : <button onMouseDown={() => setPressed(true)}>option</button>
    }
    const onSelect = vi.fn()
    render(<RemovedOnPress />)
    const option = screen.getByRole('button', { name: 'option' })
    fireEvent.mouseDown(option)
    expect(option.isConnected).toBe(false)
    fireEvent.mouseUp(option)
    expect(releaseOpenPress()).toBeNull()
    selectInside(screen.getByLabelText<HTMLTextAreaElement>('probe'))
    expect(onSelect).toHaveBeenCalledTimes(1)
  })

  it('ignores a mousedown on a detached element or on the document', () => {
    fireEvent.mouseDown(document.createElement('div'))
    fireEvent.mouseDown(document)
    expect(releaseOpenPress()).toBeNull()
  })

  it('counts a press under the body outside any root, which React sees once something portals there', () => {
    const onSelect = vi.fn()
    render(<SelectProbe onSelect={onSelect} />)
    render(createPortal(<span>portaled</span>, document.body))
    const outside = document.createElement('div')
    document.body.append(outside)
    fireEvent.mouseDown(outside)
    selectInside(screen.getByLabelText<HTMLTextAreaElement>('probe'))
    expect(onSelect).not.toHaveBeenCalled()

    expect(releaseOpenPress()?.pressed).toBe('<div>')
    outside.remove()
    onSelect.mockClear()
    const textarea = screen.getByLabelText<HTMLTextAreaElement>('probe')
    textarea.setSelectionRange(3, 7)
    fireEvent.select(textarea)
    expect(onSelect).toHaveBeenCalledTimes(1)
  })

  it('counts a press on a portal container, which React listens on as well', () => {
    const host = document.createElement('div')
    document.body.append(host)
    render(createPortal(<span>portaled</span>, host))
    fireEvent.mouseDown(host)
    expect(releaseOpenPress()?.pressed).toBe('<div>')
    host.remove()
  })

  // setup.ts fails this test: it ends with the press open. it.fails turns that
  // expected failure into a pass and fails the run if setup.ts stops reporting it.
  it.fails('fails a test that leaves a press open', () => {
    render(<SelectProbe onSelect={vi.fn()} />)
    fireEvent.mouseDown(screen.getByLabelText('probe'))
  })

  it('starts the next test with the press released', () => {
    const onSelect = vi.fn()
    render(<SelectProbe onSelect={onSelect} />)
    selectInside(screen.getByLabelText<HTMLTextAreaElement>('probe'))
    expect(onSelect).toHaveBeenCalledTimes(1)
  })

  it('releases a press whose element cleanup already unmounted', () => {
    const { unmount } = render(<SelectProbe onSelect={vi.fn()} />)
    fireEvent.mouseDown(screen.getByLabelText('probe'))
    unmount()
    expect(releaseOpenPress()?.pressed).toBe('<textarea>')

    const onSelect = vi.fn()
    render(<SelectProbe onSelect={onSelect} />)
    selectInside(screen.getByLabelText<HTMLTextAreaElement>('probe'))
    expect(onSelect).toHaveBeenCalledTimes(1)
  })
})

describe('the open-press baseline', () => {
  it('stays sorted, unique, existing and no longer than its census', () => {
    expect([...openPressBaseline].sort()).toEqual(openPressBaseline)
    expect(new Set(openPressBaseline).size).toBe(openPressBaseline.length)
    expect(openPressBaseline.length).toBeLessThanOrEqual(29)
    for (const file of openPressBaseline) expect(existsSync(resolve(process.cwd(), file)), file).toBe(true)
  })
})
