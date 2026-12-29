/**
 * The Sketch pad as an image annotator. Opened from a staged image's Annotate
 * control, the pad starts with that image as a locked background the person
 * draws on (a circle, an arrow, a word) and attaches the result as ONE PNG.
 *
 * - The image is locked, so a stray drag can't move or delete it.
 * - The image opens zoomed to fit the pad, but a small one is never blown up
 *   past its own size (100 %), where it would look blurry.
 * - Attach stays held until something is drawn on top: an untouched copy of
 *   the image is not an annotation.
 * - Only the PNG is attached: a `.excalidraw` sidecar would carry the whole
 *   image again as a data URL.
 * - "Attach original too" (off by default) tells the host to keep the
 *   original next to the annotated copy instead of replacing it.
 * - An annotation never touches the free sketch the + menu pad keeps in
 *   localStorage, and offers no "New sketch" (it would wipe the image).
 * - Enter attaches, the same as the Attach button (honouring "Attach
 *   original too"), except while Attach is held or a text label is being
 *   typed, where Enter stays a newline. The free sketch pad keeps Enter.
 */
import { act, render, screen, waitFor, fireEvent } from '@testing-library/react'
import SketchDialog from './SketchDialog'
import { renderWithProviders } from '../test/helpers'
import { sseConnected, sseDisconnected } from '../store/dashboardSlice'

type Seeded = { elements?: Array<Record<string, unknown>>; files?: Record<string, Record<string, unknown>>; scrollToContent?: boolean } | null

const pad = vi.hoisted(() => ({
  seeded: null as Seeded,
  /** What the canvas holds; the background element is always first. */
  scene: [] as Array<Record<string, unknown>>,
  /** The UIOptions the dialog hands the canvas. */
  ui: null as { canvasActions?: Record<string, unknown> } | null,
  /** Live appState fields a test sets (a text being edited, a selection). */
  appState: {} as Record<string, unknown>,
  scrollToContent: vi.fn(),
  /** Tells the dialog the canvas changed, as Excalidraw's onChange does. */
  fireChange: (() => {}) as () => void,
  exportToBlob: vi.fn(async () => new Blob(['png-bytes'], { type: 'image/png' })),
  serializeAsJSON: vi.fn(() => '{}'),
}))

