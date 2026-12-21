/**
 * A canvas card whose drawing chunk failed to load shows Try Again and Reload
 * page. Library cards lay an open button over the whole card (or wrap it in a
 * link) and draw the thumbnail in a `pointer-events-none` layer, so those
 * buttons must take the press back, or it opens the artifact instead.
 *
 * happy-dom does no hit testing, so `pointerTarget` applies the browser's two
 * rules from classes: the nearest `pointer-events-*` on the path (a parent's
 * `[&_button]:x` counts as `x` on a button below it), and a positioned box
 * later in the tree paints above the open button. The press goes there.
 */
import { describe, it, expect, vi, beforeEach, onTestFinished } from 'vitest'
import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { Link, Route, Routes } from 'react-router-dom'
import { renderWithProviders } from './helpers'
import { api } from '../api/client'
import { LibraryMasonry, type GridEntry } from '../pages/ArtifactsPageGallery'
import { ArtifactMiniThumb, ContentThumb } from '../components/library/ArtifactThumbs'
import type { Artifact } from '../types'

vi.mock('../api/client')
// The canvas thumbnail's chunk fails to load.
vi.mock('../components/canvas/CanvasThumb', () => {
  throw new Error('Failed to fetch dynamically imported module: /assets/CanvasThumb-abc123.js')
})

const art = {
  slug: 'board', name: 'Board', kind: 'canvas', version: 1, tags: [], description: '', source: 'manual',
  pinned: false, updated_at: '2026-01-01T00:00:00.000Z', created_at: '2026-01-01T00:00:00.000Z',
} as unknown as Artifact

// Try Again waits on the CanvasThumb chunk's React.lazy boundary, past the 1000ms default.
const LAZY = { timeout: 5000 }
const POSITIONED = new Set(['relative', 'absolute', 'fixed', 'sticky'])
const DESCENDANT_VARIANT = /^\[&_([a-z]+)\]:(.+)$/

/** The classes that apply to `n`: its own, plus each `[&_<tag>]:<class>` on a
 *  parent inside `card` whose tag matches `n`. */
function classesOf(n: HTMLElement, card: HTMLElement): Set<string> {
  const out = new Set(n.classList)
  for (let p = n.parentElement; p && p !== card; p = p.parentElement) {
    for (const c of p.classList) {
      const m = DESCENDANT_VARIANT.exec(c)
      if (m && m[1] === n.localName) out.add(m[2])
    }
  }
  return out
}

/** The element a real pointer press on `el` reaches, inside `card`, whose
 *  open button is laid over the whole card. */
function pointerTarget(el: HTMLElement, card: HTMLElement, openButton: HTMLElement): HTMLElement {
  for (let n: HTMLElement | null = el; n && n !== card; n = n.parentElement) {
    const classes = classesOf(n, card)
    if (classes.has('pointer-events-none')) return openButton
    if (classes.has('pointer-events-auto')) break
  }
  for (let n: HTMLElement | null = el; n && n !== card; n = n.parentElement) {
    if (n === openButton) return el
    const positioned = [...classesOf(n, card)].some(c => POSITIONED.has(c))
    if (positioned && (openButton.compareDocumentPosition(n) & Node.DOCUMENT_POSITION_FOLLOWING)) return el
  }
  return openButton
}

function press(el: HTMLElement, card: HTMLElement, openButton: HTMLElement) {
  fireEvent.click(pointerTarget(el, card, openButton))
}

/** Presses Try Again and waits for the remounted failure's new Try Again. */
async function pressTryAgain(tryAgain: HTMLElement, card: HTMLElement, openButton: HTMLElement) {
  press(tryAgain, card, openButton)
  await waitFor(() => expect(within(card).getByRole('button', { name: 'Try Again' })).not.toBe(tryAgain), LAZY)
}

let reloadPage: ReturnType<typeof vi.fn>

beforeEach(() => {
  vi.clearAllMocks()
  reloadPage = vi.fn()
  const original = window.location.reload
  Object.defineProperty(window.location, 'reload', { configurable: true, value: reloadPage })
  onTestFinished(() => { Object.defineProperty(window.location, 'reload', { configurable: true, value: original }) })
  vi.mocked(api).artifact = vi.fn().mockResolvedValue({ ...art, content: '{"nodes":[],"edges":[]}' })
})

describe('a canvas card whose thumbnail failed to load', () => {
  it('lets a click on Try Again and Reload page reach them in the gallery card', async () => {
    const onOpen = vi.fn()
    const entries: GridEntry[] = [{ kind: 'local', key: art.slug, art }]
    renderWithProviders(
      <LibraryMasonry entries={entries} cols={2} widthRef={() => {}} scrollerRef={{ current: null }} fillPage={false}
        onOpen={onOpen} onDelete={vi.fn()} deletingSlug={null} onTogglePin={vi.fn()} pinningSlug={null} />,
    )
    const tryAgain = await screen.findByRole('button', { name: 'Try Again' }, LAZY)
    const openButton = screen.getByRole('button', { name: art.name })
    const card = openButton.parentElement as HTMLElement
    // The model agrees with the card's own controls: the star takes its click, the name opens.
    const star = within(card).getByRole('button', { name: 'Star artifact' })
    expect(pointerTarget(star, card, openButton)).toBe(star)
    expect(pointerTarget(within(card).getByText(art.name), card, openButton)).toBe(openButton)

    // The open button comes first in the card, the failure later.
    expect(openButton.compareDocumentPosition(tryAgain) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    const reload = within(card).getByRole('button', { name: 'Reload page' })
    expect(pointerTarget(tryAgain, card, openButton)).toBe(tryAgain)
    expect(pointerTarget(reload, card, openButton)).toBe(reload)
    // Reload page first: Try Again remounts the failure, which replaces both buttons.
    press(reload, card, openButton)
    expect(reloadPage).toHaveBeenCalledTimes(1)
    await pressTryAgain(tryAgain, card, openButton)
    expect(onOpen).toHaveBeenCalledTimes(0)
  })

  it('lets a click on Try Again reach it in a Home card mini thumbnail', async () => {
    const onOpen = vi.fn()
    renderWithProviders(
      // The Home card's shape (ArtifactsPageHome.tsx): a full-size open button, then the tile.
      <div className="relative">
        <button type="button" aria-label={art.name} onClick={onOpen} className="absolute inset-0" />
        <ArtifactMiniThumb a={art} className="h-[140px]" />
      </div>,
    )
    const tryAgain = await screen.findByRole('button', { name: 'Try Again' }, LAZY)
    const openButton = screen.getByRole('button', { name: art.name })
    const card = openButton.parentElement as HTMLElement
    expect(pointerTarget(tryAgain, card, openButton)).toBe(tryAgain)
    await pressTryAgain(tryAgain, card, openButton)
    expect(onOpen).toHaveBeenCalledTimes(0)
  })

  it('keeps a click on Try Again from following a card link around the thumbnail', async () => {
    renderWithProviders(
      <Routes>
        <Route path="/" element={
          <Link to="/artifacts/board" aria-label={art.name} className="block">
            <div className="pointer-events-none"><ContentThumb content="{}" kind="canvas" /></div>
          </Link>
        } />
        <Route path="/artifacts/board" element={<p>opened</p>} />
      </Routes>,
    )
    const tryAgain = await screen.findByRole('button', { name: 'Try Again' }, LAZY)
    const link = screen.getByRole('link', { name: art.name })
    expect(pointerTarget(tryAgain, link, link)).toBe(tryAgain)
    await pressTryAgain(tryAgain, link, link)
    expect(screen.queryByText('opened')).toBeNull()
  })
})
