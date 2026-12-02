/**
 * pierre/tree.tsx — the skeleton covers the `@pierre/trees` chunk load.
 *
 * `React.lazy` resolves the chunk once per test file, so only a file's first
 * mount shows the skeleton while it loads. This file holds that one mount and
 * nothing else; the rest of the boundary is covered by
 * PierreWorkspaceTree.lazy.test.tsx.
 */
import { describe, it, expect, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

vi.mock('@pierre/trees/react', async () => await import('./__mocks__/pierreTreesReact'))

vi.mock('../api/client', () => ({
  api: {
    projectTree: vi.fn(),
    projectGitStatus: vi.fn(),
  },
}))

import { PierreWorkspaceTree } from '../pierre/tree'
import { api } from '../api/client'
import { treeMock } from './__mocks__/pierreTreesReact'
import { TREES_CHUNK_LOAD } from './pierreTreesChunk'

const ROOT = '/repo/project'

describe('PierreWorkspaceTree on a cold chunk', () => {
  it('shows the skeleton while the trees chunk loads, then the tree', async () => {
    vi.mocked(api.projectTree).mockResolvedValue({ root: ROOT, paths: ['README.md'], repo: true })
    vi.mocked(api.projectGitStatus).mockResolvedValue({ repo: true, repoRoot: '/repo', files: [] })
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(<QueryClientProvider client={qc}><PierreWorkspaceTree projectDir={ROOT} /></QueryClientProvider>)

    expect(screen.getByRole('status', { name: 'Loading workspace…' })).toBeInTheDocument()
    expect(treeMock.models).toHaveLength(0)

    await waitFor(() => expect(screen.getByTestId('file-tree')).toBeInTheDocument(), TREES_CHUNK_LOAD)
    expect(screen.queryByRole('status', { name: 'Loading workspace…' })).not.toBeInTheDocument()
  })
})