vi.mock('@excalidraw/excalidraw', async () => {
  const React = await import('react')
  const Pad = (props: {
    excalidrawAPI?: (api: unknown) => void
    onChange?: () => void
    renderTopRightUI?: () => React.ReactNode
    initialData?: (() => Seeded) | Seeded
    UIOptions?: { canvasActions?: Record<string, unknown> }
  }) => {
    pad.seeded = typeof props.initialData === 'function' ? props.initialData() : props.initialData ?? null
    pad.ui = props.UIOptions ?? null
    pad.fireChange = () => props.onChange?.()
    React.useEffect(() => {
      props.excalidrawAPI?.({
        getSceneElements: () => pad.scene,
        getAppState: () => ({ viewBackgroundColor: '#ffffff', ...pad.appState }),
        getFiles: () => pad.seeded?.files ?? {},
        resetScene: () => {},
        scrollToContent: pad.scrollToContent,
      })
      props.onChange?.()
      // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [])
    return React.createElement('div', { 'data-testid': 'annotate-pad' }, props.renderTopRightUI?.() ?? null)
  }
  return {
    Excalidraw: Pad,
    exportToBlob: pad.exportToBlob,
    serializeAsJSON: pad.serializeAsJSON,
    restore: (d: { elements?: unknown[] }) => ({ elements: d.elements ?? [], appState: {}, files: {} }),
    // The library's skeleton conversion, reduced to what this mode passes in.
    convertToExcalidrawElements: (skeletons: Array<Record<string, unknown>>) => skeletons.map(s => ({ ...s })),
  }
})
vi.mock('@excalidraw/excalidraw/index.css', () => ({}))
vi.mock('../lib/embedded', () => ({ isEmbeddedPane: vi.fn(() => true) }))

const IMAGE = { dataURL: 'data:image/png;base64,iVBORw0KGgo=', mimeType: 'image/png', width: 800, height: 600 }
// The locked image as the canvas holds it: the seeded skeleton, converted.
const BACKGROUND = { id: 'background', type: 'image', fileId: 'annotate-background', locked: true }
const BACKGROUND_ONLY = [BACKGROUND]
const WITH_A_CIRCLE = [BACKGROUND, { id: 'circle-1', type: 'ellipse' }]
const PAD_MOUNT = { timeout: 10_000 }

function open(onInsert = vi.fn(), onOpenChange = vi.fn()) {
  const view = renderWithProviders(
    <SketchDialog open onOpenChange={onOpenChange} onInsert={onInsert} background={IMAGE} />,
  )
  act(() => { view.store.dispatch(sseConnected()) })
  return { ...view, onInsert, onOpenChange }
}

describe('SketchDialog annotating an image', () => {
  beforeEach(() => {
    pad.seeded = null
    pad.scene = WITH_A_CIRCLE
    pad.ui = null
    pad.exportToBlob.mockClear()
    pad.serializeAsJSON.mockClear()
    pad.scrollToContent.mockClear()
    localStorage.removeItem('mc-sketch-scene')
  })
  // A test that stalls on an await under fake timers still hands the next
  // test real ones.
  afterEach(() => { vi.useRealTimers() })

  it('starts from the image as one locked element the size of the image, framed in view', async () => {
    open()
    await screen.findByTestId('annotate-pad', {}, PAD_MOUNT)
    const elements = pad.seeded?.elements ?? []
    expect(elements).toHaveLength(1)
    const [bg] = elements
    expect(bg).toMatchObject({ type: 'image', locked: true, x: 0, y: 0, width: 800, height: 600 })
    const file = pad.seeded?.files?.[bg.fileId as string]
    expect(file).toMatchObject({ dataURL: IMAGE.dataURL, mimeType: 'image/png' })
    expect(pad.seeded?.scrollToContent).toBe(true)
  })

  it('is titled as an annotation, not a sketch', async () => {
    open()
    await screen.findByTestId('annotate-pad', {}, PAD_MOUNT)
    expect(screen.getByRole('heading', { name: 'Annotate image' })).toBeInTheDocument()
  })

  it('holds Attach until something is drawn on the image', async () => {
    pad.scene = BACKGROUND_ONLY
    open()
    await screen.findByTestId('annotate-pad', {}, PAD_MOUNT)
    expect(screen.getByRole('button', { name: 'Attach to message' })).toBeDisabled()
    expect(screen.getByText('Draw something first')).toBeInTheDocument()
  })

  it('attaches one annotated PNG with no padding and no .excalidraw sidecar, and replaces the original by default', async () => {
    const { onInsert, onOpenChange } = open()
    await screen.findByTestId('annotate-pad', {}, PAD_MOUNT)
    const attach = screen.getByRole('button', { name: 'Attach to message' })
    await waitFor(() => expect(attach).not.toBeDisabled())
    expect(screen.getByRole('checkbox', { name: 'Attach original too' })).not.toBeChecked()

    fireEvent.click(attach)

    await waitFor(() => expect(onInsert).toHaveBeenCalledTimes(1))
    const [files, opts] = onInsert.mock.calls[0] as [File[], { keepOriginal: boolean }]
    expect(files).toHaveLength(1)
    expect(files[0].name).toMatch(/^annotated-.+\.png$/)
    expect(files[0].type).toBe('image/png')
    expect(opts).toEqual({ keepOriginal: false })
    expect(pad.exportToBlob).toHaveBeenCalledWith(expect.objectContaining({ mimeType: 'image/png', exportPadding: 0 }))
    expect(pad.serializeAsJSON).not.toHaveBeenCalled()
    expect(onOpenChange).toHaveBeenCalledWith(false)
  })

  it('asks the host to keep the original too when "Attach original too" is ticked', async () => {
    const { onInsert } = open()
    await screen.findByTestId('annotate-pad', {}, PAD_MOUNT)
    const attach = screen.getByRole('button', { name: 'Attach to message' })
    await waitFor(() => expect(attach).not.toBeDisabled())
    fireEvent.click(screen.getByRole('checkbox', { name: 'Attach original too' }))
    fireEvent.click(attach)
    await waitFor(() => expect(onInsert).toHaveBeenCalledTimes(1))
    expect(onInsert.mock.calls[0][1]).toEqual({ keepOriginal: true })
  })

  it('leaves the + menu pad\'s stored free sketch untouched', async () => {
    vi.useFakeTimers()
    try {
      const freeSketch = '{"type":"excalidraw","elements":[{"id":"free"}]}'
      localStorage.setItem('mc-sketch-scene', freeSketch)
      open()
      await act(async () => { await vi.advanceTimersByTimeAsync(0) })
      expect(screen.queryByTestId('annotate-pad')).not.toBeNull()
      // Past the pad's 500ms debounced write.
      await act(async () => { await vi.advanceTimersByTimeAsync(600) })
      expect(localStorage.getItem('mc-sketch-scene')).toBe(freeSketch)
      expect(pad.serializeAsJSON).not.toHaveBeenCalled()
    } finally {
      vi.useRealTimers()
      localStorage.removeItem('mc-sketch-scene')
    }
  })

  it('offers no "New sketch", which would wipe the image', async () => {
    open()
    await screen.findByTestId('annotate-pad', {}, PAD_MOUNT)
    expect(screen.queryByRole('button', { name: 'New sketch' })).toBeNull()
  })

  it('holds Attach while the pane is offline, so the annotation stays open and unattached', async () => {
    const { store, onInsert } = open()
    await screen.findByTestId('annotate-pad', {}, PAD_MOUNT)
    const attach = screen.getByRole('button', { name: 'Attach to message' })
    await waitFor(() => expect(attach).not.toBeDisabled())
    act(() => { store.dispatch(sseDisconnected()) })
    expect(attach).toBeDisabled()
    fireEvent.click(attach)
    expect(onInsert).not.toHaveBeenCalled()
  })
})

describe('SketchDialog keeping the image in the annotation', () => {
  beforeEach(() => {
    pad.seeded = null
    pad.ui = null
    pad.scene = WITH_A_CIRCLE
    pad.exportToBlob.mockClear()
    pad.scrollToContent.mockClear()
  })

  it('zooms the image to fit the pad once it is on the canvas, not just centres it', async () => {
    open()
    await screen.findByTestId('annotate-pad', {}, PAD_MOUNT)
    await waitFor(() => expect(pad.scrollToContent).toHaveBeenCalledTimes(1))
    const [target, opts] = pad.scrollToContent.mock.calls[0] as [Array<{ id: string }>, Record<string, unknown>]
    expect(target.map(e => e.id)).toEqual(['background'])
    expect(opts).toMatchObject({ fitToViewport: true, animate: false })
  })

  it('shows a small image at its own size: the fit zooms out to the pad, never in past 100 %', async () => {
    open()
    await screen.findByTestId('annotate-pad', {}, PAD_MOUNT)
    await waitFor(() => expect(pad.scrollToContent).toHaveBeenCalledTimes(1))
    const [, opts] = pad.scrollToContent.mock.calls[0] as [unknown, Record<string, unknown>]
    expect(opts).toMatchObject({ fitToViewport: true, maxZoom: 1 })
  })

  it('offers no "Reset the canvas", which would delete the image with the strokes', async () => {
    open()
    await screen.findByTestId('annotate-pad', {}, PAD_MOUNT)
    expect(pad.ui?.canvasActions?.clearCanvas).toBe(false)
  })

  it('holds Attach and says why when the image is no longer on the canvas', async () => {
    const { onInsert } = open()
    await screen.findByTestId('annotate-pad', {}, PAD_MOUNT)
    const attach = screen.getByRole('button', { name: 'Attach to message' })
    await waitFor(() => expect(attach).not.toBeDisabled())
    // "Unlock all" in the canvas menu, then a delete: only strokes are left.
    pad.scene = [{ id: 'circle-1', type: 'ellipse' }, { id: 'arrow-1', type: 'arrow' }]
    act(() => { pad.fireChange() })
    expect(attach).toBeDisabled()
    expect(screen.getByText(/The image is no longer on the canvas/)).toBeInTheDocument()
    fireEvent.click(attach)
    expect(onInsert).not.toHaveBeenCalled()
  })

  it('closes on Escape from an idle canvas, attaching nothing', async () => {
    const { onInsert, onOpenChange } = open()
    await screen.findByTestId('annotate-pad', {}, PAD_MOUNT)
    fireEvent.keyDown(screen.getByTestId('sketch-dialog'), { key: 'Escape' })
    expect(onOpenChange).toHaveBeenCalledWith(false)
    expect(onInsert).not.toHaveBeenCalled()
  })
})

describe('SketchDialog while the image to annotate is still being read', () => {
  it('opens on a busy status, titled as an annotation, with no pad and Attach held', async () => {
    pad.seeded = null
    render(<SketchDialog open onOpenChange={() => {}} onInsert={() => {}} background={null} backgroundLoading />)
    const status = await screen.findByRole('status')
    expect(status).toHaveAttribute('aria-busy', 'true')
    expect(status).toHaveTextContent('Opening the image…')
    expect(screen.getByRole('heading', { name: 'Annotate image' })).toBeInTheDocument()
    expect(screen.queryByTestId('annotate-pad')).toBeNull()
    expect(screen.getByRole('button', { name: 'Attach to message' })).toBeDisabled()
  })
})

describe('SketchDialog when the image to annotate could not be read', () => {
  it('says so in place of the pad, attaches nothing and hands off to the agent', async () => {
    const onInsert = vi.fn()
    const onOpenChange = vi.fn()
    pad.seeded = null
    render(<SketchDialog open onOpenChange={onOpenChange} onInsert={onInsert} backgroundFailed />)
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent("Couldn't open this image")
    expect(screen.queryByTestId('annotate-pad')).toBeNull()
    expect(screen.getByRole('button', { name: 'Attach to message' })).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: /ask the agent/i }))
    expect(onOpenChange).toHaveBeenCalledWith(false)
    expect(onInsert).not.toHaveBeenCalled()
  })
})

