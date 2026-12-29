/**
 * Edit on a markdown artifact opens the editor at the block the reader was
 * looking at, aligned to the top of the editor, not at line 1.
 *
 * `ContentRenderer` is mocked down to a preview of stamped paragraphs and an
 * editor that publishes a `jumpToLine` spy; layout is stubbed on
 * `getBoundingClientRect` because happy-dom has no layout engine. The preview
 * scrolls inside the body's own box (the real `ArtifactBodyNative` scroller,
 * the one `overflow-auto` element), whose top edge sits at `boxTop`; every other
 * element, the page's scroll wrapper included, sits at the page's top edge
 * (y = 100). The paragraph for line N sits at `edge + (N - scrolledTo) * 20`,
 * where `edge` is the visible top: the lower of the two tops.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { screen, waitFor, fireEvent } from '@testing-library/react'
import { Routes, Route } from 'react-router-dom'
import ArtifactDetailPage from '../pages/ArtifactDetailPage'
import { renderWithProviders } from './helpers'
import { api } from '../api/client'
import { __resetArtifactEditing } from '../utils/artifactEditGuard'
import { __resetJustCreatedBlank } from '../lib/blankHandoff'
import { __resetArtifactWrites } from '../lib/artifactWrites'
import type { Artifact } from '../types'

const jumpToLine = vi.fn()
const stamped = { value: true }

vi.mock('../api/client')
vi.mock('../pages/ChatPage', () => ({
  default: () => <div data-testid="chat-page" />,
  PREFILL_STORAGE_KEY: 'kirocrew_prefill',
}))
vi.mock('../components/ContentRenderer', async (importOriginal) => {
  const { useImperativeHandle } = await import('react')
  type Handle = import('../pierre').PierreEditorHandle
  function Editor({ editorRef }: { editorRef?: React.Ref<Handle> }) {
    useImperativeHandle(editorRef, () => ({ focus: () => {}, jumpToLine }), [])
    return <textarea aria-label="editor" />
  }
  function Preview({ displayContent, previewRef }: { displayContent: string; previewRef?: React.Ref<HTMLDivElement> }) {
    const lines = displayContent.split('\n')
    return (
      <div ref={previewRef} data-testid="preview">
        <div data-block-start="1">
          {lines.map((text, i) => (
            <p key={i} data-sourcepos={stamped.value ? `${i + 1}:1-${i + 1}:${text.length + 1}` : undefined}>{text}</p>
          ))}
        </div>
      </div>
    )
  }
  return {
    ...(await importOriginal<typeof import('../components/ContentRenderer')>()),
    ContentRenderer: ({ editing, ...rest }: {
      editing: boolean; displayContent: string; previewRef?: React.Ref<HTMLDivElement>; editorRef?: React.Ref<Handle>
    }) => editing ? <Editor {...rest} /> : <Preview {...rest} />,
  }
})

const LINES = 40
const content = Array.from({ length: LINES }, (_, i) => `line ${i + 1}`).join('\n')

const mkArtifact = (o: Partial<Artifact> = {}): Artifact => ({
  slug: 'plan', name: 'Plan', kind: 'markdown', source: 'chat', description: '',
  tags: [], version: 1, created_at: '2026-07-31T05:00:00.000000+00:00',
  updated_at: '2026-07-31T05:00:00.000000+00:00', content, ...o,
})

const realRect = Element.prototype.getBoundingClientRect
const PAGE_TOP = 100
/** Lay the preview out as if scrolled so that line `scrolledTo` sits at the visible top edge:
 *  the preview box's own top (`boxTop`), or the page's when the page has scrolled the box's
 *  top out of view. */
