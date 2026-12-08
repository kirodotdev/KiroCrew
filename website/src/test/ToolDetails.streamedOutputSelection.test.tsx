/**
 * A reader's text selection inside a running shell call's Output stays put
 * while the call streams its stdout.
 *
 * The gateway sends a running command's stdout as `tool_result` frames with
 * `final: false`, each carrying the output so far. The plain-text Output pane
 * held it as the one text child of a span, so React wrote each longer string by
 * setting the text node's data, which the DOM standard treats as replacing all
 * of it: every range boundary inside the node moves to offset 0, and a
 * selection made in a long build's output collapsed on the next frame.
 *
 * The test DOM leaves live ranges alone when character data changes, which a
 * browser does not, so the file applies the DOM standard's "replace data" range
 * steps through `liveRangeShim`.
 */
import { describe, it, expect, beforeEach, afterEach } from 'vitest'
import { act } from '@testing-library/react'
import { renderWithProviders, createTestStore } from './helpers'
import ToolCallLine from '../pages/chat/ToolCallLine'
import { clampToolOutput, sseToolResult, TOOL_OUTPUT_MAX_CHARS } from '../store/chatSlice'
import type { RootState } from '../store'
import type { ChatMessage } from '../types'
import '../i18n/all'
import { installRangeShim, removeRangeShim, select } from './liveRangeShim'

type ChatState = RootState['chat']

if (typeof globalThis.ResizeObserver === 'undefined') {
  globalThis.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver
}

const ID = 'tc_build'
const MSG: ChatMessage = { role: 'tool', content: '🔧 Running: make build', cls: '', meta: { tool_call_id: ID, kind: 'execute' } }
const O0 = 'compiling 1/40 alpha.c\ncompiling 2/40 beta.c'
const O1 = `${O0}\ncompiling 3/40 gamma.c`
const O2 = `${O1}\ncompiling 4/40 delta.c`

function store() {
  return createTestStore({
    chat: {
      messages: [MSG],
      activeSlot: 'S',
      toolLog: [{ type: 'tool', text: 'make build', tool_call_id: ID, is_shell: true, kind: 'execute', ts: 1, input: 'make build', output: O0, output_partial: true }],
      slotRunning: true,
    } as unknown as ChatState,
  })
}

/** The text node of the Output pane that holds the streamed stdout. */
function outputNode(): Text {
  for (const pre of Array.from(document.querySelectorAll('pre'))) {
    const walker = document.createTreeWalker(pre, NodeFilter.SHOW_TEXT)
    for (let n = walker.nextNode(); n; n = walker.nextNode()) {
      if ((n as Text).data.startsWith('compiling 1/40')) return n as Text
    }
  }
  throw new Error('no output text node')
}

/** The text node of the Output pane that contains `needle`. */
function textNodeWith(needle: string): Text {
  for (const pre of Array.from(document.querySelectorAll('pre'))) {
    const walker = document.createTreeWalker(pre, NodeFilter.SHOW_TEXT)
    for (let n = walker.nextNode(); n; n = walker.nextNode()) {
      if ((n as Text).data.includes(needle)) return n as Text
    }
  }
  throw new Error(`no output text node with ${needle}`)
}

const frame = (output: string) => sseToolResult({ slot: 'S', tool_call_id: ID, output, final: false })

describe('a running shell call\'s streamed Output keeps a reader\'s selection', () => {
  beforeEach(() => { installRangeShim() })
  afterEach(() => { removeRangeShim() })

  it('keeps a range over a word in the middle of the output through two frames', () => {
    const s = store()
    renderWithProviders(<ToolCallLine message={MSG} running disclosure />, { store: s })
    const node = outputNode()
    const at = O0.indexOf('beta.c')
    const range = select(node, at, at + 'beta.c'.length)
    act(() => { s.dispatch(frame(O1)) })
    act(() => { s.dispatch(frame(O2)) })
    expect(range.toString()).toBe('beta.c')
    expect([range.startOffset, range.endOffset]).toEqual([at, at + 'beta.c'.length])
    expect(outputNode().data).toBe(O2)
  })

  it('keeps a range in the clamped tail of output past the ceiling as the tail slides', () => {
    const lines = (from: number, to: number) => Array.from({ length: to - from }, (_, i) => `line ${from + i} ${'x'.repeat(40)}\n`).join('')
    const big = `${O0}\n${lines(0, 1600)}`
    expect(big.length).toBeGreaterThan(TOOL_OUTPUT_MAX_CHARS)
    const s = store()
    renderWithProviders(<ToolCallLine message={MSG} running disclosure />, { store: s })
    act(() => { s.dispatch(frame(big)) })
    const word = 'line 1590 '
    const tail = textNodeWith(word)
    const at = tail.data.indexOf(word)
    const range = select(tail, at, at + word.length)
    act(() => { s.dispatch(frame(`${big}${lines(1600, 1610)}`)) })
    act(() => { s.dispatch(frame(`${big}${lines(1600, 1620)}`)) })
    expect(range.toString()).toBe(word)
    expect(textNodeWith(word)).toBe(tail)
    const clamped = clampToolOutput(`${big}${lines(1600, 1620)}`)
    expect(tail.data).toBe(clamped.text.slice(clamped.cut!.at))
    expect(tail.data.indexOf(word)).toBeLessThan(at)
  })

  it('shows the whole output after each frame and after a rewrite', () => {
    const s = store()
    renderWithProviders(<ToolCallLine message={MSG} running disclosure />, { store: s })
    act(() => { s.dispatch(frame(O1)) })
    expect(outputNode().data).toBe(O1)
    const rewrite = 'compiling 1/40 alpha.c\nerror: rebuilt'
    act(() => { s.dispatch(frame(rewrite)) })
    expect(outputNode().data).toBe(rewrite)
  })
})
