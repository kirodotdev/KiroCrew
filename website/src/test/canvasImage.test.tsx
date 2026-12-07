/** Image shapes: the `file` node format, proportional resize and the missing-file placeholder. */
import { describe, expect, it } from 'vitest'
import { act, createEvent, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { useState } from 'react'
import CanvasEditor from '../components/canvas/CanvasEditor'
import { checkImage, fitImage, lockAspect, MAX_IMAGE_BYTES, storedImageSrc } from '../components/canvas/canvasImages'
import type { UploadImage } from '../components/canvas/useCanvasImages'
import { emptyCanvas, parseCanvas, serializeCanvas, type Canvas, type Shape } from '../components/canvas/canvasModel'

const image = (over: Partial<Shape> = {}): Shape => ({
  id: 'img1', kind: 'image', x: 10, y: 20, w: 400, h: 200, text: '', color: 'white', file: 'board.assets/shot.png', ...over,
})

const reread = (c: Canvas): Canvas => {
  const p = parseCanvas(serializeCanvas(c))
  if (!p.ok) throw new Error('unreadable')
  return p.canvas
}

describe('image file nodes', () => {
  it('writes an image as a JSON Canvas file node', () => {
    const doc = JSON.parse(serializeCanvas({ ...emptyCanvas(), shapes: [image({ alt: 'Login screen' })] }))
    expect(doc.nodes[0]).toEqual({
      id: 'img1', type: 'file', x: 10, y: 20, width: 400, height: 200, file: 'board.assets/shot.png', shape: 'image', alt: 'Login screen',
    })
  })

  it('round-trips an image with its alt text, size and lock', () => {
    const back = reread({ ...emptyCanvas(), shapes: [image({ alt: 'Login', locked: true })] })
    expect(back.shapes[0]).toMatchObject({ kind: 'image', file: 'board.assets/shot.png', alt: 'Login', w: 400, h: 200, locked: true })
  })

  it('reads a plain file node that names an image, and leaves other file nodes alone', () => {
    const raw = JSON.stringify({
      nodes: [
        { id: 'a', type: 'file', file: 'pics/a.JPG', x: 0, y: 0, width: 100, height: 50 },
        { id: 'b', type: 'file', file: 'notes/b.md', x: 0, y: 0, width: 100, height: 50, subpath: '#top' },
      ],
      edges: [],
    })
    const parsed = parseCanvas(raw)
    if (!parsed.ok) throw new Error('unreadable')
    expect(parsed.canvas.shapes.map(s => [s.id, s.kind])).toEqual([['a', 'image']])
    const out = JSON.parse(serializeCanvas(parsed.canvas))
    expect(out.nodes).toEqual(JSON.parse(raw).nodes)
  })

  it('keeps a connector attached to an image', () => {
    const rect: Shape = { id: 'r1', kind: 'rect', x: 600, y: 0, w: 220, h: 130, text: 'Note', color: 'sky' }
    const back = reread({ ...emptyCanvas(), shapes: [image(), rect], connectors: [{ id: 'c1', from: 'img1', to: 'r1' }] })
    expect(back.connectors).toEqual([expect.objectContaining({ from: 'img1', to: 'r1' })])
  })

  it('does not turn a text node into an image', () => {
    const parsed = parseCanvas(JSON.stringify({ nodes: [{ id: 't', type: 'text', text: 'x', shape: 'image', x: 0, y: 0, width: 50, height: 50 }], edges: [] }))
    if (!parsed.ok) throw new Error('unreadable')
    expect(parsed.canvas.shapes[0].kind).toBe('rect')
  })
})

describe('image minimum dimensions', () => {
  it.each([[400, 10000], [10000, 400]])('fits %s x %s with one scale for both dimensions', (w, h) => {
    const size = fitImage(w, h)
    expect(Math.min(size.w, size.h)).toBeGreaterThanOrEqual(24)
    expect(Math.abs(size.w / size.h / (w / h) - 1)).toBeLessThan(0.01)
    expect(fitImage(240, 120)).toEqual({ w: 240, h: 120 })
    expect(fitImage(1920, 1080)).toEqual({ w: 480, h: 270 })
  })

  it('reads a narrow image with its stored ratio and a minimum side of 24', () => {
    const parsed = parseCanvas(JSON.stringify({ nodes: [
      { id: 'narrow', type: 'file', file: 'assets/shot.png', x: 0, y: 0, width: 14, height: 360 },
    ], edges: [] }))
    if (!parsed.ok) throw new Error('unreadable')
    const { w, h } = parsed.canvas.shapes[0]
    expect(Math.min(w, h)).toBe(24)
    expect(w / h).toBeCloseTo(14 / 360, 8)
  })
})

describe('lockAspect', () => {
  const box = { w: 400, h: 200 }
  it('scales a corner by the side that grew more', () => {
    expect(lockAspect(box, 800, 220, true, true)).toEqual({ w: 800, h: 400 })
    expect(lockAspect(box, 420, 600, true, true)).toEqual({ w: 1200, h: 600 })
  })
  it('drives the other side from an edge', () => {
    expect(lockAspect(box, 200, 200, true, false)).toEqual({ w: 200, h: 100 })
    expect(lockAspect(box, 400, 100, false, true)).toEqual({ w: 200, h: 100 })
  })
  it('keeps both sides at 24 or more, with the ratio, so a reload does not change the box', () => {
    const small = lockAspect(box, 24, 200, true, false)
    expect(small).toEqual({ w: 48, h: 24 })
    expect(lockAspect(box, 4, 2, true, true)).toEqual({ w: 48, h: 24 })
    const saved = reread({ ...emptyCanvas(), shapes: [image({ w: small.w, h: small.h })] }).shapes[0]
    expect({ w: saved.w, h: saved.h }).toEqual(small)
  })
})

describe('storedImageSrc', () => {
  const name = `${'a'.repeat(64)}.png`
  it('addresses a stored picture of the canvas and nothing else', () => {
    expect(storedImageSrc('my board', `assets/${name}`)).toBe(`/api/artifacts/my%20board/assets/${name}`)
    expect(storedImageSrc('board', 'board.assets/shot.png')).toBeUndefined()
  })
})

describe('image rendering', () => {
  it('shows the picture when the canvas can serve it', () => {
    render(<CanvasEditor canvas={{ ...emptyCanvas(), shapes: [image({ alt: 'Login' })] }} onChange={() => {}} readOnly imageSrc={f => `/assets/${f}`} />)
    expect(screen.getByAltText('Login')).toHaveAttribute('src', '/assets/board.assets/shot.png')
  })

  it('shows a load error with the failed address and an agent hand-off', () => {
    render(<CanvasEditor canvas={{ ...emptyCanvas(), shapes: [image({ alt: 'Login' })] }} onChange={() => {}} readOnly imageSrc={f => `/assets/${f}`} />)
    fireEvent.error(screen.getByAltText('Login'))
    const notice = screen.getByTestId('canvas-image-load-error')
    expect(notice).toHaveAttribute('role', 'alert')
    expect(notice).toHaveTextContent("Couldn't load this image")
    expect(notice).toHaveTextContent('/assets/board.assets/shot.png')
    expect(within(notice).getByRole('button', { name: /Ask the agent/ })).toBeInTheDocument()
    expect(screen.queryByTestId('canvas-image-missing')).toBeNull()
  })

  it('retries a failed picture when its address changes', () => {
    const canvas = { ...emptyCanvas(), shapes: [image({ alt: 'Login' })] }
    const { rerender } = render(<CanvasEditor canvas={canvas} onChange={() => {}} readOnly imageSrc={() => '/assets/old.png'} />)
    fireEvent.error(screen.getByAltText('Login'))
    expect(screen.getByTestId('canvas-image-load-error')).toBeInTheDocument()
    rerender(<CanvasEditor canvas={canvas} onChange={() => {}} readOnly imageSrc={() => '/assets/new.png'} />)
    expect(screen.getByAltText('Login')).toHaveAttribute('src', '/assets/new.png')
    expect(screen.getByAltText('Login')).toHaveStyle({ objectFit: 'fill' })
    expect(screen.queryByTestId('canvas-image-load-error')).toBeNull()
    fireEvent.error(screen.getByAltText('Login'))
    rerender(<CanvasEditor canvas={canvas} onChange={() => {}} readOnly />)
    expect(screen.getByTestId('canvas-image-missing')).toBeInTheDocument()
    expect(screen.queryByTestId('canvas-image-load-error')).toBeNull()
  })

  it.each([false, true])('does not start a board gesture from the hand-off (readOnly=%s)', readOnly => {
    const onChange = vi.fn()
    render(<CanvasEditor canvas={{ ...emptyCanvas(), shapes: [image({ alt: 'Login' })] }} onChange={onChange} readOnly={readOnly} imageSrc={() => '/assets/shot.png'} />)
    fireEvent.error(screen.getByAltText('Login'))
    const button = within(screen.getByTestId('canvas-image-load-error')).getByRole('button', { name: /Ask the agent/ })
    const editor = screen.getByTestId('canvas-editor')
    const world = screen.getByTestId('canvas-shape').parentElement!
    const transform = world.style.transform
    fireEvent.pointerDown(button, { clientX: 140, clientY: 130, button: 0 })
    fireEvent.pointerMove(editor, { clientX: 180, clientY: 170 })
    fireEvent.pointerUp(editor, { clientX: 180, clientY: 170 })
    expect(onChange).not.toHaveBeenCalled()
    expect(world.style.transform).toBe(transform)
    expect(screen.queryByTestId('canvas-image-toolbar')).toBeNull()
  })

  it('still selects and drags a failed picture by its box', () => {
    const onChange = vi.fn()
    function Board() {
      const [canvas, setCanvas] = useState({ ...emptyCanvas(), shapes: [image({ alt: 'Login' })] })
      return <CanvasEditor canvas={canvas} onChange={next => { setCanvas(next); onChange(next) }} imageSrc={() => '/assets/shot.png'} />
    }
    render(<Board />)
    fireEvent.error(screen.getByAltText('Login'))
    const editor = screen.getByTestId('canvas-editor')
    fireEvent.pointerDown(screen.getByTestId('canvas-shape'), { clientX: 140, clientY: 130, button: 0 })
    fireEvent.pointerMove(editor, { clientX: 180, clientY: 170, ctrlKey: true })
    fireEvent.pointerUp(editor, { clientX: 180, clientY: 170 })
    expect(screen.getByTestId('canvas-image-toolbar')).toBeInTheDocument()
    expect(onChange).toHaveBeenCalled()
    expect(onChange.mock.lastCall![0].shapes[0]).toMatchObject({ x: 50, y: 60 })
  })

  it('shows a placeholder with the file name when there is no address', () => {
    render(<CanvasEditor canvas={{ ...emptyCanvas(), shapes: [image()] }} onChange={() => {}} readOnly />)
    const missing = screen.getByTestId('canvas-image-missing')
    expect(missing).toHaveTextContent('shot.png')
    expect(missing).toHaveTextContent("Can't find this image")
    expect(missing).toHaveClass('border-dashed')
    expect(screen.queryByTestId('canvas-image-load-error')).toBeNull()
  })
})

describe('image helpers', () => {
  it('takes PNG, JPEG, WebP and GIF up to the limit and nothing else', () => {
    expect(checkImage({ type: 'image/png', size: 10 })).toBeNull()
    expect(checkImage({ type: 'image/gif', size: MAX_IMAGE_BYTES })).toBeNull()
    expect(checkImage({ type: 'image/png', size: MAX_IMAGE_BYTES + 1 })).toBe('size')
    expect(checkImage({ type: 'image/svg+xml', size: 10 })).toBe('type')
    expect(checkImage({ type: '', size: 10 })).toBe('type')
  })

  it('fits a picture into the board without enlarging it', () => {
    expect(fitImage(240, 120)).toEqual({ w: 240, h: 120 })
    expect(fitImage(1920, 1080)).toEqual({ w: 480, h: 270 })
    expect(fitImage(400, 1600)).toEqual({ w: 90, h: 360 })
  })
})

const stored = { file: `assets/${'a'.repeat(64)}.png`, width: 960, height: 480 }
const png = (name = 'a.png', type = 'image/png', size = 8) => {
  const f = new File(['x'], name, { type })
  Object.defineProperty(f, 'size', { value: size })
  return f
}

function Harness({ upload, onBoard }: { upload: UploadImage; onBoard?: (c: Canvas) => void }) {
  const [board, setBoard] = useState<Canvas>(emptyCanvas())
  return (
    <CanvasEditor canvas={board} uploadImage={upload}
      onChange={c => { setBoard(c); onBoard?.(c) }} imageSrc={f => `/x/${f}`} />
  )
}

describe('adding images', () => {
  it('adds an uploaded picture from the dock button, fitted to the board and selected', async () => {
    const upload = vi.fn<UploadImage>().mockResolvedValue(stored)
    let board = emptyCanvas()
    render(<Harness upload={upload} onBoard={c => { board = c }} />)
    fireEvent.change(screen.getByTestId('canvas-image-input'), { target: { files: [png()] } })
    await waitFor(() => expect(board.shapes).toHaveLength(1))
    expect(upload).toHaveBeenCalledTimes(1)
    expect(board.shapes[0]).toMatchObject({ kind: 'image', file: stored.file, w: 480, h: 240 })
    expect(screen.getByTestId('canvas-image-toolbar')).toBeInTheDocument()
  })

  const addJpeg = async (decode: () => Promise<{ width: number; height: number; close: () => void }>) => {
    vi.stubGlobal('createImageBitmap', vi.fn(decode))
    try {
      const upload = vi.fn<UploadImage>().mockResolvedValue(stored)
      let board = emptyCanvas()
      render(<Harness upload={upload} onBoard={c => { board = c }} />)
      fireEvent.change(screen.getByTestId('canvas-image-input'), { target: { files: [png('a.jpg', 'image/jpeg')] } })
      await waitFor(() => expect(board.shapes).toHaveLength(1))
      return board.shapes[0]
    } finally {
      vi.unstubAllGlobals()
    }
  }

  it('sizes the box from the picture the browser draws, so an EXIF-rotated photo keeps its aspect', async () => {
    // The server reads the stored landscape frame (960x480); the browser draws it rotated to portrait.
    const shape = await addJpeg(async () => ({ width: 480, height: 960, close: () => {} }))
    expect(shape).toMatchObject({ kind: 'image', w: 180, h: 360 })
  })

  it('falls back to the server size when the browser cannot decode the picture', async () => {
    const shape = await addJpeg(() => Promise.reject(new Error('cannot decode')))
    expect(shape).toMatchObject({ w: 480, h: 240 })
  })

  it('adds a dropped picture where it fell and ignores other files', async () => {
    const upload = vi.fn<UploadImage>().mockResolvedValue(stored)
    let board = emptyCanvas()
    render(<Harness upload={upload} onBoard={c => { board = c }} />)
    const editor = screen.getByTestId('canvas-editor')
    // jsdom has no DragEvent, so the pointer position is set on the event itself.
    const drop = createEvent.drop(editor, { dataTransfer: { files: [png(), png('n.txt', 'text/plain')], types: ['Files'] } })
    Object.defineProperties(drop, { clientX: { value: 200 }, clientY: { value: 150 } })
    await act(async () => { fireEvent(editor, drop) })
    await waitFor(() => expect(board.shapes).toHaveLength(1))
    expect(upload).toHaveBeenCalledTimes(1)
  })

  it('adds a pasted picture, and a paste of anything else is still the board\'s own', async () => {
    const upload = vi.fn<UploadImage>().mockResolvedValue(stored)
    let board = emptyCanvas()
    render(<Harness upload={upload} onBoard={c => { board = c }} />)
    const editor = screen.getByTestId('canvas-editor')
    await act(async () => { fireEvent.paste(editor, { clipboardData: { files: [png()], types: ['Files'] } }) })
    await waitFor(() => expect(board.shapes).toHaveLength(1))
    await act(async () => { fireEvent.paste(editor, { clipboardData: { files: [], types: ['text/plain'] } }) })
    expect(upload).toHaveBeenCalledTimes(1)
  })

  it('refuses a file that is too large or not a picture, and says why', async () => {
    const upload = vi.fn<UploadImage>().mockResolvedValue(stored)
    render(<Harness upload={upload} />)
    const input = screen.getByTestId('canvas-image-input')
    fireEvent.change(input, { target: { files: [png('big.png', 'image/png', MAX_IMAGE_BYTES + 1)] } })
    expect(await screen.findByTestId('canvas-image-note')).toHaveTextContent('too large')
    fireEvent.change(input, { target: { files: [png('v.svg', 'image/svg+xml')] } })
    await waitFor(() => expect(screen.getByTestId('canvas-image-note')).toHaveTextContent('PNG, JPEG, WebP and GIF'))
    expect(upload).not.toHaveBeenCalled()
  })

  it('leaves the board alone when the upload fails, and shows the server\'s reason with a hand-off', async () => {
    const upload = vi.fn<UploadImage>().mockRejectedValue(new Error('canvas is linked to a file'))
    const onBoard = vi.fn<(c: Canvas) => void>()
    render(<Harness upload={upload} onBoard={onBoard} />)
    fireEvent.change(screen.getByTestId('canvas-image-input'), { target: { files: [png()] } })
    const notice = await screen.findByTestId('canvas-image-error')
    expect(notice).toHaveAttribute('role', 'alert')
    expect(notice).toHaveTextContent("Couldn't add that image")
    expect(notice).toHaveTextContent('canvas is linked to a file')
    expect(within(notice).getByRole('button', { name: /Ask the agent/ })).toBeInTheDocument()
    expect(screen.queryByTestId('canvas-image-note')).toBeNull()
    expect(onBoard).not.toHaveBeenCalled()
    fireEvent.click(within(notice).getByRole('button', { name: /Dismiss/ }))
    expect(screen.queryByTestId('canvas-image-error')).toBeNull()
  })

  it('keeps a picture selected, with its toolbar, when Enter is pressed on it', async () => {
    const upload = vi.fn<UploadImage>().mockResolvedValue(stored)
    render(<Harness upload={upload} />)
    fireEvent.change(screen.getByTestId('canvas-image-input'), { target: { files: [png()] } })
    await screen.findByTestId('canvas-image-toolbar')
    act(() => { fireEvent.keyDown(screen.getByTestId('canvas-editor'), { key: 'Enter', code: 'Enter' }) })
    // The toolbar only shows while nothing is being edited.
    expect(screen.getByTestId('canvas-image-toolbar')).toBeInTheDocument()
  })

  it('offers no way to add a picture where the canvas cannot store one', () => {
    render(<CanvasEditor canvas={emptyCanvas()} onChange={() => {}} />)
    expect(screen.queryByTestId('canvas-add-image')).toBeNull()
  })

  it('edits the alt text of a selected picture', async () => {
    const upload = vi.fn<UploadImage>().mockResolvedValue(stored)
    let board = emptyCanvas()
    render(<Harness upload={upload} onBoard={c => { board = c }} />)
    fireEvent.change(screen.getByTestId('canvas-image-input'), { target: { files: [png()] } })
    const alt = await screen.findByTestId('canvas-image-alt')
    fireEvent.change(alt, { target: { value: 'Login screen' } })
    expect(board.shapes[0].alt).toBe('Login screen')
  })

  it('records typing an alt text as one undo step, keeping earlier steps', async () => {
    const upload = vi.fn<UploadImage>().mockResolvedValue(stored)
    let board = emptyCanvas()
    render(<Harness upload={upload} onBoard={c => { board = c }} />)
    fireEvent.change(screen.getByTestId('canvas-image-input'), { target: { files: [png()] } })
    const alt = await screen.findByTestId('canvas-image-alt')
    for (const value of ['L', 'Lo', 'Log', 'Logi', 'Login']) fireEvent.change(alt, { target: { value } })
    expect(board.shapes[0].alt).toBe('Login')
    const undo = () => act(() => { fireEvent.keyDown(screen.getByTestId('canvas-editor'), { key: 'z', metaKey: true }) })
    undo()
    expect(board.shapes).toHaveLength(1)
    expect(board.shapes[0].alt).toBeUndefined()
    // The step before the alt text, adding the picture, is still there to undo.
    undo()
    expect(board.shapes).toHaveLength(0)
  })

  it('starts a new undo step for alt text typed after the field was left', async () => {
    const upload = vi.fn<UploadImage>().mockResolvedValue(stored)
    let board = emptyCanvas()
    render(<Harness upload={upload} onBoard={c => { board = c }} />)
    fireEvent.change(screen.getByTestId('canvas-image-input'), { target: { files: [png()] } })
    const alt = await screen.findByTestId('canvas-image-alt')
    fireEvent.change(alt, { target: { value: 'Login' } })
    fireEvent.blur(alt)
    fireEvent.change(alt, { target: { value: 'Login screen' } })
    act(() => { fireEvent.keyDown(screen.getByTestId('canvas-editor'), { key: 'z', metaKey: true }) })
    expect(board.shapes[0].alt).toBe('Login')
  })
})

describe('copying pictures between canvases', () => {
  const note = (id: string, x: number): Shape => ({ id, kind: 'sticky', x, y: 0, w: 200, h: 200, text: id, color: 'yellow' })
  const source: Canvas = {
    ...emptyCanvas(),
    shapes: [image({ file: stored.file }), note('n1', 600), note('n2', 900)],
    connectors: [{ id: 'c1', from: 'img1', to: 'n1' }, { id: 'c2', from: 'n1', to: 'n2' }],
  }
  // The view starts 120px right and 100px down, and jsdom's canvas box sits at 0,0.
  const at = (x: number, y: number) => ({ clientX: x + 120, clientY: y + 100, button: 0 })

  function copyAllFrom(id: string) {
    const { unmount } = render(<CanvasEditor canvas={source} onChange={() => {}} documentId={id} />)
    const editor = screen.getByTestId('canvas-editor')
    act(() => { fireEvent.keyDown(editor, { key: 'a', code: 'KeyA', metaKey: true }) })
    act(() => { fireEvent.contextMenu(editor, at(100, 100)) })
    fireEvent.click(screen.getByRole('menuitem', { name: /^Copy/ }))
    unmount()
  }

  function pasteInto(id: string): Canvas {
    let board = emptyCanvas()
    render(<CanvasEditor canvas={board} onChange={c => { board = c }} documentId={id} />)
    act(() => { fireEvent.contextMenu(screen.getByTestId('canvas-editor'), at(2000, 2000)) })
    fireEvent.click(screen.getByRole('menuitem', { name: /^Paste/ }))
    return board
  }

  function cutSource() {
    let board = source
    const mounted = render(<CanvasEditor canvas={board} onChange={c => { board = c }} documentId="a" />)
    const editor = screen.getByTestId('canvas-editor')
    fireEvent.keyDown(editor, { key: 'a', code: 'KeyA', metaKey: true })
    fireEvent.keyDown(editor, { key: 'x', code: 'KeyX', metaKey: true })
    fireEvent.cut(editor, { clipboardData: { setData: vi.fn() } })
    expect(board.shapes).toHaveLength(0)
    mounted.unmount()
  }

  function destination(upload: UploadImage) {
    let board = emptyCanvas()
    const changes = vi.fn()
    function Board() {
      const [current, setCurrent] = useState(board)
      return <CanvasEditor canvas={current} documentId="b" uploadImage={upload}
        onChange={c => { board = c; setCurrent(c); changes(c) }} />
    }
    const mounted = render(<Board />)
    const editor = screen.getByTestId('canvas-editor')
    return { ...mounted, editor, changes, board: () => board }
  }

  it('transfers a cut picture and notes together, keeping connectors and one undo step', async () => {
    const bytes = new Blob(['picture'], { type: 'image/png' })
    const fetchImage = vi.fn().mockResolvedValue(new Response(bytes))
    vi.stubGlobal('fetch', fetchImage)
    const targetFile = `assets/${'b'.repeat(64)}.png`
    let finishUpload!: (value: typeof stored) => void
    const upload = vi.fn<UploadImage>(() => new Promise(resolve => { finishUpload = resolve }))
    cutSource()
    const target = destination(upload)
    fireEvent.paste(target.editor, { clipboardData: { files: [], types: ['application/x-kirocrew-canvas'] } })
    await waitFor(() => expect(upload).toHaveBeenCalledTimes(1))
    expect(fetchImage).toHaveBeenCalledExactlyOnceWith(storedImageSrc('a', stored.file))
    expect(upload.mock.calls[0][0]).toBeInstanceOf(File)
    expect(upload.mock.calls[0][0].type).toBe('image/png')
    expect(await upload.mock.calls[0][0].text()).toBe('picture')
    expect(target.changes).not.toHaveBeenCalled()
    expect(screen.getByTestId('canvas-add-image')).toBeDisabled()
    await act(async () => { finishUpload({ ...stored, file: targetFile }) })
    expect(target.board().shapes.map(s => s.kind)).toEqual(['image', 'sticky', 'sticky'])
    expect(target.board().shapes[0]).toMatchObject({ file: targetFile, w: 400, h: 200 })
    const [picture, firstNote, secondNote] = target.board().shapes
    expect(target.board().connectors).toEqual([
      expect.objectContaining({ from: picture.id, to: firstNote.id }),
      expect.objectContaining({ from: firstNote.id, to: secondNote.id }),
    ])
    expect(target.changes).toHaveBeenCalledTimes(1)
    expect(screen.getByTestId('canvas-add-image')).not.toBeDisabled()
    fireEvent.keyDown(target.editor, { key: 'z', code: 'KeyZ', metaKey: true })
    expect(target.board().shapes).toHaveLength(0)
    expect(target.board().connectors).toHaveLength(0)
  })

  it.each(['fetch', 'upload'] as const)('keeps the cut clipboard recoverable after a failed %s', async failure => {
    const fetchImage = vi.fn().mockResolvedValue(failure === 'fetch'
      ? new Response(null, { status: 404, statusText: 'Not Found' })
      : new Response(new Blob(['picture'], { type: 'image/png' })))
    vi.stubGlobal('fetch', fetchImage)
    const upload = vi.fn<UploadImage>().mockRejectedValue(new Error('upload refused'))
    cutSource()
    const target = destination(upload)
    fireEvent.contextMenu(target.editor, at(2000, 2000))
    fireEvent.click(screen.getByRole('menuitem', { name: /^Paste/ }))
    expect(await screen.findByTestId('canvas-image-error')).toHaveTextContent("Couldn't add that image")
    expect(target.changes).not.toHaveBeenCalled()
    expect(target.board().shapes).toHaveLength(0)
    expect(screen.getByTestId('canvas-add-image')).not.toBeDisabled()
    if (failure === 'fetch') expect(upload).not.toHaveBeenCalled()
    target.unmount()
    const restored = pasteInto('a')
    expect(restored.shapes.map(s => s.kind)).toEqual(['image', 'sticky', 'sticky'])
    expect(restored.shapes[0].file).toBe(stored.file)
    expect(restored.connectors).toHaveLength(2)
    expect(fetchImage).toHaveBeenCalledTimes(1)
  })

  it('leaves pictures and their connectors out when the destination cannot store images', () => {
    copyAllFrom('a')
    const board = pasteInto('b')
    expect(board.shapes.map(s => s.text)).toEqual(['n1', 'n2'])
    expect(board.shapes.some(s => s.kind === 'image')).toBe(false)
    expect(board.connectors).toHaveLength(1)
  })

  it('keeps pictures in a paste into the canvas they came from', () => {
    copyAllFrom('a')
    const board = pasteInto('a')
    expect(board.shapes.map(s => s.kind)).toEqual(['image', 'sticky', 'sticky'])
    expect(board.shapes[0].file).toBe(stored.file)
    expect(board.connectors).toHaveLength(2)
  })
})

describe('board and system clipboards', () => {
  const marker = 'application/x-kirocrew-canvas'
  const note: Shape = { id: 'note', kind: 'sticky', x: 0, y: 0, w: 200, h: 200, text: 'Board note', color: 'yellow' }

  function setup(readOnly = false) {
    const upload = vi.fn<UploadImage>().mockResolvedValue(stored)
    let board: Canvas = { ...emptyCanvas(), shapes: [note] }
    function Board() {
      const [current, setCurrent] = useState(board)
      return <CanvasEditor canvas={current} onChange={c => { board = c; setCurrent(c) }} uploadImage={upload} readOnly={readOnly} />
    }
    render(<Board />)
    const editor = screen.getByTestId('canvas-editor')
    editor.focus()
    fireEvent.keyDown(editor, { key: 'a', code: 'KeyA', metaKey: true })
    return { editor, upload, board: () => board }
  }

  function clipboard() {
    const data = new Map<string, string>()
    const clip = {
      files: [png()], types: ['Files'],
      getData: vi.fn((type: string) => data.get(type) ?? ''),
      setData: vi.fn((type: string, value: string) => {
        data.set(type, value)
        if (!clip.types.includes(type)) clip.types.push(type)
      }),
    }
    return clip
  }

  it.each(['copy', 'cut'] as const)('%s replaces a screenshot with the board selection', async action => {
    const { editor, upload, board } = setup()
    const clip = clipboard()
    expect.soft(fireEvent.keyDown(editor, { key: action === 'copy' ? 'c' : 'x', code: action === 'copy' ? 'KeyC' : 'KeyX', metaKey: true })).toBe(true)
    expect.soft(fireEvent[action](editor, { clipboardData: clip })).toBe(false)
    expect.soft(clip.setData).toHaveBeenCalledWith(marker, '1')
    expect.soft(clip.setData).toHaveBeenCalledWith('text/plain', '')
    if (action === 'cut') expect(board().shapes).toHaveLength(0)
    fireEvent.keyDown(editor, { key: 'v', code: 'KeyV', metaKey: true })
    // Keep an image in the fake payload too: the board marker takes precedence.
    await act(async () => { fireEvent.paste(editor, { clipboardData: clip }) })
    expect(board().shapes.map(s => s.text)).toEqual(action === 'copy' ? ['Board note', 'Board note'] : ['Board note'])
    expect(upload).not.toHaveBeenCalled()
  })

  it('uploads an outside image copied after a board copy when its payload has no marker', async () => {
    const { editor, upload, board } = setup()
    fireEvent.keyDown(editor, { key: 'c', code: 'KeyC', ctrlKey: true })
    fireEvent.copy(editor, { clipboardData: clipboard() })
    const outside = clipboard()
    await act(async () => { fireEvent.paste(editor, { clipboardData: outside }) })
    expect(upload).toHaveBeenCalledExactlyOnceWith(outside.files[0])
    expect(board().shapes.map(s => s.kind)).toEqual(['sticky', 'image'])
  })

  it('leaves copy, cut and paste in a textarea native, even with a board copy pending', () => {
    const { editor, upload } = setup()
    fireEvent.keyDown(editor, { key: 'Enter', code: 'Enter' })
    fireEvent.keyDown(editor, { key: 'c', code: 'KeyC', metaKey: true })
    const textarea = editor.querySelector('textarea')!
    expect(textarea).not.toBeNull()
    const clip = clipboard()
    expect(fireEvent.copy(textarea, { clipboardData: clip })).toBe(true)
    expect(fireEvent.cut(textarea, { clipboardData: clip })).toBe(true)
    expect(fireEvent.paste(textarea, { clipboardData: clip })).toBe(true)
    expect(clip.setData).not.toHaveBeenCalled()
    expect(upload).not.toHaveBeenCalled()
  })

  it('leaves an empty selection copy native rather than writing a stale board marker', () => {
    const { editor } = setup()
    fireEvent.keyDown(editor, { key: 'Escape', code: 'Escape' })
    const clip = clipboard()
    expect(fireEvent.keyDown(editor, { key: 'c', code: 'KeyC', metaKey: true })).toBe(true)
    expect(fireEvent.copy(editor, { clipboardData: clip })).toBe(true)
    expect(clip.setData).not.toHaveBeenCalled()
  })

  it('context-menu Copy clears the old system picture before keyboard paste', async () => {
    const { editor, upload, board } = setup()
    const clip = clipboard()
    const writeText = vi.fn(async (text: string) => {
      clip.files = []
      clip.types = ['text/plain']
      clip.setData('text/plain', text)
    })
    const descriptor = Object.getOwnPropertyDescriptor(navigator, 'clipboard')
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText } })
    try {
      fireEvent.contextMenu(editor, { clientX: 220, clientY: 200, button: 2 })
      fireEvent.click(screen.getByRole('menuitem', { name: /^Copy/ }))
      await act(async () => { await Promise.resolve() })
      expect.soft(writeText).toHaveBeenCalledExactlyOnceWith('')
      fireEvent.keyDown(editor, { key: 'v', code: 'KeyV', metaKey: true })
      await act(async () => { fireEvent.paste(editor, { clipboardData: clip }) })
      expect(board().shapes.map(s => s.text)).toEqual(['Board note', 'Board note'])
      expect(upload).not.toHaveBeenCalled()
      await act(async () => { fireEvent.paste(editor, { clipboardData: clipboard() }) })
      expect(upload).toHaveBeenCalledTimes(1)
      expect(board().shapes.at(-1)?.kind).toBe('image')
    } finally {
      if (descriptor) Object.defineProperty(navigator, 'clipboard', descriptor)
      else Reflect.deleteProperty(navigator, 'clipboard')
    }
  })

  it.each(['unavailable', 'rejected'] as const)('pastes the menu-copied note instead of a stale picture when clipboard writes are %s', async state => {
    const descriptor = Object.getOwnPropertyDescriptor(navigator, 'clipboard')
    const execDescriptor = Object.getOwnPropertyDescriptor(document, 'execCommand')
    const execCommand = vi.fn(() => false)
    Object.defineProperty(document, 'execCommand', { configurable: true, value: execCommand })
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: state === 'unavailable' ? undefined : { writeText: vi.fn().mockRejectedValue(new Error('denied')) },
    })
    try {
      const { editor, upload, board } = setup()
      fireEvent.contextMenu(editor, { clientX: 220, clientY: 200, button: 2 })
      await act(async () => { fireEvent.click(screen.getByRole('menuitem', { name: /^Copy/ })) })
      expect(execCommand).toHaveBeenCalledExactlyOnceWith('copy')
      fireEvent.keyDown(editor, { key: 'v', code: 'KeyV', ctrlKey: true })
      await act(async () => { fireEvent.paste(editor, { clipboardData: clipboard() }) })
      expect(board().shapes.map(s => s.text)).toEqual(['Board note', 'Board note'])
      // Repeating paste still cannot upload the unchanged screenshot.
      await act(async () => { fireEvent.paste(editor, { clipboardData: clipboard() }) })
      expect(board().shapes.map(s => s.text)).toEqual(['Board note', 'Board note', 'Board note'])
      expect(upload).not.toHaveBeenCalled()
      // Leaving the window permits a newly copied external picture on return.
      fireEvent.blur(window)
      fireEvent.focus(window)
      const outside = clipboard()
      await act(async () => { fireEvent.paste(editor, { clipboardData: outside }) })
      expect(upload).toHaveBeenCalledExactlyOnceWith(outside.files[0])
      expect(board().shapes.at(-1)?.kind).toBe('image')
    } finally {
      if (descriptor) Object.defineProperty(navigator, 'clipboard', descriptor)
      else Reflect.deleteProperty(navigator, 'clipboard')
      if (execDescriptor) Object.defineProperty(document, 'execCommand', execDescriptor)
      else Reflect.deleteProperty(document, 'execCommand')
    }
  })

  it('replaces the system picture through the copy-event fallback when the async API is absent', async () => {
    const descriptor = Object.getOwnPropertyDescriptor(navigator, 'clipboard')
    const execDescriptor = Object.getOwnPropertyDescriptor(document, 'execCommand')
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: undefined })
    const clip = clipboard()
    const execCommand = vi.fn(() => {
      const event = createEvent.copy(document.activeElement!, { clipboardData: clip })
      fireEvent(document.activeElement!, event)
      if (event.defaultPrevented) {
        clip.files = []
        clip.types = ['text/plain']
      }
      return event.defaultPrevented
    })
    Object.defineProperty(document, 'execCommand', { configurable: true, value: execCommand })
    try {
      const { editor, upload, board } = setup()
      fireEvent.contextMenu(editor, { clientX: 220, clientY: 200, button: 2 })
      await act(async () => { fireEvent.click(screen.getByRole('menuitem', { name: /^Copy/ })) })
      expect(execCommand).toHaveBeenCalledExactlyOnceWith('copy')
      expect(clip.setData).toHaveBeenCalledWith('text/plain', '')
      expect(document.activeElement).toBe(editor)
      await act(async () => { fireEvent.paste(editor, { clipboardData: clip }) })
      expect(board().shapes.map(s => s.text)).toEqual(['Board note', 'Board note'])
      expect(upload).not.toHaveBeenCalled()
      // A successful replacement needs no sticky board-paste guard.
      const outside = clipboard()
      await act(async () => { fireEvent.paste(editor, { clipboardData: outside }) })
      expect(upload).toHaveBeenCalledExactlyOnceWith(outside.files[0])
    } finally {
      if (descriptor) Object.defineProperty(navigator, 'clipboard', descriptor)
      else Reflect.deleteProperty(navigator, 'clipboard')
      if (execDescriptor) Object.defineProperty(document, 'execCommand', execDescriptor)
      else Reflect.deleteProperty(document, 'execCommand')
    }
  })

  it('leaves clipboard events alone on a read-only canvas', () => {
    const { editor, upload } = setup(true)
    const clip = clipboard()
    fireEvent.keyDown(editor, { key: 'c', code: 'KeyC', metaKey: true })
    expect(fireEvent.copy(editor, { clipboardData: clip })).toBe(true)
    expect(fireEvent.paste(editor, { clipboardData: clip })).toBe(true)
    expect(clip.setData).not.toHaveBeenCalled()
    expect(upload).not.toHaveBeenCalled()
  })
})
