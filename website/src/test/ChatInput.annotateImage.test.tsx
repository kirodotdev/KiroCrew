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
import React from 'react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { screen, fireEvent, cleanup, waitFor, within } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import ChatInput from '../components/ChatInput'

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
}
vi.mock('../components/SketchDialog', () => ({
  default: ({ open, onOpenChange, onInsert, background, backgroundFailed }: PadProps) => {
    if (!open || !(background || backgroundFailed)) return null
    const png = () => new File(['png'], 'annotated-2026-12-28T21-00-00.png', { type: 'image/png' })
    return (
      <div data-testid="annotator" data-width={background?.width ?? ''} data-failed={backgroundFailed ? 'yes' : 'no'}>
        <button onClick={() => onInsert([png()], { keepOriginal: false })}>pad attach</button>
        <button onClick={() => onInsert([png()], { keepOriginal: true })}>pad attach with original</button>
        <button onClick={() => onOpenChange(false)}>pad cancel</button>
      </div>
    )
  },
}))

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
