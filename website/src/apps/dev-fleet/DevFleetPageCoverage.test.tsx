/**
 * DevFleetPage — coverage for the interaction paths the smoke suite leaves
 * cold: row-action side effects (pod up/down/restart/open, rebase, remove),
 * the detail panel's rich payload, sync/provision poll terminal states, the
 * prune failure branches, the make-live error banner, and the small render
 * helpers (relative time buckets, unknown PR state, legacy toggle).
 *
 * Every test drives the real component through fetch, so a route that stops
 * being called (or starts being called with the wrong shape) fails here.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { screen, waitFor, fireEvent, within, act } from '@testing-library/react'
import { renderWithProviders } from '../../test/helpers'

import DevFleetPage, { __resetDevFleetNoticesForTests } from './DevFleetPage'

type Body = Record<string, unknown> | unknown[] | null
type RouteHandler = (u: string, opts?: RequestInit) => Response | Promise<Response> | null

const res = (body: Body, status = 200) => new Response(JSON.stringify(body), { status })

/**
 * Install a fetch double. `handler` gets first refusal on every URL; returning
 * null falls through to the shared /fleet + /disk defaults, which every test
 * needs and none of them is about.
 */
function installFetch(fleet: Body, handler?: RouteHandler) {
  return vi.spyOn(globalThis, 'fetch').mockImplementation((url, opts) => {
    const u = typeof url === 'string' ? url : url instanceof URL ? url.toString() : (url as Request).url
    const custom = handler?.(u, opts as RequestInit | undefined)
    if (custom) return Promise.resolve(custom)
    if (u.includes('/fleet')) return Promise.resolve(res(fleet))
    if (u.includes('/disk')) return Promise.resolve(res({ total_mb: 51200 }))
    return Promise.resolve(res({}))
  })
}

const isPost = (opts?: RequestInit) => String(opts?.method || '').toUpperCase() === 'POST'
const nowSec = () => Math.floor(Date.now() / 1000)

const MAIN_ROW = { name: 'main', is_main: true, running: false, has_dist: true, behind: 0, branch: 'main', is_live: true }

/** A non-main row that is built, idle, and eligible for every row action. */
const readyRow = (over: Record<string, unknown> = {}) => ({
  name: 'wt-a', is_main: false, running: false, has_dist: true, behind: 0,
  branch: 'feat/a', path: '/w/wt-a', last_updated_at: nowSec(), ...over,
})

const fleetOf = (...worktrees: Record<string, unknown>[]) => ({ base_branch: 'main', worktrees })

function renderPage() {
  return renderWithProviders(<DevFleetPage />, { route: '/dev-fleet' })
}

// DevFleetPage's ToastHost schedules a 4s (7s for errors) window.setTimeout to
// auto-dismiss each toast, and its effect cleanup only drops the listener -- it
// never clears those timers. Every test here that raises a toast therefore
// leaves a pending callback that calls setToasts long after the test ends; once
// vitest tears the environment down, that callback hits a torn-down global and
// throws "ReferenceError: window is not defined" as an UNHANDLED error. Vitest
// reports every test as passing and still exits non-zero, so this fails CI
// without failing a test.
//
// Fake timers keep those callbacks off the real clock and clearAllTimers drops
// the pending ones at teardown. `shouldAdvanceTime` keeps the clock moving on
// its own so waitFor and the polling effects behave as they do with real timers.
beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true })
  // The latest action failure is module state (survives unmount by design);
  // do not let one test's failure seed the next test's page.
  __resetDevFleetNoticesForTests()
})
afterEach(() => {
  vi.clearAllTimers()
  vi.useRealTimers()
})

/** Wait for the first paint of the fleet table. */
async function waitForRow(name: string) {
  await waitFor(() => expect(screen.getByText(name)).toBeInTheDocument(), { timeout: 4000 })
}

/** Open a non-main row's portaled actions menu and return it. */
async function openRowMenu() {
  fireEvent.click(screen.getByLabelText('More actions'))
  return within(await screen.findByRole('menu'))
}

describe('DevFleetPage row rendering helpers', () => {
  beforeEach(() => { vi.restoreAllMocks() })

  it('surfaces the inferred main checkout once above the fleet', async () => {
    installFetch({
      ...fleetOf(MAIN_ROW),
      main_repo: '/Users/dev/work/KiroCrew',
      main_repo_inferred: true,
    })
    renderPage()
    const note = await screen.findByTestId('inferred-main-checkout')
    expect(note).toHaveTextContent('The primary checkout this fleet is discovered from')
    expect(note).toHaveTextContent('/Users/dev/work/KiroCrew')
    expect(screen.getAllByTestId('inferred-main-checkout')).toHaveLength(1)
  })

  it('renders each relative-time bucket for the UPDATED column', async () => {
    // relTime() is fmtRelative's narrow style, so the column reads the
    // locale's own words: 5m ago / 3d ago / 2mo ago in English.
    installFetch(fleetOf(
      MAIN_ROW,
      readyRow({ name: 'wt-mins', path: '/w/1', last_updated_at: nowSec() - 300 }),
      readyRow({ name: 'wt-days', path: '/w/2', last_updated_at: nowSec() - 3 * 86400 }),
      readyRow({ name: 'wt-months', path: '/w/3', last_updated_at: nowSec() - 70 * 86400 }),
    ))
    renderPage()
    await waitForRow('wt-mins')
    expect(screen.getByText('5m ago')).toBeInTheDocument()
    expect(screen.getByText('3d ago')).toBeInTheDocument()
    expect(screen.getByText('2mo ago')).toBeInTheDocument()
  })

  it('renders an ellipsis PR pill for a state the UI does not model, and still sorts', async () => {
    // Two non-main rows force the comparator to run, so prRank sees the
    // unknown state too — it must rank with the PR-less rows rather than throw.
    installFetch(fleetOf(
      readyRow({ name: 'wt-open', path: '/w/1', pr: { number: 1, state: 'OPEN', url: 'https://example.test/pr/1' } }),
      readyRow({ name: 'wt-weird', path: '/w/2', pr: { number: 2, state: 'SOMETHING_NEW', url: 'https://example.test/pr/2' } }),
    ))
    renderPage()
    await waitForRow('wt-weird')
    expect(screen.getByText('\u2026')).toBeInTheDocument()
    expect(screen.getByText('open')).toBeInTheDocument()
  })

  it('hides legacy worktrees behind a toggle that reveals them on click', async () => {
    installFetch(fleetOf(MAIN_ROW, readyRow({ name: 'wt-old', path: '/w/old', legacy: true })))
    renderPage()
    await waitFor(() => expect(screen.getByText(/legacy worktrees hidden/)).toBeInTheDocument(), { timeout: 4000 })
    expect(screen.queryByText('wt-old')).toBeNull()
    fireEvent.click(screen.getByText(/legacy worktrees hidden/))
    expect(screen.getByText('wt-old')).toBeInTheDocument()
    expect(screen.getByText(/Hide 1 legacy worktrees/)).toBeInTheDocument()
  })

  it('offers Open plus the pod lifecycle menu items for a running, built worktree', async () => {
    installFetch(fleetOf(MAIN_ROW, readyRow({ running: true, health: 200 })))
    renderPage()
    await waitForRow('wt-a')
    expect(screen.getByText('Open')).toBeInTheDocument()
    const menu = await openRowMenu()
    expect(menu.getByText('Restart pod')).toBeInTheDocument()
    expect(menu.getByText('Stop pod')).toBeInTheDocument()
    // Spin up is the mutually exclusive one — the pod is already running.
    expect(menu.queryByText('Spin up pod')).toBeNull()
  })
})

describe('DevFleetPage portaled popovers', () => {
  beforeEach(() => { vi.restoreAllMocks() })

  it('closes the row menu on a scroll, because its position is fixed', async () => {
    installFetch(fleetOf(MAIN_ROW, readyRow()))
    renderPage()
    await waitForRow('wt-a')
    fireEvent.click(screen.getByLabelText('More actions'))
    expect(await screen.findByRole('menu')).toBeInTheDocument()
    fireEvent.scroll(window)
    await waitFor(() => expect(screen.queryByRole('menu')).toBeNull())
  })

  it('closes the confirm popover on a resize and on Cancel', async () => {
    installFetch(fleetOf(MAIN_ROW))
    renderPage()
    await waitFor(() => expect(screen.getByText('Pull+Build')).toBeInTheDocument(), { timeout: 4000 })
    const trigger = screen.getByText('Pull+Build').closest('button') as HTMLButtonElement

    fireEvent.click(trigger)
    expect(await screen.findByRole('dialog', { name: 'Pull + Build main' })).toBeInTheDocument()
    fireEvent.resize(window)
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())

    fireEvent.click(trigger)
    const pop = await screen.findByRole('dialog', { name: 'Pull + Build main' })
    fireEvent.click(within(pop).getByText('Cancel'))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  })
})

