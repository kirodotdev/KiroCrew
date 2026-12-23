/**
 * The read-only transcript guard: a press on a control inside a conversation
 * card (a change card's Apply) never reaches it, a control that only reads
 * (Copy) still works, and with the guard off nothing changes.
 */
import { describe, it, expect, vi } from 'vitest'
import { cloneElement, useRef, type ReactElement } from 'react'
import { render, fireEvent } from '@testing-library/react'

import { ERROR_CARD_READERS, ERROR_CARD_WRITERS, useReadOnlyTranscriptGuard } from './ChatPaneReadOnly'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'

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

  it('lets an error card\'s copy and open controls through: they read or navigate, and write nothing', () => {
    const onWrite = vi.fn()
    const onRead = vi.fn()
    const readers = [...ERROR_CARD_READERS]
    function ErrorRow() {
      const ref = useRef<HTMLDivElement>(null)
      useReadOnlyTranscriptGuard(ref, true, 'slot')
      return (
        <div ref={ref}>
          <div data-testid="error-card">
            {readers.map(id => <button key={id} type="button" data-testid={id} onClick={onRead}>{id}</button>)}
            <button type="button" data-testid="error-card-fresh-session" onClick={onWrite}>Fresh session</button>
            <button type="button" data-testid="error-card-pick-model" onClick={onWrite}>Pick model</button>
          </div>
        </div>
      )
    }
    const view = render(<ErrorRow />)
    for (const id of readers) fireEvent.click(view.getByTestId(id))
    expect(onRead).toHaveBeenCalledTimes(readers.length)
    fireEvent.click(view.getByTestId('error-card-fresh-session'))
    fireEvent.click(view.getByTestId('error-card-pick-model'))
    expect(onWrite).not.toHaveBeenCalled()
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

/** The opening tag of each control a file draws, braces balanced. */
function controlTags(source: string): string[] {
  const tags: string[] = []
  const start = /<(button|Btn|Clickable|motion\.button)\b/g
  for (let m = start.exec(source); m; m = start.exec(source)) {
    let depth = 0
    let i = m.index
    for (; i < source.length; i++) {
      const ch = source[i]
      if (ch === '{') depth++
      else if (ch === '}') depth--
      else if (ch === '>' && depth === 0) break
    }
    tags.push(source.slice(m.index, i + 1))
  }
  return tags
}

describe('the error-card family in a read-only transcript', () => {
  const FILES = ['pages/chat/ErrorCard.tsx', 'pages/chat/HostSandboxUnavailableCard.tsx', 'pages/chat/AgentSpecChoiceCard.tsx', 'pages/chat/KiroCliSignInRow.tsx']
  const sorted = new Set<string>([...ERROR_CARD_READERS, ...ERROR_CARD_WRITERS])

  it('sorts every control those cards draw as a reader or a writer, so a new one is caught here', () => {
    const unsorted: string[] = []
    const seen = new Set<string>()
    for (const file of FILES) {
      const source = readFileSync(join(__dirname, '..', file), 'utf-8')
      for (const tag of controlTags(source)) {
        const attr = /data-testid=(\{[^}]*\}|"[^"]*")/.exec(tag)
        const ids = attr ? [...attr[1].matchAll(/'([^']+)'|"([^"]+)"/g)].map(x => x[1] ?? x[2]) : []
        if (!ids.length) unsorted.push(`${file}: a control with no data-testid`)
        for (const id of ids) {
          seen.add(id)
          if (!sorted.has(id)) unsorted.push(`${file}: ${id}`)
        }
      }
    }
    expect(unsorted).toEqual([])
    // Every sorted id is still drawn by one of those files.
    expect([...sorted].filter(id => !seen.has(id))).toEqual([])
  })

  it('a reader and a writer are never the same control', () => {
    expect(ERROR_CARD_READERS.filter(id => (ERROR_CARD_WRITERS as readonly string[]).includes(id))).toEqual([])
  })
})