describe('SketchDialog without an image', () => {
  it('still renders the free sketch pad with its own title and New sketch', async () => {
    pad.scene = [{ id: 'rect-1' }]
    render(<SketchDialog open onOpenChange={() => {}} onInsert={() => {}} />)
    await screen.findByTestId('annotate-pad', {}, PAD_MOUNT)
    expect(screen.getByRole('heading', { name: 'Sketch pad' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'New sketch' })).toBeInTheDocument()
    expect(screen.queryByRole('checkbox', { name: 'Attach original too' })).toBeNull()
  })
})

/**
 * Enter attaches the annotation: a person who has drawn their arrow can send
 * it on without reaching for the mouse. It does exactly what the Attach button
 * does, so it does nothing while Attach is held (nothing drawn yet, or the
 * image deleted), and a text label being typed keeps Enter as its newline.
 * Excalidraw's own plain Enter on a selected shape (start a text label in it)
 * gives way in annotation mode; Cmd/Ctrl+Enter (its line editor) is left alone.
 * The free sketch pad keeps Excalidraw's Enter as it was.
 */
describe('SketchDialog attaching the annotation with Enter', () => {
  beforeEach(() => {
    pad.seeded = null
    pad.ui = null
    pad.scene = WITH_A_CIRCLE
    pad.appState = {}
    pad.exportToBlob.mockClear()
    pad.serializeAsJSON.mockClear()
  })
  afterEach(() => { pad.appState = {} })

  async function ready(onInsert = vi.fn()) {
    const view = open(onInsert)
    await screen.findByTestId('annotate-pad', {}, PAD_MOUNT)
    await waitFor(() => expect(screen.getByRole('button', { name: 'Attach to message' })).not.toBeDisabled())
    return view
  }
  const enter = (init: Record<string, unknown> = {}) =>
    fireEvent.keyDown(screen.getByTestId('annotate-pad'), { key: 'Enter', ...init })

  it('attaches on Enter exactly as the Attach button does, replacing the original by default', async () => {
    const { onInsert, onOpenChange } = await ready()
    enter()
    await waitFor(() => expect(onInsert).toHaveBeenCalledTimes(1))
    const [files, opts] = onInsert.mock.calls[0] as [File[], { keepOriginal: boolean }]
    expect(files).toHaveLength(1)
    expect(files[0].name).toMatch(/^annotated-.+\.png$/)
    expect(opts).toEqual({ keepOriginal: false })
    expect(onOpenChange).toHaveBeenCalledWith(false)
  })

  it('keeps the original too on Enter when "Attach original too" is ticked, also with the checkbox focused', async () => {
    const { onInsert } = await ready()
    const box = screen.getByRole('checkbox', { name: 'Attach original too' })
    fireEvent.click(box)
    fireEvent.keyDown(box, { key: 'Enter' })
    await waitFor(() => expect(onInsert).toHaveBeenCalledTimes(1))
    expect(onInsert.mock.calls[0][1]).toEqual({ keepOriginal: true })
  })

  it('takes Enter from a selected shape, so the canvas does not also start a text label in it', async () => {
    pad.appState = { selectedElementIds: { 'arrow-1': true } }
    pad.scene = [BACKGROUND, { id: 'arrow-1', type: 'arrow' }]
    const { onInsert } = await ready()
    expect(enter()).toBe(false)
    await waitFor(() => expect(onInsert).toHaveBeenCalledTimes(1))
  })

  it('does nothing on Enter before anything is drawn', async () => {
    pad.scene = BACKGROUND_ONLY
    const onInsert = vi.fn()
    open(onInsert)
    await screen.findByTestId('annotate-pad', {}, PAD_MOUNT)
    expect(enter()).toBe(true)
    await act(async () => {})
    expect(pad.exportToBlob).not.toHaveBeenCalled()
    expect(onInsert).not.toHaveBeenCalled()
  })

  it('does nothing on Enter once the image is gone from the canvas', async () => {
    const { onInsert } = await ready()
    pad.scene = [{ id: 'circle-1', type: 'ellipse' }]
    act(() => { pad.fireChange() })
    expect(enter()).toBe(true)
    await act(async () => {})
    expect(pad.exportToBlob).not.toHaveBeenCalled()
    expect(onInsert).not.toHaveBeenCalled()
  })

  it('leaves Enter to a text label being typed, where it is a newline', async () => {
    const { onInsert } = await ready()
    pad.appState = { editingTextElement: { id: 'text-1', type: 'text' } }
    expect(enter()).toBe(true)
    await act(async () => {})
    expect(pad.exportToBlob).not.toHaveBeenCalled()
    expect(onInsert).not.toHaveBeenCalled()
  })

  it('leaves a modified Enter (Cmd/Ctrl, Shift, Alt) and an IME composition to the canvas', async () => {
    const { onInsert } = await ready()
    for (const init of [{ metaKey: true }, { ctrlKey: true }, { shiftKey: true }, { altKey: true }, { isComposing: true }]) {
      expect(enter(init)).toBe(true)
    }
    await act(async () => {})
    expect(pad.exportToBlob).not.toHaveBeenCalled()
    expect(onInsert).not.toHaveBeenCalled()
  })

  it('leaves Enter on a focused button to that button, so Attach is never pressed twice', async () => {
    const { onInsert } = await ready()
    fireEvent.keyDown(screen.getByRole('button', { name: 'Attach to message' }), { key: 'Enter' })
    await act(async () => {})
    expect(pad.exportToBlob).not.toHaveBeenCalled()
    expect(onInsert).not.toHaveBeenCalled()
  })

  it('keeps Enter as it was on the free sketch pad', async () => {
    pad.scene = [{ id: 'rect-1' }]
    const onInsert = vi.fn()
    render(<SketchDialog open onOpenChange={() => {}} onInsert={onInsert} />)
    await screen.findByTestId('annotate-pad', {}, PAD_MOUNT)
    expect(enter()).toBe(true)
    await act(async () => {})
    expect(pad.exportToBlob).not.toHaveBeenCalled()
    expect(onInsert).not.toHaveBeenCalled()
  })
})
