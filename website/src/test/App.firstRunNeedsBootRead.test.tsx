/**
 * First run's chapters write the host's flags, so they wait for the host's own
 * answer: a browser whose first-run state read failed and that holds no flags
 * of its own must not replay first run from an empty localStorage.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { fireEvent, screen, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import type { QueryClient } from '@tanstack/react-query'
import { namedCeiling } from './namedCeiling'

const themeState = {
  colorTheme: 'kiro',
  theme: 'dark' as const,
  mode: 'dark' as const,
  // A new browser: no flag of its own says first run is done.
  onboarded: false,
  importOnboarded: false,
  themeBootReady: true,
  themeBootRead: false,
  themes: [],
  allThemes: [],
  markOnboarded: vi.fn(),
  markImportOnboarded: vi.fn(),

  setColorTheme: vi.fn(),
  setMode: vi.fn(),
}

vi.mock('../hooks/useTheme', () => ({
  useTheme: () => themeState,
  ThemeProvider: ({ children }: { children: ReactNode }) => children,
}))

vi.mock('../pages/ChatPage', () => ({ default: () => <div data-testid="chat-page">ChatPage</div> }))
vi.mock('../pages/SystemPage', () => ({ default: () => null }))
vi.mock('../pages/ProjectsPage', () => ({ default: () => null }))
vi.mock('../pages/LogsPage', () => ({ default: () => null }))
vi.mock('../pages/KiroCrewAgentsPage', () => ({ default: () => null }))

import { renderWithProviders } from './helpers'
import App from '../App'
import { api } from '../api/client'

const importChapterOpen = () => screen.queryByText(/bring your crew with you/i) !== null

const chapterReady = () => namedCeiling('FIRST_RUN_CHAPTER_READY', 5000)
const ownerAnswered = (client: QueryClient, owner: boolean | null = true) =>
  waitFor(() => expect(client.getQueryData(['shared-crew', 'viewer', 'owner-ok'])).toBe(owner), chapterReady())

beforeEach(() => {
  localStorage.clear()
  themeState.themeBootRead = false
  themeState.importOnboarded = false
  themeState.markOnboarded.mockClear()
  // The owner's tab, so only the boot read decides (`useViewerIsNotOwner`).
  vi.spyOn(api, 'viewerOwnerOk').mockResolvedValue(true)
})
afterEach(() => { vi.restoreAllMocks() })

describe('first run and the first-run state read', () => {
  it('stays closed when the read failed and this browser has no flags', async () => {
    const { queryClient } = renderWithProviders(<App />, { route: '/chat' })
    await ownerAnswered(queryClient)
    await screen.findByTestId('chat-page')
    expect(importChapterOpen()).toBe(false)
  })

  it('closes the tour seeded from this browser\'s flags when the read failed', async () => {
    localStorage.setItem('mc-import-onboarded', '1')
    themeState.importOnboarded = true
    const { queryClient } = renderWithProviders(<App />, { route: '/chat' })
    await ownerAnswered(queryClient)
    await screen.findByTestId('chat-page')
    await waitFor(() => expect(screen.queryByText(/choose a mode, a color theme/i)).toBeNull())
    expect(themeState.markOnboarded).not.toHaveBeenCalled()
  })

  it('opens once the host answers that first run is due', async () => {
    themeState.themeBootRead = true
    vi.spyOn(api, 'onboardingImportScan').mockResolvedValue({
      sources: [{ id: 'codex', name: 'Codex', detected: true, detail: 'synthetic', categories: [] }],
      skipped: [], merge_only: true,
    })
    const { queryClient } = renderWithProviders(<App />, { route: '/chat' })
    await ownerAnswered(queryClient)
    await screen.findByText(/bring your crew with you/i, {}, chapterReady())
  })
})

it('continues from About you to the tour without querying or importing Crew memory', async () => {
  themeState.themeBootRead = true
  themeState.importOnboarded = true
  const list = vi.spyOn(api, 'memoryCloudRestoreInstances')
  const load = vi.spyOn(api, 'memoryCloudRestore')
  const { queryClient } = renderWithProviders(<App />, { route: '/chat' })
  await ownerAnswered(queryClient)
  await screen.findByText('Pick your look', {}, chapterReady())
  fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
  await screen.findByRole('heading', { name: 'Tell Kiro about you' })
  fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
  await waitFor(() => expect(localStorage.getItem('mc-onboarding-step')).toBe('3'))
  expect(screen.queryByRole('heading', { name: 'Bring your memory' })).toBeNull()
  expect(list).not.toHaveBeenCalled()
  expect(load).not.toHaveBeenCalled()
})
