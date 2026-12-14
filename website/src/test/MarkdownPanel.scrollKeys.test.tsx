/**
 * A click in a file's text gives focus to the file's own scroll box.
 *
 * The Bot page mounts the side panel inside `<main tabIndex={-1}>`. A click on
 * text that is not focusable focuses the nearest focusable ancestor, and Page
 * Up, Page Down, Home, End, Space and the arrow keys scroll the focused element
 * or one of its ancestors. With `<main>` as that ancestor the file's scroll box
 * is below the focus, so the keys move nothing. The scroll box is the focus
 * target, and a Tab stop, because it is the one element here that never moves:
 * a focus target that scrolls with the text reaches up under the desktop app's
 * window-drag band, which takes every `[tabindex]` box out of the band.
 * happy-dom scrolls nothing by key, so these tests pin the focus target;
 * `markdown-panel-scroll-keys.spec.ts` presses the keys in a real browser.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, cleanup } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

vi.mock('../api/client', () => ({
  api: {
    artifacts: vi.fn().mockResolvedValue({ artifacts: [] }),
    artifact: vi.fn().mockResolvedValue({}),
    fileDiff: vi.fn().mockResolvedValue({ diff: '', original: '', status: 'clean' }),
    revealPath: vi.fn(),
  },
}))

const { default: MarkdownPanel } = await import('../components/MarkdownPanel')

const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })

beforeEach(() => {
  qc.clear()
  vi.stubGlobal('fetch', vi.fn(async () => ({
    ok: true, status: 200, headers: { get: () => null }, json: async () => ({}), text: async () => '',
  })))
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

/** The file tab as the Bot page mounts it: inside the page's focusable `<main>`. */
function renderInBotPage(filePath: string, content: string) {
  render(
    <MemoryRouter><QueryClientProvider client={qc}>
      <main id="main-content" tabIndex={-1}>
        <MarkdownPanel embedded filePath={filePath} content={content} onSave={async () => {}} onClose={() => {}} initialDiffMode={false} />
      </main>
    </QueryClientProvider></MemoryRouter>,
  )
}

/** What a click on `text` focuses: its nearest focusable ancestor. */
function expectClickFocusesScrollBox(text: HTMLElement, fileName: string) {
  const scrollBox = text.closest('.overflow-auto')
  expect(scrollBox, 'the text is not inside a scroll box').not.toBeNull()
  expect(text.closest('[tabindex]'), 'a click in the text would focus <main>, which cannot scroll the file by key').toBe(scrollBox)
  // A Tab stop a screen reader can name, with the keyboard focus ring drawn inside the box.
  expect(scrollBox).toHaveAttribute('tabindex', '0')
  expect(scrollBox).toHaveAttribute('role', 'region')
  expect(scrollBox).toHaveAttribute('aria-label', fileName)
  expect(scrollBox).not.toHaveClass('outline-hidden')
}

describe('MarkdownPanel scroll keys on the Bot page', () => {
  it('a click in a Bot workspace document focuses the document scroll box, not <main>', async () => {
    renderInBotPage('/ws/research/design.md', '# Design\n\nFirst paragraph of the design.\n')
    expectClickFocusesScrollBox(await screen.findByText('First paragraph of the design.'), 'design.md')
  })

  it('a click in a plain text file focuses the file scroll box, not <main>', async () => {
    renderInBotPage('/ws/research/notes.txt', 'First line of the notes.\n')
    expectClickFocusesScrollBox(await screen.findByText('First line of the notes.'), 'notes.txt')
  })
})
