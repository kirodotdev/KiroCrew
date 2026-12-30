/** Spreadsheet cells pasted into a Markdown file (`CodeEditor` -> `PierreEditorImpl`)
 *  become a GFM table. Pierre does not run under happy-dom, so a double binds a fake editor. */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, cleanup } from '@testing-library/react'
import { useEffect, type ReactNode } from 'react'

const pierre = vi.hoisted(() => ({
  text: '',
  edits: [] as { range: unknown; newText: string }[],
  selections: [] as unknown[],
}))

const fakeEditor = {
  getState: () => ({ selections: [{ start: { line: 0, character: 6 }, end: { line: 0, character: 6 }, direction: 'none' }] }),
  getText: () => pierre.text,
  applyEdits: (edits: { range: unknown; newText: string }[]) => { pierre.edits.push(...edits) },
  setSelections: (s: unknown[]) => { pierre.selections = s },
}

vi.mock('@pierre/diffs/edit', () => ({ Editor: class {} }))

vi.mock('@pierre/diffs/react', async () => {
  const { createContext } = await import('react')
  function File(props: { editorOptions?: { onAttach?: (e: unknown) => void } }) {
    const onAttach = props.editorOptions?.onAttach
    useEffect(() => { onAttach?.(fakeEditor) }, [onAttach])
    return (
      <>
        <div data-deletions=""><div data-content="" data-testid="pierre-deletions" /></div>
        <div data-content="" data-testid="pierre-content" />
      </>
    )
  }
  return {
    Virtualizer: ({ children }: { children?: ReactNode }) => <div>{children}</div>,
    EditProvider: ({ children }: { children?: ReactNode }) => <>{children}</>,
    File,
    MultiFileDiff: () => null,
    FileDiff: () => null,
    WorkerPoolContext: createContext(null),
  }
})

vi.mock('../pierre/PierreImpl', async () => {
  const { activeWorkerPool, contentCacheKey, usePierreThemes } = await vi.importActual<typeof import('../pierre/PierreImpl')>('../pierre/PierreImpl')
  return {
    activeWorkerPool,
    contentCacheKey,
    usePierreThemes,
    PierreShell: ({ children }: { children?: ReactNode }) => <div>{children}</div>,
    usePierreWorkerPool: () => ({ phase: 'ready', generation: 1, pool: {} }),
    useRegisterEditorSurface: () => {},
  }
})

vi.mock('../pierre', async () => {
  const { PierreEditorImpl } = await vi.importActual<typeof import('../pierre/PierreEditorImpl')>('../pierre/PierreEditorImpl')
  return { PierreEditor: PierreEditorImpl }
})

import { CodeEditor } from '../components/CodeEditor'
import { PierreEditor } from '../pierre'

function paste(target: Element, data: Record<string, string>): Event {
  const event = new Event('paste', { bubbles: true, cancelable: true, composed: true })
  Object.defineProperty(event, 'clipboardData', { value: { getData: (type: string) => data[type] ?? '' } })
  target.dispatchEvent(event)
  return event
}

beforeEach(() => {
  cleanup()
  pierre.edits.length = 0
  pierre.selections = []
})

describe('CodeEditor table paste', () => {
  it('inserts spreadsheet cells as a GFM table on its own lines in a .md file', () => {
    pierre.text = 'Intro text'
    const { getByTestId } = render(<CodeEditor content={pierre.text} lang="markdown" lineNums wordWrap filePath="notes/readme.md" onChange={() => {}} />)
    const event = paste(getByTestId('pierre-content'), { 'text/plain': 'a\tb\n1\t2\n' })
    expect(event.defaultPrevented).toBe(true)
    expect(pierre.edits).toEqual([{
      range: { start: { line: 0, character: 6 }, end: { line: 0, character: 6 } },
      newText: '\n\n| a | b |\n| --- | --- |\n| 1 | 2 |\n\n',
    }])
    const caret = { line: 4, character: 9 }
    expect(pierre.selections).toEqual([{ start: caret, end: caret, direction: 'none' }])
  })

  it('leaves the paste to Pierre in other file types and in a live diff\'s deletions column', () => {
    pierre.text = ''
    const ts = render(<CodeEditor content="" lang="typescript" lineNums wordWrap filePath="src/a.ts" onChange={() => {}} />)
    expect(paste(ts.getByTestId('pierre-content'), { 'text/plain': 'a\tb\n1\t2' }).defaultPrevented).toBe(false)
    ts.unmount()
    const md = render(<CodeEditor content="" lang="markdown" lineNums wordWrap filePath="notes/readme.md" onChange={() => {}} />)
    expect(paste(md.getByTestId('pierre-deletions'), { 'text/plain': 'a\tb\n1\t2' }).defaultPrevented).toBe(false)
    md.unmount()
    // A chat snippet editor does not opt in, even under a Markdown name.
    const snippet = render(<PierreEditor file={{ name: 'snippet.markdown', contents: '' }} onChange={() => {}} />)
    expect(paste(snippet.getByTestId('pierre-content'), { 'text/plain': 'a\tb\n1\t2' }).defaultPrevented).toBe(false)
    expect(pierre.edits).toEqual([])
  })
})
