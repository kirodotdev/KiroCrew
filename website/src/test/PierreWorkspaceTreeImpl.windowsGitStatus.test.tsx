/**
 * PierreWorkspaceTreeImpl — git status on a Windows gateway. The tree's root is
 * the gateway's `realpath` of the project (`C:\work\...`), while
 * `git rev-parse --show-toplevel` names the repository root with forward
 * slashes (`C:/work/...`); the lanes and the Changes view must still find
 * every changed file. A POSIX root keeps its byte-for-byte match.
 *
 * Conventions and fixtures: `PierreWorkspaceTreeImpl.test.tsx` and
 * `PierreWorkspaceTreeImplTestUtils.tsx`.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { screen, waitFor } from '@testing-library/react'

vi.mock('@pierre/trees/react', async () => await import('./__mocks__/pierreTreesReact'))

vi.mock('../api/client', () => ({
  api: {
    projectTree: vi.fn(),
    projectGitStatus: vi.fn(),
    listApps: vi.fn(),
    invokeFileMenuItem: vi.fn().mockResolvedValue({}),
  },
}))
vi.mock('../components/AppIcon', () => ({ default: () => null }))
import { api } from '../api/client'
import { treeMock } from './__mocks__/pierreTreesReact'
import { mkTree, mkStatus, mkFile, renderTree, waitForTree } from './PierreWorkspaceTreeImplTestUtils'
import { namedCeiling } from './namedCeiling'

const WIN_ROOT = 'C:\\Équipe partagée\\project'
const GIT_TOPLEVEL = 'C:/Équipe partagée'

// Both queries (tree, then git status) resolve before the lanes memo commits.
const lanesSettleOn = (expected: unknown) =>
  waitFor(() => expect(treeMock.last().calls.gitStatus.at(-1)).toEqual(expected), namedCeiling('GIT_LANES', 2000))

function serve(root: string, repoRoot: string, files: string[]) {
  vi.mocked(api.projectTree).mockResolvedValue(mkTree({ root }))
  vi.mocked(api.projectGitStatus).mockResolvedValue(
    mkStatus(files.map(p => mkFile(p, 'M')), { repoRoot }),
  )
}

beforeEach(() => {
  treeMock.reset()
  serve(WIN_ROOT, GIT_TOPLEVEL, ['project/src/a/b.ts'])
})

afterEach(() => {
  vi.clearAllMocks()
})

describe('PierreWorkspaceTreeImpl — git status on a Windows gateway', () => {
  it('puts git status lanes on the rows when git names the repository root with forward slashes', async () => {
    renderTree({ projectDir: WIN_ROOT })
    await waitForTree()

    await lanesSettleOn([{ path: 'src/a/b.ts', status: 'modified' }])
  })

  it('lists the changed files in changed mode instead of reporting a clean tree', async () => {
    renderTree({ projectDir: WIN_ROOT, mode: 'changed' })

    // Changed mode fetches git status without waiting on the tree query.
    await waitFor(() => expect(treeMock.last().calls.resetPaths).toEqual([['src/a/b.ts']]), namedCeiling('CHANGED_ROWS', 2000))
    expect(screen.queryByText('Working tree clean')).not.toBeInTheDocument()
  })

  it('finds the changed files of a project on a network share', async () => {
    const uncRoot = '\\\\fileserver\\shared\\Équipe partagée\\project'
    serve(uncRoot, '//fileserver/shared/Équipe partagée', ['project/src/a/b.ts'])
    renderTree({ projectDir: uncRoot })
    await waitForTree()

    await lanesSettleOn([{ path: 'src/a/b.ts', status: 'modified' }])
  })

  it('matches the roots when git and realpath spell the drive letter in different case', async () => {
    const lowerRoot = 'c:\\Équipe partagée\\project'
    serve(lowerRoot, GIT_TOPLEVEL, ['project/src/a/b.ts'])
    renderTree({ projectDir: lowerRoot })
    await waitForTree()

    await lanesSettleOn([{ path: 'src/a/b.ts', status: 'modified' }])
  })

  it('leaves out a sibling folder whose name only starts with the project name', async () => {
    serve(WIN_ROOT, GIT_TOPLEVEL, ['project/a.ts', 'project-other/b.ts'])
    renderTree({ projectDir: WIN_ROOT })
    await waitForTree()

    await lanesSettleOn([{ path: 'a.ts', status: 'modified' }])
  })
})

describe('PierreWorkspaceTreeImpl — git status on a POSIX gateway', () => {
  it('matches a root spelled with two leading slashes byte for byte', async () => {
    serve('//srv/repo/project', '//srv/repo', ['project/a.ts', 'PROJECT/b.ts'])
    renderTree({ projectDir: '//srv/repo/project' })
    await waitForTree()

    await lanesSettleOn([{ path: 'a.ts', status: 'modified' }])
  })

  it('keeps the exact, case-sensitive match and a backslash inside a file name', async () => {
    serve('/repo/project', '/repo', [
      'project/a.ts',
      'project/we\\ird.ts',
      'project-other/b.ts',
      'Project/c.ts',
    ])
    renderTree({ projectDir: '/repo/project' })
    await waitForTree()

    await lanesSettleOn([
      { path: 'a.ts', status: 'modified' },
      { path: 'we\\ird.ts', status: 'modified' },
    ])
  })
})
