/**
 * Escape typed in the side panel's code editor leaves the file open (#23975).
 *
 * The panel answers Escape anywhere on the page by closing its file, so a press
 * meant for the editor (to drop a selection, say) closed the file mid-edit. A
 * field elsewhere in the panel, the Files rail's filter, keeps its Escape too.
 * Escape from a control that is not a field, or from outside the panel (the chat
 * composer beside it included: it yields the key to an open file), still closes it.
 */
import { describe, it, expect, vi, afterEach, beforeEach } from 'vitest'
import { forwardRef, useImperativeHandle, useState, type ReactNode } from 'react'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../hooks/useEscapeLayer'
import { act, render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { PierreEditorHandle } from '../pierre'

// Pierre's editable surface lives in a shadow root happy-dom cannot paint; a
// textarea is the editable field inside the panel's body this needs. With
// `stopsEscape` it stands in for a field in the panel that answers its own
// Escape and stops it (the image comment box in full screen).
const editorStub = vi.hoisted(() => ({ stopsEscape: false }))
vi.mock('../pierre', async importOriginal => ({
  ...(await importOriginal<Record<string, unknown>>()),
  PierreEditor: forwardRef<PierreEditorHandle, { file: { contents: string } }>(
    function PierreEditorStub({ file }, ref) {
      useImperativeHandle(ref, () => ({ jumpToLine: () => {}, focus: () => {} }), [])
      return <textarea data-testid="pierre-editor" aria-label="Code editor" defaultValue={file.contents}
        onKeyDown={e => { if (e.key === 'Escape' && editorStub.stopsEscape) e.stopPropagation() }} />
    },
  ),
}))

vi.mock('../api/client', () => ({
  api: {
    artifacts: vi.fn().mockResolvedValue({ artifacts: [] }),
    artifact: vi.fn().mockResolvedValue({}),
    fileDiff: vi.fn().mockResolvedValue({ diff: '', original: '', status: 'clean' }),
    revealPath: vi.fn(),
  },
}))

const { default: MarkdownPanel } = await import('../components/MarkdownPanel')

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('MarkdownPanel — Escape in the code editor (#23975)', () => {
  it('keeps the file open from a field in the panel and closes it from anywhere else', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({
      ok: true, status: 200, headers: { get: () => null }, json: async () => ({}), text: async () => '',
    })))
    const onClose = vi.fn()
    render(
      <MemoryRouter><QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MarkdownPanel embedded filePath="/proj/app.py" content={'print(1)\n'} onSave={async () => {}} onClose={onClose}
          railOpen browserRail={<div><input aria-label="Filter files" /><button type="button">Collapse</button></div>} />
        <textarea aria-label="Message" />
      </QueryClientProvider></MemoryRouter>,
    )
    // A clean, unwatched buffer closes without an await, so a close either of
    // these presses started would already have landed here.
    fireEvent.keyDown(await screen.findByTestId('pierre-editor'), { key: 'Escape' })
    fireEvent.keyDown(screen.getByLabelText('Filter files'), { key: 'Escape' })
    expect(onClose).not.toHaveBeenCalled()
    fireEvent.keyDown(screen.getByRole('button', { name: 'Collapse' }), { key: 'Escape' })
    expect(onClose).toHaveBeenCalledTimes(1)
    fireEvent.keyDown(screen.getByLabelText('Message'), { key: 'Escape' })
    expect(onClose).toHaveBeenCalledTimes(2)
  })
})

/** A lower layer on the Escape stack, ranked as a flyout. */
function Flyout({ log }: { log: string[] }) {
  const [open, setOpen] = useState(true)
  useEscapeLayer(open, () => { log.push('flyout'); setOpen(false); return 'take' }, ESCAPE_PRIORITY.flyout)
  return null
}

/** Stand-in composer: its React key handler logs the press and then does what
 *  `mode` says, the way the prompt stash list stops the press it closes on. */
function Composer({ log, mode }: { log: string[]; mode: 'watch' | 'stop' | 'claim' }) {
  return (
    <textarea aria-label="Message" onKeyDown={e => {
      if (e.key !== 'Escape') return
      log.push('composer')
      if (mode === 'stop') e.stopPropagation()
      if (mode === 'claim') e.preventDefault()
    }} />
  )
}

