/**
 * A valid .json file longer than the gateway's read cap, opened in the file
 * panel. `/api/file-read` hands over the first 512,000 characters with
 * `X-Truncated: true`; the shared read (`fetchFileRead`) and `partialReadCause`
 * turn that into the tab's `partial: 'truncated'`, and the side panel renders
 * `MarkdownPanel` with that text, as `SidePanelTabBodies` does. The cut belongs
 * to the read, not to the file, so the viewer must not call the file invalid
 * or offer the agent a repair of it.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, within, act } from '@testing-library/react'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

import { createTestStore } from './helpers'
import MarkdownPanel from '../components/MarkdownPanel'
import { fetchFileRead, partialReadCause, type FileReadResult } from '../utils/fileReadQuery'
import { i18nT } from '../i18n/t'

// The syntax-highlighted source view, stubbed as the other MarkdownPanel suites
// stub it. The JSON, JSONL and Excalidraw viewers under test are the real ones.
vi.mock('../pierre', () => ({
  PierreCode: () => <div data-testid="pierre-code" />,
  PierreEditor: () => <div data-testid="pierre-editor" />,
  PierreFilePair: () => <div data-testid="pierre-diff" />,
  PierrePatch: () => <div data-testid="pierre-patch" />,
}))

// `_FILE_READ_CAP` in the gateway's file handlers, in characters. The frontend
// has no copy of it: the body arrives already cut, with the header.
const READ_CAP = 512_000

/** A pretty-printed JSON document longer than the cap, like a generated export. */
function largeValidJson(): string {
  const rows = Array.from({ length: 6000 }, (_, i) => ({ id: i, name: `row-${i}`, note: 'n'.repeat(60) }))
  return JSON.stringify({ rows }, null, 2)
}

function gatewayAnswers(path: string, body: string, headers: Record<string, string>) {
  const lower = new Map(Object.entries(headers).map(([k, v]) => [k.toLowerCase(), v]))
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
    const url = String(input)
    const isRead = url.startsWith('/api/file-read') && url.includes(encodeURIComponent(path))
    return Promise.resolve({
      ok: true,
      status: 200,
      headers: { get: (k: string) => (isRead ? lower.get(k.toLowerCase()) ?? null : null) },
      text: () => Promise.resolve(isRead ? body : ''),
      json: () => Promise.resolve({}),
    } as unknown as Response)
  }))
}

async function readThroughGateway(path: string, body: string, headers: Record<string, string> = {}): Promise<FileReadResult> {
  gatewayAnswers(path, body, headers)
  return fetchFileRead(path)
}

function renderTab(path: string, read: FileReadResult) {
  const store = createTestStore()
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <Provider store={store}>
      <QueryClientProvider client={queryClient}>
        <MemoryRouter>
          <MarkdownPanel
            embedded
            filePath={path}
            content={read.text}
            binary={read.binary}
            partial={partialReadCause(read)}
            onContentChange={vi.fn()}
            onSave={vi.fn(() => Promise.resolve())}
            onClose={vi.fn()}
          />
        </MemoryRouter>
      </QueryClientProvider>
    </Provider>,
  )
}

const partialNotice = (cause: 'truncated' | 'redacted') =>
  i18nT('components.markdownPanel.partial_copy_preview', {
    reason: cause === 'truncated'
      ? i18nT('components.markdownPanel.partial_reason_truncated')
      : i18nT('components.markdownPanel.partial_reason_redacted'),
  })

const EXPORT = '/projects/demo/output/export.json'

beforeEach(() => {
  gatewayAnswers('', '', {})
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('a valid .json file longer than the read cap, in the file panel', () => {
  it.each([
    ['cut at the cap', { 'X-Truncated': 'true', 'Content-Type': 'application/json' }],
    ['cut at the cap and redacted', { 'X-Truncated': 'true', 'X-Redacted': 'true', 'Content-Type': 'application/json' }],
  ])('is not called invalid JSON when the read was %s', async (_how, headers) => {
    const whole = largeValidJson()
    expect(whole.length).toBeGreaterThan(READ_CAP)
    expect(() => JSON.parse(whole)).not.toThrow()

    const read = await readThroughGateway(EXPORT, whole.slice(0, READ_CAP), headers)
    expect(read.text.length).toBe(READ_CAP)
    expect(partialReadCause(read)).toBe('truncated')

    renderTab(EXPORT, read)
    expect(screen.getByTestId('markdown-panel-partial-notice').textContent).toBe(partialNotice('truncated'))
    expect(screen.queryByTestId('json-viewer-error')?.textContent ?? null).toBeNull()
    // Drawn as its source, the view a code file gets.
    expect(screen.getByTestId('pierre-code')).toBeInTheDocument()
  })

  it('is not called invalid JSON in full screen either', async () => {
    const read = await readThroughGateway(EXPORT, largeValidJson().slice(0, READ_CAP), { 'X-Truncated': 'true' })
    renderTab(EXPORT, read)
    fireEvent.click(screen.getByTestId('markdown-panel-more-options'))
    fireEvent.click(await screen.findByRole('menuitem', { name: /full screen/i }))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).queryByTestId('json-viewer-error')?.textContent ?? null).toBeNull()
    expect(within(dialog).getByTestId('pierre-code')).toBeInTheDocument()
  })
})

