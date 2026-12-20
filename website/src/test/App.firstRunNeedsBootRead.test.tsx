/**
 * First run's chapters write the host's flags, so they wait for the host's own
 * answer: a browser whose first-run state read failed and that holds no flags
 * of its own must not replay first run from an empty localStorage.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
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
import * as basePath from '../lib/basePath'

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

const RESTORE_COMMAND = 'kirocrew setup --restore-memory NEW_HOME_NAME'
const loadChoice = () => screen.queryByRole('button', { name: 'Load memory from another Crew instance' })

describe('the memory load and its terminal note on the first Customize step', () => {
  beforeEach(() => {
    vi.spyOn(api, 'memoryCloudRestoreInstances').mockResolvedValue({ instances: [], reason: 'no_instances', loaded: null, interrupted: '' })
    themeState.themeBootRead = true
    themeState.importOnboarded = true
  })

  it('needs an explicit incomplete host flag, offers the load and keeps the terminal command', async () => {
    const list = vi.spyOn(api, 'memoryCloudRestoreInstances')
    const { queryClient } = renderWithProviders(<App />, { route: '/chat' })
    await ownerAnswered(queryClient)
    await screen.findByText('Pick your look', {}, chapterReady())
    // Older gateways can answer boot without a completion flag.
    act(() => { queryClient.setQueryData(['theme-boot'], { color: 'kiro' }) })
    expect(screen.queryByText(RESTORE_COMMAND)).toBeNull()
    expect(loadChoice()).toBeNull()
    expect(list).not.toHaveBeenCalled()
    act(() => { queryClient.setQueryData(['theme-boot'], { onboarded: false }) })
    const command = await screen.findByText(RESTORE_COMMAND, { selector: 'code' })
    expect(command.closest('button, a, form')).toBeNull()
    expect(screen.getByText(/in your own terminal on the host/i)).toHaveTextContent('creates a separate home without changing the running gateway')
    // The confirmed owner can now read durable status without opening the picker.
    expect(loadChoice()).toBeInTheDocument()
    expect(list).toHaveBeenCalledTimes(1)
    act(() => { queryClient.setQueryData(['theme-boot'], { onboarded: true }) })
    await waitFor(() => expect(screen.queryByText(RESTORE_COMMAND)).toBeNull())
    expect(loadChoice()).toBeNull()
  })

  it.each([false, null])('stays hidden with owner answer %s even when first run is due', async owner => {
    vi.spyOn(api, 'viewerOwnerOk').mockResolvedValue(owner)
    const { queryClient } = renderWithProviders(<App />, { route: '/chat' })
    act(() => { queryClient.setQueryData(['theme-boot'], { onboarded: false }) })
    await ownerAnswered(queryClient, owner)
    expect(screen.queryByText(RESTORE_COMMAND)).toBeNull()
    expect(loadChoice()).toBeNull()
    expect(api.memoryCloudRestoreInstances).not.toHaveBeenCalled()
  })

  it('withholds the load and the command in a relayed pane even if its forwarded session is the owner', async () => {
    vi.spyOn(basePath, 'isRelayedPane').mockReturnValue(true)
    const { queryClient } = renderWithProviders(<App />, { route: '/chat' })
    act(() => { queryClient.setQueryData(['theme-boot'], { onboarded: false }) })
    await screen.findByText('Pick your look', {}, chapterReady())
    expect(screen.queryByText(RESTORE_COMMAND)).toBeNull()
    expect(loadChoice()).toBeNull()
    expect(api.memoryCloudRestoreInstances).not.toHaveBeenCalled()
  })

  it('hides the load and the command if a previously successful owner check fails', async () => {
    const { queryClient } = renderWithProviders(<App />, { route: '/chat' })
    act(() => { queryClient.setQueryData(['theme-boot'], { onboarded: false }) })
    await screen.findByText(RESTORE_COMMAND, {}, chapterReady())
    vi.spyOn(api, 'viewerOwnerOk').mockRejectedValue(new Error('Owner check unavailable'))
    await act(async () => { await queryClient.invalidateQueries({ queryKey: ['shared-crew', 'viewer', 'owner-ok'] }) })
    await waitFor(() => expect(screen.queryByText(RESTORE_COMMAND)).toBeNull())
    expect(loadChoice()).toBeNull()
  })

  it.each(['mc-start-onboarding', 'mc-start-import'])('hides the handoff on %s even if first run is still due', async event => {
    vi.spyOn(api, 'onboardingImportScan').mockResolvedValue({ sources: [], skipped: [], merge_only: true })
    vi.spyOn(api, 'onboardingImportState').mockResolvedValue({ ok: true })
    const { queryClient } = renderWithProviders(<App />, { route: '/chat' })
    act(() => { queryClient.setQueryData(['theme-boot'], { onboarded: false }) })
    await screen.findByText(RESTORE_COMMAND, {}, chapterReady())
    act(() => { window.dispatchEvent(new CustomEvent(event, { detail: { continueOnboarding: true } })) })
    if (event === 'mc-start-import') await waitFor(() => expect(api.onboardingImportState).toHaveBeenCalledWith({ completed: true }))
    await screen.findByText('Pick your look', {}, chapterReady())
    expect(screen.queryByText(RESTORE_COMMAND)).toBeNull()
    expect(loadChoice()).toBeNull()
  })

  it('skipping the step loads nothing', async () => {
    const list = vi.spyOn(api, 'memoryCloudRestoreInstances')
    const load = vi.spyOn(api, 'memoryCloudRestore')
    const { queryClient } = renderWithProviders(<App />, { route: '/chat' })
    act(() => { queryClient.setQueryData(['theme-boot'], { onboarded: false }) })
    await screen.findByText(RESTORE_COMMAND, {}, chapterReady())
    fireEvent.click(screen.getByRole('button', { name: 'Skip all setup and onboarding' }))
    await waitFor(() => expect(loadChoice()).toBeNull())
    expect(list).toHaveBeenCalledTimes(1)
    expect(load).not.toHaveBeenCalled()
  })
})
