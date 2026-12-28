/**
 * Annotate a staged image from the composer: a person pastes a screenshot,
 * clicks the tile's Annotate pencil, draws on it in the Sketch pad and
 * attaches the result. Every surface that renders the shared composer with
 * uploads (main chat, split panes, side chat, crew window) gets this.
 *
 * - The annotated PNG goes through the composer's own upload path.
 * - By default it REPLACES the original, but only once the annotated copy has
 *   actually landed in the staged list: a failed upload must never leave the
 *   person with neither picture.
 * - "Attach original too" keeps both; Cancel changes nothing.
 * - A composer that cannot upload offers no Annotate control.
 *
 * The pad itself is covered by SketchDialog.annotate.test.tsx; here it is a
 * stand-in that exposes what the composer handed it.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, screen, fireEvent, cleanup, waitFor, within } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import ChatInput from '../components/ChatInput'
import { __resetComposerSendHoldsForTests, registerComposerUpload, unregisterComposerUpload } from '../utils/composerSendHolds'

const loader = vi.hoisted(() => ({
  load: vi.fn(async (_src: string) => ({ dataURL: 'data:image/png;base64,AAAA', mimeType: 'image/png', width: 640, height: 480 })),
}))
vi.mock('../components/chat-input/annotationImage', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../components/chat-input/annotationImage')>()),
  loadAnnotationImage: loader.load,
}))

type PadProps = {
  open: boolean
  onOpenChange: (open: boolean) => void
  onInsert: (files: File[], annotation?: { keepOriginal: boolean }) => void
  background?: { width: number } | null
  backgroundFailed?: boolean
  backgroundLoading?: boolean
  returnFocusRef?: { current: HTMLElement | null }
}
const padLife = vi.hoisted(() => ({ mounted: 0 }))
vi.mock('../components/SketchDialog', async () => {
  const React = await import('react')
  function AnnotatorStandIn(props: PadProps) {
      const { open, onOpenChange, onInsert, background, backgroundFailed, backgroundLoading, returnFocusRef } = props
      // The annotator (not the + menu pad, which takes no `background`) is
      // mounted for as long as the composer keeps it, and its image, around.
      const annotator = 'background' in props
      React.useEffect(() => {
        if (!annotator) return
        padLife.mounted += 1
        return () => { padLife.mounted -= 1 }
      }, [annotator])
      if (!open || !(background || backgroundFailed || backgroundLoading)) return null
      const png = () => new File(['png'], 'annotated-2026-12-28T21-00-00.png', { type: 'image/png' })
      // Radix's onCloseAutoFocus, reduced to what the composer hands the dialog.
      const close = () => { onOpenChange(false); returnFocusRef?.current?.focus() }
      return (
        <div data-testid="annotator" data-width={background?.width ?? ''} data-failed={backgroundFailed ? 'yes' : 'no'} data-loading={backgroundLoading ? 'yes' : 'no'}>
          <button onClick={() => { onInsert([png()], { keepOriginal: false }); close() }}>pad attach</button>
          <button onClick={() => { onInsert([png()], { keepOriginal: true }); close() }}>pad attach with original</button>
          <button onClick={close}>pad cancel</button>
        </div>
      )
  }
  return { default: AnnotatorStandIn }
})

const ORIGINAL = '/home/alice/.kiro/crew/uploads/0123456789abcdef0123456789abcdef_pasted-image.png'
const LANDED = '/home/alice/.kiro/crew/uploads/fedcba9876543210fedcba9876543210_annotated-2026-12-28T21-00-00.png'

const base = { value: '', onChange: vi.fn(), onSend: vi.fn() }

function annotateTile() {
  const tile = screen.getByRole('group', { name: 'pasted-image.png' })
  fireEvent.click(within(tile).getByRole('button', { name: 'Annotate' }))
}

describe('ChatInput: annotating a staged image', () => {
  beforeEach(() => {
    // Back to the vi.fn(impl) default, so the failure test's one-shot rejection
    // never reaches another test.
    loader.load.mockReset()
    if (!window.ResizeObserver) {
      window.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} } as unknown as typeof ResizeObserver
    }
  })
  afterEach(() => { vi.restoreAllMocks(); cleanup() })

  it('opens the pad on the staged image, read from the same address the tile shows', async () => {
    renderWithProviders(<ChatInput {...base} pendingFiles={[ORIGINAL]} onUploadFiles={vi.fn()} onRemoveFile={vi.fn()} />)
    annotateTile()
    const pad = await screen.findByTestId('annotator')
    expect(loader.load).toHaveBeenCalledWith(`/api/file-raw?path=${encodeURIComponent(ORIGINAL)}`)
    expect(pad).toHaveAttribute('data-width', '640')
  })

  it('uploads the annotated PNG and drops the original only once the copy has landed', async () => {
    const onUploadFiles = vi.fn()
    const onRemoveFile = vi.fn()
    const view = renderWithProviders(<ChatInput {...base} pendingFiles={[ORIGINAL]} onUploadFiles={onUploadFiles} onRemoveFile={onRemoveFile} />)
    annotateTile()
    fireEvent.click(await screen.findByRole('button', { name: 'pad attach' }))

    expect(onUploadFiles).toHaveBeenCalledTimes(1)
    const [files] = onUploadFiles.mock.calls[0] as [File[]]
    expect(files.map(f => f.name)).toEqual(['annotated-2026-12-28T21-00-00.png'])
    // Still uploading: the original stays, so a failed upload loses nothing.
    expect(onRemoveFile).not.toHaveBeenCalled()

    view.rerender(<ChatInput {...base} pendingFiles={[ORIGINAL, LANDED]} onUploadFiles={onUploadFiles} onRemoveFile={onRemoveFile} />)
    await waitFor(() => expect(onRemoveFile).toHaveBeenCalledWith(ORIGINAL))
    expect(onRemoveFile).toHaveBeenCalledTimes(1)
  })

  it('keeps the original next to the annotated copy when "Attach original too" was ticked', async () => {
    const onUploadFiles = vi.fn()
    const onRemoveFile = vi.fn()
    const view = renderWithProviders(<ChatInput {...base} pendingFiles={[ORIGINAL]} onUploadFiles={onUploadFiles} onRemoveFile={onRemoveFile} />)
    annotateTile()
    fireEvent.click(await screen.findByRole('button', { name: 'pad attach with original' }))
    expect(onUploadFiles).toHaveBeenCalledTimes(1)

    view.rerender(<ChatInput {...base} pendingFiles={[ORIGINAL, LANDED]} onUploadFiles={onUploadFiles} onRemoveFile={onRemoveFile} />)
    // Give a stray replace every chance to run before asserting it did not.
    await screen.findByRole('group', { name: 'annotated-2026-12-28T21-00-00.png' })
    expect(onRemoveFile).not.toHaveBeenCalled()
  })

  it('changes nothing staged when the pad is cancelled', async () => {
    const onUploadFiles = vi.fn()
    const onRemoveFile = vi.fn()
    renderWithProviders(<ChatInput {...base} pendingFiles={[ORIGINAL]} onUploadFiles={onUploadFiles} onRemoveFile={onRemoveFile} />)
    annotateTile()
    fireEvent.click(await screen.findByRole('button', { name: 'pad cancel' }))
    await waitFor(() => expect(screen.queryByTestId('annotator')).toBeNull())
    expect(onUploadFiles).not.toHaveBeenCalled()
    expect(onRemoveFile).not.toHaveBeenCalled()
  })

  it('opens the pad on its failure state when the image cannot be read', async () => {
    loader.load.mockRejectedValueOnce(new Error('HTTP 404'))
    renderWithProviders(<ChatInput {...base} pendingFiles={[ORIGINAL]} onUploadFiles={vi.fn()} onRemoveFile={vi.fn()} />)
    annotateTile()
    expect(await screen.findByTestId('annotator')).toHaveAttribute('data-failed', 'yes')
  })

  it('offers no Annotate control on a composer that cannot upload', () => {
    renderWithProviders(<ChatInput {...base} pendingFiles={[ORIGINAL]} onRemoveFile={vi.fn()} />)
    const tile = screen.getByRole('group', { name: 'pasted-image.png' })
    expect(within(tile).queryByRole('button', { name: 'Annotate' })).toBeNull()
  })
})

/** A read the test resolves by hand, to order two reads or hold one open. */
function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>(r => { resolve = r })
  return { promise, resolve }
}
const image = (width: number) => ({ dataURL: 'data:image/png;base64,AAAA', mimeType: 'image/png', width, height: 480 })

