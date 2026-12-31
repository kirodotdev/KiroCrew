/** A library card keeps its pop-out when Remove is the owner's alone. */
import { describe, expect, it, vi } from 'vitest'
import { fireEvent, screen } from '@testing-library/react'

import { ArtifactCardGrid, type HomeHandlers } from '../pages/ArtifactsPageHome'
import type { Artifact } from '../types'
import { renderWithProviders } from './helpers'

const REPORT = { slug: 'report', name: 'Report', kind: 'markdown', version: 1, created_at: '', updated_at: '', tags: [] } as unknown as Artifact
const HANDLERS: HomeHandlers = {
  onOpen: vi.fn(), onTogglePin: vi.fn(), pinningSlug: null, onMaterialize: vi.fn(), materializingPath: null, onPreviewDoc: vi.fn(),
}

function openMenu(onDelete?: (a: Artifact) => void) {
  renderWithProviders(<ArtifactCardGrid artifacts={[REPORT]} folders={[]} h={HANDLERS} onDelete={onDelete} deletingSlug={null} />)
  fireEvent.keyDown(screen.getByRole('button', { name: 'More actions' }), { key: 'Enter' })
  return screen.findAllByRole('menuitem').then(items => items.map(item => item.textContent?.trim()))
}

describe('ArtifactCardGrid card menu', () => {
  it('holds pop-out and remove for whoever may delete', async () => {
    expect(await openMenu(vi.fn())).toEqual(['Pop out to window', 'Remove from library'])
  })

  it('keeps pop-out when the delete is not offered', async () => {
    expect(await openMenu()).toEqual(['Pop out to window'])
  })
})
