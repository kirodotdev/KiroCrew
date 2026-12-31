/**
 * A canvas artifact on its detail page: it saves itself after a pause, never
 * over content changed elsewhere, never over a document it cannot read, and a
 * past version only pans and zooms. Plus the library thumbnail.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, renderHook, screen, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { ApiError } from '../api/apiError'
import type { Artifact } from '../types'
import { copyToClipboard } from '../utils/clipboard'
import { emptyCanvas, parseCanvas, serializeCanvas, type Canvas } from '../components/canvas/canvasModel'
import { canvasDocument, discardCanvas, flushCanvas } from '../components/canvas/canvasPending'
import { NavigationLeaveGuardProvider, useMayLeaveForNavigation } from '../components/NavigationLeaveGuard'

const updateArtifact = vi.fn()
const artifact = vi.fn()
const createArtifact = vi.fn()
const setArtifactFolder = vi.fn()
const deleteArtifact = vi.fn()
vi.mock('../utils/clipboard', async importOriginal => ({
  ...await importOriginal<typeof import('../utils/clipboard')>(),
  copyToClipboard: vi.fn().mockResolvedValue(true),
}))
vi.mock('../api/client', () => ({
  api: {
    updateArtifact: (...a: unknown[]) => updateArtifact(...a),
    artifact: (...a: unknown[]) => artifact(...a),
    createArtifact: (...a: unknown[]) => createArtifact(...a),
    setArtifactFolder: (...a: unknown[]) => setArtifactFolder(...a),
    deleteArtifact: (...a: unknown[]) => deleteArtifact(...a),
  },
}))

const { default: CanvasArtifactBody } = await import('../components/canvas/CanvasArtifactBody')
const { default: CanvasThumb } = await import('../components/canvas/CanvasThumb')
const { ContentThumb } = await import('../components/library/ArtifactThumbs')
const { default: CustomColor } = await import('../components/canvas/CustomColor')
const { default: CanvasContextMenu } = await import('../components/canvas/CanvasContextMenu')
const { useArtifactsPageCreate } = await import('../pages/useArtifactsPageCreate')
const { default: CanvasPanelView } = await import('../components/canvas/CanvasPanelView')
const { fileTypeForKind } = await import('../components/ArtifactBody')

const withShapes = (n: number): Canvas => ({
  ...emptyCanvas(),
  shapes: Array.from({ length: n }, (_, i) => ({ id: `s${i}`, kind: 'sticky' as const, x: i * 240, y: 0, w: 200, h: 200, text: '', color: 'yellow' as const })),
})

const art = (content: string, extra: Partial<Artifact> = {}): Artifact => ({
  slug: 'board', name: 'Board', kind: 'canvas', content, content_token: 't1', version: 1,
  ...extra,
} as Artifact)

function wrap(children: ReactNode) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return <QueryClientProvider client={qc}>{children}</QueryClientProvider>
}

/** Drop a sticky with the dock: the one edit every test makes. */
function addSticky() {
  fireEvent.click(screen.getByTestId('tool-sticky'))
  const canvas = screen.getByTestId('canvas-editor')
  act(() => { fireEvent.pointerDown(canvas, { clientX: 400, clientY: 400, button: 0, pointerId: 1 }) })
  act(() => { fireEvent.pointerUp(window, { clientX: 400, clientY: 400, button: 0, pointerId: 1 }) })
  // The new sticky opens for typing; it needs text, since an empty one goes when its edit ends.
  const editor = screen.getByTestId('canvas-shape-editor') as HTMLTextAreaElement
  fireEvent.change(editor, { target: { value: 'Note' } })
  act(() => { editor.blur() })
}

beforeEach(() => {
  vi.useFakeTimers()
})

afterEach(() => {
  vi.useRealTimers()
  cleanup()
  updateArtifact.mockReset()
  artifact.mockReset()
  createArtifact.mockReset()
  setArtifactFolder.mockReset()
  deleteArtifact.mockReset()
})