// The upload downscales a large picture before it is sent, and a PNG that is
// still over the byte cap is re-encoded as JPEG under the same stem.
const LANDED_AS_JPEG = '/home/alice/.kiro/crew/uploads/abcdefabcdefabcdefabcdefabcdefab_annotated-2026-12-28T21-00-00.jpg'
const RESIZED = {
  [LANDED_AS_JPEG]: { name: 'annotated-2026-12-28T21-00-00.png', fromW: 3000, fromH: 2000, toW: 1568, toH: 1045, fromBytes: 9_400_000, toBytes: 610_000 },
}
const SECOND = '/home/alice/.kiro/crew/uploads/11111111111111111111111111111111_second-shot.png'
const LANDED_TWICE = '/home/alice/.kiro/crew/uploads/22222222222222222222222222222222_annotated-2026-12-28T21-00-00.png'

describe('ChatInput: replacing an annotated image whatever the upload did to it', () => {
  beforeEach(() => {
    loader.load.mockReset()
    __resetComposerSendHoldsForTests()
    if (!window.ResizeObserver) {
      window.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} } as unknown as typeof ResizeObserver
    }
  })
  afterEach(() => { vi.restoreAllMocks(); cleanup() })

  it('drops the original when the annotated copy landed re-encoded as JPEG, as the upload result records', async () => {
    const onUploadFiles = vi.fn()
    const onRemoveFile = vi.fn()
    const view = renderWithProviders(<ChatInput {...base} pendingFiles={[ORIGINAL]} onUploadFiles={onUploadFiles} onRemoveFile={onRemoveFile} />)
    annotateTile()
    fireEvent.click(await screen.findByRole('button', { name: 'pad attach' }))

    view.rerender(<ChatInput {...base} pendingFiles={[ORIGINAL, LANDED_AS_JPEG]} resizedInfo={RESIZED} onUploadFiles={onUploadFiles} onRemoveFile={onRemoveFile} />)
    await waitFor(() => expect(onRemoveFile).toHaveBeenCalledWith(ORIGINAL))
  })

  it('drops the original when the copy landed as JPEG on a surface that keeps no resize record', async () => {
    const onUploadFiles = vi.fn()
    const onRemoveFile = vi.fn()
    const view = renderWithProviders(<ChatInput {...base} pendingFiles={[ORIGINAL]} onUploadFiles={onUploadFiles} onRemoveFile={onRemoveFile} />)
    annotateTile()
    fireEvent.click(await screen.findByRole('button', { name: 'pad attach' }))

    view.rerender(<ChatInput {...base} pendingFiles={[ORIGINAL, LANDED_AS_JPEG]} onUploadFiles={onUploadFiles} onRemoveFile={onRemoveFile} />)
    await waitFor(() => expect(onRemoveFile).toHaveBeenCalledWith(ORIGINAL))
  })

  it('replaces each original when two annotations are uploading at once', async () => {
    loader.load.mockResolvedValue(image(640))
    const onUploadFiles = vi.fn()
    const onRemoveFile = vi.fn()
    const view = renderWithProviders(<ChatInput {...base} pendingFiles={[ORIGINAL, SECOND]} onUploadFiles={onUploadFiles} onRemoveFile={onRemoveFile} />)
    annotateTile()
    fireEvent.click(await screen.findByRole('button', { name: 'pad attach' }))
    await waitFor(() => expect(screen.queryByTestId('annotator')).toBeNull())
    fireEvent.click(within(screen.getByRole('group', { name: 'second-shot.png' })).getByRole('button', { name: 'Annotate' }))
    fireEvent.click(await screen.findByRole('button', { name: 'pad attach' }))
    expect(onUploadFiles).toHaveBeenCalledTimes(2)

    view.rerender(<ChatInput {...base} pendingFiles={[ORIGINAL, SECOND, LANDED, LANDED_TWICE]} onUploadFiles={onUploadFiles} onRemoveFile={onRemoveFile} />)
    await waitFor(() => expect(onRemoveFile).toHaveBeenCalledTimes(2))
    expect(onRemoveFile.mock.calls.map(c => c[0]).sort()).toEqual([ORIGINAL, SECOND].sort())
  })

  it('takes one landed copy for one original: the second waits for its own copy', async () => {
    loader.load.mockResolvedValue(image(640))
    const onUploadFiles = vi.fn()
    const onRemoveFile = vi.fn()
    const view = renderWithProviders(<ChatInput {...base} pendingFiles={[ORIGINAL, SECOND]} onUploadFiles={onUploadFiles} onRemoveFile={onRemoveFile} />)
    annotateTile()
    fireEvent.click(await screen.findByRole('button', { name: 'pad attach' }))
    await waitFor(() => expect(screen.queryByTestId('annotator')).toBeNull())
    fireEvent.click(within(screen.getByRole('group', { name: 'second-shot.png' })).getByRole('button', { name: 'Annotate' }))
    fireEvent.click(await screen.findByRole('button', { name: 'pad attach' }))

    // Only the first copy is back; the parent drops what was removed.
    view.rerender(<ChatInput {...base} pendingFiles={[ORIGINAL, SECOND, LANDED]} onUploadFiles={onUploadFiles} onRemoveFile={onRemoveFile} />)
    await waitFor(() => expect(onRemoveFile).toHaveBeenCalledWith(ORIGINAL))
    view.rerender(<ChatInput {...base} pendingFiles={[SECOND, LANDED]} onUploadFiles={onUploadFiles} onRemoveFile={onRemoveFile} />)
    await screen.findByRole('group', { name: 'second-shot.png' })
    expect(onRemoveFile).toHaveBeenCalledTimes(1)
  })

  it('keeps the original when the upload ends without the copy landing, and forgets the replace', async () => {
    const controller = new AbortController()
    const onUploadFiles = vi.fn(() => { registerComposerUpload('slot-a', controller, 'annotated.png') })
    const onRemoveFile = vi.fn()
    const view = renderWithProviders(<ChatInput {...base} uploadSlot="slot-a" pendingFiles={[ORIGINAL]} onUploadFiles={onUploadFiles} onRemoveFile={onRemoveFile} />)
    annotateTile()
    fireEvent.click(await screen.findByRole('button', { name: 'pad attach' }))
    // The upload fails: the host reports it and stages nothing.
    act(() => { unregisterComposerUpload('slot-a', controller) })
    expect(screen.getByRole('group', { name: 'pasted-image.png' })).toBeInTheDocument()

    // A same-named file staged later by other means is not taken for the copy.
    view.rerender(<ChatInput {...base} uploadSlot="slot-a" pendingFiles={[ORIGINAL, LANDED]} onUploadFiles={onUploadFiles} onRemoveFile={onRemoveFile} />)
    await screen.findByRole('group', { name: 'annotated-2026-12-28T21-00-00.png' })
    expect(onRemoveFile).not.toHaveBeenCalled()
  })

  it('removes nothing more when the person already removed the original themselves', async () => {
    const onUploadFiles = vi.fn()
    const onRemoveFile = vi.fn()
    const view = renderWithProviders(<ChatInput {...base} pendingFiles={[ORIGINAL]} onUploadFiles={onUploadFiles} onRemoveFile={onRemoveFile} />)
    annotateTile()
    fireEvent.click(await screen.findByRole('button', { name: 'pad attach' }))
    view.rerender(<ChatInput {...base} pendingFiles={[]} onUploadFiles={onUploadFiles} onRemoveFile={onRemoveFile} />)
    view.rerender(<ChatInput {...base} pendingFiles={[LANDED]} onUploadFiles={onUploadFiles} onRemoveFile={onRemoveFile} />)
    await screen.findByRole('group', { name: 'annotated-2026-12-28T21-00-00.png' })
    expect(onRemoveFile).not.toHaveBeenCalled()
  })
})

