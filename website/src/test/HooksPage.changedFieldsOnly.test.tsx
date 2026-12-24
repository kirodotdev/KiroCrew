/**
 * The hook edit form sends only the fields the person changed.
 *
 * The server merges an update per key, so a form opened before another tab or an
 * agent changed the hook must not send the fields it never touched: a stale tab
 * that renames a hook would otherwise put back the command it opened with.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, render, screen, fireEvent, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { i18nT } from '../i18n/t'

const updateHook = vi.fn().mockResolvedValue({})
const createHook = vi.fn().mockResolvedValue({})
const STORED = {
  id: 'h1', name: 'lint on stop', event: 'Stop', matcher: '', matcher_mode: 'glob',
  command: 'rm -rf build && make lint', enabled: true, timeout: 30, skills: [],
  scope_bot: '', scope_folder: '',
}

const EXTRA: (typeof STORED)[] = []
const hooks = vi.fn(async () => ({ hooks: [STORED, ...EXTRA] }))

vi.mock('../api/client', () => ({
  api: new Proxy({} as Record<string, unknown>, {
    get: (_t, prop: string) => {
      if (prop === 'hooks') return hooks
      if (prop === 'updateHook') return updateHook
      if (prop === 'createHook') return createHook
      return vi.fn().mockResolvedValue({})
    },
  }),
}))

vi.mock('../providers', () => ({
  useProvider: () => ({
    id: 'acp',
    capabilities: { hooks: false },
    labels: { hooksSection: 'Provider hooks' },
    fetchProviderHooks: () => Promise.resolve({}),
  }),
}))

import HooksPage from '../pages/HooksPage'

beforeEach(() => { vi.clearAllMocks(); updateHook.mockReset().mockResolvedValue({}); STORED.scope_folder = ''; EXTRA.length = 0 })

function renderPage() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <HooksPage />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

async function openEdit() {
  renderPage()
  fireEvent.keyDown(await screen.findByRole('button', { name: i18nT('pages.hooksPage.more_actions') }), { key: 'Enter' })
  fireEvent.click(await screen.findByRole('menuitem', { name: i18nT('pages.hooksPage.edit') }))
  await screen.findByLabelText(i18nT('pages.hooksPage.command'))
}

const field = (key: string) => screen.getByLabelText(i18nT(key))
const save = () => fireEvent.click(screen.getByRole('button', { name: i18nT('pages.hooksPage.save') }))

describe('hooks page — the edit form sends only what changed', () => {
  it('a rename sends the name alone, so another tab\'s command survives', async () => {
    await openEdit()
    fireEvent.change(field('pages.hooksPage.hook_name'), { target: { value: 'lint when a turn ends' } })
    save()
    await waitFor(() => expect(updateHook).toHaveBeenCalledTimes(1))
    expect(updateHook).toHaveBeenCalledWith('h1', { name: 'lint when a turn ends' })
  })

  it('a command and timeout edit sends those two fields', async () => {
    await openEdit()
    fireEvent.change(field('pages.hooksPage.command'), { target: { value: 'make lint' } })
    fireEvent.change(field('pages.hooksPage.timeout'), { target: { value: '45' } })
    save()
    await waitFor(() => expect(updateHook).toHaveBeenCalledTimes(1))
    expect(updateHook).toHaveBeenCalledWith('h1', { command: 'make lint', timeout: 45 })
  })

  it('a cleared command is sent as the change it is', async () => {
    await openEdit()
    fireEvent.change(field('pages.hooksPage.command'), { target: { value: '' } })
    save()
    await waitFor(() => expect(updateHook).toHaveBeenCalledTimes(1))
    expect(updateHook).toHaveBeenCalledWith('h1', { command: '' })
  })

  it('a matcher edit carries its event and mode, so another tab\'s mode cannot pair with it', async () => {
    await openEdit()
    fireEvent.change(field('pages.hooksPage.matcher'), { target: { value: '*deploy*' } })
    save()
    await waitFor(() => expect(updateHook).toHaveBeenCalledTimes(1))
    expect(updateHook).toHaveBeenCalledWith('h1', { event: 'Stop', matcher: '*deploy*', matcher_mode: 'glob' })
  })

  it.each(['/srv/repo', ' /srv/repo'])('removing stray spaces from the folder (%j) is a change, sent trimmed', async typed => {
    STORED.scope_folder = ' /srv/repo '
    await openEdit()
    fireEvent.change(field('pages.hooksPage.scope_folder'), { target: { value: typed } })
    save()
    await waitFor(() => expect(updateHook).toHaveBeenCalledTimes(1))
    expect(updateHook).toHaveBeenCalledWith('h1', { scope_bot: '', scope_folder: '/srv/repo' })
  })

  it('a save with nothing changed, or changed back, sends nothing and closes the form', async () => {
    await openEdit()
    fireEvent.change(field('pages.hooksPage.command'), { target: { value: 'make lint' } })
    fireEvent.change(field('pages.hooksPage.command'), { target: { value: STORED.command } })
    save()
    await waitFor(() => expect(screen.queryByLabelText(i18nT('pages.hooksPage.command'))).toBeNull())
    expect(updateHook).not.toHaveBeenCalled()
  })

  it('a save changed back after a failed update closes the form and clears the error', async () => {
    updateHook.mockRejectedValueOnce(new Error('timeout out of range'))
    await openEdit()
    fireEvent.change(field('pages.hooksPage.timeout'), { target: { value: '301' } })
    save()
    expect(await screen.findByText('timeout out of range')).toBeInTheDocument()
    fireEvent.change(field('pages.hooksPage.timeout'), { target: { value: '30' } })
    save()
    await waitFor(() => expect(screen.queryByLabelText(i18nT('pages.hooksPage.command'))).toBeNull())
    expect(screen.queryByText('timeout out of range')).toBeNull()
    expect(updateHook).toHaveBeenCalledTimes(1)
  })

  it('the form is held while an update is in flight, so no later edit is diffed or dropped', async () => {
    let settle: (v: unknown) => void = () => {}
    updateHook.mockImplementationOnce(() => new Promise(r => { settle = r }))
    await openEdit()
    fireEvent.change(field('pages.hooksPage.timeout'), { target: { value: '45' } })
    save()
    await waitFor(() => expect(field('pages.hooksPage.timeout')).toBeDisabled())
    expect(screen.getByRole('button', { name: i18nT('pages.hooksPage.save') })).toHaveAttribute('aria-busy', 'true')
    save()
    await act(async () => {})
    expect(updateHook).toHaveBeenCalledTimes(1)
    settle({})
    await waitFor(() => expect(screen.queryByLabelText(i18nT('pages.hooksPage.command'))).toBeNull())
  })

  it('a save in flight holds and closes only its own editor, not one opened meanwhile', async () => {
    EXTRA.push({ ...STORED, id: 'h2', name: 'second hook' })
    let settle: (v: unknown) => void = () => {}
    updateHook.mockImplementationOnce(() => new Promise(r => { settle = r }))
    renderPage()
    const edit = async (row: number) => {
      fireEvent.keyDown((await screen.findAllByRole('button', { name: i18nT('pages.hooksPage.more_actions') }))[row], { key: 'Enter' })
      fireEvent.click(await screen.findByRole('menuitem', { name: i18nT('pages.hooksPage.edit') }))
    }
    await edit(0)
    fireEvent.change(await screen.findByLabelText(i18nT('pages.hooksPage.timeout')), { target: { value: '45' } })
    save()
    await waitFor(() => expect(field('pages.hooksPage.timeout')).toBeDisabled())
    await edit(1)
    await waitFor(() => expect(field('pages.hooksPage.hook_name')).toHaveValue('second hook'))
    expect(field('pages.hooksPage.timeout')).toBeEnabled()
    const reads = hooks.mock.calls.length
    settle({})
    await waitFor(() => expect(hooks.mock.calls.length).toBeGreaterThan(reads))
    expect(field('pages.hooksPage.hook_name')).toHaveValue('second hook')
  })

  it('a scope edit sends the bot and folder together', async () => {
    await openEdit()
    fireEvent.change(field('pages.hooksPage.scope_folder'), { target: { value: '/srv/a' } })
    save()
    await waitFor(() => expect(updateHook).toHaveBeenCalledTimes(1))
    expect(updateHook).toHaveBeenCalledWith('h1', { scope_bot: '', scope_folder: '/srv/a' })
  })

  it.each([['/srv/a', '/srv/a '], [' /srv/a ', ' /srv/a  ']])('a folder %j only padded with more spaces is not sent', async (stored, typed) => {
    STORED.scope_folder = stored
    await openEdit()
    fireEvent.change(field('pages.hooksPage.scope_folder'), { target: { value: typed } })
    save()
    await waitFor(() => expect(screen.queryByLabelText(i18nT('pages.hooksPage.command'))).toBeNull())
    expect(updateHook).not.toHaveBeenCalled()
  })

  it('the create form still sends every field', async () => {
    renderPage()
    fireEvent.click(await screen.findByRole('button', { name: i18nT('pages.hooksPage.new_hook') }))
    fireEvent.change(field('pages.hooksPage.hook_name'), { target: { value: 'fmt' } })
    fireEvent.change(field('pages.hooksPage.command'), { target: { value: 'make fmt' } })
    save()
    await waitFor(() => expect(createHook).toHaveBeenCalledTimes(1))
    expect(createHook.mock.calls[0][0]).toEqual(expect.objectContaining({
      name: 'fmt', command: 'make fmt', event: expect.any(String), matcher: '', matcher_mode: 'glob',
      skills: [], timeout: 30, scope_bot: '', scope_folder: '',
    }))
  })
})