describe('MarkdownPanel — Escape through the Escape stack (#25202)', () => {
  // A listener that acts only on a press nobody claimed (the notification
  // banner): window bubble, skips a defaultPrevented Escape.
  let unclaimed: (e: KeyboardEvent) => void
  beforeEach(() => {
    vi.stubGlobal('fetch', vi.fn(async () => ({
      ok: true, status: 200, headers: { get: () => null }, json: async () => ({}), text: async () => '',
    })))
  })
  afterEach(() => { window.removeEventListener('keydown', unclaimed) })

  async function mount(log: string[], extra: ReactNode) {
    unclaimed = e => { if (e.key === 'Escape' && !e.defaultPrevented) log.push('unclaimed') }
    window.addEventListener('keydown', unclaimed)
    render(
      <MemoryRouter><QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MarkdownPanel embedded filePath="/proj/app.py" content={'print(1)\n'} onSave={async () => {}} onClose={() => log.push('panel')} />
        {extra}
      </QueryClientProvider></MemoryRouter>,
    )
    await screen.findByTestId('pierre-editor')
  }

  it('closes the top layer first, then the file, and the file consumes its press', async () => {
    const log: string[] = []
    await mount(log, <Flyout log={log} />)
    fireEvent.keyDown(document.body, { key: 'Escape' })
    expect(log).toEqual(['flyout'])
    fireEvent.keyDown(document.body, { key: 'Escape' })
    expect(log).toEqual(['flyout', 'panel'])
  })

  it('lets the composer see a press from it first, then closes the file once', async () => {
    const log: string[] = []
    await mount(log, <Composer log={log} mode="watch" />)
    fireEvent.keyDown(screen.getByLabelText('Message'), { key: 'Escape' })
    expect(log).toEqual(['composer', 'panel'])
  })

  it('leaves the file open when a composer handler stops the press', async () => {
    const log: string[] = []
    await mount(log, <Composer log={log} mode="stop" />)
    fireEvent.keyDown(screen.getByLabelText('Message'), { key: 'Escape' })
    expect(log).toEqual(['composer'])
    // The press it gave up on leaves nothing armed for the next one.
    await act(async () => { await new Promise(r => setTimeout(r, 0)) })
    fireEvent.keyDown(document.body, { key: 'Escape' })
    expect(log).toEqual(['composer', 'panel'])
  })

  it('leaves the file open when a composer handler claims the press', async () => {
    const log: string[] = []
    await mount(log, <Composer log={log} mode="claim" />)
    fireEvent.keyDown(screen.getByLabelText('Message'), { key: 'Escape' })
    expect(log).toEqual(['composer'])
  })

  it('still closes the file when the composer layer yields the press', async () => {
    // While an optimize runs, the composer answers Escape as a stack layer and
    // yields a press its gate declines, as it does while this panel is open.
    const log: string[] = []
    function OptimizingComposer() {
      useEscapeLayer(true, () => { log.push('composer layer'); return 'yield' }, ESCAPE_PRIORITY.composer)
      return <Composer log={log} mode="watch" />
    }
    await mount(log, <OptimizingComposer />)
    fireEvent.keyDown(screen.getByLabelText('Message'), { key: 'Escape' })
    expect(log).toEqual(['composer layer', 'composer', 'panel'])
  })

  it('closes the file on a press in the panel that a higher layer yields to its marker', async () => {
    // A flyout-priority layer that yields on `[data-escape-owner]` (a composer
    // action popover, a redaction card) ends the walk before the panel's layer.
    const log: string[] = []
    function MarkerYielder() {
      useEscapeLayer(true, e => {
        if ((e.target as Element | null)?.closest?.('[data-escape-owner]')) return 'yield'
        log.push('flyout')
        return 'take'
      }, ESCAPE_PRIORITY.flyout)
      return null
    }
    await mount(log, <MarkerYielder />)
    fireEvent.keyDown(screen.getByRole('button', { name: 'Toggle diff view' }), { key: 'Escape' })
    expect(log).toEqual(['panel'])
  })

  it('lets a control in the panel answer its own Escape first', async () => {
    // Any control in the panel with its own key handler, not a field: one that
    // stops the press keeps the file open; one that does not still closes it,
    // after its handler ran.
    const log: string[] = []
    const rail = (
      <div>
        <button type="button" onKeyDown={e => { if (e.key === 'Escape') { log.push('stopper'); e.stopPropagation() } }}>Stopper</button>
        <button type="button" onKeyDown={e => { if (e.key === 'Escape') log.push('watcher') }}>Watcher</button>
      </div>
    )
    unclaimed = e => { if (e.key === 'Escape' && !e.defaultPrevented) log.push('unclaimed') }
    window.addEventListener('keydown', unclaimed)
    render(
      <MemoryRouter><QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MarkdownPanel embedded filePath="/proj/app.py" content={'print(1)\n'} onSave={async () => {}} onClose={() => log.push('panel')}
          railOpen browserRail={rail} />
      </QueryClientProvider></MemoryRouter>,
    )
    fireEvent.keyDown(await screen.findByRole('button', { name: 'Stopper' }), { key: 'Escape' })
    expect(log).toEqual(['stopper'])
    fireEvent.keyDown(screen.getByRole('button', { name: 'Watcher' }), { key: 'Escape' })
    expect(log).toEqual(['stopper', 'watcher', 'panel'])
  })

  it('leaves a press from a dialog in front to that dialog', async () => {
    // Modal's shape: a role="dialog" outside the panel that dismisses on window
    // bubble and skips a claimed press (the `unclaimed` listener here).
    const log: string[] = []
    await mount(log, <div role="dialog" aria-label="Save workflow"><input aria-label="Workflow name" /></div>)
    fireEvent.keyDown(screen.getByLabelText('Workflow name'), { key: 'Escape' })
    expect(log).toEqual(['unclaimed'])
  })

  it('lets a field in full screen answer its own Escape first', async () => {
    const log: string[] = []
    await mount(log, null)
    fireEvent.click(screen.getByTestId('markdown-panel-more-options'))
    fireEvent.click(await screen.findByRole('menuitem', { name: /full screen/i }))
    const dialog = await screen.findByRole('dialog', { name: /full screen/i })
    editorStub.stopsEscape = true
    try {
      fireEvent.keyDown(within(dialog).getByTestId('pierre-editor'), { key: 'Escape' })
    } finally { editorStub.stopsEscape = false }
    expect(screen.getByRole('dialog', { name: /full screen/i })).toBeInTheDocument()
    // A field that does not stop the press still leaves full screen, after it.
    fireEvent.keyDown(within(dialog).getByTestId('pierre-editor'), { key: 'Escape' })
    await waitFor(() => expect(screen.queryByRole('dialog', { name: /full screen/i })).toBeNull())
    expect(log).toEqual([])
  })
})
