import { describe, it, expect, vi, afterEach } from 'vitest'
import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { CustomThemeRow } from '../pages/settings/CustomThemeRow'
import { renderWithProviders } from './helpers'
import { api, ApiError } from '../api/client'
import type { ThemeEntry } from '../hooks/useTheme'
import type { ThemeRefreshResult } from '../api/client/themes'

const INSTALLED: ThemeEntry = {
  value: 'custom-lcars',
  label: '🖖 LCARS',
  custom: true,
  installed: true,
  refreshable: true,
  sourceRecorded: true,
  sourceLabel: 'https://github.com/o/lcars',
}

function result(refresh: Partial<ThemeRefreshResult['refresh']>): ThemeRefreshResult {
  return {
    ok: true,
    slug: 'lcars',
    refresh: { type: 'github', previous_commit: 'a'.repeat(40), commit: 'b'.repeat(40), changed: true, ...refresh },
  }
}

function renderRow(theme: ThemeEntry = INSTALLED, listed = true) {
  const handlers = { onEdit: vi.fn(), onDelete: vi.fn(), onRefreshed: vi.fn(async () => listed) }
  const { rerender } = renderWithProviders(<CustomThemeRow theme={theme} catalogUpdatedAt={1} {...handlers} />)
  /** The catalog lands again (a Retry or a background refetch succeeded). */
  const catalogLands = (at: number) => rerender(<CustomThemeRow theme={theme} catalogUpdatedAt={at} {...handlers} />)
  return { ...handlers, catalogLands }
}

/** A promise the test settles by hand, so the busy state is observed deterministically. */
function deferred<T>() {
  let resolve!: (v: T) => void
  const promise = new Promise<T>((r) => { resolve = r })
  return { promise, resolve }
}

afterEach(() => {
  vi.restoreAllMocks()
})

describe('CustomThemeRow', () => {
  it('offers Refresh with the recorded source only for a refreshable installed pack', () => {
    renderRow()
    const refresh = screen.getByRole('button', { name: 'Refresh' })
    expect(refresh).toHaveAttribute('title', 'Fetch this theme again from https://github.com/o/lcars')
    expect(screen.queryByRole('button', { name: 'Edit' })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Delete' })).toBeInTheDocument()
  })

  it('shows no Refresh for an editor-created theme', () => {
    renderRow({ value: 'custom-sunset', label: '🌇 Sunset', custom: true, installed: false })
    expect(screen.queryByRole('button', { name: 'Refresh' })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Edit' })).toBeInTheDocument()
  })

  it('shows no Refresh and no hint for a pack uploaded as a zip', () => {
    renderRow({ ...INSTALLED, refreshable: false, sourceLabel: undefined })
    expect(screen.queryByRole('button', { name: 'Refresh' })).not.toBeInTheDocument()
    expect(screen.queryByText(/install it once more/i)).not.toBeInTheDocument()
  })

  it('explains how to enable Refresh for a pack installed before sources were recorded', () => {
    renderRow({ ...INSTALLED, refreshable: false, sourceRecorded: false, sourceLabel: undefined })
    expect(screen.queryByRole('button', { name: 'Refresh' })).not.toBeInTheDocument()
    expect(screen.getByText('Install it once more from its source to enable Refresh')).toBeInTheDocument()
  })

  it('refreshes, holds the row while it runs, then reports the new commit and refetches', async () => {
    const user = userEvent.setup()
    const pending = deferred<ThemeRefreshResult>()
    const spy = vi.spyOn(api, 'refreshTheme').mockReturnValue(pending.promise)
    const { onRefreshed, onDelete } = renderRow()

    await user.click(screen.getByRole('button', { name: 'Refresh' }))

    expect(spy).toHaveBeenCalledWith('lcars')
    const busy = await screen.findByRole('button', { name: 'Refreshing…' })
    expect(busy).toHaveAttribute('aria-busy', 'true')
    expect(screen.getByRole('button', { name: 'Delete' })).toBeDisabled()
    await user.click(screen.getByRole('button', { name: 'Delete' }))
    expect(onDelete).not.toHaveBeenCalled()

    pending.resolve(result({ commit: '0123456789abcdef0123456789abcdef01234567' }))

    expect(await screen.findByText('Updated to 0123456')).toBeInTheDocument()
    expect(onRefreshed).toHaveBeenCalledTimes(1)
    expect(screen.getByRole('button', { name: 'Delete' })).not.toBeDisabled()
  })

  it('says so when the pack was updated but the theme list could not be refetched', async () => {
    const user = userEvent.setup()
    vi.spyOn(api, 'refreshTheme').mockResolvedValue(result({ commit: 'c'.repeat(40) }))
    const { onRefreshed, catalogLands } = renderRow(INSTALLED, false)
    await user.click(screen.getByRole('button', { name: 'Refresh' }))
    expect(await screen.findByText('Could not refresh the theme list. It is out of date.')).toBeInTheDocument()
    expect(screen.getByText('Updated to ccccccc')).toBeInTheDocument()
    expect(onRefreshed).toHaveBeenCalledTimes(1)

    // Once the catalog loads again, the picker's notice is the only one: the
    // row drops its copy and keeps saying what the refresh did.
    catalogLands(2)
    expect(screen.queryByText('Could not refresh the theme list. It is out of date.')).not.toBeInTheDocument()
    expect(screen.getByText('Updated to ccccccc')).toBeInTheDocument()
  })

  it('shows no stale-list notice when the refetch succeeded', async () => {
    const user = userEvent.setup()
    vi.spyOn(api, 'refreshTheme').mockResolvedValue(result({ changed: false }))
    renderRow()
    await user.click(screen.getByRole('button', { name: 'Refresh' }))
    expect(await screen.findByText('Already up to date')).toBeInTheDocument()
    expect(screen.queryByText('Could not refresh the theme list. It is out of date.')).not.toBeInTheDocument()
  })

  it('says when the pack was already up to date', async () => {
    const user = userEvent.setup()
    vi.spyOn(api, 'refreshTheme').mockResolvedValue(result({ changed: false }))
    renderRow()
    await user.click(screen.getByRole('button', { name: 'Refresh' }))
    expect(await screen.findByText('Already up to date')).toBeInTheDocument()
  })

  it('says Updated for a folder source, which has no commit', async () => {
    const user = userEvent.setup()
    vi.spyOn(api, 'refreshTheme').mockResolvedValue(
      result({ type: 'local', path: '/srv/lcars', previous_commit: null, commit: null }),
    )
    renderRow({ ...INSTALLED, sourceLabel: '/srv/lcars' })
    await user.click(screen.getByRole('button', { name: 'Refresh' }))
    expect(await screen.findByText('Updated')).toBeInTheDocument()
  })

  it('shows the server refusal inline and does not refetch', async () => {
    const user = userEvent.setup()
    vi.spyOn(api, 'refreshTheme').mockRejectedValue(
      new ApiError(409, 'the source now holds a differently named theme; install it as a new theme instead'),
    )
    const { onRefreshed } = renderRow()
    await user.click(screen.getByRole('button', { name: 'Refresh' }))
    await waitFor(() => {
      expect(screen.getByText(/differently named theme/)).toBeInTheDocument()
    })
    expect(onRefreshed).not.toHaveBeenCalled()
    expect(screen.getByRole('button', { name: 'Refresh' })).toBeInTheDocument()
  })
})
