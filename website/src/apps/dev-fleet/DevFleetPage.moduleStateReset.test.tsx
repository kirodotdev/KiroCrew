/**
 * The page's notice state is reset before every test by the setup, not by each file.
 *
 * DevFleetPage keeps its latest action failure in module state, so a failure that lands
 * while the page is unmounted is still shown when the user comes back. The page
 * registers its reset with `lib/moduleStateReset` and `integration/setup.ts` runs it
 * before each test, so a file that never calls the reset itself still starts clean. The two
 * tests run in order: the first leaves a failure behind, the second must not see it.
 * Neither calls `__resetDevFleetNoticesForTests`.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { screen, waitFor, fireEvent, within, act } from '@testing-library/react'
import { renderWithProviders } from '../../test/helpers'

import DevFleetPage from './DevFleetPage'

const res = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status })

const FLEET = {
  base_branch: 'main',
  worktrees: [
    { name: 'main', is_main: true, running: false, has_dist: true, behind: 0, branch: 'main', is_live: true },
    {
      name: 'wt-a', is_main: false, running: false, has_dist: true, behind: 0,
      // Any fixed time: no assertion reads the row's UPDATED label.
      branch: 'feat/a', path: '/w/wt-a', last_updated_at: 1_700_000_000,
    },
  ],
}

function installFetch(rebase: () => Promise<Response>) {
  vi.spyOn(globalThis, 'fetch').mockImplementation((url, opts) => {
    const u = typeof url === 'string' ? url : url instanceof URL ? url.toString() : (url as Request).url
    const post = String((opts as RequestInit | undefined)?.method || '').toUpperCase() === 'POST'
    if (u.includes('/rebase') && post) return rebase()
    if (u.includes('/fleet')) return Promise.resolve(res(FLEET))
    if (u.includes('/disk')) return Promise.resolve(res({ total_mb: 51200 }))
    return Promise.resolve(res({}))
  })
}

async function renderAndWaitForRow() {
  const view = renderWithProviders(<DevFleetPage />, { route: '/dev-fleet' })
  await waitFor(() => expect(screen.getByText('wt-a')).toBeInTheDocument(), { timeout: 4000 })
  return view
}

describe('DevFleetPage notice state between tests', () => {
  beforeEach(() => { vi.restoreAllMocks() })

  it('keeps a failed action in module state after the page unmounts', async () => {
    installFetch(() => Promise.reject(new Error('rebase endpoint down')))
    const view = await renderAndWaitForRow()
    fireEvent.click(screen.getByLabelText('More actions'))
    fireEvent.click(within(await screen.findByRole('menu')).getByText('Rebase onto base branch'))
    const dialog = await screen.findByRole('dialog')
    await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: 'Rebase' })) })
    await waitFor(() => expect(screen.getByTestId('devfleet-action-error')).toHaveTextContent('rebase endpoint down'))
    view.unmount()
    // Mounting again in the same test seeds the notice from module state: that state
    // is what the next test must not inherit.
    await renderAndWaitForRow()
    expect(screen.getByTestId('devfleet-action-error')).toHaveTextContent('rebase endpoint down')
  })

  it('starts the next test with no failure from the test before', async () => {
    installFetch(() => Promise.resolve(res({ ok: true, head: 'aaaaaaa' })))
    await renderAndWaitForRow()
    expect(screen.queryByText('rebase endpoint down')).toBeNull()
  })
})
