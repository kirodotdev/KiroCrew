/**
 * The read-only transcript guard: a press on a control inside a conversation
 * card (a change card's Apply) never reaches it, a control that only reads
 * (Copy) still works, and with the guard off nothing changes.
 */
import { describe, it, expect, vi } from 'vitest'
import { cloneElement, useRef, type ReactElement } from 'react'
import { render, fireEvent } from '@testing-library/react'

import { useReadOnlyTranscriptGuard } from './ChatPaneReadOnly'

function Pane({ on, onApply, onCopy }: { on: boolean; onApply: () => void; onCopy: () => void }) {
  const ref = useRef<HTMLDivElement>(null)
  useReadOnlyTranscriptGuard(ref, on, 'slot')
  return (
    <div ref={ref}>
      <div data-testid="conversation-card">
        <button type="button" data-testid="change-card-apply" onClick={onApply} onKeyDown={e => { if (e.key === 'Enter') onApply() }}>Apply</button>
        <button type="button" data-testid="change-card-memory-next" onClick={onCopy}>Next</button>
        <a href="#lesson" onClick={onCopy}>Review</a>
      </div>
      <div data-testid="grill-card"><button type="button" onClick={onApply}>Start</button></div>
      <button type="button" data-testid="guide-start" onClick={onApply}>Start guide</button>
      <button type="button" data-testid="guide-replay" onClick={onApply}>Show again</button>
      <button type="button" onClick={onCopy}>Copy</button>
    </div>
  )
}

describe('useReadOnlyTranscriptGuard', () => {
  it('swallows a press on a writing control while on, and lets a reading control through', () => {
    const onApply = vi.fn()
    const onCopy = vi.fn()
    const view = render(<Pane on onApply={onApply} onCopy={onCopy} />)
    const apply = view.getByRole('button', { name: 'Apply' })
    fireEvent.click(apply)
    fireEvent.keyDown(apply, { key: 'Enter' })
    expect(onApply).not.toHaveBeenCalled()
    fireEvent.click(view.getByRole('button', { name: 'Start' }))
    fireEvent.click(view.getByRole('button', { name: 'Start guide' }))
    fireEvent.click(view.getByRole('button', { name: 'Show again' }))
    expect(onApply).not.toHaveBeenCalled()
    fireEvent.click(view.getByRole('button', { name: 'Copy' }))
    // A card's reading controls (its pager, a link) still work.
    fireEvent.click(view.getByRole('button', { name: 'Next' }))
    fireEvent.click(view.getByRole('link', { name: 'Review' }))
    expect(onCopy).toHaveBeenCalledTimes(3)
  })

  it('holds every control a conversation card draws but its readers', () => {
    const onWrite = vi.fn()
    const onRead = vi.fn()
    function Card() {
      const ref = useRef<HTMLDivElement>(null)
      useReadOnlyTranscriptGuard(ref, true, 'slot')
      return (
        <div ref={ref}>
          <div data-testid="conversation-card">
            <button type="button" data-testid="change-card-undo" onClick={onWrite}>Undo</button>
            <button type="button" data-testid="change-card-refresh" onClick={onWrite}>Refresh</button>
            <button type="button" data-testid="self-change-undo" onClick={onWrite}>Undo self</button>
            <input aria-label="Folder" onChange={onWrite} />
            <button type="button" aria-expanded={false} data-testid="change-card-details" onClick={onRead}>Details</button>
            <button type="button" aria-haspopup="menu" onClick={onRead}>More</button>
            <button type="button" data-testid="change-card-memory-prev" onClick={onRead}>Previous</button>
          </div>
        </div>
      )
    }
    const view = render(<Card />)
    for (const name of ['Undo', 'Refresh', 'Undo self']) fireEvent.click(view.getByRole('button', { name }))
    fireEvent.change(view.getByRole('textbox', { name: 'Folder' }), { target: { value: 'x' } })
    expect(onWrite).not.toHaveBeenCalled()
    for (const name of ['Details', 'More', 'Previous']) fireEvent.click(view.getByRole('button', { name }))
    expect(onRead).toHaveBeenCalledTimes(3)
  })

  it('holds every control an error row draws (a spec pin, a restart) but its disclosure and Copy', () => {
    const onWrite = vi.fn()
    const onRead = vi.fn()
    function ErrorRow() {
      const ref = useRef<HTMLDivElement>(null)
      useReadOnlyTranscriptGuard(ref, true, 'slot')
      return (
        <div ref={ref}>
          <div data-testid="error-card">
            <button type="button" data-testid="agent-spec-choice-use" onClick={onWrite}>Use</button>
            <button type="button" onClick={onWrite}>Restart gateway</button>
            <button type="button" aria-expanded={false} onClick={onRead}>Details</button>
            <button type="button" data-testid="copy-command-button" onClick={onRead}>Copy</button>
          </div>
        </div>
      )
    }
    const view = render(<ErrorRow />)
    for (const name of ['Use', 'Restart gateway']) fireEvent.click(view.getByRole('button', { name }))
    expect(onWrite).not.toHaveBeenCalled()
    for (const name of ['Details', 'Copy']) fireEvent.click(view.getByRole('button', { name }))
    expect(onRead).toHaveBeenCalledTimes(2)
  })

  it('holds every card kind\'s writers by one rule and lets each one\'s readers through', () => {
    // Each card root with one writer it really draws and one reader.
    const cards: [root: string, writer: string, reader: ReactElement<{ onClick?: () => void }>][] = [
      ['conversation-card', 'change-card-apply', <button key="r" type="button" aria-expanded={false}>read</button>],
      ['error-card', 'agent-spec-choice-use', <button key="r" type="button" data-testid="copy-command-button">read</button>],
      ['blocked-link-entry', 'blocked-link-allow', <button key="r" type="button" data-testid="blocked-link-open-once">read</button>],
      ['blocked-link-entry', 'blocked-link-undo', <button key="r" type="button" data-testid="blocked-link-cancel">read</button>],
      ['browser-live-card', 'browser-live-close-live', <button key="r" type="button" data-testid="browser-live-copy-url">read</button>],
      ['grill-card', 'grill-card-start', <button key="r" type="button" aria-haspopup="menu">read</button>],
    ]
    for (const [root, writer, reader] of cards) {
      const onWrite = vi.fn()
      const onRead = vi.fn()
      function Row() {
        const ref = useRef<HTMLDivElement>(null)
        useReadOnlyTranscriptGuard(ref, true, 'slot')
        return (
          <div ref={ref}>
            <div data-testid={root}>
              <button type="button" data-testid={writer} onClick={onWrite}>write</button>
              <input aria-label="field" onChange={onWrite} />
              {cloneElement(reader, { onClick: onRead })}
            </div>
          </div>
        )
      }
      const view = render(<Row />)
      fireEvent.click(view.getByRole('button', { name: 'write' }))
      fireEvent.change(view.getByRole('textbox', { name: 'field' }), { target: { value: 'x' } })
      fireEvent.click(view.getByRole('button', { name: 'read' }))
      expect(onWrite, `${root}: ${writer}`).not.toHaveBeenCalled()
      expect(onRead, `${root}: reader`).toHaveBeenCalledTimes(1)
      view.unmount()
    }
  })

  it('changes nothing while off', () => {
    const onApply = vi.fn()
    const view = render(<Pane on={false} onApply={onApply} onCopy={vi.fn()} />)
    fireEvent.click(view.getByRole('button', { name: 'Apply' }))
    expect(onApply).toHaveBeenCalledTimes(1)
  })
})
