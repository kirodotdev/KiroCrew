/**
 * First run's chapters write the host's flags, so they wait for the host's own
 * answer: a browser whose first-run state read failed and that holds no flags
 * of its own must not replay first run from an empty localStorage.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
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
const NO_INSTANCES = {
  instances: [], reason: 'no_instances', retry: 'ask' as const, can_restore: true, terminal_restore: true,
  loaded: null, interrupted: '',
}
const loadChoice = () => screen.queryByRole('button', { name: 'Load memory from another Crew instance' })
const memoryStep = () => screen.queryByRole('heading', { name: 'Bring your memory' })
const pressContinue = () => fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
/** Pick your look, then About you, then Continue: the memory step if it is offered, else the tour. */
const pastAboutYou = async () => {
  await screen.findByText('Pick your look', {}, chapterReady())
  pressContinue()
  await screen.findByRole('heading', { name: 'Tell Kiro about you' })
  pressContinue()
  await waitFor(() => expect(screen.queryByRole('heading', { name: 'Tell Kiro about you' })).toBeNull())
}
const firstRunOwed = (client: QueryClient) => act(() => { client.setQueryData(['theme-boot'], { onboarded: false }) })

describe('the memory load has a first-run step of its own, after About you', () => {
  beforeEach(() => {
    vi.spyOn(api, 'memoryCloudRestoreInstances').mockResolvedValue(NO_INSTANCES)
    themeState.themeBootRead = true
    themeState.importOnboarded = true
  })

  it('is not part of the look step, and is counted only once the host says first run is owed', async () => {
    const list = vi.spyOn(api, 'memoryCloudRestoreInstances')
    const { queryClient } = renderWithProviders(<App />, { route: '/chat' })
    await ownerAnswered(queryClient)
    await screen.findByText('Pick your look', {}, chapterReady())
    // Older gateways can answer boot without a completion flag.
    act(() => { queryClient.setQueryData(['theme-boot'], { color: 'kiro' }) })
    expect(screen.getByText('Customize · 1 of 2')).toBeInTheDocument()
    firstRunOwed(queryClient)
    expect(await screen.findByText('Customize · 1 of 3')).toBeInTheDocument()
    // The look step holds no memory control, and nothing was asked of the gateway yet.
    expect(loadChoice()).toBeNull()
    expect(screen.queryByText(RESTORE_COMMAND)).toBeNull()
    expect(list).not.toHaveBeenCalled()
  })

  it('opens under its own heading with the load and the terminal command, and closes when first run is no longer owed', async () => {
    const list = vi.spyOn(api, 'memoryCloudRestoreInstances')
    const { queryClient } = renderWithProviders(<App />, { route: '/chat' })
    await ownerAnswered(queryClient)
    firstRunOwed(queryClient)
    await pastAboutYou()
    expect(memoryStep()).toBeInTheDocument()
    expect(screen.getByText('Customize · 3 of 3')).toBeInTheDocument()
    expect(screen.queryByText('Pick your look')).toBeNull()
    // The confirmed owner reads durable status without opening the picker.
    expect(loadChoice()).toBeInTheDocument()
    const command = await screen.findByText(RESTORE_COMMAND, { selector: 'code' })
    expect(command.closest('button, a, form')).toBeNull()
    expect(list).toHaveBeenCalledTimes(1)
    act(() => { queryClient.setQueryData(['theme-boot'], { onboarded: true }) })
    await waitFor(() => expect(memoryStep()).toBeNull())
    expect(loadChoice()).toBeNull()
    expect(screen.queryByText(RESTORE_COMMAND)).toBeNull()
  })

  it.each([false, null])('stays hidden with owner answer %s even when first run is due', async owner => {
    vi.spyOn(api, 'viewerOwnerOk').mockResolvedValue(owner)
    const { queryClient } = renderWithProviders(<App />, { route: '/chat' })
    firstRunOwed(queryClient)
    await ownerAnswered(queryClient, owner)
    expect(screen.queryByText(/Customize · \d of 3/)).toBeNull()
    expect(memoryStep()).toBeNull()
    expect(loadChoice()).toBeNull()
    expect(api.memoryCloudRestoreInstances).not.toHaveBeenCalled()
  })

  it('withholds the step in a relayed pane even if its forwarded session is the owner', async () => {
    vi.spyOn(basePath, 'isRelayedPane').mockReturnValue(true)
    const { queryClient } = renderWithProviders(<App />, { route: '/chat' })
    firstRunOwed(queryClient)
    await screen.findByText('Customize · 1 of 2', {}, chapterReady())
    await pastAboutYou()
    expect(memoryStep()).toBeNull()
    expect(loadChoice()).toBeNull()
    expect(api.memoryCloudRestoreInstances).not.toHaveBeenCalled()
  })

  it('closes the step if a previously successful owner check fails', async () => {
    const { queryClient } = renderWithProviders(<App />, { route: '/chat' })
    firstRunOwed(queryClient)
    await pastAboutYou()
    await screen.findByText(RESTORE_COMMAND)
    vi.spyOn(api, 'viewerOwnerOk').mockRejectedValue(new Error('Owner check unavailable'))
    await act(async () => { await queryClient.invalidateQueries({ queryKey: ['shared-crew', 'viewer', 'owner-ok'] }) })
    await waitFor(() => expect(memoryStep()).toBeNull())
    expect(loadChoice()).toBeNull()
    expect(screen.queryByText(RESTORE_COMMAND)).toBeNull()
  })

  it.each(['mc-start-onboarding', 'mc-start-import'])('is not part of a replay started by %s even if first run is still due', async event => {
    vi.spyOn(api, 'onboardingImportScan').mockResolvedValue({ sources: [], skipped: [], merge_only: true })
    vi.spyOn(api, 'onboardingImportState').mockResolvedValue({ ok: true })
    const { queryClient } = renderWithProviders(<App />, { route: '/chat' })
    firstRunOwed(queryClient)
    await screen.findByText('Customize · 1 of 3', {}, chapterReady())
    act(() => { window.dispatchEvent(new CustomEvent(event, { detail: { continueOnboarding: true } })) })
    if (event === 'mc-start-import') await waitFor(() => expect(api.onboardingImportState).toHaveBeenCalledWith({ completed: true }))
    await screen.findByText('Customize · 1 of 2', {}, chapterReady())
    await pastAboutYou()
    expect(memoryStep()).toBeNull()
    expect(loadChoice()).toBeNull()
    expect(api.memoryCloudRestoreInstances).not.toHaveBeenCalled()
  })

  it('skipping the step loads nothing', async () => {
    const list = vi.spyOn(api, 'memoryCloudRestoreInstances')
    const load = vi.spyOn(api, 'memoryCloudRestore')
    const { queryClient } = renderWithProviders(<App />, { route: '/chat' })
    firstRunOwed(queryClient)
    await pastAboutYou()
    await screen.findByText(RESTORE_COMMAND)
    fireEvent.click(screen.getByRole('button', { name: 'Skip all setup and onboarding' }))
    await waitFor(() => expect(memoryStep()).toBeNull())
    expect(loadChoice()).toBeNull()
    expect(list).toHaveBeenCalledTimes(1)
    expect(load).not.toHaveBeenCalled()
  })

  it('Continue leaves the step for the tour with nothing loaded, and Back returns to About you', async () => {
    const load = vi.spyOn(api, 'memoryCloudRestore')
    const { queryClient } = renderWithProviders(<App />, { route: '/chat' })
    firstRunOwed(queryClient)
    await pastAboutYou()
    expect(memoryStep()).toBeInTheDocument()
    // The app shell behind the scrim has a Back of its own; this is the step's.
    fireEvent.click(within(screen.getByRole('dialog', { name: 'Customize Kiro Crew' })).getByRole('button', { name: 'Back' }))
    expect(await screen.findByRole('heading', { name: 'Tell Kiro about you' })).toBeInTheDocument()
    expect(screen.getByText('Customize · 2 of 3')).toBeInTheDocument()
    pressContinue()
    await waitFor(() => expect(memoryStep()).toBeInTheDocument())
    pressContinue()
    await waitFor(() => expect(memoryStep()).toBeNull())
    expect(screen.queryByRole('heading', { name: 'Tell Kiro about you' })).toBeNull()
    expect(localStorage.getItem('mc-onboarding-step')).toBe('3')
    expect(localStorage.getItem('mc-onboarding-memory')).toBeNull()
    expect(load).not.toHaveBeenCalled()
  })

  it('comes back to the step after a reload, which a staged load asks for', async () => {
    localStorage.setItem('mc-onboarding-step', '2')
    localStorage.setItem('mc-onboarding-memory', '1')
    vi.spyOn(api, 'memoryCloudRestoreInstances').mockResolvedValue({
      ...NO_INSTANCES, reason: '', retry: '', status: 'completed', instanceId: 'a'.repeat(32), importedRecords: 12,
    })
    const { queryClient } = renderWithProviders(<App />, { route: '/chat' })
    firstRunOwed(queryClient)
    await waitFor(() => expect(memoryStep()).toBeInTheDocument(), chapterReady())
    expect(await screen.findByRole('heading', { name: 'Import complete' })).toBeInTheDocument()
    expect(screen.getByTestId('memory-load')).toHaveTextContent('Records imported: 12')
  })
})