describe('DevFleetPage detail panel', () => {
  beforeEach(() => { vi.restoreAllMocks() })

  const DETAIL = {
    branch: 'feat/a',
    design_docs: ['docs/rfc-a.md', 'docs/rfc-b.md'],
    commits: [{ hash: 'abc1234', subject: 'add the thing', when: '2 days ago' }],
    disk_mb: 512,
    pod_running: true,
    pod_port: 7791,
    own_commits: 1,
    real_dirty: true,
  }

  it('renders design docs, commits and the pod-log control from the detail payload', async () => {
    installFetch(fleetOf(MAIN_ROW, readyRow({ running: true, health: 200 })), (u) => {
      if (u.includes('/worktree?name=')) return res(DETAIL)
      if (u.includes('/pod/logs')) return res({ ok: true, logs: 'pod line one\npod line two' })
      return null
    })
    renderPage()
    await waitForRow('wt-a')
    fireEvent.click(screen.getByLabelText('Expand'))

    await waitFor(() => expect(screen.getByText('docs/rfc-a.md')).toBeInTheDocument(), { timeout: 4000 })
    expect(screen.getByText('docs/rfc-b.md')).toBeInTheDocument()
    expect(screen.getByText('abc1234')).toBeInTheDocument()
    expect(screen.getByText('add the thing')).toBeInTheDocument()
    expect(screen.getByText('2 days ago')).toBeInTheDocument()
    expect(screen.getByText(/Disk:\s*512\s*MB/)).toBeInTheDocument()

    // The pod-log control only exists while the pod is running.
    fireEvent.click(screen.getByText('Load pod logs'))
    await waitFor(() => expect(screen.getByText(/pod line one/)).toBeInTheDocument())
    // Second click collapses without refetching.
    fireEvent.click(screen.getByText('Hide logs'))
    await waitFor(() => expect(screen.queryByText(/pod line one/)).toBeNull())
  })

  it('reports a pod-log failure instead of rendering an empty panel', async () => {
    installFetch(fleetOf(MAIN_ROW, readyRow({ running: true, health: 200 })), (u) => {
      if (u.includes('/worktree?name=')) return res(DETAIL)
      if (u.includes('/pod/logs')) return res({ ok: false, error: 'journalctl unavailable' })
      return null
    })
    renderPage()
    await waitForRow('wt-a')
    fireEvent.click(screen.getByLabelText('Expand'))
    await waitFor(() => expect(screen.getByText('Load pod logs')).toBeInTheDocument(), { timeout: 4000 })
    fireEvent.click(screen.getByText('Load pod logs'))
    await waitFor(() => expect(screen.getByText('journalctl unavailable')).toBeInTheDocument())
  })

  it('reports a pod-log transport failure', async () => {
    installFetch(fleetOf(MAIN_ROW, readyRow({ running: true, health: 200 })), (u) => {
      if (u.includes('/worktree?name=')) return res(DETAIL)
      if (u.includes('/pod/logs')) return Promise.reject(new Error('log stream refused'))
      return null
    })
    renderPage()
    await waitForRow('wt-a')
    fireEvent.click(screen.getByLabelText('Expand'))
    await waitFor(() => expect(screen.getByText('Load pod logs')).toBeInTheDocument(), { timeout: 4000 })
    fireEvent.click(screen.getByText('Load pod logs'))
    await waitFor(() => expect(screen.getByText('log stream refused')).toBeInTheDocument())
  })

  it('surfaces a detail fetch failure on the row instead of an empty panel', async () => {
    installFetch(fleetOf(MAIN_ROW, readyRow()), (u) => {
      if (u.includes('/worktree?name=')) return Promise.reject(new Error('detail backend down'))
      return null
    })
    renderPage()
    await waitForRow('wt-a')
    fireEvent.click(screen.getByLabelText('Expand'))
    await waitFor(() => expect(screen.getByText('detail backend down')).toBeInTheDocument(), { timeout: 4000 })
  })
})

describe('DevFleetPage remove worktree', () => {
  beforeEach(() => { vi.restoreAllMocks() })

  it('removes an empty worktree after the non-destructive confirm copy', async () => {
    const removeBodies: string[] = []
    installFetch(fleetOf(MAIN_ROW, readyRow()), (u, opts) => {
      if (u.includes('/worktree/remove')) { removeBodies.push(String(opts?.body)); return res({ ok: true }) }
      if (u.includes('/worktree?name=')) return res({ branch: 'feat/a', own_commits: 0, real_dirty: false })
      return null
    })
    renderPage()
    await waitForRow('wt-a')
    fireEvent.click(screen.getByLabelText('Expand'))
    await waitFor(() => expect(screen.getByText('Remove')).toBeInTheDocument(), { timeout: 4000 })
    fireEvent.click(screen.getByText('Remove'))

    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText(/Empty worktree/)).toBeInTheDocument()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Remove' }))
    await waitFor(() => expect(screen.getByText('Removed wt-a')).toBeInTheDocument())
    // An empty checkout needs no --force.
    expect(removeBodies[0]).toContain('"force":false')
  })

  it('forces removal of unmerged work only behind the Delete anyway confirm, and reports refusal', async () => {
    const removeBodies: string[] = []
    installFetch(fleetOf(MAIN_ROW, readyRow()), (u, opts) => {
      if (u.includes('/worktree/remove')) { removeBodies.push(String(opts?.body)); return res({ ok: false, error: 'worktree is locked' }) }
      if (u.includes('/worktree?name=')) return res({ branch: 'feat/a', own_commits: 4, real_dirty: true })
      return null
    })
    renderPage()
    await waitForRow('wt-a')
    fireEvent.click(screen.getByLabelText('Expand'))
    await waitFor(() => expect(screen.getByText('Remove')).toBeInTheDocument(), { timeout: 4000 })
    fireEvent.click(screen.getByText('Remove'))

    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText(/Has unmerged work/)).toBeInTheDocument()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Delete anyway' }))
    await waitFor(() => expect(screen.getByText('worktree is locked')).toBeInTheDocument())
    expect(removeBodies[0]).toContain('"force":true')
  })

  it('discards untracked scratch when the only dirt is untracked files', async () => {
    // dirty_tracked === false && dirty_untracked > 0 -> the row is removable by
    // discarding those files, so the remove POST must authorize it.
    const removeBodies: string[] = []
    installFetch(fleetOf(MAIN_ROW, readyRow()), (u, opts) => {
      if (u.includes('/worktree/remove')) { removeBodies.push(String(opts?.body)); return res({ ok: true }) }
      if (u.includes('/worktree?name=')) return res({
        branch: 'feat/a', own_commits: 1, real_dirty: true,
        dirty_tracked: false, dirty_untracked: 3, dirty_untracked_paths: ['a.py', 'b.md', 'c.mjs'],
      })
      return null
    })
    renderPage()
    await waitForRow('wt-a')
    fireEvent.click(screen.getByLabelText('Expand'))
    await waitFor(() => expect(screen.getByText('Remove')).toBeInTheDocument(), { timeout: 4000 })
    fireEvent.click(screen.getByText('Remove'))

    const dialog = await screen.findByRole('dialog')
    // COMPOSITION GUARD (UX blocker): this tree carries unmerged commits AND
    // untracked scratch, and the request still sends force -- so the confirm
    // must state BOTH stakes. If the discard sentence ever replaces the
    // unmerged-work warning again, a permanent branch deletion reads as
    // harmless cleanup and this assertion fails.
    expect(within(dialog).getByText(/removing DELETES permanently/i)).toBeInTheDocument()
    expect(within(dialog).getByText(/also discards untracked files/i)).toBeInTheDocument()
    // and it names the files it would destroy
    expect(within(dialog).getByText(/a\.py, b\.md, c\.mjs/)).toBeInTheDocument()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Delete anyway' }))
    await waitFor(() => expect(screen.getByText('Removed wt-a')).toBeInTheDocument())
    const body = JSON.parse(removeBodies[0])
    // The exact displayed list travels with the request -- consent covers those
    // specific files, and the server refuses unless the set still matches.
    expect(body.discard_untracked_paths).toEqual(['a.py', 'b.md', 'c.mjs'])
  })

  it('does NOT discard when a tracked file is modified (guard must not regress)', async () => {
    // dirty_tracked === true is unfinished work — no discard is offered, so the
    // remove POST omits discard_untracked_paths and the backend keeps protecting it.
    const removeBodies: string[] = []
    installFetch(fleetOf(MAIN_ROW, readyRow()), (u, opts) => {
      if (u.includes('/worktree/remove')) { removeBodies.push(String(opts?.body)); return res({ ok: true }) }
      if (u.includes('/worktree?name=')) return res({
        branch: 'feat/a', own_commits: 1, real_dirty: true,
        dirty_tracked: true, dirty_untracked: 0, dirty_untracked_paths: [],
      })
      return null
    })
    renderPage()
    await waitForRow('wt-a')
    fireEvent.click(screen.getByLabelText('Expand'))
    await waitFor(() => expect(screen.getByText('Remove')).toBeInTheDocument(), { timeout: 4000 })
    fireEvent.click(screen.getByText('Remove'))

    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Delete anyway' }))
    await waitFor(() => expect(screen.getByText('Removed wt-a')).toBeInTheDocument())
    const body = JSON.parse(removeBodies[0])
    // No discard is offered for tracked dirt, so the field must be ABSENT
    // entirely (undefined serializes away) -- not sent as false.
    expect('discard_untracked_paths' in body).toBe(false)
  })

  it('does NOT offer a discard when the untracked list is truncated', async () => {
    // The server caps the path list at 20 and refuses a partial consent, so a
    // count (35) that exceeds the returned paths (20) is an INCOMPLETE list: the
    // UI must not offer the affordance at all. Sending it would promise a
    // destruction the backend rejects, and the confirm must not claim discard.
    const removeBodies: string[] = []
    const paths20 = Array.from({ length: 20 }, (_, i) => `scratch${i}.tmp`)
    installFetch(fleetOf(MAIN_ROW, readyRow()), (u, opts) => {
      if (u.includes('/worktree/remove')) { removeBodies.push(String(opts?.body)); return res({ ok: true }) }
      if (u.includes('/worktree?name=')) return res({
        branch: 'feat/a', own_commits: 1, real_dirty: true,
        dirty_tracked: false, dirty_untracked: 35, dirty_untracked_paths: paths20,
      })
      return null
    })
    renderPage()
    await waitForRow('wt-a')
    fireEvent.click(screen.getByLabelText('Expand'))
    await waitFor(() => expect(screen.getByText('Remove')).toBeInTheDocument(), { timeout: 4000 })
    fireEvent.click(screen.getByText('Remove'))

    const dialog = await screen.findByRole('dialog')
    // Unmerged work is still disclosed; the discard sentence must be absent.
    expect(within(dialog).getByText(/removing DELETES permanently/i)).toBeInTheDocument()
    expect(within(dialog).queryByText(/also discards untracked files/i)).toBeNull()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Delete anyway' }))
    await waitFor(() => expect(screen.getByText('Removed wt-a')).toBeInTheDocument())
    const body = JSON.parse(removeBodies[0])
    expect('discard_untracked_paths' in body).toBe(false)
  })

  it('reports a transport failure on the removal', async () => {
    installFetch(fleetOf(MAIN_ROW, readyRow()), (u) => {
      if (u.includes('/worktree/remove')) return Promise.reject(new Error('remove endpoint down'))
      if (u.includes('/worktree?name=')) return res({ branch: 'feat/a', shipped: true })
      return null
    })
    renderPage()
    await waitForRow('wt-a')
    fireEvent.click(screen.getByLabelText('Expand'))
    await waitFor(() => expect(screen.getByText('Remove')).toBeInTheDocument(), { timeout: 4000 })
    fireEvent.click(screen.getByText('Remove'))
    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Remove' }))
    await waitFor(() => expect(screen.getByText('remove endpoint down')).toBeInTheDocument())
  })

  it('abandons the removal when the confirm is cancelled', async () => {
    let removeCalls = 0
    installFetch(fleetOf(MAIN_ROW, readyRow()), (u) => {
      if (u.includes('/worktree/remove')) { removeCalls++; return res({ ok: true }) }
      if (u.includes('/worktree?name=')) return res({ branch: 'feat/a', shipped: true })
      return null
    })
    renderPage()
    await waitForRow('wt-a')
    fireEvent.click(screen.getByLabelText('Expand'))
    await waitFor(() => expect(screen.getByText('Remove')).toBeInTheDocument(), { timeout: 4000 })
    fireEvent.click(screen.getByText('Remove'))

    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText(/PR merged/)).toBeInTheDocument()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(removeCalls).toBe(0)
  })
})

