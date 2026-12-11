/**
 * A reader's text selection inside a running shell call's Output stays put
 * while the call streams its stdout.
 *
 * The gateway sends a running command's stdout as `tool_result` frames with
 * `final: false`, each carrying the output so far. Writing each longer string
 * as the data of one text node replaces all of it, which moves every range
 * boundary inside the node to offset 0, so the plain-text Output appends the
 * new tail to its node instead. JSON-shaped and diff output keep their
 * highlighted rendering.
 */
import { describe, it, expect, beforeEach, afterEach } from 'vitest'
import { act } from '@testing-library/react'
import { renderWithProviders, createTestStore } from './helpers'
import { installRangeShim, removeRangeShim, select } from './liveRangeShim'
import ToolCallLine from '../pages/chat/ToolCallLine'
import { sseToolResult } from '../store/chatSlice'
import type { RootState } from '../store'
import type { ChatMessage } from '../types'
import '../i18n/all'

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

function mount(output: string) {
  const store = createTestStore({
    chat: {
      messages: [MSG],
      activeSlot: 'S',
      toolLog: [{ type: 'tool', text: 'make build', tool_call_id: ID, is_shell: true, kind: 'execute', ts: 1, input: 'make build', output, output_partial: true }],
      slotRunning: true,
    } as unknown as ChatState,
  })
  renderWithProviders(<ToolCallLine message={MSG} running disclosure />, { store })
  return store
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

const frame = (output: string) => sseToolResult({ slot: 'S', tool_call_id: ID, output, final: false })

describe('a running shell call\'s streamed Output keeps a reader\'s selection', () => {
  beforeEach(() => { installRangeShim() })
  afterEach(() => { removeRangeShim() })

  it('keeps a range over a word in the middle of the output through two frames', () => {
    const store = mount(O0)
    const at = O0.indexOf('beta.c')
    const range = select(outputNode(), at, at + 'beta.c'.length)
    act(() => { store.dispatch(frame(O1)) })
    act(() => { store.dispatch(frame(O2)) })
    expect(outputNode().data).toBe(O2)
    expect(window.getSelection()!.toString()).toBe('beta.c')
    expect([range.startOffset, range.endOffset]).toEqual([at, at + 'beta.c'.length])
  })

  it('shows the whole output after each frame and after a rewrite', () => {
    const store = mount(O0)
    act(() => { store.dispatch(frame(O1)) })
    expect(outputNode().data).toBe(O1)
    const rewrite = 'compiling 1/40 alpha.c\nerror: rebuilt'
    act(() => { store.dispatch(frame(rewrite)) })
    expect(outputNode().data).toBe(rewrite)
  })

  it.each([
    ['JSON-shaped', '[1, 2, 3]', 'pre span[style*="--json-num"]'],
    ['diff', '--- a/app.c\n+++ b/app.c\n@@ -1 +1 @@\n-old\n+new', 'pre .pierre-surface'],
  ])('keeps %s output on its highlighted rendering', (_kind, output, selector) => {
    mount(output)
    expect(document.querySelector(selector)).not.toBeNull()
  })
})