function scrollPreviewTo(scrolledTo: number, { boxTop = PAGE_TOP }: { boxTop?: number } = {}) {
  const edge = Math.max(boxTop, PAGE_TOP)
  Element.prototype.getBoundingClientRect = function (this: Element) {
    const m = /^(\d+):/.exec(this.getAttribute('data-sourcepos') ?? '')
    const box = !m && this.classList.contains('overflow-auto')
    const top = m ? edge + (+m[1] - scrolledTo) * 20 : box ? boxTop : PAGE_TOP
    const height = m ? 20 : 600
    return { top, bottom: top + height, height, width: 100, left: 0, right: 100, x: 0, y: top, toJSON: () => ({}) } as DOMRect
  }
}

async function clickEdit(artifact = mkArtifact()) {
  vi.mocked(api).artifact = vi.fn().mockResolvedValue(artifact)
  renderWithProviders(
    <Routes><Route path="/artifacts/:slug" element={<ArtifactDetailPage />} /></Routes>,
    { route: `/artifacts/${artifact.slug}` },
  )
  await screen.findByTestId('preview')
  fireEvent.click(await screen.findByRole('button', { name: 'Edit content' }))
  await screen.findByLabelText('editor')
}

describe('ArtifactDetailPage: Edit opens where the preview was', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    stamped.value = true
    __resetArtifactEditing()
    __resetJustCreatedBlank()
    __resetArtifactWrites()
    vi.mocked(api.sandboxDocUrl).mockResolvedValue({ url: '/sandbox-doc/test/tok' })
    vi.mocked(api).artifactVersions = vi.fn().mockResolvedValue({ slug: 'plan', versions: [1] })
    vi.mocked(api).artifactEvents = vi.fn().mockResolvedValue({ slug: 'plan', events: [] })
    vi.mocked(api).artifactComments = vi.fn().mockResolvedValue({ comments: [] })
    vi.mocked(api).chatSlots = vi.fn().mockResolvedValue([])
  })
  afterEach(() => { Element.prototype.getBoundingClientRect = realRect })

  it('opens at the block in the middle of the preview, aligned to the top', async () => {
    scrollPreviewTo(20)
    await clickEdit()
    await waitFor(() => expect(jumpToLine).toHaveBeenCalledExactlyOnceWith(20, undefined, 'top'))
  })

  it('opens at the block at the preview box\'s own top when content above it pushes the box down', async () => {
    // `boxTop` stands in for a tall description or an open Publish panel above the box.
    scrollPreviewTo(20, { boxTop: 300 })
    await clickEdit()
    await waitFor(() => expect(jumpToLine).toHaveBeenCalledExactlyOnceWith(20, undefined, 'top'))
  })

  it('opens at the block at the page\'s top edge when the page has scrolled the box\'s top away', async () => {
    scrollPreviewTo(25, { boxTop: -200 })
    await clickEdit()
    await waitFor(() => expect(jumpToLine).toHaveBeenCalledExactlyOnceWith(25, undefined, 'top'))
  })

  it('still leaves a short document that does not scroll at the top', async () => {
    scrollPreviewTo(1, { boxTop: 300 })
    await clickEdit(mkArtifact({ content: 'one\ntwo\nthree' }))
    expect(jumpToLine).not.toHaveBeenCalled()
  })

  it('opens at the last block when the preview was scrolled to the end', async () => {
    scrollPreviewTo(LINES)
    await clickEdit()
    await waitFor(() => expect(jumpToLine).toHaveBeenCalledExactlyOnceWith(LINES, undefined, 'top'))
  })

  it('leaves the editor at the top when the preview was at the top', async () => {
    scrollPreviewTo(1)
    await clickEdit()
    expect(jumpToLine).not.toHaveBeenCalled()
  })

  it('leaves the editor at the top when the preview carries no source positions', async () => {
    stamped.value = false
    scrollPreviewTo(20)
    await clickEdit()
    expect(jumpToLine).not.toHaveBeenCalled()
  })

  it('reads no line for a document that is not markdown', async () => {
    scrollPreviewTo(20)
    await clickEdit(mkArtifact({ kind: 'text' }))
    expect(jumpToLine).not.toHaveBeenCalled()
  })
})