describe('DevFleetPage rebase', () => {
  beforeEach(() => { vi.restoreAllMocks() })

  async function confirmRebase() {
    const menu = await openRowMenu()
    fireEvent.click(menu.getByText('Rebase onto base branch'))
    const dialog = await screen.findByRole('dialog')
    // The confirm resolves the page's pending askConfirm promise; its continuation sets the busy
    // flag a microtask later, so the click runs in an async act.
    await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: 'Rebase' })) })
  }

  it('shows the new HEAD inline on success and clears it when dismissed', async () => {
    installFetch(fleetOf(MAIN_ROW, readyRow()), (u, opts) => {
      if (u.includes('/rebase') && isPost(opts)) return res({ ok: true, head: 'deadbeefcafe', ahead: 2, behind: 0 })
      return null
    })
    renderPage()
    await waitForRow('wt-a')
    await confirmRebase()
    // Toast and inline row marker both carry the short HEAD.
    await waitFor(() => expect(screen.getAllByText('Rebased (HEAD deadbee)').length).toBeGreaterThan(0))
    fireEvent.click(screen.getByLabelText('Dismiss'))
    await waitFor(() => expect(screen.queryByLabelText('Dismiss')).toBeNull())
  })

  it('reports an aborted rebase distinctly from a hard failure', async () => {
    installFetch(fleetOf(MAIN_ROW, readyRow()), (u, opts) => {
      if (u.includes('/rebase') && isPost(opts)) return res({ ok: false, conflict: true })
      return null
    })
    renderPage()
    await waitForRow('wt-a')
    await confirmRebase()
    await waitFor(() => expect(screen.getByText('Conflicts \u2014 aborted')).toBeInTheDocument())
    expect(screen.getByText('Rebase conflicts')).toBeInTheDocument()
    // The row's own notice (the page-level action error carries a Dismiss too).
    fireEvent.click(within(screen.getByTestId('rebase-error-wt-a')).getByLabelText('Dismiss'))
    await waitFor(() => expect(screen.queryByTestId('rebase-error-wt-a')).toBeNull())
  })

  it('surfaces the server error text for a failed rebase', async () => {
    installFetch(fleetOf(MAIN_ROW, readyRow()), (u, opts) => {
      if (u.includes('/rebase') && isPost(opts)) return res({ ok: false, error: 'dirty working tree' })
      return null
    })
    renderPage()
    await waitForRow('wt-a')
    await confirmRebase()
    await waitFor(() => expect(screen.getAllByText('dirty working tree').length).toBeGreaterThan(0))
    fireEvent.click(within(screen.getByTestId('rebase-error-wt-a')).getByLabelText('Dismiss'))
    await waitFor(() => expect(screen.queryByTestId('rebase-error-wt-a')).toBeNull())
  })

  it('reports a transport failure without leaving an inline marker behind', async () => {
    installFetch(fleetOf(MAIN_ROW, readyRow()), (u, opts) => {
      if (u.includes('/rebase') && isPost(opts)) return Promise.reject(new Error('rebase endpoint down'))
      return null
    })
    renderPage()
    await waitForRow('wt-a')
    await confirmRebase()
    await waitFor(() => expect(screen.getByText('rebase endpoint down')).toBeInTheDocument())
    // A throw produces no verdict, so the row carries no rebase marker; the
    // failure is reported by the page-level action notice instead.
    expect(screen.queryByTestId('rebase-error-wt-a')).toBeNull()
    expect(screen.getByTestId('devfleet-action-error')).toHaveTextContent('rebase endpoint down')
  })

  it('does not touch the branch when the rebase confirm is cancelled', async () => {
    let rebaseCalls = 0
    installFetch(fleetOf(MAIN_ROW, readyRow()), (u, opts) => {
      if (u.includes('/rebase') && isPost(opts)) { rebaseCalls++; return res({ ok: true, head: 'aaaaaaa' }) }
      return null
    })
    renderPage()
    await waitForRow('wt-a')
    const menu = await openRowMenu()
    fireEvent.click(menu.getByText('Rebase onto base branch'))
    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(rebaseCalls).toBe(0)
  })
})

describe('DevFleetPage pod actions', () => {
  beforeEach(() => { vi.restoreAllMocks() })

  function stubWindowOpen() {
    const fake = { opener: {} as unknown, location: { href: '' }, close: vi.fn() }
    vi.spyOn(window, 'open').mockReturnValue(fake as unknown as Window)
    return fake
  }

  it('opens the pod in a severed tab once the URL comes back', async () => {
    const fake = stubWindowOpen()
    installFetch(fleetOf(MAIN_ROW, readyRow({ running: true, health: 200 })), (u, opts) => {
      if (u === '/api/apps/dev-fleet/pod-token' && isPost(opts)) return res({ ok: true, url: 'https://pod.example.test/?k=1' })
      return null
    })
    renderPage()
    await waitForRow('wt-a')
    fireEvent.click(screen.getByText('Open'))
    await waitFor(() => expect(fake.location.href).toBe('https://pod.example.test/?k=1'))
    // The pod runs worktree code under test — it must not keep a handle back.
    expect(fake.opener).toBeNull()
  })

  it('closes the blank tab and reports the error when the mint fails', async () => {
    const fake = stubWindowOpen()
    installFetch(fleetOf(MAIN_ROW, readyRow({ running: true, health: 200 })), (u, opts) => {
      if (u === '/api/apps/dev-fleet/pod-token' && isPost(opts)) return res({ ok: false, error: 'mint refused' })
      return null
    })
    renderPage()
    await waitForRow('wt-a')
    fireEvent.click(screen.getByText('Open'))
    await waitFor(() => expect(screen.getByText('mint refused')).toBeInTheDocument())
    expect(fake.close).toHaveBeenCalled()
  })

  it('mints through the gateway and closes the blank tab when it refuses with a non-2xx', async () => {
    // The pod refuses a mint from the sandboxed backend (member_owner_token_refused),
    // so the token comes from the gateway's owner-only route. An auth refusal there
    // throws rather than answering in-band, and must not strand the blank tab.
    const fake = stubWindowOpen()
    const posted: string[] = []
    installFetch(fleetOf(MAIN_ROW, readyRow({ running: true, health: 200 })), (u, opts) => {
      if (u.includes('pod') && u.includes('token') && isPost(opts)) {
        posted.push(u)
        return res({ ok: false, error: 'owner only' }, 403)
      }
      return null
    })
    renderPage()
    await waitForRow('wt-a')
    fireEvent.click(screen.getByText('Open'))
    await waitFor(() => expect(fake.close).toHaveBeenCalled())
    expect(posted).toEqual(['/api/apps/dev-fleet/pod-token'])
    expect(fake.location.href).toBe('')
  })

  it('spins a pod up from the row menu and confirms it came up', async () => {
    const posted: string[] = []
    installFetch(fleetOf(MAIN_ROW, readyRow()), (u, opts) => {
      if (u === '/api/apps/dev-fleet/pod-up' && isPost(opts)) { posted.push(u); return res({ ok: true }) }
      return null
    })
    renderPage()
    await waitForRow('wt-a')
    const menu = await openRowMenu()
    fireEvent.click(menu.getByText('Spin up pod'))
    await waitFor(() => expect(screen.getByText('Pod up: wt-a')).toBeInTheDocument())
    expect(posted).toEqual(['/api/apps/dev-fleet/pod-up'])
  })

  it('reports a pod start failure with the server reason', async () => {
    installFetch(fleetOf(MAIN_ROW, readyRow()), (u, opts) => {
      if (u === '/api/apps/dev-fleet/pod-up' && isPost(opts)) return res({ ok: false, error: 'port 7791 in use' })
      return null
    })
    renderPage()
    await waitForRow('wt-a')
    const menu = await openRowMenu()
    fireEvent.click(menu.getByText('Spin up pod'))
    await waitFor(() => expect(screen.getByText('port 7791 in use')).toBeInTheDocument())
  })

  it('stops a running pod from the row menu', async () => {
    installFetch(fleetOf(MAIN_ROW, readyRow({ running: true, health: 200 })), (u, opts) => {
      if (u === '/api/apps/dev-fleet/pod-down' && isPost(opts)) return res({ ok: true })
      return null
    })
    renderPage()
    await waitForRow('wt-a')
    const menu = await openRowMenu()
    fireEvent.click(menu.getByText('Stop pod'))
    await waitFor(() => expect(screen.getByText('Stopped wt-a')).toBeInTheDocument())
  })

  it('restarts a running pod from the row menu', async () => {
    installFetch(fleetOf(MAIN_ROW, readyRow({ running: true, health: 200 })), (u, opts) => {
      if (u === '/api/apps/dev-fleet/pod-restart' && isPost(opts)) return res({ ok: true })
      return null
    })
    renderPage()
    await waitForRow('wt-a')
    const menu = await openRowMenu()
    fireEvent.click(menu.getByText('Restart pod'))
    await waitFor(() => expect(screen.getByText('Restarted wt-a')).toBeInTheDocument())
  })

  it('reports a transport failure from a pod action', async () => {
    installFetch(fleetOf(MAIN_ROW, readyRow({ running: true, health: 200 })), (u, opts) => {
      if (u === '/api/apps/dev-fleet/pod-down' && isPost(opts)) return Promise.reject(new Error('socket hang up'))
      return null
    })
    renderPage()
    await waitForRow('wt-a')
    const menu = await openRowMenu()
    fireEvent.click(menu.getByText('Stop pod'))
    await waitFor(() => expect(screen.getByText('socket hang up')).toBeInTheDocument())
  })

  it('falls back to a named window when the blank tab is blocked', async () => {
    // A blocked popup returns null, so there is no handle to point at the pod —
    // the URL has to be opened on its own, still without an opener.
    const openSpy = vi.spyOn(window, 'open').mockReturnValue(null)
    installFetch(fleetOf(MAIN_ROW, readyRow({ running: true, health: 200 })), (u, opts) => {
      if (u === '/api/apps/dev-fleet/pod-token' && isPost(opts)) return res({ ok: true, url: 'https://pod.example.test/late' })
      return null
    })
    renderPage()
    await waitForRow('wt-a')
    fireEvent.click(screen.getByText('Open'))
    await waitFor(() => expect(openSpy).toHaveBeenCalledTimes(2))
    expect(openSpy).toHaveBeenLastCalledWith('https://pod.example.test/late', '_blank', 'noopener')
  })

  it('hands the QA run to a fresh chat session with the worktree name in the prompt', async () => {
    installFetch(fleetOf(MAIN_ROW, readyRow()))
    const { store } = renderPage()
    await waitForRow('wt-a')
    const menu = await openRowMenu()
    fireEvent.click(menu.getByText('QA + video'))
    await waitFor(() => expect(store.getState().chat.pendingInput).toContain("worktree 'wt-a'"))
    expect(store.getState().chat.pendingInput).toContain('pod-e2e')
  })
})

