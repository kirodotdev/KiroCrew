import { MemoryRouter } from 'react-router-dom'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within, act } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import React from 'react'

// A failed favorites save is reported once, under the form the editor keeps
// open, and not a second time by the page's dashboard-config banner.
const { server, updateDashboardConfigMock } = vi.hoisted(() => {
  // `favorites` is the list as saved, which another tab may change after this
  // page read it; `readFails` refuses reads after the page's first.
  // `otherSaves` are lists other tabs save, one landing just before each of this
  // page's writes. A write naming a base list that is no longer saved is refused
  // as the server refuses it.
  const server: { refuse: boolean; hold: Promise<void> | null; favorites: unknown[]; reads: number; readFails: boolean; otherSaves: unknown[][] } = { refuse: false, hold: null, favorites: [], reads: 0, readFails: false, otherSaves: [] }
  return {
    server,
    updateDashboardConfigMock: vi.fn(async (body: { session_favorites?: unknown[]; session_favorites_base?: unknown[] }) => {
      const { ApiError } = await import('../api/apiError')
      if (server.hold) await server.hold
      if (server.refuse) throw new ApiError(500, 'failed', JSON.stringify({ error: 'failed', code: 'dashboard_config_write_failed' }))
      const other = server.otherSaves.shift()
      if (other) server.favorites = other
      if (body.session_favorites_base && JSON.stringify(body.session_favorites_base) !== JSON.stringify(server.favorites)) {
        throw new ApiError(409, 'changed', JSON.stringify({ error: 'the saved favorites changed since they were read', code: 'session_favorites_changed' }))
      }
      if (body.session_favorites) server.favorites = body.session_favorites
      return { ok: true }
    }),
  }
})

const FAVORITE = { label: 'Review', agent: '', agent_kind: '', model: 'auto', reasoning_effort: '', memory_mode: '' }

vi.mock('../api/client', () => ({
  api: {
    dashboardConfig: async () => {
      server.reads += 1
      if (server.readFails && server.reads > 1) throw new Error('config read failed')
      return { restore_sessions: false, restore_window_minutes: 30, merge_queued_messages: false, widget_density: 'more', session_favorites: [...server.favorites] }
    },
    voiceConfig: () => Promise.resolve({ enabled: false, voice: 'Ruth', engine: 'neural', rate: '100%', autoSpeak: false, aws_profile: '', region: '' }),
    sttConfig: () => Promise.resolve({ enabled: false, provider: '', model: '', available: false, streaming: false, transcribe_region: '', transcribe_profile: '', language_code: 'en-US', models: {}, language_codes: [] }),
    kirocrewConfig: () => Promise.resolve({}),
    models: () => Promise.resolve([{ model_name: 'auto', description: 'Default' }]),
    patchConfig: () => Promise.resolve({}),
    updateDashboardConfig: updateDashboardConfigMock,
    tipsStatus: () => Promise.resolve({ enabled_config: true, opted_out: false }),
    featureVideoStatus: () => Promise.resolve({ enabled: true, download_enabled: false, release: 'r1', cached: 0, total: 0, downloading: null }),
  },
}))

vi.mock('../hooks/useTheme', async importOriginal => ({
  ...await importOriginal<typeof import('../hooks/useTheme')>(),
  useTheme: () => ({ theme: 'dark', colorTheme: 'default', themeVersion: 0 }),
}))

import { ChatPanel } from '../pages/settings/ChatPanel'
import { api } from '../api/client'
import { UIModeProvider } from '../hooks/useUIMode'
import { Provider } from 'react-redux'
import { createTestStore } from './helpers'

function renderFavorites() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(<MemoryRouter initialEntries={['/settings?tab=chat&sub=favorite-sessions']}><Provider store={createTestStore()}><QueryClientProvider client={qc}><UIModeProvider><ChatPanel /></UIModeProvider></QueryClientProvider></Provider></MemoryRouter>)
}

