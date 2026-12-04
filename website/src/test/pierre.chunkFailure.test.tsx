/**
 * A Pierre view whose chunk fails to load keeps the failure in the view's place.
 *
 * The code, patch, file pair and editor views are lazy chunks. When one fails
 * to load, the failure must show where the view would be and never reach the
 * host's boundary (the chat route's, which would replace the whole chat page).
 * A code fence keeps its plain text above the notice. There is no agent
 * hand-off: the chat composer and the open file editors beside these views may
 * hold unsaved drafts. Try Again must run the import again, because React.lazy
 * caches a rejected import, and the editor's forwarded handle must reach the
 * editor it then loads.
 *
 * ResizeObserver is removed, so WarmSwap reveals at once (its no-observer
 * branch) and the test reads the revealed surface, not the paint timing.
 */
import '../i18n/all'
import { createRef, type ReactNode } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'

import ErrorBoundary from '../components/ErrorBoundary'
import { PierreCode, PierreEditor, type PierreEditorHandle } from '../pierre'
import { i18nT } from '../i18n/t'

const chunks = vi.hoisted(() => ({
  code: { fail: true, imports: 0 },
  editor: { fail: true, imports: 0 },
  handle: { jumpToLine: () => {}, focus: () => {} },
}))

// Each view's module as its chunk: an import that rejects the way a browser
// rejects a module script it could not fetch, until the test restores it.
vi.mock('../pierre/PierreImpl', () => {
  chunks.code.imports += 1
  if (chunks.code.fail) throw new TypeError('Failed to fetch dynamically imported module: /assets/PierreImpl.js')
  return {
    PierreCodeImpl: ({ file }: { file: { contents: string } }) => <div data-testid="pierre-code-loaded">{file.contents}</div>,
  }
})
vi.mock('../pierre/PierreEditorImpl', async () => {
  chunks.editor.imports += 1
  if (chunks.editor.fail) throw new TypeError('Failed to fetch dynamically imported module: /assets/PierreEditorImpl.js')
  const { forwardRef, useImperativeHandle } = await import('react')
  return {
    PierreEditorImpl: forwardRef<PierreEditorHandle>(function LoadedEditor(_props, ref) {
      useImperativeHandle(ref, () => chunks.handle)
      return <div data-testid="pierre-editor-loaded" />
    }),
  }
})

/** A named ceiling for the lazy import, its rejection and the boundary's commit on a loaded worker. */
const CHUNK_SETTLE_TIMEOUT_MS = 5000

afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

function renderInChatRoute(view: ReactNode) {
  // React logs the caught render error; the boundary handling it is the point.
  vi.spyOn(console, 'error').mockImplementation(() => {})
  vi.stubGlobal('ResizeObserver', undefined)
  render(
    <ErrorBoundary scope="test-chat-route" fallback={<div data-testid="chat-route-boundary-fallback" />}>
      <div data-testid="view">{view}</div>
    </ErrorBoundary>,
  )
}

async function findTryAgain() {
  return screen.findByRole('button', { name: i18nT('components.errorBoundary.try_again') }, { timeout: CHUNK_SETTLE_TIMEOUT_MS })
}

function expectFailureInPlace(title: string) {
  expect(screen.getByTestId('view')).toHaveTextContent(title)
  expect(screen.queryByTestId('chat-route-boundary-fallback'), 'the failure stays in the view').toBeNull()
  expect(
    screen.queryByRole('button', { name: i18nT('components.askAgent.ask_the_agent') }),
    'no hand-off beside unsaved drafts',
  ).toBeNull()
}

describe('Pierre views when their chunk fails to load', () => {
  it('a code view shows the notice under its plain text, and Try Again imports the chunk again', async () => {
    renderInChatRoute(<PierreCode file={{ name: 'hello.py', contents: 'print("hello")' }} />)
    const tryAgain = await findTryAgain()
    expect(chunks.code.imports).toBe(1)
    expectFailureInPlace(i18nT('components.pierre.code_view_load_failed'))
    expect(screen.getByTestId('view'), 'the plain text stays readable').toHaveTextContent('print("hello")')

    chunks.code.fail = false
    fireEvent.click(tryAgain)
    expect(
      await screen.findByTestId('pierre-code-loaded', {}, { timeout: CHUNK_SETTLE_TIMEOUT_MS }),
    ).toHaveTextContent('print("hello")')
    expect(chunks.code.imports, 'Try Again runs the import again').toBe(2)
  })

  it('the editor shows the notice in its place, and the editor Try Again loads takes the forwarded handle', async () => {
    const ref = createRef<PierreEditorHandle>()
    renderInChatRoute(<PierreEditor ref={ref} file={{ name: 'notes.txt', contents: 'draft' }} onChange={() => {}} />)
    const tryAgain = await findTryAgain()
    expect(chunks.editor.imports).toBe(1)
    expectFailureInPlace(i18nT('components.pierre.editor_load_failed'))

    chunks.editor.fail = false
    fireEvent.click(tryAgain)
    await screen.findByTestId('pierre-editor-loaded', {}, { timeout: CHUNK_SETTLE_TIMEOUT_MS })
    expect(chunks.editor.imports, 'Try Again runs the import again').toBe(2)
    expect(ref.current, 'the handle reaches the loaded editor').toBe(chunks.handle)
  })
})