describe('DevFleetPage sync run lifecycle', () => {
  beforeEach(() => { vi.restoreAllMocks() })

  async function startSync() {
    const trigger = screen.getByText('Pull+Build').closest('button') as HTMLButtonElement
    fireEvent.click(trigger)
    fireEvent.click(await screen.findByRole('button', { name: 'Start' }))
  }

  it('renders the success stepper and a filtered log when the run finishes clean', async () => {
    installFetch(fleetOf(MAIN_ROW), (u, opts) => {
      if (u.includes('/sync') && isPost(opts)) return res({ ok: true, run_id: 'sync-ok' })
      if (u.includes('/run?id=sync-ok')) {
        return res({ status: 'done', exit_code: 0, output: ['::step::5::restart', 'build finished'], started: nowSec() - 20 })
      }
      return null
    })
    renderPage()
    await waitFor(() => expect(screen.getByText('Pull+Build')).toBeInTheDocument(), { timeout: 4000 })
    await startSync()
    await waitFor(
      () => expect(screen.getByText('restart gateway to apply the new build')).toBeInTheDocument(),
      { timeout: 8000 },
    )
    // The step markers are protocol, not output — the panel must not show them.
    fireEvent.click(screen.getByLabelText('Toggle log'))
    const pre = await waitFor(() => document.querySelector('pre') as HTMLPreElement)
    expect(pre.textContent).toContain('build finished')
    expect(pre.textContent).not.toContain('::step::')
    fireEvent.click(screen.getByLabelText('Dismiss sync status'))
    await waitFor(() => expect(screen.queryByLabelText('Dismiss sync status')).toBeNull())
  }, 20000)

  it('renders the failure stepper with the last output line when the run exits non-zero', async () => {
    installFetch(fleetOf(MAIN_ROW), (u, opts) => {
      if (u.includes('/sync') && isPost(opts)) return res({ ok: true, run_id: 'sync-bad' })
      if (u.includes('/run?id=sync-bad')) {
        return res({ status: 'done', exit_code: 2, output: ['npm ci failed'], started: nowSec() - 5 })
      }
      return null
    })
    renderPage()
    await waitFor(() => expect(screen.getByText('Pull+Build')).toBeInTheDocument(), { timeout: 4000 })
    await startSync()
    await waitFor(() => expect(screen.getByText('Pull+Build failed')).toBeInTheDocument(), { timeout: 8000 })
    expect(screen.getByText('Pull+Build failed (exit 2): npm ci failed')).toBeInTheDocument()
    fireEvent.click(screen.getByLabelText('Toggle log'))
    expect((document.querySelector('pre') as HTMLPreElement).textContent).toContain('npm ci failed')
    fireEvent.click(screen.getByLabelText('Dismiss sync status'))
    await waitFor(() => expect(screen.queryByLabelText('Dismiss sync status')).toBeNull())
  }, 20000)

  it('names a failed step from its stderr tail, not from the stale stdout line that follows it', async () => {
    // The sync runner merges every step's stdout and stderr into one pipe, and a
    // child block-buffers stdout to a pipe while writing stderr unbuffered — so a
    // refused `git merge --ff-only` ENDS with its `Updating <old>..<new>` progress
    // line, after the diagnostic. Naming the failure from the last output line
    // therefore yields "Pull+Build failed: Updating 2f9ed9724..bf09e50e5", which
    // names nothing a user can act on. The runner labels the failing step's stderr
    // tail, and that is what must render.
    const output = [
      '::step::1::Merge',
      'error: Your local changes to the following files would be overwritten by merge:',
      '\tconfig-baseline.json',
      'Please commit your changes or stash them before you merge.',
      'Aborting',
      'Updating 2f9ed9724..bf09e50e5',
      '::steperr::1::error: Your local changes to the following files would be overwritten by merge:',
      '::steperr::1::\tconfig-baseline.json',
      '::steperr::1::Please commit your changes or stash them before you merge.',
      '::steperr::1::Aborting',
    ]
    installFetch(fleetOf(MAIN_ROW), (u, opts) => {
      if (u.includes('/sync') && isPost(opts)) return res({ ok: true, run_id: 'sync-merge' })
      if (u.includes('/run?id=sync-merge')) {
        return res({ status: 'done', exit_code: 1, output, started: nowSec() - 5 })
      }
      return null
    })
    renderPage()
    await waitFor(() => expect(screen.getByText('Pull+Build')).toBeInTheDocument(), { timeout: 4000 })
    await startSync()
    await waitFor(() => expect(screen.getByText('Pull+Build failed')).toBeInTheDocument(), { timeout: 8000 })

    const notice = screen.getByTestId('sync-error')
    expect(notice.textContent).toContain('would be overwritten by merge')
    expect(notice.textContent).toContain('config-baseline.json')
    // The progress line is not what the failure is named after.
    expect(notice.textContent).not.toContain('Updating 2f9ed9724')

    // Both markers are protocol: the log shows the transcript once, with no
    // duplicated tail and no `::steperr::` prefixes leaking through.
    fireEvent.click(screen.getByLabelText('Toggle log'))
    const pre = await waitFor(() => document.querySelector('pre') as HTMLPreElement)
    expect(pre.textContent).not.toContain('::steperr::')
    expect(pre.textContent).not.toContain('::step::')
    expect(pre.textContent).toContain('Updating 2f9ed9724..bf09e50e5')
    expect(pre.textContent?.match(/Aborting/g)).toHaveLength(1)
  }, 20000)

  it('keeps the failure notice visible when a step forges a blank stderr marker', async () => {
    // `::steperr::` is a label on a worktree-controlled stream, so a step can
    // print one itself. An all-blank forged tail must not resolve to the empty
    // message ErrorNotice renders as nothing — that would hide the failure.
    installFetch(fleetOf(MAIN_ROW), (u, opts) => {
      if (u.includes('/sync') && isPost(opts)) return res({ ok: true, run_id: 'sync-forged' })
      if (u.includes('/run?id=sync-forged')) {
        return res({
          status: 'done',
          exit_code: 1,
          output: ['::step::0::Pull', 'real failure text', '::steperr::0::   '],
          started: nowSec() - 5,
        })
      }
      return null
    })
    renderPage()
    await waitFor(() => expect(screen.getByText('Pull+Build')).toBeInTheDocument(), { timeout: 4000 })
    await startSync()
    await waitFor(() => expect(screen.getByText('Pull+Build failed')).toBeInTheDocument(), { timeout: 8000 })
    expect(screen.getByTestId('sync-error').textContent).toContain('real failure text')
  }, 20000)

  it('declares the run lost when the registry 404s mid-poll instead of freezing the bar', async () => {
    installFetch(fleetOf(MAIN_ROW), (u, opts) => {
      if (u.includes('/sync') && isPost(opts)) return res({ ok: true, run_id: 'sync-gone' })
      if (u.includes('/run?id=sync-gone')) return res({ error: 'unknown run' }, 404)
      return null
    })
    renderPage()
    await waitFor(() => expect(screen.getByText('Pull+Build')).toBeInTheDocument(), { timeout: 4000 })
    await startSync()
    await waitFor(
      () => expect(screen.getByText('Sync run lost (gateway restarted mid-sync). Re-run Pull+Build.')).toBeInTheDocument(),
      { timeout: 8000 },
    )
    expect(screen.getByText(/run lost; check git state/)).toBeInTheDocument()
  }, 20000)

  it('reports a transport failure on the sync POST without leaving the button stuck', async () => {
    installFetch(fleetOf(MAIN_ROW), (u, opts) => {
      if (u.includes('/sync') && isPost(opts)) return Promise.reject(new Error('gateway unreachable'))
      return null
    })
    renderPage()
    await waitFor(() => expect(screen.getByText('Pull+Build')).toBeInTheDocument(), { timeout: 4000 })
    await startSync()
    await waitFor(() => expect(screen.getByText('gateway unreachable')).toBeInTheDocument())
    expect(screen.getByText('Pull+Build').closest('button')).not.toBeDisabled()
  })

  it('lets a reattached in-flight run be inspected and dismissed', async () => {
    installFetch({ ...fleetOf(MAIN_ROW), sync_run_id: 'sync-live' }, (u) => {
      if (u.includes('/run?id=sync-live')) {
        return res({ status: 'running', output: ['::step::3::npm ci', 'installing deps'], started: nowSec() - 45, step_label: '3/5 npm ci' })
      }
      return null
    })
    renderPage()
    await waitFor(() => expect(screen.getByText('Syncing')).toBeInTheDocument(), { timeout: 6000 })
    expect(screen.getByText('3/5 npm ci')).toBeInTheDocument()
    fireEvent.click(screen.getByLabelText('Toggle log'))
    const pre = await waitFor(() => document.querySelector('pre') as HTMLPreElement)
    expect(pre.textContent).toContain('installing deps')
    fireEvent.click(screen.getByLabelText('Dismiss sync status'))
    await waitFor(() => expect(screen.queryByText('Syncing')).toBeNull())
  }, 15000)
})

