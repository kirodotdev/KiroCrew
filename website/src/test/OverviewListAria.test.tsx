/** The Skills and Steering list panes use roles their rows can satisfy.
 *
 *  Each row is a `role="button"` with `aria-current` for the open one. A
 *  `role="listbox"` owns only `option` children, so the old container failed
 *  axe's `aria-required-children` (critical): a screen reader announced an
 *  empty list box with buttons inside it. The container is a labelled group,
 *  and no listbox is left holding rows that are not options.
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const mockApi = vi.hoisted(() => ({
  skills: vi.fn(),
  skill: vi.fn(),
  skillsPending: vi.fn(),
  steeringFiles: vi.fn(),
  steeringFile: vi.fn(),
}))
vi.mock('../api/client', () => ({ api: mockApi, ApiError: class ApiError extends Error {} }))
vi.mock('../providers', () => ({ useProvider: () => ({ labels: { pluginRegistryName: 'Packages' } }) }))
vi.mock('../components/SkillDirectoryBrowser', () => ({ default: () => <div>browser</div> }))
vi.mock('../components/MarkdownRenderer', () => ({ default: ({ content }: { content: string }) => <div>{content}</div> }))

import SkillsTab from '../pages/overview/SkillsTab'
import SteeringTab from '../pages/overview/SteeringTab'

function mount(el: React.ReactElement) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
  return render(<QueryClientProvider client={qc}><MemoryRouter>{el}</MemoryRouter></QueryClientProvider>)
}

beforeEach(() => {
  Object.values(mockApi).forEach(m => m.mockReset())
  mockApi.skills.mockResolvedValue([
    { key: 'triage', name: 'triage', description: 'Sort issues', source: 'kirocrew', loaded_by_agents: [] },
    { key: 'notes', name: 'notes', description: 'Draft notes', source: 'kirocrew', loaded_by_agents: [] },
  ])
  mockApi.skillsPending.mockResolvedValue([])
  mockApi.skill.mockResolvedValue({ name: 'triage', content: '---\nname: triage\n---\nbody', hash: 'h' })
  mockApi.steeringFiles.mockResolvedValue({
    files: [
      { key: 'user/a.md', name: 'a.md', rel: 'a.md', source: 'user', path: '~/.kiro/steering/a.md', size: 1, description: 'A', inclusion: 'always' },
      { key: 'user/b.md', name: 'b.md', rel: 'b.md', source: 'user', path: '~/.kiro/steering/b.md', size: 1, description: 'B', inclusion: 'always' },
    ],
    roots: [{ source: 'user', path: '~/.kiro/steering', exists: true }],
    project: '', project_key: '', project_state: 'none',
  })
  mockApi.steeringFile.mockResolvedValue({ key: 'user/a.md', content: 'x', path: '~/.kiro/steering/a.md', source: 'user' })
})

describe('Skills and Steering list panes', () => {
  it('groups the Skills rows and leaves no listbox without options', async () => {
    mount(<SkillsTab />)
    const group = await screen.findByRole('group', { name: 'Skills' })
    await waitFor(() => expect(within(group).getAllByRole('button', { name: /^Select / })).toHaveLength(2))
    expect(screen.queryByRole('listbox', { name: 'Skills' })).toBeNull()
  })

  it('groups the Steering rows and leaves no listbox without options', async () => {
    mount(<SteeringTab />)
    const group = await screen.findByRole('group', { name: 'Steering files' })
    await waitFor(() => expect(within(group).getAllByRole('button', { name: /^Select / })).toHaveLength(2))
    expect(screen.queryByRole('listbox', { name: 'Steering files' })).toBeNull()
  })
})
