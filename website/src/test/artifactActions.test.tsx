import { describe, it, expect, vi, beforeEach } from 'vitest'
import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { Routes, Route } from 'react-router-dom'
import ArtifactsPage from '../pages/ArtifactsPage'
import ArtifactDetailPage from '../pages/ArtifactDetailPage'
import { renderWithProviders } from './helpers'
import { api } from '../api/client'
import type { Artifact } from '../types'
import { DropdownMenuItem } from '../components/ui/dropdown-menu'
import { registerArtifactActions, type ArtifactActionProps } from '../components/library/artifactActions'
import { findMoreItem } from './artifactMoreMenu'

vi.mock('../api/client')
vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => false }))
vi.mock('../pages/ChatPage', () => ({ default: () => <div />, PREFILL_STORAGE_KEY: 'kirocrew_prefill' }))

/**
 * An edition's artifact actions reach every library entry and the viewer
 * through `registerArtifactActions`: its menu items in a "More actions" menu
 * (beside the pop-out, which moves into it), its detail line under the name.
 * A contribution that throws costs only itself.
 *
 * The registry is module-global and this file registers at load, as an
 * edition does; `artifactActions.stock.test.tsx` covers the build with none.
 */

const picked = vi.fn()

function ExampleItems({ artifact, surface }: ArtifactActionProps) {
  return (
    <DropdownMenuItem onSelect={() => picked(artifact.slug, surface)}>
      <span>Example action</span>
    </DropdownMenuItem>
  )
}

function ExampleDetail({ artifact, surface }: ArtifactActionProps) {
  return <span>{`Example detail: ${artifact.slug} on ${surface}`}</span>
}

function Broken(): never {
  throw new Error('broken contribution')
}

registerArtifactActions({ id: 'example', menuItems: ExampleItems, detail: ExampleDetail })
registerArtifactActions({ id: 'broken', menuItems: Broken, detail: Broken })

const mk = (overrides: Partial<Artifact> = {}): Artifact => ({
  slug: 'launch-notes',
  name: 'Launch Notes',
  kind: 'markdown',
  source: 'chat',
  pinned: false,
  description: '',
  content: '# Notes',
  tags: [],
  version: 1,
  created_at: '2026-11-01T10:00:00.000000+00:00',
  updated_at: '2026-11-01T10:00:00.000000+00:00',
  ...overrides,
})

function seed(artifact: Artifact) {
  const m = vi.mocked(api)
  m.artifacts = vi.fn().mockResolvedValue({ artifacts: [artifact] })
  m.artifact = vi.fn().mockResolvedValue(artifact)
  m.artifactFolders = vi.fn().mockResolvedValue({ folders: [] })
  m.artifactSessionDocs = vi.fn().mockResolvedValue({ docs: [] })
  m.themeBoot = vi.fn().mockResolvedValue({})
  m.publishProviders = vi.fn().mockResolvedValue({ providers: [] })
  m.getArtifactPublishProviders = vi.fn().mockResolvedValue({ providers: [], kind: artifact.kind })
  return m
}

const LIBRARY_MS = { timeout: 5000 }

/** Open the entry's "More actions" menu and pick the contributed item. */
async function pickFromEntryMenu(scope: HTMLElement) {
  const trigger = within(scope).getByRole('button', { name: 'More actions' })
  fireEvent.pointerDown(trigger, { button: 0, ctrlKey: false, pointerType: 'mouse' })
  // The pop-out stays reachable, now in the same menu.
  expect(await screen.findByRole('menuitem', { name: 'Pop out to window' })).toBeInTheDocument()
  // The broken contribution says so in the menu, with its hand-off, instead
  // of silently dropping out.
  const menu = screen.getByRole('menu')
  expect(within(menu).getByText('Something went wrong')).toBeInTheDocument()
  expect(within(menu).getByRole('menuitem', { name: 'Ask the agent' })).toBeInTheDocument()
  fireEvent.click(await screen.findByRole('menuitem', { name: 'Example action' }))
}