describe('DevFleetPage provision failures', () => {
  beforeEach(() => { vi.restoreAllMocks() })

  const unbuilt = readyRow({ name: 'wt-new', has_dist: false, path: '/w/new' })

  it('keeps a visible failed stepper when the run never starts', async () => {
    installFetch(fleetOf(MAIN_ROW, unbuilt), (u, opts) => {
      if (u.includes('/pod/provision') && isPost(opts)) return res({ ok: false })
      return null
    })
    renderPage()
    await waitForRow('wt-new')
    fireEvent.click(screen.getByText('Provision'))
    await waitFor(() => expect(screen.getByText('Provision failed')).toBeInTheDocument())
    // Both the toast and the stepper's last-output line carry the reason.
    expect(screen.getAllByText('Provision failed to start').length).toBeGreaterThan(0)
    fireEvent.click(within(screen.getByTestId('provision-error-wt-new')).getByLabelText('Dismiss'))
    await waitFor(() => expect(screen.queryByText('Provision failed')).toBeNull())
  })

  it('keeps a visible failed stepper when the provision POST cannot be sent', async () => {
    installFetch(fleetOf(MAIN_ROW, unbuilt), (u, opts) => {
      if (u.includes('/pod/provision') && isPost(opts)) return Promise.reject(new Error('provision endpoint down'))
      return null
    })
    renderPage()
    await waitForRow('wt-new')
    fireEvent.click(screen.getByText('Provision'))
    await waitFor(() => expect(screen.getByText('Provision failed')).toBeInTheDocument())
    expect(screen.getAllByText('provision endpoint down').length).toBeGreaterThan(0)
    fireEvent.click(within(screen.getByTestId('provision-error-wt-new')).getByLabelText('Dismiss'))
  })

  it('rides out unreadable polls and treats a non-running status as terminal', async () => {
    // Poll 1 throws, poll 2 returns no run at all, poll 3 reports the timeout —
    // only the third is terminal, and the first two must not end the run.
    let polls = 0
    installFetch(fleetOf(MAIN_ROW, unbuilt), (u, opts) => {
      if (u.includes('/pod/provision') && isPost(opts)) return res({ ok: true, run_id: 'prov-1' })
      if (u.includes('/run?id=prov-1')) {
        polls++
        if (polls === 1) return Promise.reject(new Error('poll blipped'))
        if (polls === 2) return res(null)
        return res({ status: 'timeout', output: ['pip install still running'] })
      }
      return null
    })
    renderPage()
    await waitForRow('wt-new')
    fireEvent.click(screen.getByText('Provision'))
    await waitFor(() => expect(screen.getByText('Provision timed out')).toBeInTheDocument(), { timeout: 14000 })
    expect(polls).toBeGreaterThanOrEqual(3)
    // The accumulated output is retained and auto-expanded on failure.
    expect(screen.getAllByText('pip install still running').length).toBeGreaterThan(0)
  }, 25000)

  it('names a failed provision step from its stderr tail, not from the stale stdout line that follows it', async () => {
    // Same defect class as the sync runner's: provision runs pip/npm with both
    // streams landing in ONE pipe, a child block-buffers stdout to a pipe while
    // writing stderr unbuffered, so the stdout progress line flushes LAST. The
    // provision runner labels the failing step's stderr tail with the same
    // `::steperr::` markers the sync runner uses, and the notice must read them
    // -- one rule for both failure notices.
    const output = [
      '  $ /w/new/.venv/bin/pip install --editable /w/new  (cwd=/w/new)',
      'ERROR: Could not install packages due to an OSError: [Errno 13] Permission denied',
      'Consider using the `--user` option or check the permissions.',
      'Collecting kiro-crew',
      '::steperr::2::ERROR: Could not install packages due to an OSError: [Errno 13] Permission denied',
      '::steperr::2::Consider using the `--user` option or check the permissions.',
      "pod: provisioning 'wt-new' failed (see output above)",
    ]
    installFetch(fleetOf(MAIN_ROW, unbuilt), (u, opts) => {
      if (u.includes('/pod/provision') && isPost(opts)) return res({ ok: true, run_id: 'prov-err' })
      if (u.includes('/run?id=prov-err')) return res({ status: 'done', exit_code: 1, output })
      return null
    })
    renderPage()
    await waitForRow('wt-new')
    fireEvent.click(screen.getByText('Provision'))
    // Toast and notice both carry the title; the notice is the one under test.
    const notice = await waitFor(() => screen.getByTestId('provision-error-wt-new'), { timeout: 8000 })
    expect(notice.textContent).toContain('Provision failed (exit 1)')
    expect(notice.textContent).toContain('Permission denied')
    expect(notice.textContent).toContain('Consider using the `--user` option')
    // Neither the stdout progress line nor the CLI's closing line names the failure.
    expect(notice.textContent).not.toContain('Collecting kiro-crew')
    expect(notice.textContent).not.toContain('see output above')
    expect(notice.textContent).not.toContain('::steperr::')

    // The log is the transcript once: markers filtered, tail not duplicated.
    const pre = await waitFor(() => document.querySelector('pre') as HTMLPreElement)
    expect(pre.textContent).not.toContain('::steperr::')
    expect(pre.textContent).toContain('Collecting kiro-crew')
    expect(pre.textContent?.match(/Consider using the/g)).toHaveLength(1)
  }, 20000)
})

describe('DevFleetPage prune failures', () => {
  beforeEach(() => { vi.restoreAllMocks() })

  const CANDIDATES = { ok: true, candidates: [{ name: 'wt-a', code: 'merged' }], kept: [], scanned: 1 }

  it('reports a refused preview', async () => {
    installFetch(fleetOf(MAIN_ROW, readyRow()), (u) => {
      if (u.includes('/prune-candidates')) return res({ ok: false, error: 'git ls-remote failed' })
      return null
    })
    renderPage()
    await waitForRow('wt-a')
    fireEvent.click(screen.getByText('Prune merged'))
    await waitFor(() => expect(screen.getByText('git ls-remote failed')).toBeInTheDocument())
    expect(screen.queryByText('Prune worktrees')).toBeNull()
  })

  it('says so plainly when the scan finds neither candidates nor kept rows', async () => {
    installFetch(fleetOf(MAIN_ROW, readyRow()), (u) => {
      if (u.includes('/prune-candidates')) return res({ ok: true, candidates: [], kept: [], scanned: 0 })
      return null
    })
    renderPage()
    await waitForRow('wt-a')
    fireEvent.click(screen.getByText('Prune merged'))
    await waitFor(() => expect(screen.getByText('Nothing to prune')).toBeInTheDocument())
    expect(screen.queryByText('Prune worktrees')).toBeNull()
  })

  it('reports a transport failure on the preview', async () => {
    installFetch(fleetOf(MAIN_ROW, readyRow()), (u) => {
      if (u.includes('/prune-candidates')) return Promise.reject(new Error('scan transport failed'))
      return null
    })
    renderPage()
    await waitForRow('wt-a')
    fireEvent.click(screen.getByText('Prune merged'))
    await waitFor(() => expect(screen.getByText('scan transport failed')).toBeInTheDocument())
  })

  it('refuses to run with every candidate deselected', async () => {
    let runCalls = 0
    installFetch(fleetOf(MAIN_ROW, readyRow()), (u) => {
      if (u.includes('/prune-candidates')) return res(CANDIDATES)
      if (u.includes('/prune-run')) { runCalls++; return res({ ok: true }) }
      return null
    })
    renderPage()
    await waitForRow('wt-a')
    fireEvent.click(screen.getByText('Prune merged'))
    await waitFor(() => expect(screen.getByText('Prune worktrees')).toBeInTheDocument())
    // The dialog is opened by an async handler (pruneShipped awaits the
    // candidates fetch before committing setPruneSelected + setPruneDialog).
    // A click dispatched while that commit's work is still pending is lost:
    // the controlled checkbox's change never reaches React, its DOM state is
    // reverted on the next commit, and the run fires with the row still
    // selected. Drain the pending work first, then assert the deselect
    // actually landed before acting on it.
    await act(async () => {})
    const checkbox = screen.getByLabelText('Select wt-a') as HTMLInputElement
    fireEvent.click(checkbox)
    await waitFor(() => expect(checkbox).not.toBeChecked())
    fireEvent.click(screen.getByText('Remove selected'))
    await waitFor(() => expect(screen.getByText('Nothing selected')).toBeInTheDocument())
    expect(runCalls).toBe(0)
  })

  it('drops the checklist when the run is rejected, rather than showing every row Pending', async () => {
    installFetch(fleetOf(MAIN_ROW, readyRow()), (u) => {
      if (u.includes('/prune-candidates')) return res(CANDIDATES)
      if (u.includes('/prune-run')) return res({ ok: false, error: 'prune already running' })
      return null
    })
    renderPage()
    await waitForRow('wt-a')
    fireEvent.click(screen.getByText('Prune merged'))
    await waitFor(() => expect(screen.getByText('Prune worktrees')).toBeInTheDocument())
    fireEvent.click(screen.getByText('Remove selected'))
    await waitFor(() => expect(screen.getByText('prune already running')).toBeInTheDocument())
    expect(screen.queryByText('Pruning worktrees')).toBeNull()
  })

  it('drops the checklist when the run POST cannot be sent', async () => {
    installFetch(fleetOf(MAIN_ROW, readyRow()), (u) => {
      if (u.includes('/prune-candidates')) return res(CANDIDATES)
      if (u.includes('/prune-run')) return Promise.reject(new Error('prune transport failed'))
      return null
    })
    renderPage()
    await waitForRow('wt-a')
    fireEvent.click(screen.getByText('Prune merged'))
    await waitFor(() => expect(screen.getByText('Prune worktrees')).toBeInTheDocument())
    fireEvent.click(screen.getByText('Remove selected'))
    await waitFor(() => expect(screen.getByText('prune transport failed')).toBeInTheDocument())
    expect(screen.queryByText('Pruning worktrees')).toBeNull()
  })

  it('terminates a name the backend never tracked as an explained failure', async () => {
    // The worktree vanished between preview and execute, so it is absent from
    // the status payload — it must not sit "Pending" in a finished checklist.
    installFetch(fleetOf(MAIN_ROW, readyRow()), (u) => {
      if (u.includes('/prune-candidates')) return res(CANDIDATES)
      if (u.includes('/prune-run')) return res({ ok: true })
      if (u.includes('/prune-status')) return res({ running: false, done: 1, items: {} })
      return null
    })
    renderPage()
    await waitForRow('wt-a')
    fireEvent.click(screen.getByText('Prune merged'))
    await waitFor(() => expect(screen.getByText('Prune worktrees')).toBeInTheDocument())
    fireEvent.click(screen.getByText('Remove selected'))
    await waitFor(
      () => expect(screen.getByTestId('prune-item-wt-a')).toHaveAttribute('data-status', 'failed'),
      { timeout: 8000 },
    )
    expect(screen.getByText('not processed (unknown or no longer a worktree)')).toBeInTheDocument()
    expect(screen.getByText('Prune complete')).toBeInTheDocument()
  }, 15000)

  it('rides out an unreadable status poll instead of abandoning the run', async () => {
    let statusPolls = 0
    installFetch(fleetOf(MAIN_ROW, readyRow()), (u) => {
      if (u.includes('/prune-candidates')) return res(CANDIDATES)
      if (u.includes('/prune-run')) return res({ ok: true })
      if (u.includes('/prune-status')) {
        statusPolls++
        if (statusPolls === 1) return Promise.reject(new Error('status blipped'))
        if (statusPolls === 2) return res(null)
        return res({ running: false, done: 1, items: { 'wt-a': { status: 'done', error: null } } })
      }
      return null
    })
    renderPage()
    await waitForRow('wt-a')
    fireEvent.click(screen.getByText('Prune merged'))
    await waitFor(() => expect(screen.getByText('Prune worktrees')).toBeInTheDocument())
    fireEvent.click(screen.getByText('Remove selected'))
    await waitFor(
      () => expect(screen.getByTestId('prune-item-wt-a')).toHaveAttribute('data-status', 'done'),
      { timeout: 12000 },
    )
    expect(statusPolls).toBeGreaterThanOrEqual(3)
    expect(screen.getByText('Prune complete')).toBeInTheDocument()
  }, 20000)
})

