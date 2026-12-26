/**
 * SourcesPopover: the install path that was typed is kept in memory while the
 * page is away, until it is installed or cleared. An install takes it, and gives
 * it back when it fails, unless a newer path was typed meanwhile.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, render, screen, fireEvent, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { createConnectedTestStore } from './helpers'

const mocks = vi.hoisted(() => ({ installApp: vi.fn() }))
vi.mock('../api/client', () => ({
  SEARCH_MIN_CHARS: 2,
  api: new Proxy(mocks as Record<string, unknown>, {
    get: (t, p: string) => (p in t ? t[p] : vi.fn().mockResolvedValue([])),
  }),
}))
vi.mock('../rum', () => ({ recordEvent: vi.fn() }))
vi.mock('../components/RegistryManager', () => ({ default: () => <div /> }))

import SourcesPopover from '../components/appstore/SourcesPopover'

/** One visit of the page that holds Sources, with Sources open. */
function visit(onError = vi.fn()) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  const view = render(
    <Provider store={createConnectedTestStore()}><QueryClientProvider client={qc}>
      <SourcesPopover open onOpenChange={() => {}} onError={onError} />
    </QueryClientProvider></Provider>,
  )
  return { ...view, onError }
}
const box = () => screen.getByRole<HTMLInputElement>('textbox', { name: 'App directory path' })
const type = (value: string) => fireEvent.change(box(), { target: { value } })
const install = () => fireEvent.click(screen.getByRole('button', { name: 'Install' }))
/** Installs that end when the test says so, by the order they started in. */
function heldInstall() {
  const ends: { ok: (_: { name: string }) => void; fail: (_: Error) => void }[] = []
  mocks.installApp.mockImplementation(() => new Promise((ok, fail) => { ends.push({ ok, fail }) }))
  return { ok: (i = 0) => act(async () => ends[i].ok({ name: 'notes' })), fail: (i = 0) => act(async () => ends[i].fail(new Error('no manifest'))) }
}

beforeEach(() => {
  vi.clearAllMocks()
  mocks.installApp.mockResolvedValue({ name: 'notes' })
})

describe('the install path in Sources', () => {
  it('is there on the way back to the page, until it is cleared', () => {
    const first = visit()
    expect(box()).toHaveValue('')
    type('/workspace/apps/notes')
    first.unmount()

    const second = visit()
    expect(box()).toHaveValue('/workspace/apps/notes')
    type('')
    second.unmount()

    visit()
    expect(box()).toHaveValue('')
  })

  it('is gone once it is installed', async () => {
    const first = visit()
    type('/workspace/apps/notes')
    install()
    await waitFor(() => expect(box()).toHaveValue(''))
    expect(mocks.installApp).toHaveBeenCalledWith('/workspace/apps/notes')
    first.unmount()

    visit()
    expect(box()).toHaveValue('')
  })

  it('comes back when the install fails', async () => {
    mocks.installApp.mockRejectedValue(new Error('no manifest'))
    const first = visit()
    type('/workspace/apps/notes')
    install()
    await waitFor(() => expect(first.onError).toHaveBeenCalledWith('no manifest'))
    expect(box()).toHaveValue('/workspace/apps/notes')
    first.unmount()

    visit()
    expect(box()).toHaveValue('/workspace/apps/notes')
  })

  it.each([
    ['a newer path that was typed', '/workspace/apps/board', 'fail' as const],
    ['a newer path that was typed', '/workspace/apps/board', 'ok' as const],
    ['a box that was cleared', '', 'fail' as const],
  ])('keeps %s before an older install ends (%s, %s)', async (_, newer, outcome) => {
    const held = heldInstall()
    const first = visit()
    type('/workspace/apps/notes')
    install()
    await waitFor(() => expect(mocks.installApp).toHaveBeenCalled())
    type('/workspace/apps/board')
    type(newer)
    await held[outcome]()
    expect(box()).toHaveValue(newer)
    first.unmount()

    visit()
    expect(box()).toHaveValue(newer)
  })

  it('leaves the open box alone when installs fail after their visit, and has the first failed path from the next visit on', async () => {
    const held = heldInstall()
    const started = (n: number) => waitFor(() => expect(mocks.installApp).toHaveBeenCalledTimes(n))
    const first = visit()
    type('/workspace/apps/notes')
    install()
    await started(1)
    first.unmount()

    const second = visit()
    type('/workspace/apps/board')
    install()
    await started(2)
    second.unmount()

    const third = visit()
    expect(box()).toHaveValue('')
    await held.fail(1)
    await held.fail(0)
    expect(box()).toHaveValue('')
    third.unmount()

    visit()
    expect(box()).toHaveValue('/workspace/apps/board')
  })

  it('keeps the path the box shows when an install of an earlier visit failed first', async () => {
    const held = heldInstall()
    const first = visit()
    type('/workspace/apps/notes')
    install()
    await waitFor(() => expect(mocks.installApp).toHaveBeenCalledTimes(1))
    first.unmount()

    const second = visit()
    type('/workspace/apps/board')
    install()
    await waitFor(() => expect(mocks.installApp).toHaveBeenCalledTimes(2))
    await held.fail(0)
    await held.fail(1)
    expect(box()).toHaveValue('/workspace/apps/board')
    second.unmount()

    visit()
    expect(box()).toHaveValue('/workspace/apps/board')
  })
})
