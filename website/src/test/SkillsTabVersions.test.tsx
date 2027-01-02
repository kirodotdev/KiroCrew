import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor, fireEvent, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'

/* ── Mocks: must run before importing the component ── */
const mockApi = vi.hoisted(() => ({
  skills: vi.fn(),
  skill: vi.fn(),
  skillsPending: vi.fn(),
  skillPendingDetail: vi.fn(),
  approvePendingSkill: vi.fn(),
  skillVersions: vi.fn(),
}))
vi.mock('../api/client', () => ({ api: mockApi }))

vi.mock('../providers', () => ({
  useProvider: () => ({ labels: { pluginRegistryName: 'Packages' } }),
}))

vi.mock('../components/SkillDirectoryBrowser', () => ({
  default: () => <div data-testid="dir-browser">browser</div>,
}))

vi.mock('../components/MarkdownRenderer', () => ({
  default: ({ content }: { content: string }) => <div data-testid="md">{content}</div>,
}))

import SkillsTab from '../pages/overview/SkillsTab'
import { namedCeiling } from './namedCeiling'

/** The skills list answers, the selection lands on a skill, and its versions query draws. */
const VERSIONS_ROW_DRAWS = () => namedCeiling('VERSIONS_ROW_DRAWS', 5000)
/** Opening a pending row enables its detail query, whose body draws. */
const PENDING_DETAIL_DRAWS = () => namedCeiling('PENDING_DETAIL_DRAWS', 5000)
/** The approval answers, its invalidations run, and the versions query reads again. */
const APPROVAL_SETTLES = () => namedCeiling('APPROVAL_SETTLES', 5000)

const ALPHA = {
  key: 'auto/alpha-check',
  name: 'auto/alpha-check',
  description: 'Alpha',
  source: 'kirocrew',
  inject_on_trigger: true,
  size_bytes: 300,
  deliveries: 1,
}
const BETA = { ...ALPHA, key: 'auto/beta-check', name: 'auto/beta-check', description: 'Beta', size_bytes: 400 }

const SAVED_AT = '2026-12-01T08:00:00+00:00'

const PENDING_ROW = {
  slug: 'fresh-skill',
  name: 'auto/fresh-skill',
  description: 'brand new procedure',
  has_scripts: false,
  kind: 'new',
  target: null,
  base_version: null,
}

function mount() {
  mockApi.skills.mockResolvedValue([ALPHA, BETA])
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter><SkillsTab /></MemoryRouter>
    </QueryClientProvider>,
  )
}

beforeEach(() => {
  vi.resetAllMocks()
  mockApi.skill.mockResolvedValue({ name: 'x', content: '---\nname: x\n---\nbody' })
  mockApi.skillsPending.mockResolvedValue({ pending: [] })
  mockApi.skillVersions.mockImplementation((key: string) =>
    Promise.resolve({
      current_version: 3,
      versions: key === BETA.key
        ? [{ version: 2, saved_at: SAVED_AT }, { version: 1, saved_at: SAVED_AT }]
        : [{ version: 1, saved_at: SAVED_AT }],
    }),
  )
})

describe('saved versions on the Skills page', () => {
  it('shows one row of each kind for the selected skill as the selection moves', async () => {
    /* The versions row sits beside the injection row under one parent, and each is
       keyed by the skill: two equal keys there leave stale rows behind on a change. */
    mount()
    expect(await screen.findByTestId('skill-versions', {}, VERSIONS_ROW_DRAWS())).toHaveTextContent('1')

    fireEvent.click(screen.getAllByText(BETA.key)[0])

    await waitFor(
      () => expect(within(screen.getByTestId('skill-versions')).getByText('2')).toBeInTheDocument(),
      VERSIONS_ROW_DRAWS(),
    )
    expect(screen.getAllByTestId('skill-versions')).toHaveLength(1)
    expect(screen.getAllByRole('switch', { name: /inject full content on match/i })).toHaveLength(1)
    expect(mockApi.skillVersions).toHaveBeenCalledWith(BETA.key)
  })

  it('reads the versions again after an approval, which saves the replaced text as one', async () => {
    mockApi.skillsPending.mockResolvedValue({ pending: [PENDING_ROW] })
    mockApi.skillPendingDetail.mockResolvedValue({
      name: PENDING_ROW.name,
      content: 'step one',
      scripts: [],
      content_sha256: 'c'.repeat(64),
    })
    mockApi.approvePendingSkill.mockResolvedValue({ ok: true, name: PENDING_ROW.name })
    mount()
    await screen.findByTestId('skill-versions', {}, VERSIONS_ROW_DRAWS())
    const reads = mockApi.skillVersions.mock.calls.length

    fireEvent.click(await screen.findByText('Review'))
    await screen.findByText(/step one/, {}, PENDING_DETAIL_DRAWS())
    fireEvent.click(screen.getByText('Approve').closest('button')!)

    await waitFor(() => expect(mockApi.approvePendingSkill).toHaveBeenCalled(), APPROVAL_SETTLES())
    await waitFor(
      () => expect(mockApi.skillVersions.mock.calls.length).toBeGreaterThan(reads),
      APPROVAL_SETTLES(),
    )
  })
})