describe('a canvas artifact', () => {
  it.each([
    { source_copy_only: true, canAddImage: true },
    { source_copy_only: false, canAddImage: false },
    { source_copy_only: undefined, canAddImage: false },
  ])('offers image upload for a source copy only when source_copy_only=$source_copy_only', ({ source_copy_only, canAddImage }) => {
    render(wrap(<CanvasArtifactBody artifact={art(serializeCanvas(emptyCanvas()), {
      source_path: '/Downloads/board.canvas', source_copy_only,
    })} isCurrent />))
    if (canAddImage) {
      expect(screen.getByRole('button', { name: 'Add image' })).toBeEnabled()
    } else {
      expect(screen.queryByRole('button', { name: 'Add image' })).not.toBeInTheDocument()
    }
  })

  it('lets the page canvas shrink to a short popout without a fixed height floor', () => {
    render(wrap(<CanvasArtifactBody artifact={art(serializeCanvas(emptyCanvas()))} isCurrent />))
    const page = screen.getByTestId('canvas-artifact-page')
    expect(page).toHaveClass('min-h-0')
    expect(page).not.toHaveClass('min-h-[420px]')
  })

  it('saves a pause after the last change, as a live save on the token it read, and chains the next token', async () => {
    updateArtifact.mockResolvedValueOnce({ content_token: 't2' }).mockResolvedValueOnce({ content_token: 't3' })
    render(wrap(<CanvasArtifactBody artifact={art(serializeCanvas(emptyCanvas()))} isCurrent />))
    expect(screen.getByTestId('canvas-save-status').textContent).toBe('Saved')

    addSticky()
    expect(screen.getByTestId('canvas-save-status').textContent).toBe('Unsaved changes')
    expect(updateArtifact).not.toHaveBeenCalled()
    await act(async () => { await vi.advanceTimersByTimeAsync(800) })
    expect(updateArtifact).toHaveBeenCalledTimes(1)
    const [slug, body] = updateArtifact.mock.calls[0] as [string, { content: string; snapshot: boolean; expected_token: string }]
    expect(slug).toBe('board')
    expect(body.snapshot).toBe(false)
    expect(body.expected_token).toBe('t1')
    const saved = parseCanvas(body.content)
    expect(saved.ok && saved.canvas.shapes.map(s => s.kind)).toEqual(['sticky'])
    expect(screen.getByTestId('canvas-save-status').textContent).toBe('Saved')

    addSticky()
    await act(async () => { await vi.advanceTimersByTimeAsync(800) })
    expect((updateArtifact.mock.calls[1][1] as { expected_token: string }).expected_token).toBe('t2')
  })

  it('a canvas changed elsewhere stops saving and asks; keeping mine saves on the live token', async () => {
    updateArtifact.mockRejectedValueOnce(new ApiError(409, 'stale', JSON.stringify({ current_token: 'tX' })))
    render(wrap(<CanvasArtifactBody artifact={art(serializeCanvas(emptyCanvas()))} isCurrent />))
    addSticky()
    await act(async () => { await vi.advanceTimersByTimeAsync(800) })
    expect(screen.getByText('This canvas changed somewhere else')).toBeTruthy()

    // Further edits wait for the person's choice rather than retrying into the same refusal.
    addSticky()
    await act(async () => { await vi.advanceTimersByTimeAsync(2000) })
    expect(updateArtifact).toHaveBeenCalledTimes(1)

    artifact.mockResolvedValueOnce({ ...art(serializeCanvas(withShapes(3))), content_token: 'tLive' })
    updateArtifact.mockResolvedValueOnce({ content_token: 'tMine' })
    await act(async () => { fireEvent.click(screen.getByText('Keep my version')); await vi.advanceTimersByTimeAsync(0) })
    expect(updateArtifact).toHaveBeenCalledTimes(2)
    const body = updateArtifact.mock.calls[1][1] as { content: string; expected_token: string; placeholders_token?: string }
    expect(body.expected_token).toBe('tLive')
    expect(body.placeholders_token).toBeUndefined()
    const mine = parseCanvas(body.content)
    expect(mine.ok && mine.canvas.shapes).toHaveLength(2)
    expect(screen.queryByText('This canvas changed somewhere else')).toBeNull()
  })

  it('a masked canvas changed elsewhere offers Copy my edited notes and Reload, never Keep my version', async () => {
    updateArtifact.mockRejectedValueOnce(new ApiError(409, 'stale', JSON.stringify({ current_token: 'tX' })))
    const masked = { ...withShapes(1), shapes: withShapes(1).shapes.map(s => ({ ...s, text: 'token [REDACTED: credential]' })) }
    render(wrap(<CanvasArtifactBody artifact={art(serializeCanvas(masked), { content_redacted: true })} isCurrent />))
    addSticky()
    await act(async () => { await vi.advanceTimersByTimeAsync(800) })
    expect(screen.getByText('This canvas changed somewhere else')).toBeTruthy()
    expect(screen.getByText(/keeping your version isn't possible here/)).toBeTruthy()
    expect(screen.queryByText('Keep my version')).toBeNull()
    expect(screen.queryByTestId('canvas-masked-note')).toBeNull()
    expect(screen.getByText('Reload the canvas')).toBeTruthy()

    // The page's unsaved text goes to the clipboard: only the sticky it added differs from the read.
    await act(async () => { fireEvent.click(screen.getByText('Copy my edited notes')); await vi.advanceTimersByTimeAsync(0) })
    expect(copyToClipboard).toHaveBeenCalledWith('Note')
    expect(screen.getByText('Copied')).toBeTruthy()
    expect(updateArtifact).toHaveBeenCalledTimes(1)
  })

  it('a refused masked merge says what happened and offers a reload, not a retry that fails again', async () => {
    updateArtifact.mockRejectedValueOnce(new ApiError(400, 'raw server text', JSON.stringify({ code: 'masked_merge_stale' })))
    render(wrap(<CanvasArtifactBody artifact={art(serializeCanvas(emptyCanvas()))} isCurrent />))
    addSticky()
    await act(async () => { await vi.advanceTimersByTimeAsync(800) })
    expect(screen.getByText(/Another device or tab changed this canvas, and it holds a hidden credential/)).toBeTruthy()
    expect(screen.queryByText('raw server text')).toBeNull()
    expect(screen.queryByText('Try saving again')).toBeNull()

    artifact.mockResolvedValueOnce({ ...art(serializeCanvas(withShapes(3))), content_token: 'tLive' })
    await act(async () => { fireEvent.click(screen.getByText('Reload the canvas')); await vi.advanceTimersByTimeAsync(0) })
    expect(screen.queryByText('The canvas could not be saved')).toBeNull()
  })

  it.each([
    ['masked_merge_copied', /copies or moves a hidden credential to another note/],
    ['masked_merge_restored', /brings back a note whose hidden credential was already deleted/],
    ['masked_merge_edited', /can be edited only before the first one or after the last one/],
    ['masked_merge_refused', /touches a hidden credential in a way that can't be saved/],
  ])('a refusal with code %s names its own cause and offers Reload, not a retry', async (code, message) => {
    updateArtifact.mockRejectedValueOnce(new ApiError(400, 'raw server text', JSON.stringify({ code })))
    render(wrap(<CanvasArtifactBody artifact={art(serializeCanvas(emptyCanvas()))} isCurrent />))
    addSticky()
    await act(async () => { await vi.advanceTimersByTimeAsync(800) })
    expect(screen.getByText(message)).toBeTruthy()
    expect(screen.queryByText('Try saving again')).toBeNull()
    expect(screen.getByText('Reload the canvas')).toBeTruthy()
    expect(screen.queryByText('Copy my edited notes')).toBeNull()
  })

  it('a stale refusal also offers to copy the edited notes before the reload that drops them', async () => {
    updateArtifact.mockRejectedValueOnce(new ApiError(400, 'raw', JSON.stringify({ code: 'masked_merge_stale' })))
    render(wrap(<CanvasArtifactBody artifact={art(serializeCanvas(emptyCanvas()), { content_redacted: true })} isCurrent />))
    addSticky()
    await act(async () => { await vi.advanceTimersByTimeAsync(800) })
    await act(async () => { fireEvent.click(screen.getByText('Copy my edited notes')); await vi.advanceTimersByTimeAsync(0) })
    expect(copyToClipboard).toHaveBeenCalledWith('Note')
    expect(screen.getByText('Reload the canvas')).toBeTruthy()
  })

  it('serializes Keep mine then Reload until the overwrite PATCH settles', async () => {
    updateArtifact.mockRejectedValueOnce(new ApiError(409, 'stale', '{}'))
    const { rerender } = render(wrap(<CanvasArtifactBody artifact={art(serializeCanvas(emptyCanvas()))} isCurrent />))
    addSticky()
    await act(async () => { await vi.advanceTimersByTimeAsync(800) })
    const mine = canvasDocument('board')
    let server = art(serializeCanvas(withShapes(3)), { content_token: 'tLive' })
    // The page has learned of the conflicting version, but keeps the local draft.
    rerender(wrap(<CanvasArtifactBody artifact={server} isCurrent />))
    let resolveKeep!: (value: Artifact) => void
    let resolveReload!: (value: Artifact) => void
    let resolvePatch!: () => void
    artifact.mockReturnValueOnce(new Promise<Artifact>(resolve => { resolveKeep = resolve }))
      .mockReturnValueOnce(new Promise<Artifact>(resolve => { resolveReload = resolve }))
    const patch = new Promise<void>(resolve => { resolvePatch = resolve })
    updateArtifact.mockImplementationOnce(async (_slug: string, body: { content: string; expected_token: string }) => {
      expect(body.expected_token).toBe(server.content_token)
      await patch
      server = art(body.content, { content_token: 'tMine' })
      return server
    })

    const keep = screen.getByRole('button', { name: 'Keep my version' })
    const reload = screen.getByRole('button', { name: 'Reload the canvas' })
    fireEvent.click(keep)
    fireEvent.click(reload)
    const disabledDuringRead = [keep, reload].every(button => (button as HTMLButtonElement).disabled)
    await act(async () => { resolveKeep(server); await vi.advanceTimersByTimeAsync(0) })
    // A second read, if incorrectly started, lands while the PATCH is pending.
    await act(async () => { resolveReload(server); await vi.advanceTimersByTimeAsync(0) })
    const shownDuringPatch = canvasDocument('board')
    await act(async () => { resolvePatch(); await vi.advanceTimersByTimeAsync(0) })
    rerender(wrap(<CanvasArtifactBody artifact={server} isCurrent />))

    expect(canvasDocument('board')).toBe(server.content)
    expect(server.content).toBe(mine)
    expect(shownDuringPatch).toBe(mine)
    expect(artifact).toHaveBeenCalledTimes(1)
    expect(updateArtifact).toHaveBeenCalledTimes(2) // The refused autosave, then one overwrite.
    expect(disabledDuringRead).toBe(true)
    expect(screen.getByTestId('canvas-save-status')).toHaveTextContent('Saved')
  })

  it('reloading after a conflict drops my edits and shows what is stored now', async () => {
    updateArtifact.mockRejectedValueOnce(new ApiError(409, 'stale', '{}'))
    render(wrap(<CanvasArtifactBody artifact={art(serializeCanvas(emptyCanvas()))} isCurrent />))
    addSticky()
    await act(async () => { await vi.advanceTimersByTimeAsync(800) })
    artifact.mockResolvedValueOnce({ ...art(serializeCanvas(withShapes(3))), content_token: 'tLive' })
    await act(async () => { fireEvent.click(screen.getByText('Reload the canvas')); await vi.advanceTimersByTimeAsync(0) })
    expect(screen.getAllByTestId('canvas-shape')).toHaveLength(3)
    expect(updateArtifact).toHaveBeenCalledTimes(1)
  })

  it('a document that is not a canvas is never opened for editing, so nothing is saved over it', async () => {
    render(wrap(<CanvasArtifactBody artifact={art('# notes, not a canvas')} isCurrent />))
    expect(screen.getByText("This canvas can't be opened")).toBeTruthy()
    expect(screen.queryByTestId('canvas-editor')).toBeNull()
    await act(async () => { await vi.advanceTimersByTimeAsync(2000) })
    expect(updateArtifact).not.toHaveBeenCalled()
  })

  it('a canvas mirroring a file on disk has no token to save against, so it opens read-only and never saves', async () => {
    render(wrap(<CanvasArtifactBody artifact={art(serializeCanvas(withShapes(2)), { content_token: undefined, source_path: '/work/board.canvas' })} isCurrent />))
    expect(screen.getAllByTestId('canvas-shape')).toHaveLength(2)
    expect(screen.queryByTestId('canvas-dock')).toBeNull()
    expect(screen.getByTestId('canvas-readonly-note').textContent).toBe('Linked file: read only')
    act(() => { fireEvent.keyDown(screen.getByTestId('canvas-editor'), { key: 'a', metaKey: true }) })
    act(() => { fireEvent.keyDown(screen.getByTestId('canvas-editor'), { key: 'Backspace' }) })
    expect(screen.getAllByTestId('canvas-shape')).toHaveLength(2)
    await act(async () => { await vi.advanceTimersByTimeAsync(2000) })
    expect(updateArtifact).not.toHaveBeenCalled()
  })

  it('a canvas whose shown text was masked stays editable, and its save carries the placeholders on the read\'s token', async () => {
    const masked = { ...withShapes(1), shapes: withShapes(1).shapes.map(s => ({ ...s, text: 'token [REDACTED: credential]' })) }
    updateArtifact.mockResolvedValueOnce({ content_token: 't2' })
    render(wrap(<CanvasArtifactBody artifact={art(serializeCanvas(masked), { content_redacted: true })} isCurrent />))
    expect(screen.getByTestId('canvas-dock')).toBeTruthy()
    expect(screen.queryByTestId('canvas-readonly-note')).toBeNull()
    expect(screen.getByTestId('canvas-masked-note')).toHaveTextContent('[REDACTED: credential] stands for a saved key. Edit the words around it and the key stays. Delete it to delete the key.')
    addSticky()
    await act(async () => { await vi.advanceTimersByTimeAsync(800) })
    expect(updateArtifact).toHaveBeenCalledTimes(1)
    const sent = updateArtifact.mock.calls[0][1] as { content: string; expected_token: string; placeholders_token?: string }
    expect(sent.expected_token).toBe('t1')
    expect(sent.placeholders_token).toBe('t1')
    const doc = parseCanvas(sent.content)
    expect(doc.ok && doc.canvas.shapes.map(s => s.text)).toEqual(['token [REDACTED: credential]', 'Note'])
  })

  it('a page that showed no placeholder sends no marker, even after a save masked what it typed', async () => {
    const typed = { ...withShapes(1), shapes: withShapes(1).shapes.map(s => ({ ...s, text: 'typed text' })) }
    updateArtifact.mockImplementationOnce(async (_slug: string, body: { content: string }) => {
      const read = parseCanvas(body.content)
      if (!read.ok) throw new Error('not a canvas')
      const content = serializeCanvas({ ...read.canvas, shapes: read.canvas.shapes.map(s => (s.text ? { ...s, text: '[REDACTED: credential]' } : s)) })
      return { content, content_token: 't2', content_redacted: true }
    })
    render(wrap(<CanvasArtifactBody artifact={art(serializeCanvas(typed))} isCurrent />))
    expect(screen.queryByTestId('canvas-masked-note')).toBeNull()
    addSticky()
    await act(async () => { await vi.advanceTimersByTimeAsync(800) })
    const first = updateArtifact.mock.calls[0][1] as { content: string; placeholders_token?: string }
    expect(first.placeholders_token).toBeUndefined()
    // The page keeps the text it typed, not the reply's placeholder.
    expect(canvasDocument('board')).toBe(first.content)
    expect(screen.queryByTestId('canvas-masked-note')).toBeNull()
    updateArtifact.mockResolvedValueOnce({ content_token: 't3' })
    addSticky()
    await act(async () => { await vi.advanceTimersByTimeAsync(800) })
    expect(updateArtifact).toHaveBeenCalledTimes(2)
    const second = updateArtifact.mock.calls[1][1] as { content: string; expected_token: string; placeholders_token?: string }
    expect(second.expected_token).toBe('t2')
    expect(second.placeholders_token).toBeUndefined()
    const doc = parseCanvas(second.content)
    expect(doc.ok && doc.canvas.shapes.map(s => s.text)).toEqual(['typed text', 'Note', 'Note'])
  })

  it('a pending eyedropper cannot save after a read-only read arrives', async () => {
    let resolveDropper!: (value: { sRGBHex: string }) => void
    const result = new Promise<{ sRGBHex: string }>(resolve => { resolveDropper = resolve })
    const open = vi.fn(() => result)
    vi.stubGlobal('EyeDropper', class { open = open })
    try {
      const initial = withShapes(1)
      const { rerender } = render(wrap(<CanvasArtifactBody artifact={art(serializeCanvas(initial))} isCurrent />))
      fireEvent.keyDown(screen.getByTestId('canvas-editor'), { key: 'a', metaKey: true })
      fireEvent.click(screen.getByLabelText('Colour'))
      fireEvent.click(screen.getByLabelText('Colour: custom colour'))
      fireEvent.click(screen.getByLabelText('Pick a colour from the screen'))
      expect(open).toHaveBeenCalledTimes(1)
      expect(updateArtifact).not.toHaveBeenCalled()

      const masked = { ...initial, shapes: initial.shapes.map(s => ({ ...s, text: 'On disk' })) }
      rerender(wrap(<CanvasArtifactBody artifact={art(serializeCanvas(masked), { content_token: undefined, source_path: '/work/board.canvas' })} isCurrent />))
      expect(screen.getByTestId('canvas-readonly-note').textContent).toBe('Linked file: read only')
      expect(screen.queryByTestId('custom-color')).toBeNull()
      await act(async () => { resolveDropper({ sRGBHex: '#123456' }); await result })
      await act(async () => { await flushCanvas('board') })
      expect(updateArtifact).not.toHaveBeenCalled()
      expect(canvasDocument('board')).toBe(serializeCanvas(masked))
    } finally {
      vi.unstubAllGlobals()
    }
  })

  describe('masked text in a read after this page saved', () => {
    const url = `https://example.com/?q=${'a'.repeat(240)}`
    const typed = (): Canvas => ({ ...withShapes(1), shapes: withShapes(1).shapes.map(s => ({ ...s, text: url })) })
    const masked = (doc: string): string => {
      const read = parseCanvas(doc)
      if (!read.ok) throw new Error('not a canvas')
      return serializeCanvas({ ...read.canvas, shapes: read.canvas.shapes.map(s => s.text ? { ...s, text: '[REDACTED]' } : s) })
    }
    /** Mount with the long link typed, add a sticky, and let the autosave land on t2. */
    async function savedOnT2() {
      updateArtifact.mockResolvedValueOnce({ content_token: 't2' })
      const view = render(wrap(<CanvasArtifactBody artifact={art(serializeCanvas(typed()))} isCurrent />))
      addSticky()
      await act(async () => { await vi.advanceTimersByTimeAsync(800) })
      expect(updateArtifact).toHaveBeenCalledTimes(1)
      return { ...view, saved: (updateArtifact.mock.calls[0][1] as { content: string }).content }
    }

    it('masking only the bytes this page saved keeps its own canvas on screen and editable', async () => {
      const { rerender, saved } = await savedOnT2()
      rerender(wrap(<CanvasArtifactBody artifact={art(masked(saved), { content_token: 't2', content_redacted: true })} isCurrent />))
      expect(screen.queryByTestId('canvas-readonly-note')).toBeNull()
      expect(screen.getByTestId('canvas-dock')).toBeTruthy()
      expect(canvasDocument('board')).toBe(saved)
      expect(screen.getAllByTestId('canvas-shape').map(s => s.textContent).join('')).toContain(url)

      updateArtifact.mockResolvedValueOnce({ content_token: 't3' })
      addSticky()
      await act(async () => { await vi.advanceTimersByTimeAsync(800) })
      expect(updateArtifact).toHaveBeenCalledTimes(2)
      const next = updateArtifact.mock.calls[1][1] as { content: string; expected_token: string }
      expect(next.expected_token).toBe('t2')
      const doc = parseCanvas(next.content)
      expect(doc.ok && doc.canvas.shapes.map(s => s.text)).toEqual([url, 'Note', 'Note'])
    })

    it('masked text under a token this page did not save shows the masked read and stays editable on that token', async () => {
      const { rerender, saved } = await savedOnT2()
      rerender(wrap(<CanvasArtifactBody artifact={art(masked(saved), { content_token: 't3', content_redacted: true })} isCurrent />))
      expect(screen.getByTestId('canvas-dock')).toBeTruthy()
      expect(screen.queryByTestId('canvas-readonly-note')).toBeNull()
      expect(canvasDocument('board')).toBe(masked(saved))
      updateArtifact.mockResolvedValueOnce({ content_token: 't4' })
      addSticky()
      await act(async () => { await vi.advanceTimersByTimeAsync(800) })
      expect(updateArtifact).toHaveBeenCalledTimes(2)
      expect((updateArtifact.mock.calls[1][1] as { expected_token: string }).expected_token).toBe('t3')
    })

    it('a second save while the page still reads its first save\'s masked copy keeps the canvas editable, on the newest token', async () => {
      updateArtifact.mockResolvedValueOnce({ content_token: 't1' }).mockResolvedValueOnce({ content_token: 't2' }).mockResolvedValueOnce({ content_token: 't3' })
      const { rerender } = render(wrap(<CanvasArtifactBody artifact={art(serializeCanvas(typed()), { content_token: 't0' })} isCurrent />))
      addSticky()
      await act(async () => { await vi.advanceTimersByTimeAsync(800) })
      const first = (updateArtifact.mock.calls[0][1] as { content: string }).content
      // The refetch after the first save reads it back masked, and stays there.
      const stale = art(masked(first), { content_token: 't1', content_redacted: true })
      rerender(wrap(<CanvasArtifactBody artifact={stale} isCurrent />))
      addSticky()
      await act(async () => { await vi.advanceTimersByTimeAsync(800) })
      expect(updateArtifact).toHaveBeenCalledTimes(2)
      expect((updateArtifact.mock.calls[1][1] as { expected_token: string }).expected_token).toBe('t1')
      rerender(wrap(<CanvasArtifactBody artifact={{ ...stale }} isCurrent />))
      expect(screen.queryByTestId('canvas-readonly-note')).toBeNull()
      expect(screen.getAllByTestId('canvas-shape')).toHaveLength(3)
      expect(screen.getAllByTestId('canvas-shape').map(s => s.textContent).join('')).toContain(url)

      // Undo still holds the second sticky (its text, then the sticky itself), and
      // its save names the second save's token.
      act(() => { fireEvent.keyDown(screen.getByTestId('canvas-editor'), { key: 'z', ctrlKey: true }) })
      act(() => { fireEvent.keyDown(screen.getByTestId('canvas-editor'), { key: 'z', ctrlKey: true }) })
      expect(screen.getAllByTestId('canvas-shape')).toHaveLength(2)
      await act(async () => { await vi.advanceTimersByTimeAsync(800) })
      expect(updateArtifact).toHaveBeenCalledTimes(3)
      expect((updateArtifact.mock.calls[2][1] as { expected_token: string }).expected_token).toBe('t2')
    })
  })

  it('reloading into masked text shows the masked read at once and stays editable', async () => {
    updateArtifact.mockRejectedValueOnce(new ApiError(409, 'stale', '{}'))
    render(wrap(<CanvasArtifactBody artifact={art(serializeCanvas(emptyCanvas()))} isCurrent />))
    addSticky()
    await act(async () => { await vi.advanceTimersByTimeAsync(800) })
    artifact.mockResolvedValueOnce({ ...art(serializeCanvas(withShapes(3))), content_token: 'tLive', content_redacted: true })
    await act(async () => { fireEvent.click(screen.getByText('Reload the canvas')); await vi.advanceTimersByTimeAsync(0) })
    expect(screen.getAllByTestId('canvas-shape')).toHaveLength(3)
    expect(screen.getByTestId('canvas-dock')).toBeTruthy()
    expect(screen.queryByTestId('canvas-readonly-note')).toBeNull()
  })

  it('a past version pans and zooms but has no tools and never saves', async () => {
    render(wrap(<CanvasArtifactBody artifact={art(serializeCanvas(withShapes(2)))} isCurrent={false} />))
    expect(screen.getAllByTestId('canvas-shape')).toHaveLength(2)
    expect(screen.queryByTestId('canvas-dock')).toBeNull()
    expect(screen.getByTestId('canvas-readonly-note')).toBeTruthy()
    const canvas = screen.getByTestId('canvas-editor')
    act(() => { fireEvent.doubleClick(canvas, { clientX: 400, clientY: 600 }) })
    act(() => { fireEvent.keyDown(canvas, { key: 'Backspace' }) })
    expect(screen.getAllByTestId('canvas-shape')).toHaveLength(2)
    await act(async () => { await vi.advanceTimersByTimeAsync(2000) })
    expect(updateArtifact).not.toHaveBeenCalled()
  })
})

describe('a canvas never loses or overwrites work', () => {
  it('coming back to Live from an identical past version saves on the live token', async () => {
    const body = serializeCanvas(withShapes(1))
    updateArtifact.mockResolvedValueOnce({ content_token: 't2' })
    // Mounted on the past version first: a versioned read carries no token.
    const { rerender } = render(wrap(<CanvasArtifactBody artifact={art(body, { content_token: undefined })} isCurrent={false} />))
    rerender(wrap(<CanvasArtifactBody artifact={art(body, { content_token: 'tLive' })} isCurrent />))
    addSticky()
    await act(async () => { await vi.advanceTimersByTimeAsync(800) })
    expect((updateArtifact.mock.calls[0][1] as { expected_token?: string }).expected_token).toBe('tLive')
  })

  it('a flush sends a waiting edit at once, so a snapshot taken next holds it', async () => {
    updateArtifact.mockResolvedValueOnce({ content_token: 't2' })
    render(wrap(<CanvasArtifactBody artifact={art(serializeCanvas(emptyCanvas()))} isCurrent />))
    addSticky()
    let saved: boolean | undefined
    await act(async () => { saved = await flushCanvas('board') })
    expect(saved).toBe(true)
    expect(updateArtifact).toHaveBeenCalledTimes(1)
    expect(screen.getByTestId('canvas-save-status').textContent).toBe('Saved')
  })

  it('a flush after a failed save tries again, and says when it still cannot save', async () => {
    updateArtifact.mockRejectedValueOnce(new Error('offline')).mockRejectedValueOnce(new Error('offline'))
    render(wrap(<CanvasArtifactBody artifact={art(serializeCanvas(emptyCanvas()))} isCurrent />))
    addSticky()
    await act(async () => { await vi.advanceTimersByTimeAsync(800) })
    let saved: boolean | undefined
    await act(async () => { saved = await flushCanvas('board') })
    expect(saved).toBe(false)
    expect(updateArtifact).toHaveBeenCalledTimes(2)

    updateArtifact.mockResolvedValueOnce({ content_token: 't2' })
    await act(async () => { saved = await flushCanvas('board') })
    expect(saved).toBe(true)
  })

  it('leaving with edits a failed save left behind asks first, and discarding shows the stored canvas', async () => {
    updateArtifact.mockRejectedValueOnce(new Error('offline'))
    let mayLeave: () => boolean = () => true
    function Probe() { mayLeave = useMayLeaveForNavigation(); return null }
    render(wrap(
      <NavigationLeaveGuardProvider>
        <CanvasArtifactBody artifact={art(serializeCanvas(emptyCanvas()))} isCurrent />
        <Probe />
      </NavigationLeaveGuardProvider>,
    ))
    addSticky()
    await act(async () => { await vi.advanceTimersByTimeAsync(800) })
    let answer: boolean | undefined
    act(() => { answer = mayLeave() })
    expect(answer).toBe(false)
    expect(screen.getByText('Discard unsaved changes?')).toBeTruthy()

    act(() => { discardCanvas('board') })
    expect(screen.queryAllByTestId('canvas-shape')).toHaveLength(0)
    act(() => { answer = mayLeave() })
    expect(answer).toBe(true)
  })

  it('an exit that asked about a failed save goes on once its edits are discarded', async () => {
    updateArtifact.mockRejectedValueOnce(new Error('offline'))
    const goOn = vi.fn()
    let mayLeave: (resume?: () => void) => boolean = () => true
    function Probe() { mayLeave = useMayLeaveForNavigation(); return null }
    render(wrap(
      <NavigationLeaveGuardProvider>
        <CanvasArtifactBody artifact={art(serializeCanvas(emptyCanvas()))} isCurrent />
        <Probe />
      </NavigationLeaveGuardProvider>,
    ))
    addSticky()
    await act(async () => { await vi.advanceTimersByTimeAsync(800) })
    act(() => { mayLeave(goOn) })
    expect(goOn).not.toHaveBeenCalled()
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Discard changes' })) })
    expect(goOn).toHaveBeenCalledTimes(1)
  })

  it('undo after the canvas changed elsewhere cannot write the old canvas back', async () => {
    updateArtifact.mockResolvedValueOnce({ content_token: 't2' })
    const { rerender } = render(wrap(<CanvasArtifactBody artifact={art(serializeCanvas(emptyCanvas()))} isCurrent />))
    addSticky()
    await act(async () => { await vi.advanceTimersByTimeAsync(800) })
    expect(updateArtifact).toHaveBeenCalledTimes(1)

    // Another tab adds shapes; the refetch brings them in.
    rerender(wrap(<CanvasArtifactBody artifact={art(serializeCanvas(withShapes(3)), { content_token: 't3' })} isCurrent />))
    expect(screen.getAllByTestId('canvas-shape')).toHaveLength(3)
    const canvas = screen.getByTestId('canvas-editor')
    act(() => { fireEvent.keyDown(canvas, { key: 'z', metaKey: true, ctrlKey: true }) })
    expect(screen.getAllByTestId('canvas-shape')).toHaveLength(3)
    await act(async () => { await vi.advanceTimersByTimeAsync(2000) })
    expect(updateArtifact).toHaveBeenCalledTimes(1)
  })

  it('a text edit left open while the canvas changes elsewhere cannot write the old canvas back', async () => {
    const { rerender } = render(wrap(<CanvasArtifactBody artifact={art(serializeCanvas(withShapes(1)))} isCurrent />))
    const canvas = screen.getByTestId('canvas-editor')
    // The one sticky, selected and opened for typing.
    act(() => { fireEvent.keyDown(canvas, { key: 'a', metaKey: true }) })
    act(() => { fireEvent.keyDown(canvas, { key: 'Enter' }) })
    expect(screen.getByTestId('canvas-shape-editor')).toBeTruthy()

    // Another tab adds shapes while the sticky's editor is still open, untouched.
    rerender(wrap(<CanvasArtifactBody artifact={art(serializeCanvas(withShapes(3)), { content_token: 't3' })} isCurrent />))
    const open = screen.queryByTestId('canvas-shape-editor') as HTMLTextAreaElement | null
    if (open) act(() => { open.blur() })
    act(() => { fireEvent.keyDown(canvas, { key: 'z', metaKey: true }) })
    expect(screen.getAllByTestId('canvas-shape')).toHaveLength(3)
    await act(async () => { await vi.advanceTimersByTimeAsync(2000) })
    expect(updateArtifact).not.toHaveBeenCalled()
  })

  it('leaving right after an edit holds the exit until the save lands', async () => {
    let resolveSave: (v: unknown) => void = () => undefined
    updateArtifact.mockReturnValueOnce(new Promise(r => { resolveSave = r }))
    let mayLeave: () => boolean = () => true
    function Probe() { mayLeave = useMayLeaveForNavigation(); return null }
    render(wrap(
      <NavigationLeaveGuardProvider>
        <CanvasArtifactBody artifact={art(serializeCanvas(emptyCanvas()))} isCurrent />
        <Probe />
      </NavigationLeaveGuardProvider>,
    ))
    addSticky()
    let answer: boolean | undefined
    // Before the debounce: the exit is held and the save goes out now, while the page is still here.
    act(() => { answer = mayLeave() })
    expect(answer).toBe(false)
    expect(updateArtifact).toHaveBeenCalledTimes(1)
    expect(screen.queryByText('Discard unsaved changes?')).toBeNull()
    await act(async () => { resolveSave({ content_token: 't2' }); await vi.advanceTimersByTimeAsync(0) })
    act(() => { answer = mayLeave() })
    expect(answer).toBe(true)
  })

  it('a download reads what the canvas shows, before its autosave has run', () => {
    render(wrap(<CanvasArtifactBody artifact={art(serializeCanvas(emptyCanvas()))} isCurrent />))
    addSticky()
    const shown = parseCanvas(canvasDocument('board') ?? '')
    expect(shown.ok && shown.canvas.shapes).toHaveLength(1)
    expect(updateArtifact).not.toHaveBeenCalled()
  })

  it('a past version has no live document to export, so its stored snapshot is used', () => {
    render(wrap(<CanvasArtifactBody artifact={art(serializeCanvas(withShapes(2)))} isCurrent={false} />))
    expect(canvasDocument('board')).toBeNull()
  })

  it('an unreadable canvas offers to hand the problem to the agent', () => {
    render(wrap(<CanvasArtifactBody artifact={art('# notes, not a canvas')} isCurrent />))
    expect(screen.getByText("This canvas can't be opened")).toBeTruthy()
    expect(screen.getByText('Ask the agent')).toBeTruthy()
  })

  it('an unreadable canvas on the canvas page has no hand-off that would drop a comment draft', () => {
    const slot = document.createElement('div')
    document.body.appendChild(slot)
    try {
      render(wrap(<CanvasArtifactBody artifact={art('# notes, not a canvas')} isCurrent noticeSlot={slot} />))
      expect(within(slot).getByText("This canvas can't be opened")).toBeTruthy()
      expect(screen.queryByText('Ask the agent')).toBeNull()
    } finally {
      slot.remove()
    }
  })
})

describe('the canvas on a phone', () => {
  it('owns finger drags, keeps the dock inside the canvas, and moves zoom off the dock row', () => {
    render(wrap(<CanvasArtifactBody artifact={art(serializeCanvas(emptyCanvas()))} isCurrent />))
    expect(screen.getByTestId('canvas-editor').style.touchAction).toBe('none')
    const dock = screen.getByTestId('canvas-dock').className
    expect(dock).toContain('max-w-[calc(100%-1.5rem)]')
    expect(dock).toContain('overflow-x-auto')
    // Zoom stays off the dock's row at every width.
    const zoom = screen.getByTestId('canvas-zoom').className.split(' ')
    expect(zoom).toContain('top-3')
    expect(zoom).not.toContain('md:bottom-5')
  })
})

describe('the custom colour field', () => {
  it('focusing the hex field and leaving it untouched recolours nothing', () => {
    const onHex = vi.fn()
    // A swatch-coloured shape: no custom hex, so the field shows the start colour.
    render(<CustomColor hex={undefined} start="#3FAAFF" onHex={onHex} />)
    const field = screen.getByLabelText('Hex colour') as HTMLInputElement
    act(() => { field.focus() })
    act(() => { field.blur() })
    expect(onHex).not.toHaveBeenCalled()

    act(() => { field.focus() })
    fireEvent.change(field, { target: { value: '#112233' } })
    act(() => { field.blur() })
    expect(onHex).toHaveBeenLastCalledWith('#112233', true, false)
  })
})

describe('the custom colour picker', () => {
  /** Give the picker's square and hue bar a real size, as a browser lays them out. */
  const sized = (el: HTMLElement) => {
    el.getBoundingClientRect = () => ({ left: 0, top: 0, width: 100, height: 100, right: 100, bottom: 100, x: 0, y: 0, toJSON: () => ({}) })
    return el
  }

  it('the square and the hue bar show each step live and record the whole drag once, on release', () => {
    const onHex = vi.fn()
    render(<CustomColor hex="#FF0000" start="#FF0000" onHex={onHex} />)
    const square = sized(screen.getByTestId('custom-square'))
    fireEvent.pointerDown(square, { clientX: 100, clientY: 0, pointerId: 1 })
    fireEvent.pointerMove(square, { clientX: 50, clientY: 50, buttons: 1, pointerId: 1 })
    // A move with no button held is a hover, not part of the drag.
    fireEvent.pointerMove(square, { clientX: 0, clientY: 0, buttons: 0, pointerId: 1 })
    fireEvent.pointerUp(square, { clientX: 50, clientY: 50, pointerId: 1 })
    expect(onHex.mock.calls.map(c => c[1])).toEqual([false, false, true])
    expect(onHex.mock.calls.map(c => c[2])).toEqual([true, false, false])
    expect(onHex).toHaveBeenLastCalledWith('#804040', true, false)

    const hue = sized(screen.getByTestId('custom-hue'))
    fireEvent.pointerDown(hue, { clientX: 50, clientY: 5, pointerId: 2 })
    expect(onHex).toHaveBeenLastCalledWith('#408080', false, true)
    fireEvent.pointerUp(hue, { clientX: 50, clientY: 5, pointerId: 2 })
    expect(onHex).toHaveBeenLastCalledWith('#408080', true, false)
  })

  it('Enter in the hex field commits what was typed, and text that is not a colour falls back on leaving', () => {
    const onHex = vi.fn()
    render(<CustomColor hex="#FF0000" start="#FF0000" onHex={onHex} />)
    const field = screen.getByLabelText('Hex colour') as HTMLInputElement
    act(() => { field.focus() })
    fireEvent.change(field, { target: { value: '#00F' } })
    expect(onHex).toHaveBeenLastCalledWith('#0000FF', false, true)
    fireEvent.change(field, { target: { value: '#00FF00' } })
    expect(onHex).toHaveBeenLastCalledWith('#00FF00', false, false)
    fireEvent.change(field, { target: { value: '#00F' } })
    fireEvent.keyDown(field, { key: 'Enter' })
    expect(onHex).toHaveBeenLastCalledWith('#0000FF', true, false)

    onHex.mockReset()
    act(() => { field.focus() })
    fireEvent.change(field, { target: { value: 'not a colour' } })
    expect(onHex).not.toHaveBeenCalled()
    act(() => { field.blur() })
    expect(field.value).toBe('#0000FF')
    expect(onHex).not.toHaveBeenCalled()
  })

  it('the eyedropper, where the browser has one, picks a colour from the screen as one step', async () => {
    const open = vi.fn().mockResolvedValue({ sRGBHex: '#123456' })
    vi.stubGlobal('EyeDropper', class { open = open })
    try {
      const onHex = vi.fn()
      render(<CustomColor hex="#FF0000" start="#FF0000" onHex={onHex} />)
      await act(async () => { fireEvent.click(screen.getByLabelText('Pick a colour from the screen')); await Promise.resolve() })
      expect(onHex).toHaveBeenLastCalledWith('#123456', true, true)
    } finally {
      vi.unstubAllGlobals()
    }
  })
})

describe('the canvas right-click menu', () => {
  it('arrow keys move between the items it offers, Escape closes it, and an item runs then closes', () => {
    const onAction = vi.fn()
    const onClose = vi.fn()
    render(<CanvasContextMenu x={10} y={10} bounds={{ w: 800, h: 800 }} hasSelection={false} canPaste anyLocked={false} onAction={onAction} onClose={onClose} />)
    const menu = screen.getByTestId('canvas-context-menu')
    const enabled = within(menu).getAllByRole('menuitem').filter(b => !(b as HTMLButtonElement).disabled)
    // With nothing selected only paste is offered; locked shapes are what unlock-all needs.
    expect(enabled.map(b => b.textContent)).toEqual([expect.stringContaining('Paste')])
    act(() => { enabled[0].focus() })
    fireEvent.keyDown(menu, { key: 'ArrowDown' })
    expect(document.activeElement).toBe(enabled[0])
    fireEvent.keyDown(menu, { key: 'ArrowUp' })
    expect(document.activeElement).toBe(enabled[0])
    fireEvent.keyDown(menu, { key: 'Tab' })
    expect(onClose).not.toHaveBeenCalled()
    fireEvent.keyDown(menu, { key: 'Escape' })
    expect(onClose).toHaveBeenCalledTimes(1)
    fireEvent.click(enabled[0])
    expect(onAction).toHaveBeenCalledWith('paste')
    expect(onClose).toHaveBeenCalledTimes(2)
  })

  it('with a selection every item steps in order, wrapping at the ends', () => {
    render(<CanvasContextMenu x={10} y={10} bounds={{ w: 800, h: 800 }} hasSelection canPaste={false} anyLocked onAction={vi.fn()} onClose={vi.fn()} />)
    const menu = screen.getByTestId('canvas-context-menu')
    const enabled = within(menu).getAllByRole('menuitem').filter(b => !(b as HTMLButtonElement).disabled)
    act(() => { enabled[0].focus() })
    fireEvent.keyDown(menu, { key: 'ArrowDown' })
    expect(document.activeElement).toBe(enabled[1])
    fireEvent.keyDown(menu, { key: 'ArrowUp' })
    fireEvent.keyDown(menu, { key: 'ArrowUp' })
    expect(document.activeElement).toBe(enabled[enabled.length - 1])
  })
})

describe('New canvas on the Artifacts page', () => {
  const hook = (scope: { view: 'grid' | 'table'; filtersActive: boolean; scopeFolderId: string }) => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
    const navigate = vi.fn()
    const invalidateFolders = vi.fn()
    const view = renderHook(() => useArtifactsPageCreate({ qc, navigate, invalidateFolders, ...scope }), {
      wrapper: ({ children }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>,
    })
    return { ...view, navigate, invalidateFolders }
  }

  it('stores an empty canvas with its kind named, files it in the folder being browsed, and opens it', async () => {
    createArtifact.mockResolvedValueOnce({ slug: 'untitled-canvas', name: 'Untitled canvas' })
    setArtifactFolder.mockResolvedValueOnce({})
    const { result, navigate } = hook({ view: 'grid', filtersActive: false, scopeFolderId: 'f1' })
    await act(async () => { result.current.handleNewCanvas(); await vi.runAllTimersAsync() })
    const body = createArtifact.mock.calls[0][0] as { kind: string; content: string }
    expect(body.kind).toBe('canvas')
    expect(body.content).toBe(serializeCanvas(emptyCanvas()))
    expect(parseCanvas(body.content)).toMatchObject({ ok: true, canvas: emptyCanvas() })
    expect(setArtifactFolder).toHaveBeenCalledWith('untitled-canvas', 'f1')
    expect(navigate).toHaveBeenCalledWith('/artifacts/untitled-canvas')
    expect(result.current.addError).toBeNull()
  })

  it('a canvas that could not be filed stays on the library, so the note saying it landed at the top is read', async () => {
    createArtifact.mockResolvedValueOnce({ slug: 'untitled-canvas', name: 'Untitled canvas' })
    setArtifactFolder.mockRejectedValueOnce(new Error('gone'))
    const { result, navigate } = hook({ view: 'grid', filtersActive: false, scopeFolderId: 'stale' })
    await act(async () => { result.current.handleNewCanvas(); await vi.runAllTimersAsync() })
    expect(navigate).not.toHaveBeenCalled()
    expect(result.current.addError).toBeTruthy()
  })

  it('a filtered or table view files nothing, since no folder is being browsed', async () => {
    createArtifact.mockResolvedValueOnce({ slug: 'untitled-canvas', name: 'Untitled canvas' })
    const { result } = hook({ view: 'table', filtersActive: false, scopeFolderId: 'f1' })
    await act(async () => { result.current.handleNewCanvas(); await vi.runAllTimersAsync() })
    expect(setArtifactFolder).not.toHaveBeenCalled()
  })

  it('New Artifact creates a blank document in the browsed folder and opens it', async () => {
    createArtifact.mockResolvedValueOnce({ slug: 'untitled', name: 'Untitled' })
    setArtifactFolder.mockRejectedValueOnce(new Error('gone'))
    const { result, navigate } = hook({ view: 'grid', filtersActive: false, scopeFolderId: 'f1' })
    await act(async () => { result.current.handleNewArtifact(); await vi.runAllTimersAsync() })
    expect((createArtifact.mock.calls[0][0] as { content: string }).content).toBe('')
    expect(navigate).toHaveBeenCalledWith('/artifacts/untitled')
    expect(result.current.addError).toBeTruthy()
  })

  it('Add Artifact imports a .canvas file as a canvas and opens it, or reports where it could not file it', async () => {
    const doc = serializeCanvas(withShapes(1))
    createArtifact.mockImplementation(async (b: { content: string }) => ({ slug: 'board', name: 'Board', content: b.content }))
    const { result, navigate } = hook({ view: 'grid', filtersActive: false, scopeFolderId: 'f1' })
    // Clicking Add Artifact opens the file picker.
    const picker = document.createElement('input')
    const click = vi.spyOn(picker, 'click')
    ;(result.current.addFileInputRef as { current: HTMLInputElement | null }).current = picker
    act(() => { result.current.handleAddArtifact() })
    expect(click).toHaveBeenCalled()

    setArtifactFolder.mockResolvedValueOnce({})
    const pick = (file: File | undefined) => ({ target: { files: file ? [file] : [], value: 'x' } } as unknown as React.ChangeEvent<HTMLInputElement>)
    await act(async () => { await result.current.handleAddArtifactFile(pick(new File([doc], 'Board.canvas'))); await vi.runAllTimersAsync() })
    expect((createArtifact.mock.calls[0][0] as { kind: string }).kind).toBe('canvas')
    expect(navigate).toHaveBeenCalledWith('/artifacts/board')

    setArtifactFolder.mockRejectedValueOnce(new Error('gone'))
    await act(async () => { await result.current.handleAddArtifactFile(pick(new File([doc], 'Board.canvas'))); await vi.runAllTimersAsync() })
    expect(result.current.addError).toBeTruthy()

    // Nothing picked does nothing; a file of a type it cannot import is a hint, not a failure.
    await act(async () => { await result.current.handleAddArtifactFile(pick(undefined)) })
    await act(async () => { await result.current.handleAddArtifactFile(pick(new File(['x'], 'photo.bmp'))) })
    expect(result.current.pickHint).toBeTruthy()
    createArtifact.mockReset()
  })

  it('an import whose text a read would redact is refused by the gateway, and nothing is opened or removed', async () => {
    createArtifact.mockRejectedValueOnce(new ApiError(400, 'refused', JSON.stringify({ code: 'content_redacted' })))
    const { result, navigate } = hook({ view: 'grid', filtersActive: false, scopeFolderId: '' })
    await act(async () => {
      result.current.addArtifactMut.mutate({ name: 'notes', content: 'value=plain', kind: 'text', folder: '' })
      await vi.runAllTimersAsync()
    })
    expect(createArtifact).toHaveBeenCalledWith(expect.objectContaining({ refuse_redacted: true }))
    expect(deleteArtifact).not.toHaveBeenCalled()
    expect(navigate).not.toHaveBeenCalled()
    expect(result.current.addError).toBeTruthy()
  })
})

describe('a canvas in the chat side panel', () => {
  it('shows a stored picture from its canvas', () => {
    const file = `assets/${'b'.repeat(64)}.png`
    const pic = { id: 'p', kind: 'image' as const, x: 0, y: 0, w: 100, h: 80, text: '', color: 'white', file, alt: 'Shot' }
    render(wrap(<CanvasPanelView content={serializeCanvas({ ...withShapes(0), shapes: [pic] })} heightStyle={{ height: 400 }} slug="my-board" />))
    expect(screen.getByAltText('Shot')).toHaveAttribute('src', `/api/artifacts/my-board/${file}`)
  })

  it('draws the canvas read-only, and a document that is not one offers the agent', () => {
    const { unmount } = render(wrap(<CanvasPanelView content={serializeCanvas(withShapes(2))} heightStyle={{ height: 400 }} />))
    expect(screen.getByTestId('canvas-panel-view')).toBeTruthy()
    expect(screen.getAllByTestId('canvas-shape')).toHaveLength(2)
    expect(screen.queryByTestId('canvas-dock')).toBeNull()
    unmount()
    render(wrap(<CanvasPanelView content="# notes" heightStyle={{ height: 400 }} />))
    expect(screen.getByText("This canvas can't be opened")).toBeTruthy()
    expect(screen.getByText('Ask the agent')).toBeTruthy()
  })

  it('anything without the canvas view renders a canvas as JSON, never as prose', () => {
    expect(fileTypeForKind('canvas')).toBe('json')
  })
})

describe('the canvas thumbnail', () => {
  it('draws one mark per shape, and says so when the canvas is empty', () => {
    const { container, unmount } = render(<CanvasThumb content={serializeCanvas(withShapes(3))} />)
    expect(container.querySelectorAll('[data-testid="canvas-thumb-shape"]')).toHaveLength(3)
    unmount()
    render(<CanvasThumb content={serializeCanvas(emptyCanvas())} />)
    expect(screen.getByText('Empty canvas')).toBeTruthy()
  })
  it('does not call a canvas of free lines alone empty', () => {
    render(<CanvasThumb content={serializeCanvas({ ...emptyCanvas(), connectors: [{ id: 'l', fromPt: { x: 0, y: 0 }, toPt: { x: 90, y: 40 } }] })} />)
    expect(screen.queryByText('Empty canvas')).toBeNull()
  })
  it('in a library card, shows the neutral tile while content is unread, and the label once an empty canvas is read', async () => {
    const { container, unmount } = render(<ContentThumb content="" kind="canvas" />)
    expect(screen.queryByText('Empty canvas')).toBeNull()
    expect(container.querySelector('.h-\\[64px\\].bg-bg-elevated')).toBeTruthy()
    unmount()
    render(<ContentThumb content={serializeCanvas(emptyCanvas())} kind="canvas" />)
    // The thumbnail's drawing code loads in its own chunk: settle that import.
    await act(async () => { await import('../components/canvas/CanvasThumb') })
    expect(screen.getByText('Empty canvas')).toBeTruthy()
  })
})