describe('Artifact action seam', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
  })

  it('puts the actions on a Home row, with the detail under its name', async () => {
    localStorage.setItem('mc-artifacts-view', 'table')
    seed(mk())
    renderWithProviders(<ArtifactsPage />, { route: '/artifacts' })
    const row = (await screen.findByText('Example detail: launch-notes on list', {}, LIBRARY_MS)).closest('li') as HTMLElement
    // The broken detail's notice hands off: a list entry holds no draft.
    const handoff = within(row).getByRole('button', { name: 'Ask the agent' })
    // The notice carries the caught error's own message, which the hand-off
    // matches against the journalled report.
    expect(within(row).getByText('broken contribution')).toBeInTheDocument()
    // A detail line sits above the row's stretched open button and keeps its
    // clicks, so its own controls work instead of opening the entry.
    for (const el of [within(row).getByText('Example detail: launch-notes on list'), handoff]) {
      expect(el.closest('.relative.z-10')).not.toBeNull()
      const escaped = vi.fn()
      document.addEventListener('click', escaped)
      fireEvent.click(el.closest('[role="presentation"]') as HTMLElement)
      document.removeEventListener('click', escaped)
      expect(escaped).not.toHaveBeenCalled()
    }
    await pickFromEntryMenu(row)
    await waitFor(() => expect(picked).toHaveBeenCalledWith('launch-notes', 'list'))
  })

  it('puts the actions on a Home card', async () => {
    localStorage.setItem('mc-artifacts-view', 'grid')
    seed(mk())
    renderWithProviders(<ArtifactsPage />, { route: '/artifacts' })
    const card = (await screen.findByText('Example detail: launch-notes on list', {}, LIBRARY_MS)).closest('.group') as HTMLElement
    await pickFromEntryMenu(card)
    await waitFor(() => expect(picked).toHaveBeenCalledWith('launch-notes', 'list'))
  })

  it('puts the actions on an All artifacts table row in place of the bare pop-out', async () => {
    localStorage.setItem('mc-artifacts-view', 'table')
    seed(mk())
    renderWithProviders(<ArtifactsPage />, { route: '/artifacts?scope=all' })
    const detail = await screen.findByText('Example detail: launch-notes on list', {}, LIBRARY_MS)
    const row = detail.closest('tr') as HTMLElement
    // No stretched open button here: the line is not lifted, so it cannot draw
    // over the sticky actions cell.
    expect(detail.closest('.z-10')).toBeNull()
    expect(within(row).queryByRole('button', { name: 'Pop out to window' })).toBeNull()
    await pickFromEntryMenu(row)
    await waitFor(() => expect(picked).toHaveBeenCalledWith('launch-notes', 'list'))
  })

  it('offers the actions in the viewer More menu, with the detail in the header', async () => {
    seed(mk())
    renderWithProviders(
      <Routes><Route path="/artifacts/:slug" element={<ArtifactDetailPage />} /></Routes>,
      { route: '/artifacts/launch-notes' },
    )
    expect(await screen.findByText('Example detail: launch-notes on viewer', {}, LIBRARY_MS)).toBeInTheDocument()
    // The broken detail's notice offers no hand-off: the header also shows
    // while an unsaved edit is open.
    expect(screen.getByText('Something went wrong')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Ask the agent' })).toBeNull()
    const item = await findMoreItem('Example action')
    // The broken contribution's notice is in the menu, but with no hand-off:
    // the viewer may hold an unsent comment draft.
    const menu = item.closest('[role="menu"]') as HTMLElement
    expect(within(menu).getByText('Something went wrong')).toBeInTheDocument()
    expect(within(menu).queryByRole('menuitem', { name: 'Ask the agent' })).toBeNull()
    fireEvent.click(item)
    await waitFor(() => expect(picked).toHaveBeenCalledWith('launch-notes', 'viewer'))
  })

  it('rejects an unusable registration', () => {
    expect(() => registerArtifactActions({ id: '', detail: ExampleDetail })).toThrow(/non-empty id/)
    expect(() => registerArtifactActions({ id: ' padded ', detail: ExampleDetail })).toThrow(/non-empty id/)
    expect(() => registerArtifactActions({ id: 'nothing' })).toThrow(/neither menuItems nor detail/)
    expect(() => registerArtifactActions({ id: 'example', detail: ExampleDetail })).toThrow(/already registered/)
  })
})