describe('DevFleetPage make live', () => {
  beforeEach(() => { vi.restoreAllMocks() })

  async function confirmMakeLive() {
    const menu = await openRowMenu()
    fireEvent.click(menu.getByText('Make live'))
    const dialog = await screen.findByRole('dialog')
    await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: /Make live/i })) })
  }

  it('shows the completed-cutover Undo banner and posts an explicit undo', async () => {
    const bodies: string[] = []
    installFetch(
      {
        ...fleetOf(
          { ...MAIN_ROW, path: '/w/main', is_live: false },
          readyRow({ name: 'wt-live', path: '/w/wt-live', is_live: true }),
        ),
        gateway_service_active: false,
        manual_restart: 'kirocrew restart',
        undo_target: { name: 'main', path: '/w/main' },
      },
      (u, opts) => {
        if (u.includes('/api/gateway/live-target/cutover') && isPost(opts)) {
          bodies.push(String(opts?.body))
          return res({ ok: true, staged_only: true, notice: 'Undo staged.' })
        }
        return null
      },
    )
    renderPage()
    const banner = await screen.findByTestId('make-live-undo-banner')
    expect(banner).toHaveTextContent('The dashboard is now using “wt-live”.')
    const undo = within(banner).getByRole('button', { name: 'Switch back to main' })
    // At rest it must not be the stock transparent Btn, which disappears on the ok tint.
    expect(undo).toHaveClass('bg-bg-elevated', 'border-border-strong')
    expect(undo).not.toHaveClass('bg-transparent')
    fireEvent.click(undo)
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText(/The dashboard will keep using its current version/)).toBeInTheDocument()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Switch back to main' }))

    await waitFor(() => expect(bodies).toHaveLength(1))
    expect(JSON.parse(bodies[0])).toEqual({ path: '/w/main', undo: true })
    expect(screen.queryByText('Restarting — reconnecting…')).toBeNull()
  }, 15000)

  it('dismisses only the current cutover Undo banner', async () => {
    installFetch({
      ...fleetOf(
        { ...MAIN_ROW, path: '/w/main', is_live: false },
        readyRow({ name: 'wt-live', path: '/w/wt-live', is_live: true }),
      ),
      undo_target: { name: 'main', path: '/w/main' },
    })
    const first = renderPage()
    const banner = await screen.findByTestId('make-live-undo-banner')
    fireEvent.click(within(banner).getByLabelText('Dismiss'))
    await waitFor(() => expect(screen.queryByTestId('make-live-undo-banner')).toBeNull())

    first.unmount()
    renderPage()
    await waitForRow('wt-live')
    expect(screen.queryByTestId('make-live-undo-banner')).toBeNull()
  })

  it('shows the banner again when the same cutover pair recurs after a different one', async () => {
    // feature -> main dismissed, then back to main, then the SAME feature made
    // live again: the path pair is identical, but it is a new cutover and must
    // not inherit the earlier dismissal.
    const featureLive = {
      ...fleetOf(
        { ...MAIN_ROW, path: '/w/main', is_live: false },
        readyRow({ name: 'wt-live', path: '/w/wt-live', is_live: true }),
      ),
      undo_target: { name: 'main', path: '/w/main' },
    }
    const mainLive = {
      ...fleetOf(
        { ...MAIN_ROW, path: '/w/main', is_live: true },
        readyRow({ name: 'wt-live', path: '/w/wt-live', is_live: false }),
      ),
      undo_target: { name: 'wt-live', path: '/w/wt-live' },
    }
    installFetch(featureLive)
    const first = renderPage()
    const banner = await screen.findByTestId('make-live-undo-banner')
    fireEvent.click(within(banner).getByLabelText('Dismiss'))
    await waitFor(() => expect(screen.queryByTestId('make-live-undo-banner')).toBeNull())
    first.unmount()

    installFetch(mainLive)
    const second = renderPage()
    await screen.findByTestId('make-live-undo-banner')
    second.unmount()

    installFetch(featureLive)
    renderPage()
    await screen.findByTestId('make-live-undo-banner')
  })

  it('offers Cancel cutover on the live main row while a cutover is staged, and cancels without a restart handshake', async () => {
    // A staged cutover is cancelled by re-confirming the LIVE checkout as the
    // live target — the backend re-pins the pointer and nothing restarts, so
    // the flow must not enter the restart overlay or the identity handshake.
    const bodies: string[] = []
    let healthPolled = false
    installFetch(
      {
        ...fleetOf({ ...MAIN_ROW, path: '/w/main' }, readyRow({ name: 'wt-staged', path: '/w/wt-staged', is_staged: true })),
        gateway_service_active: false,
        staged_target: '/w/wt-staged',
        staged_cancel_available: true,
        manual_restart: 'kirocrew restart',
      },
      (u, opts) => {
        if (u.includes('/api/gateway/live-target/cutover') && isPost(opts)) {
          bodies.push(String(opts?.body))
          return res({ ok: true, cancelled: true, target: '/w/main', notice: 'Staged cutover cancelled. main stays the live target and no restart is needed.' })
        }
        if (u.includes('/health')) { healthPolled = true; return res({}) }
        return null
      },
    )
    renderPage()
    await waitForRow('wt-staged')
    fireEvent.click(screen.getByText('Cancel staged cutover').closest('button') as HTMLButtonElement)
    const dialog = await screen.findByRole('dialog')
    // The dialog names the staged worktree the operator is backing out of
    // (in the title and the body, so either match satisfies the check).
    expect(within(dialog).getAllByText(/wt-staged/).length).toBeGreaterThan(0)
    fireEvent.click(within(dialog).getByRole('button', { name: /Cancel staged cutover/i }))
    // The backend-authored notice surfaces, the POST carried the LIVE row's
    // path, and no restart overlay or health handshake ever started.
    await waitFor(() => expect(screen.getByText(/no restart is needed/i)).toBeInTheDocument())
    expect(bodies).toHaveLength(1)
    expect(JSON.parse(bodies[0]).path).toBe('/w/main')
    // The cancel is bound to the confirmed stage so a concurrent re-stage is
    // refused server-side instead of silently discarded.
    expect(JSON.parse(bodies[0]).expected_staged).toBe('/w/wt-staged')
    expect(screen.queryByText('Restarting — reconnecting…')).toBeNull()
    expect(healthPolled).toBe(false)
  }, 15000)

  it('hides the cancel control when no cutover is staged', async () => {
    installFetch(fleetOf(MAIN_ROW, readyRow()))
    renderPage()
    await waitForRow('wt-a')
    expect(screen.queryByText('Cancel staged cutover')).toBeNull()
    const menu = await openRowMenu()
    expect(menu.queryByText('Cancel staged cutover')).toBeNull()
  })

  it('offers Cancel staged cutover in a live feature row\u2019s menu', async () => {
    // The live checkout is not always main: after a cutover to a feature
    // worktree, a NEW stage (e.g. back onto main) must be cancellable from the
    // feature row that is currently live.
    installFetch({
      ...fleetOf(
        { ...MAIN_ROW, is_live: false, is_staged: true, path: '/w/main' },
        readyRow({ is_live: true }),
      ),
      gateway_service_active: false,
      staged_target: '/w/main',
      staged_cancel_available: true,
    })
    renderPage()
    await waitForRow('wt-a')
    const menu = await openRowMenu()
    expect(menu.getByText('Cancel staged cutover')).toBeInTheDocument()
  })

  it('hides the cancel control when the backend would refuse the pointer-only cancel', async () => {
    // A stage can outlive the host state it was created in: if the service
    // manager becomes drivable after staging, the cutover refuses the
    // pointer-only cancel (staged_cutover_pending) because the stage also
    // carries a service definition. The backend reports that predicate as
    // staged_cancel_available; when it is false (or absent — older backend),
    // the control must not render a promise the POST cannot keep.
    installFetch({
      ...fleetOf({ ...MAIN_ROW, path: '/w/main' }, readyRow({ name: 'wt-staged', path: '/w/wt-staged', is_staged: true })),
      gateway_service_active: true,
      staged_target: '/w/wt-staged',
      staged_cancel_available: false,
    })
    renderPage()
    await waitForRow('wt-staged')
    expect(screen.queryByText('Cancel staged cutover')).toBeNull()
  })

  it('restart confirm names the staged worktree it will boot while a stage is pending', async () => {
    // A restart with a stage pending COMPLETES the cutover — the opposite of
    // the cancel beside it. The confirm must say which checkout comes up.
    installFetch({
      ...fleetOf({ ...MAIN_ROW, path: '/w/main' }, readyRow({ name: 'wt-staged', path: '/w/wt-staged', is_staged: true })),
      gateway_service_active: true,
      staged_target: '/w/wt-staged',
      staged_cancel_available: false,
    })
    renderPage()
    await waitForRow('wt-staged')
    fireEvent.click(screen.getByLabelText('Restart gateway'))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText(/comes back up on .wt-staged./)).toBeInTheDocument()
    expect(within(dialog).queryByText(/Applies the last Pull\+Build/)).toBeNull()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
  })

  it('hides Make live on the already-staged row', async () => {
    // On a staged row "Make live" only re-stages, and beside the cancel it
    // misreads as "complete the cutover now".
    installFetch({
      ...fleetOf({ ...MAIN_ROW, path: '/w/main' }, readyRow({ name: 'wt-staged', path: '/w/wt-staged', is_staged: true })),
      gateway_service_active: false,
      staged_target: '/w/wt-staged',
      staged_cancel_available: true,
    })
    renderPage()
    await waitForRow('wt-staged')
    const menu = await openRowMenu()
    expect(menu.queryByText('Make live')).toBeNull()
    expect(menu.getByText('Cancel staged cutover')).toBeInTheDocument()
  })

  it('offers the cancel on the STAGED row itself and still posts the live path', async () => {    // The staged row wears the "Restart pending" badge, so it is where an
    // operator who staged the wrong worktree looks first. Its menu offers the
    // same cancel; the POST still names the LIVE checkout (re-confirming it
    // is the cancel) bound to the confirmed stage.
    const bodies: string[] = []
    installFetch(
      {
        ...fleetOf({ ...MAIN_ROW, path: '/w/main' }, readyRow({ name: 'wt-staged', path: '/w/wt-staged', is_staged: true })),
        gateway_service_active: false,
        staged_target: '/w/wt-staged',
        staged_cancel_available: true,
      },
      (u, opts) => {
        if (u.includes('/api/gateway/live-target/cutover') && isPost(opts)) {
          bodies.push(String(opts?.body))
          return res({ ok: true, cancelled: true, target: '/w/main', notice: 'Staged cutover cancelled.' })
        }
        return null
      },
    )
    renderPage()
    await waitForRow('wt-staged')
    const menu = await openRowMenu()
    fireEvent.click(menu.getByText('Cancel staged cutover'))
    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: /Cancel staged cutover/i }))
    await waitFor(() => expect(bodies).toHaveLength(1))
    expect(JSON.parse(bodies[0]).path).toBe('/w/main')
    expect(JSON.parse(bodies[0]).expected_staged).toBe('/w/wt-staged')
  }, 15000)

  it('collapses Restart and Cancel staged cutover into one overflow menu when both apply', async () => {    // Reachable on a foreground-eligible host: Restart is offered via the
    // foreground last resort (gateway_service_active true) while the staged
    // cancel is also accepted (staged_cancel_available true). Rendering both
    // as siblings would put a third button beside Pull+Build, breaking the
    // two-button row cap — they collapse into a single overflow trigger.
    installFetch({
      ...fleetOf({ ...MAIN_ROW, path: '/w/main' }, readyRow({ name: 'wt-staged', path: '/w/wt-staged', is_staged: true })),
      gateway_service_active: true,
      staged_target: '/w/wt-staged',
      staged_cancel_available: true,
    })
    renderPage()
    await waitForRow('wt-staged')
    // Neither gateway action renders as an inline button…
    expect(screen.queryByText('Cancel staged cutover')).toBeNull()
    expect(screen.queryByLabelText('Restart gateway')).toBeNull()
    // …both live in the main row's overflow menu (first More-actions trigger:
    // rows render main first).
    fireEvent.click(screen.getAllByLabelText('More actions')[0])
    const menu = within(await screen.findByRole('menu'))
    expect(menu.getByText('Restart')).toBeInTheDocument()
    expect(menu.getByText('Cancel staged cutover')).toBeInTheDocument()
  })

  it('refuses a cutover to a worktree whose path the backend did not report', async () => {
    let posts = 0
    installFetch(fleetOf(MAIN_ROW, readyRow({ path: undefined })), (u, opts) => {
      if (u.includes('/api/gateway/live-target/cutover') && isPost(opts)) { posts++; return res({ ok: true }) }
      return null
    })
    renderPage()
    await waitForRow('wt-a')
    const menu = await openRowMenu()
    fireEvent.click(menu.getByText('Make live'))
    await waitFor(() => expect(screen.getByText('Cannot resolve worktree path for wt-a')).toBeInTheDocument())
    // No confirm was even offered, and nothing was staged.
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(posts).toBe(0)
  })

  it('keeps a refused cutover on the page in a persistent banner', async () => {
    installFetch(fleetOf(MAIN_ROW, readyRow()), (u, opts) => {
      if (u.includes('/api/gateway/live-target/cutover') && isPost(opts)) return res({ ok: false, error: 'worktree is not built — run Provision first' })
      return null
    })
    renderPage()
    await waitForRow('wt-a')
    await confirmMakeLive()
    const banner = await waitFor(() => screen.getByTestId('gateway-restart-error'))
    expect(banner).toHaveTextContent('worktree is not built')
  })

  it('names the failed operation when the cutover POST cannot be sent', async () => {
    installFetch(fleetOf(MAIN_ROW, readyRow()), (u, opts) => {
      if (u.includes('/api/gateway/live-target/cutover') && isPost(opts)) return Promise.reject(new Error('Failed to fetch'))
      return null
    })
    renderPage()
    await waitForRow('wt-a')
    await confirmMakeLive()
    const banner = await waitFor(() => screen.getByTestId('gateway-restart-error'))
    // Bare transport text says nothing on its own — the banner must lead with
    // what failed.
    expect(banner).toHaveTextContent('Make live failed: Failed to fetch')
  })

  it('stages nothing when the cutover confirm is cancelled', async () => {
    let posts = 0
    installFetch(fleetOf(MAIN_ROW, readyRow()), (u, opts) => {
      if (u.includes('/api/gateway/live-target/cutover') && isPost(opts)) { posts++; return res({ ok: true }) }
      return null
    })
    renderPage()
    await waitForRow('wt-a')
    const menu = await openRowMenu()
    fireEvent.click(menu.getByText('Make live'))
    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(posts).toBe(0)
  })
})