describe('ChatInput: opening the annotator', () => {
  beforeEach(() => {
    loader.load.mockReset()
    if (!window.ResizeObserver) {
      window.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} } as unknown as typeof ResizeObserver
    }
  })
  afterEach(() => { vi.restoreAllMocks(); cleanup() })

  it('opens at once on a loading state while the image is still being read', async () => {
    const read = deferred<ReturnType<typeof image>>()
    loader.load.mockReturnValueOnce(read.promise)
    renderWithProviders(<ChatInput {...base} pendingFiles={[ORIGINAL]} onUploadFiles={vi.fn()} onRemoveFile={vi.fn()} />)
    annotateTile()
    expect(await screen.findByTestId('annotator')).toHaveAttribute('data-loading', 'yes')
    await act(async () => { read.resolve(image(640)) })
    expect(screen.getByTestId('annotator')).toHaveAttribute('data-loading', 'no')
    expect(screen.getByTestId('annotator')).toHaveAttribute('data-width', '640')
  })

  it('shows the image of the last Annotate click when an earlier read finishes later', async () => {
    const first = deferred<ReturnType<typeof image>>()
    const second = deferred<ReturnType<typeof image>>()
    loader.load.mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise)
    renderWithProviders(<ChatInput {...base} pendingFiles={[ORIGINAL, SECOND]} onUploadFiles={vi.fn()} onRemoveFile={vi.fn()} />)
    annotateTile()
    fireEvent.click(within(screen.getByRole('group', { name: 'second-shot.png' })).getByRole('button', { name: 'Annotate' }))
    await act(async () => { second.resolve(image(300)) })
    await act(async () => { first.resolve(image(640)) })
    expect(screen.getByTestId('annotator')).toHaveAttribute('data-width', '300')
  })

  it('returns focus to the tile\'s Annotate button when a keyboard user cancels', async () => {
    loader.load.mockResolvedValue(image(640))
    renderWithProviders(<ChatInput {...base} pendingFiles={[ORIGINAL]} onUploadFiles={vi.fn()} onRemoveFile={vi.fn()} />)
    const pencil = within(screen.getByRole('group', { name: 'pasted-image.png' })).getByRole('button', { name: 'Annotate' })
    // Tabbed to and pressed: the pencil holds focus when it is activated.
    pencil.focus()
    fireEvent.click(pencil)
    fireEvent.click(await screen.findByRole('button', { name: 'pad cancel' }))
    expect(document.activeElement).toBe(pencil)
  })

  it('lets go of the image once the annotator has closed', async () => {
    vi.useFakeTimers()
    try {
      loader.load.mockResolvedValue(image(640))
      renderWithProviders(<ChatInput {...base} pendingFiles={[ORIGINAL]} onUploadFiles={vi.fn()} onRemoveFile={vi.fn()} />)
      annotateTile()
      await act(async () => { await vi.advanceTimersByTimeAsync(0) })
      fireEvent.click(screen.getByRole('button', { name: 'pad cancel' }))
      expect(padLife.mounted).toBe(1)
      // Past the dialog's exit animation.
      await act(async () => { await vi.advanceTimersByTimeAsync(1000) })
      expect(padLife.mounted).toBe(0)
    } finally {
      vi.useRealTimers()
    }
  })
})
