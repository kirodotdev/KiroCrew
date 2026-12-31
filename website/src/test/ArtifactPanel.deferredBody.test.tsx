/**
 * The side panel's natively-rendered document body commits at LOW priority.
 *
 * That body is parsed and laid out whole in one commit, so a republish of a
 * large document lands as one uninterruptible pass on the same main thread the
 * chat beside it is typing on. `useDeferredValue` splits it: the urgent pass
 * keeps the document already on screen, and the new one commits behind it.
 *
 * Pinned structurally — the sequence of `content` the body is handed — rather
 * than by wall time, which says nothing on an instrumented runner. The first
 * render must NOT be deferred (opening a tab is urgent), and the comment
 * overlay must read the same text the body it paints over is rendering.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, waitFor } from '@testing-library/react'
import { Routes, Route } from 'react-router-dom'
import ArtifactPanel from '../components/ArtifactPanel'
import { renderWithProviders } from './helpers'
import { api } from '../api/client'
import type { Artifact } from '../types'

const SLUG = 'release-plan'
const FIRST = '# Release plan\n\nfirst body'
const SECOND = '# Release plan\n\nsecond body'

vi.mock('../api/client')

/** Every `content` the native body was rendered with, in commit order. */
const bodyContents: string[] = []
/** Every `content` the prose comment overlay was derived from. */
const overlayContents: string[] = []
/** When set, every `kind` the native body was rendered with, in commit order. */
let bodyKinds: string[] | null = null

vi.mock('../components/ArtifactBody', () => ({
  ArtifactBodyNative: ({ content, kind }: { content: string; kind: string }) => {
    bodyContents.push(content)
    bodyKinds?.push(kind)
    return <div data-testid="native-body">{content}</div>
  },
  ArtifactBodyIframe: () => <div data-testid="iframe-body" />,
  ArtifactBodyImage: () => <div data-testid="image-body" />,
}))

// The panel derives the prose overlay's comments from the body text; record
// which text it used so the overlay cannot drift ahead of what is on screen.
vi.mock('../components/codeComments', async (importOriginal) => {
  const real = await importOriginal<typeof import('../components/codeComments')>()
  return {
    ...real,
    proseOverlayComments: (content: string, comments: unknown) => {
      overlayContents.push(content)
      return real.proseOverlayComments(content, comments as never)
    },
  }
})

const artifactAt = (content: string): Artifact => ({
  slug: SLUG,
  name: 'Release plan',
  kind: 'markdown',
  source: 'chat',
  description: '',
  tags: [],
  version: 1,
  created_at: '2026-06-01T00:00:00Z',
  updated_at: '2026-06-01T00:00:00Z',
  content,
})

function renderPanel(content: string) {
  return renderWithProviders(
    <Routes>
      <Route
        path="/"
        element={<ArtifactPanel slug={SLUG} kind="markdown" content={content} onClose={() => {}} embedded />}
      />
    </Routes>,
  )
}

describe('ArtifactPanel defers the document body', () => {
  beforeEach(() => {
    bodyContents.length = 0
    overlayContents.length = 0
    bodyKinds = null
    vi.mocked(api.artifact).mockReset()
  })

  it('renders the first body urgently, with no deferred pass behind it', async () => {
    vi.mocked(api.artifact).mockResolvedValue(artifactAt(FIRST))
    renderPanel(FIRST)
    expect(await screen.findByTestId('native-body')).toHaveTextContent('first body')
    // Every render so far carried the document on screen: `useDeferredValue`
    // has no previous value to hold back on a mount.
    expect(new Set(bodyContents)).toEqual(new Set([FIRST]))
  })

  it('keeps the rendered document for one more pass when a republish arrives', async () => {
    // Driven through the seed prop, which is what a test can move: the live
    // query and the host's seed both land on the same `effectiveContent`, and
    // with the fetch refused the seed is the authoritative one. The panel still
    // renders it — the loading and failure branches are gated on having no seed
    // at all.
    vi.mocked(api.artifact).mockRejectedValue(new Error('offline'))
    const { rerender } = renderPanel(FIRST)
    expect(await screen.findByTestId('native-body')).toHaveTextContent('first body')
    bodyContents.length = 0

    rerender(
      <Routes>
        <Route
          path="/"
          element={<ArtifactPanel slug={SLUG} kind="markdown" content={SECOND} onClose={() => {}} embedded />}
        />
      </Routes>,
    )

    await waitFor(() => expect(screen.getByTestId('native-body')).toHaveTextContent('second body'))
    // The urgent pass re-rendered the body with the text already on screen;
    // the new document arrived in the pass behind it. Without the deferral the
    // body never sees the old text again after the prop moves.
    expect(bodyContents[0]).toBe(FIRST)
    expect(bodyContents.at(-1)).toBe(SECOND)
  })

  it('never hands the body text deferred from another kind', async () => {
    // A kind change lands with its new text in the same update. Deferring the
    // text alone would render the old document under the new kind for a pass,
    // which reads a markdown body as invalid JSON.
    const JSON_BODY = '{"release": "plan"}'
    vi.mocked(api.artifact).mockRejectedValue(new Error('offline'))
    const kinds: string[] = []
    bodyKinds = kinds
    const { rerender } = renderPanel(FIRST)
    expect(await screen.findByTestId('native-body')).toHaveTextContent('first body')
    bodyContents.length = 0
    kinds.length = 0

    rerender(
      <Routes>
        <Route
          path="/"
          element={<ArtifactPanel slug={SLUG} kind="json" content={JSON_BODY} onClose={() => {}} embedded />}
        />
      </Routes>,
    )

    await waitFor(() => expect(screen.getByTestId('native-body')).toHaveTextContent('release'))
    // Every pass after the change pairs the new kind with the new text.
    expect(kinds.every(k => k === 'json')).toBe(true)
    expect(bodyContents.every(c => c === JSON_BODY)).toBe(true)
    bodyKinds = null
  })

  it('derives the prose comment overlay from the text the body is rendering', async () => {
    vi.mocked(api.artifact).mockResolvedValue(artifactAt(FIRST))
    renderPanel(FIRST)
    await screen.findByTestId('native-body')
    // Same source text on both sides: an overlay resolving quotes against a
    // document the reader cannot see yet would anchor nothing.
    expect(overlayContents.length).toBeGreaterThan(0)
    for (const seen of overlayContents) expect(bodyContents).toContain(seen)
  })
})