describe('DevFleetPage gateway restart handshake', () => {
  const origReload = window.location.reload

  beforeEach(() => { vi.restoreAllMocks() })
  afterEach(() => {
    Object.defineProperty(window.location, 'reload', { configurable: true, value: origReload })
  })

  it('reloads once a gateway answers when no identity was captured', async () => {
    const reloadSpy = vi.fn()
    Object.defineProperty(window.location, 'reload', { configurable: true, value: reloadSpy })
    installFetch({ ...fleetOf(MAIN_ROW), gateway_service_active: true }, (u, opts) => {
      if (u.includes('/api/restart') && isPost(opts)) return res({ ok: true })
      return null
    })
    renderPage()
    await waitFor(() => expect(screen.getByLabelText('Restart gateway')).toBeInTheDocument(), { timeout: 4000 })
    fireEvent.click(screen.getByLabelText('Restart gateway'))
    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Restart' }))
    // No start_id in the response -> legacy degrade: any answer means "back".
    await waitFor(() => expect(reloadSpy).toHaveBeenCalled(), { timeout: 12000 })
  }, 20000)

  it('reports a refused restart in the persistent banner', async () => {
    installFetch({ ...fleetOf(MAIN_ROW), gateway_service_active: true }, (u, opts) => {
      if (u.includes('/api/restart') && isPost(opts)) return res({ ok: false, error: 'systemctl: unit not loaded' })
      return null
    })
    renderPage()
    await waitFor(() => expect(screen.getByLabelText('Restart gateway')).toBeInTheDocument(), { timeout: 4000 })
    fireEvent.click(screen.getByLabelText('Restart gateway'))
    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Restart' }))
    const banner = await waitFor(() => screen.getByTestId('gateway-restart-error'))
    expect(banner).toHaveTextContent('systemctl: unit not loaded')
    // Dismissing the banner is the user's job, so it must survive until then.
    fireEvent.click(within(banner).getByRole('button', { name: 'Dismiss' }))
    await waitFor(() => expect(screen.queryByTestId('gateway-restart-error')).toBeNull())
  }, 15000)

  it('says in its own words that the gateway waits out a worktree removal', async () => {
    let posts = 0
    installFetch({ ...fleetOf(MAIN_ROW), gateway_service_active: true }, (u, opts) => {
      if (u.includes('/api/restart') && isPost(opts)) {
        posts++
        return res({ ok: false, code: 'removal_in_progress', error: 'Cannot restart: a worktree removal is in progress.' }, 409)
      }
      return null
    })
    renderPage()
    await waitFor(() => expect(screen.getByLabelText('Restart gateway')).toBeInTheDocument(), { timeout: 4000 })
    fireEvent.click(screen.getByLabelText('Restart gateway'))
    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Restart' }))
    const banner = await waitFor(() => screen.getByTestId('gateway-restart-error'))
    expect(banner).toHaveTextContent('Restart waits for a worktree removal. Try again once it finishes.')
    expect(banner).not.toHaveTextContent('Cannot restart')
    expect(posts).toBe(1)
  }, 15000)

  it('names the failed operation when the restart POST cannot be sent', async () => {
    installFetch({ ...fleetOf(MAIN_ROW), gateway_service_active: true }, (u, opts) => {
      if (u.includes('/api/restart') && isPost(opts)) return Promise.reject(new Error('Failed to fetch'))
      return null
    })
    renderPage()
    await waitFor(() => expect(screen.getByLabelText('Restart gateway')).toBeInTheDocument(), { timeout: 4000 })
    fireEvent.click(screen.getByLabelText('Restart gateway'))
    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Restart' }))
    const banner = await waitFor(() => screen.getByTestId('gateway-restart-error'))
    expect(banner).toHaveTextContent('Restart failed: Failed to fetch')
  }, 15000)

  it('does not bounce the gateway when the restart confirm is cancelled', async () => {
    let posts = 0
    installFetch({ ...fleetOf(MAIN_ROW), gateway_service_active: true }, (u, opts) => {
      if (u.includes('/api/restart') && isPost(opts)) { posts++; return res({ ok: true }) }
      return null
    })
    renderPage()
    await waitFor(() => expect(screen.getByLabelText('Restart gateway')).toBeInTheDocument(), { timeout: 4000 })
    fireEvent.click(screen.getByLabelText('Restart gateway'))
    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(posts).toBe(0)
  })
})