/** Remove the one favorite through its row menu, which saves the list at once. */
async function removeTheFavorite() {
  const more = await screen.findByLabelText('More actions for Review')
  await waitFor(() => expect(more).not.toBeDisabled())
  fireEvent.pointerDown(more, { button: 0, pointerType: 'mouse' })
  const remove = await screen.findByRole('menuitem', { name: 'Remove favorite' })
  // The save reads the saved list before it writes, and starts the write once
  // that read resolves: run the click in an async act so that start lands inside it.
  await act(async () => { fireEvent.click(remove) })
}

describe('ChatPanel settings -- favorite sessions', () => {
  beforeEach(() => {
    updateDashboardConfigMock.mockClear()
    server.refuse = false
    server.hold = null
    server.favorites = [FAVORITE]
    server.reads = 0
    server.readFails = false
    server.otherSaves = []
  })

  it('shows the empty state only after the dashboard config returns an empty list', async () => {
    server.favorites = []
    let failRead!: (error: Error) => void
    const read = vi.spyOn(api, 'dashboardConfig').mockImplementationOnce(() =>
      new Promise((_resolve, reject) => { failRead = reject }),
    )
    renderFavorites()
    const add = await screen.findByTestId('session-favorite-add')
    await waitFor(() => expect(read).toHaveBeenCalledTimes(1))
    expect(add).toBeDisabled()
    expect(screen.queryByText(/^No favorites yet/)).toBeNull()

    await act(async () => { failRead(new Error('config read failed')) })
    const failure = await screen.findByText('Failed to load dashboard config.')
    expect(add).toBeDisabled()
    expect(screen.queryByText(/^No favorites yet/)).toBeNull()

    const bannerRow = failure.closest('[role="alert"]')!.parentElement!
    fireEvent.click(within(bannerRow).getByRole('button', { name: 'Retry' }))
    expect(await screen.findByText(/^No favorites yet/)).toBeInTheDocument()
    expect(add).toBeEnabled()
  })

  it('a change is applied to the list as saved, keeping a favorite another tab added', async () => {
    renderFavorites()
    await screen.findByLabelText('More actions for Review')
    // Another tab saves a second favorite; this page still shows only Review.
    const other = { ...FAVORITE, label: 'From another tab' }
    server.favorites = [FAVORITE, other]
    await removeTheFavorite()
    await waitFor(() => expect(updateDashboardConfigMock).toHaveBeenCalledWith({ session_favorites: [other], session_favorites_base: [FAVORITE, other] }))
    expect(await screen.findByText('From another tab')).toBeInTheDocument()
  })

  it('a favorite another tab saves between this page reading the list and writing it survives', async () => {
    renderFavorites()
    await screen.findByLabelText('More actions for Review')
    const other = { ...FAVORITE, label: 'From another tab' }
    server.otherSaves = [[FAVORITE, other]]
    await removeTheFavorite()
    // The first write was built on [Review] and is refused; the change is made
    // again on the list the other tab left.
    await waitFor(() => expect(updateDashboardConfigMock).toHaveBeenCalledTimes(2))
    expect(updateDashboardConfigMock).toHaveBeenLastCalledWith({ session_favorites: [other], session_favorites_base: [FAVORITE, other] })
    await waitFor(() => expect(server.favorites).toEqual([other]))
    expect(await screen.findByText('From another tab')).toBeInTheDocument()
    expect(screen.getByTestId('session-favorites-editor').querySelector('[role="alert"]')).toBeNull()
    expect(screen.queryByText('Failed to save dashboard config')).toBeNull()
  })

  it('a save that keeps losing to other tabs fails once, under the list, and writes nothing', async () => {
    renderFavorites()
    await screen.findByLabelText('More actions for Review')
    const others = [1, 2, 3].map(n => [FAVORITE, { ...FAVORITE, label: `Other ${n}` }])
    server.otherSaves = [...others]
    await removeTheFavorite()
    const editor = screen.getByTestId('session-favorites-editor')
    await waitFor(() => expect(editor.querySelector('[role="alert"]')?.textContent ?? '').not.toBe(''))
    expect(updateDashboardConfigMock).toHaveBeenCalledTimes(3)
    expect(server.favorites).toEqual(others[2])
    expect(screen.queryByText('Failed to save dashboard config')).toBeNull()
  })

  it('a failed read of the saved list writes nothing and says so under the list', async () => {
    server.readFails = true
    renderFavorites()
    await removeTheFavorite()
    const editor = screen.getByTestId('session-favorites-editor')
    await waitFor(() => expect(editor.querySelector('[role="alert"]')?.textContent ?? '').toContain('config read failed'))
    expect(updateDashboardConfigMock).not.toHaveBeenCalled()
    expect(screen.getByTestId('session-favorite-0')).toBeInTheDocument()
    // Said once, there: the page did not lose its config, so it shows no load
    // banner and keeps its controls working.
    expect(screen.queryByText(/Failed to load dashboard config/)).toBeNull()
    expect(screen.queryByText('Failed to save dashboard config')).toBeNull()
    expect(screen.getByLabelText('More actions for Review')).not.toBeDisabled()
    expect(screen.getByLabelText('Edit favorite')).not.toBeDisabled()
  })

  it('reports a failed favorites save on the page banner once the editor has been left', async () => {
    server.refuse = true
    let release = () => {}
    server.hold = new Promise<void>(resolve => { release = resolve })
    renderFavorites()
    await removeTheFavorite()
    await waitFor(() => expect(updateDashboardConfigMock).toHaveBeenCalledWith({ session_favorites: [], session_favorites_base: [FAVORITE] }))
    // Leave for another Chat page while the save is still in flight...
    fireEvent.click(await screen.findByRole('option', { name: 'Transcript' }))
    await waitFor(() => expect(screen.queryByTestId('session-favorites-editor')).toBeNull())
    release()
    // ...so the editor's own notice is gone, and the banner says it instead.
    expect(await screen.findByText('Failed to save dashboard config')).toBeInTheDocument()
  })

  it('reports a failed favorites save on the page banner after leaving and coming back before it fails', async () => {
    server.refuse = true
    let release = () => {}
    server.hold = new Promise<void>(resolve => { release = resolve })
    renderFavorites()
    await removeTheFavorite()
    await waitFor(() => expect(updateDashboardConfigMock).toHaveBeenCalledWith({ session_favorites: [], session_favorites_base: [FAVORITE] }))
    // Leave while the save is in flight, then come back: the editor on screen
    // now is a new one, which never started that save and cannot report it.
    fireEvent.click(await screen.findByRole('option', { name: 'Transcript' }))
    await waitFor(() => expect(screen.queryByTestId('session-favorites-editor')).toBeNull())
    fireEvent.click(await screen.findByRole('option', { name: 'Favorite sessions' }))
    const editor = await screen.findByTestId('session-favorites-editor')
    release()
    expect(await screen.findByText('Failed to save dashboard config')).toBeInTheDocument()
    expect(editor.querySelector('[role="alert"]')).toBeNull()
  })

  it('reports a failed favorites save once, under the list', async () => {
    server.refuse = true
    renderFavorites()
    await removeTheFavorite()
    await waitFor(() => expect(updateDashboardConfigMock).toHaveBeenCalledWith({ session_favorites: [], session_favorites_base: [FAVORITE] }))
    const editor = screen.getByTestId('session-favorites-editor')
    // The editor's own notice, under the list it kept on screen...
    await waitFor(() => expect(editor.querySelector('[role="alert"]')?.textContent ?? '').not.toBe(''))
    expect(screen.getByTestId('session-favorite-0')).toBeInTheDocument()
    // ...and not the page banner beside it: the mutation's failure hook runs
    // before the editor's own catch, so a banner would already be here.
    expect(screen.queryByText('Failed to save dashboard config')).toBeNull()
  })

  it('saves the list without a notice when the server accepts it', async () => {
    renderFavorites()
    await removeTheFavorite()
    await waitFor(() => expect(updateDashboardConfigMock).toHaveBeenCalledWith({ session_favorites: [], session_favorites_base: [FAVORITE] }))
    await waitFor(() => expect(screen.getByTestId('session-favorites-editor').querySelector('[role="alert"]')).toBeNull())
    expect(screen.queryByText('Failed to save dashboard config')).toBeNull()
  })
})