describe('reads the fix must leave as they are', () => {
  it('a whole small .json file still draws as a tree, with no notice', async () => {
    const path = '/projects/demo/config.json'
    const read = await readThroughGateway(path, JSON.stringify({ name: 'demo', items: [1, 2, 3] }, null, 2), { 'Content-Type': 'application/json' })
    expect(partialReadCause(read)).toBe(false)

    renderTab(path, read)
    expect(screen.queryByTestId('json-viewer-error')).toBeNull()
    expect(screen.queryByTestId('markdown-panel-partial-notice')).toBeNull()
    expect(screen.getByText('"name"')).toBeInTheDocument()
    expect(screen.getAllByRole('button', { expanded: true }).length).toBeGreaterThan(0)
  })

  it('a redacted but whole .json read still draws as a tree, under the redaction notice', async () => {
    const path = '/projects/demo/settings.json'
    const read = await readThroughGateway(path, JSON.stringify({ region: 'us-east-1', token: '[REDACTED]' }, null, 2), { 'X-Redacted': 'true' })
    expect(partialReadCause(read)).toBe('redacted')

    renderTab(path, read)
    expect(screen.queryByTestId('json-viewer-error')).toBeNull()
    expect(screen.getByTestId('markdown-panel-partial-notice').textContent).toBe(partialNotice('redacted'))
    expect(screen.getByText('"region"')).toBeInTheDocument()
  })

  it.each([
    ['/projects/demo/table.csv', 'id,name\n1,alpha\n2,be'],
    ['/projects/demo/notes.md', '# Notes\n\nThe first part of a long'],
  ])('a capped file that is not JSON keeps the cut notice (%s)', async (path, body) => {
    const read = await readThroughGateway(path, body, { 'X-Truncated': 'true' })
    renderTab(path, read)
    expect(screen.getByTestId('markdown-panel-partial-notice').textContent).toBe(partialNotice('truncated'))
    expect(screen.queryByTestId('json-viewer-error')).toBeNull()
  })
})

describe('the same cut in the sibling viewers', () => {
  it('a capped .jsonl does not call its cut last line invalid JSON', async () => {
    const path = '/projects/demo/events.jsonl'
    const body = Array.from({ length: 5 }, (_, i) => JSON.stringify({ seq: i, kind: 'event' })).join('\n').slice(0, -6)
    const read = await readThroughGateway(path, body, { 'X-Truncated': 'true' })
    renderTab(path, read)
    expect(screen.getByTestId('markdown-panel-partial-notice').textContent).toBe(partialNotice('truncated'))
    expect(screen.queryAllByTestId('json-viewer-error').map(n => n.textContent)).toEqual([])
    // Only the cut last line is left out; the whole lines before it still draw.
    expect(screen.getByText(i18nT('components.fileRenderers.lines_count', { count: 4, n: '4' }))).toBeInTheDocument()
  })

  it('a .jsonl whose cut landed on a line break keeps its last line', async () => {
    const path = '/projects/demo/events.jsonl'
    const body = Array.from({ length: 3 }, (_, i) => JSON.stringify({ seq: i }) + '\n').join('')
    const read = await readThroughGateway(path, body, { 'X-Truncated': 'true' })
    renderTab(path, read)
    expect(screen.getByText(i18nT('components.fileRenderers.lines_count', { count: 3, n: '3' }))).toBeInTheDocument()
  })

  it('a whole .jsonl keeps the error on a line that really is invalid', async () => {
    const path = '/projects/demo/events.jsonl'
    const read = await readThroughGateway(path, '{"seq":0}\n{"seq":')
    renderTab(path, read)
    expect(screen.getAllByTestId('json-viewer-error')).toHaveLength(1)
  })

  it('a capped .excalidraw scene does not report a failed render', async () => {
    const path = '/projects/demo/board.excalidraw'
    const scene = JSON.stringify({ type: 'excalidraw', version: 2, elements: [{ id: 'a', type: 'rectangle', x: 0, y: 0, width: 10, height: 10 }] }, null, 2)
    const read = await readThroughGateway(path, scene.slice(0, scene.length - 20), { 'X-Truncated': 'true' })
    renderTab(path, read)
    await act(async () => { await vi.dynamicImportSettled() })
    await act(async () => {})
    expect(screen.getByTestId('markdown-panel-partial-notice').textContent).toBe(partialNotice('truncated'))
    expect(screen.queryByTestId('excalidraw-render-error')?.textContent ?? null).toBeNull()
    expect(screen.getByTestId('pierre-code')).toBeInTheDocument()
  })
})