describe('DevFleetPage post-action refresh', () => {
  beforeEach(() => { vi.restoreAllMocks() })

  it('falls back to a plain invalidate when the forced rebuild returns no data', async () => {
    const urls: string[] = []
    installFetch(null, (u) => {
      if (u.includes('/fleet')) {
        urls.push(u)
        // The forced rebuild answers with no payload at all.
        return u.includes('fresh=1') ? res(null) : res(fleetOf(MAIN_ROW, readyRow()))
      }
      return null
    })
    renderPage()
    await waitForRow('wt-a')
    const before = urls.length
    // Refresh is an item in the toolbar's More actions menu; Radix opens on pointerdown.
    fireEvent.pointerDown(screen.getByTestId('fleet-toolbar-more'), { button: 0, ctrlKey: false, pointerType: 'mouse' })
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Refresh' }))
    await waitFor(() => expect(urls.some((u) => u.includes('fresh=1'))).toBe(true))
    // The empty forced answer must not become the rendered state: a plain
    // refetch follows and the rows survive.
    await waitFor(() => expect(urls.length).toBeGreaterThan(before + 1))
    expect(screen.getByText('wt-a')).toBeInTheDocument()
  })

  it('falls back to a plain invalidate when the forced rebuild fails outright', async () => {
    const urls: string[] = []
    installFetch(null, (u) => {
      if (u.includes('/fleet')) {
        urls.push(u)
        return u.includes('fresh=1')
          ? Promise.reject(new Error('rebuild failed'))
          : res(fleetOf(MAIN_ROW, readyRow()))
      }
      return null
    })
    renderPage()
    await waitForRow('wt-a')
    const before = urls.length
    // Refresh is an item in the toolbar's More actions menu; Radix opens on pointerdown.
    fireEvent.pointerDown(screen.getByTestId('fleet-toolbar-more'), { button: 0, ctrlKey: false, pointerType: 'mouse' })
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Refresh' }))
    await waitFor(() => expect(urls.some((u) => u.includes('fresh=1'))).toBe(true))
    await waitFor(() => expect(urls.length).toBeGreaterThan(before + 1))
    expect(screen.getByText('wt-a')).toBeInTheDocument()
  })
})

describe('DevFleetPage prune discard-untracked', () => {
  beforeEach(() => { vi.restoreAllMocks() })

  /** Open the prune dialog against a candidates/kept payload and wait for it. */
  async function openPrune(payload: Record<string, unknown>, extra?: RouteHandler) {
    installFetch(fleetOf(MAIN_ROW, readyRow()), (u, opts) => {
      const e = extra?.(u, opts)
      if (e) return e
      if (u.includes('/prune-candidates')) return res(payload)
      return null
    })
    renderPage()
    await waitForRow('wt-a')
    fireEvent.click(screen.getByText('Prune merged'))
    await waitFor(() => expect(screen.getByText('Prune worktrees')).toBeInTheDocument())
  }

  const scratchOnlyKept = { name: 'wt-scratch', code: 'merged_dirty', dirty: true, dirty_tracked: false, dirty_untracked: 2, dirty_untracked_paths: ['probe.py', 'note.md'] }
  const trackedKept = { name: 'wt-tracked', code: 'merged_dirty', dirty: true, dirty_tracked: true, dirty_untracked: 0, dirty_untracked_paths: [] }
  const unverifiableKept = { name: 'wt-unver', code: 'dirty_check_failed', dirty: true }
  // Untracked-only, but the server capped the returned paths (20) below the true
  // count (35): an INCOMPLETE list the backend refuses to accept as consent.
  const truncatedScratchKept = { name: 'wt-trunc', code: 'merged_dirty', dirty: true, dirty_tracked: false, dirty_untracked: 35, dirty_untracked_paths: Array.from({ length: 20 }, (_, i) => `s${i}.tmp`) }
  // A clean kept row (no dirt) is force-checkable but is NOT scratch-only, so
  // ticking it must add to force_names without a discard_untracked_paths entry.
  const cleanKept = { name: 'wt-clean', code: 'merged', dirty: false, dirty_tracked: false, dirty_untracked: 0, dirty_untracked_paths: [] }

  it('enables the override for a scratch-only kept row but not for tracked-dirty or unverifiable rows', async () => {
    await openPrune({ ok: true, candidates: [], kept: [scratchOnlyKept, trackedKept, unverifiableKept], scanned: 3 })
    // Scratch-only: checkable, because ticking it discards exactly those files.
    expect(screen.getByLabelText('Force remove wt-scratch')).not.toBeDisabled()
    // Modified tracked file: unfinished work the override must not destroy.
    expect(screen.getByLabelText('Force remove wt-tracked')).toBeDisabled()
    // git status failed: dirt is unverifiable, so the override is refused.
    expect(screen.getByLabelText('Force remove wt-unver')).toBeDisabled()
  })

  it('sends a scratch-only kept row in force_names and a discard_untracked_paths map entry', async () => {
    const runBodies: string[] = []
    await openPrune(
      { ok: true, candidates: [], kept: [scratchOnlyKept], scanned: 1 },
      (u, opts) => {
        if (u.includes('/prune-run')) { runBodies.push(String(opts?.body)); return res({ ok: true, total: 1 }) }
        if (u.includes('/prune-status')) return res({
          running: false, total: 1, done: 1, current: null,
          results: [{ name: 'wt-scratch', ok: true }],
          items: { 'wt-scratch': { status: 'done', error: null } },
        })
        return null
      },
    )
    // Tick the scratch-only override, then Remove + confirm the force dialog.
    // The dialog is opened by an async handler; drain that commit before
    // toggling the controlled checkbox, then observe it before submitting.
    await act(async () => {})
    const box = screen.getByLabelText('Force remove wt-scratch') as HTMLInputElement
    fireEvent.click(box)
    await waitFor(() => expect(box).toBeChecked())
    fireEvent.click(screen.getByText('Remove selected'))
    fireEvent.click(await screen.findByText('Delete anyway'))
    await waitFor(() => expect(runBodies.length).toBe(1))
    const body = JSON.parse(runBodies[0])
    expect(body.force_names).toEqual(['wt-scratch'])
    // The map keys the row name to the EXACT displayed path list, so the server
    // can re-check the set is unchanged before discarding.
    expect(body.discard_untracked_paths).toEqual({ 'wt-scratch': ['probe.py', 'note.md'] })
  }, 15000)

  it('renders the discard-untracked hint when a scratch-only kept row is present', async () => {
    await openPrune({ ok: true, candidates: [], kept: [scratchOnlyKept], scanned: 1 })
    expect(screen.getByText(/held up only by untracked scratch/i)).toBeInTheDocument()
  })

  it('does not render the discard-untracked hint when every kept row has tracked dirt', async () => {
    await openPrune({ ok: true, candidates: [], kept: [trackedKept], scanned: 1 })
    expect(screen.queryByText(/held up only by untracked scratch/i)).toBeNull()
  })

  it('disables the override for an untracked-only kept row whose path list is truncated', async () => {
    // dirty_tracked === false, but the returned list (20) is short of the true
    // count (35): the server refuses a partial consent, so this is NOT a valid
    // scratch-only row and the override must stay disabled.
    await openPrune({ ok: true, candidates: [], kept: [truncatedScratchKept], scanned: 1 })
    expect(screen.getByLabelText('Force remove wt-trunc')).toBeDisabled()
    // A truncated list is not a scratch-only row, so its hint is absent too.
    expect(screen.queryByText(/held up only by untracked scratch/i)).toBeNull()
  })

  it('posts a discard_untracked_paths map keyed by name to the exact path array for a ticked scratch-only row', async () => {
    const runBodies: string[] = []
    await openPrune(
      { ok: true, candidates: [], kept: [scratchOnlyKept], scanned: 1 },
      (u, opts) => {
        if (u.includes('/prune-run')) { runBodies.push(String(opts?.body)); return res({ ok: true, total: 1 }) }
        if (u.includes('/prune-status')) return res({
          running: false, total: 1, done: 1, current: null,
          results: [{ name: 'wt-scratch', ok: true }],
          items: { 'wt-scratch': { status: 'done', error: null } },
        })
        return null
      },
    )
    await act(async () => {})
    const box = screen.getByLabelText('Force remove wt-scratch') as HTMLInputElement
    fireEvent.click(box)
    await waitFor(() => expect(box).toBeChecked())
    fireEvent.click(screen.getByText('Remove selected'))
    fireEvent.click(await screen.findByText('Delete anyway'))
    await waitFor(() => expect(runBodies.length).toBe(1))
    const body = JSON.parse(runBodies[0])
    expect(body.force_names).toEqual(['wt-scratch'])
    // The map's value is EXACTLY the row's displayed path array, under its name.
    expect(body.discard_untracked_paths).toEqual({ 'wt-scratch': ['probe.py', 'note.md'] })
  }, 15000)

  it('adds a ticked non-scratch kept row to force_names with NO discard_untracked_paths entry', async () => {
    // A clean kept row is force-checkable but carries no scratch to discard, so
    // it goes into force_names alone and contributes nothing to the map.
    const runBodies: string[] = []
    await openPrune(
      { ok: true, candidates: [], kept: [cleanKept], scanned: 1 },
      (u, opts) => {
        if (u.includes('/prune-run')) { runBodies.push(String(opts?.body)); return res({ ok: true, total: 1 }) }
        if (u.includes('/prune-status')) return res({
          running: false, total: 1, done: 1, current: null,
          results: [{ name: 'wt-clean', ok: true }],
          items: { 'wt-clean': { status: 'done', error: null } },
        })
        return null
      },
    )
    await act(async () => {})
    const box = screen.getByLabelText('Force remove wt-clean') as HTMLInputElement
    fireEvent.click(box)
    await waitFor(() => expect(box).toBeChecked())
    fireEvent.click(screen.getByText('Remove selected'))
    fireEvent.click(await screen.findByText('Delete anyway'))
    await waitFor(() => expect(runBodies.length).toBe(1))
    const body = JSON.parse(runBodies[0])
    expect(body.force_names).toEqual(['wt-clean'])
    expect(body.discard_untracked_paths).toEqual({})
  }, 15000)
})
