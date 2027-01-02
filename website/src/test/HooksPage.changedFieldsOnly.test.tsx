/**
 * The hook edit form sends only the fields the person changed.
 *
 * The server merges an update per key, so a form opened before another tab or an
 * agent changed the hook must not send the fields it never touched: a stale tab
 * that renames a hook would otherwise put back the command it opened with.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, render, screen, fireEvent, waitFor, within } from '@testing-library/react'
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

beforeEach(() => { vi.clearAllMocks(); hooks.mockReset().mockImplementation(async () => ({ hooks: [STORED, ...EXTRA] })); updateHook.mockReset().mockResolvedValue({}); STORED.scope_bot = ''; STORED.scope_folder = ''; EXTRA.length = 0 })

function renderPage() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  return render(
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
// Radix Select: open the trigger, then click the option.
const pick = async (key: string, option: RegExp | string) => {
  fireEvent.click(field(key))
  fireEvent.click(await screen.findByRole('option', { name: option }))
}
// Enable shows only after the toggle mutation succeeds, its success refetches the
// list and the new row renders: a three-step chain, so the wait gets more than the
// 1000ms default.
const enabledAgain = () => screen.findByRole('button', { name: i18nT('pages.hooksPage.enable_hook') }, { timeout: 5000 })
// The list read a toggle starts comes from the mutation's success: the same chain.
const listReads = (n: number) => waitFor(() => expect(hooks).toHaveBeenCalledTimes(n), { timeout: 5000 })

describe('hooks page — the edit form sends only what changed', () => {
  it('a rename sends the name alone, so another tab\'s command survives', async () => {
    await openEdit()
    fireEvent.change(field('pages.hooksPage.hook_name'), { target: { value: 'lint when a turn ends' } })
    const reads = hooks.mock.calls.length
    let readsAtUpdate = -1
    updateHook.mockImplementationOnce(async () => { readsAtUpdate = hooks.mock.calls.length; return {} })
    save()
    await waitFor(() => expect(updateHook).toHaveBeenCalledTimes(1))
    expect(updateHook).toHaveBeenCalledWith('h1', { name: 'lint when a turn ends' })
    expect(readsAtUpdate).toBe(reads)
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

  it.each([
    ['event', () => pick('pages.hooksPage.event', /^UserPromptSubmit/), { event: 'UserPromptSubmit', matcher: '', matcher_mode: 'glob' }],
    ['mode', () => pick('pages.hooksPage.matcher_mode', /^regex/), { event: 'Stop', matcher: '', matcher_mode: 'regex' }],
  ])('an %s edit with nothing moved sends the whole trigger group', async (_what, edit, sent) => {
    await openEdit()
    await edit()
    save()
    await waitFor(() => expect(updateHook).toHaveBeenCalledTimes(1))
    expect(updateHook).toHaveBeenCalledWith('h1', sent)
  })

  it.each([['event', { event: 'UserPromptSubmit' }], ['matcher', { matcher: '*build*' }], ['mode', { matcher_mode: 'regex' }]])(
    'a matcher edit is refused, draft kept, when another tab moved the stored %s', async (_what, moved) => {
      await openEdit()
      hooks.mockImplementation(async () => ({ hooks: [{ ...STORED, ...moved }] }))
      fireEvent.change(field('pages.hooksPage.matcher'), { target: { value: '*deploy*' } })
      save()
      expect(await screen.findByText(i18nT('pages.hooksPage.changed_elsewhere_refused'))).toBeInTheDocument()
      expect(updateHook).not.toHaveBeenCalled()
      expect(field('pages.hooksPage.matcher')).toHaveValue('*deploy*')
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

  it('a save changed back on another hook leaves a pending update\'s refusal on screen', async () => {
    EXTRA.push({ ...STORED, id: 'h2', name: 'second hook' })
    let refuse: (e: Error) => void = () => {}
    updateHook.mockImplementationOnce(() => new Promise((_r, j) => { refuse = j }))
    renderPage()
    const edit = async (row: number) => {
      fireEvent.keyDown((await screen.findAllByRole('button', { name: i18nT('pages.hooksPage.more_actions') }))[row], { key: 'Enter' })
      fireEvent.click(await screen.findByRole('menuitem', { name: i18nT('pages.hooksPage.edit') }))
    }
    await edit(0)
    fireEvent.change(await screen.findByLabelText(i18nT('pages.hooksPage.timeout')), { target: { value: '301' } })
    save()
    await waitFor(() => expect(field('pages.hooksPage.timeout')).toBeDisabled())
    await edit(1)
    await waitFor(() => expect(field('pages.hooksPage.hook_name')).toHaveValue('second hook'))
    save()
    await waitFor(() => expect(screen.queryByLabelText(i18nT('pages.hooksPage.hook_name'))).toBeNull())
    await act(async () => { refuse(new Error('timeout out of range')) })
    expect(await screen.findByText('timeout out of range')).toBeInTheDocument()
    expect(updateHook).toHaveBeenCalledTimes(1)
  })

  it('a changed save on another hook neither hides a pending update\'s refusal nor frees its editor', async () => {
    EXTRA.push({ ...STORED, id: 'h2', name: 'second hook' })
    let refuse: (e: Error) => void = () => {}
    updateHook.mockImplementationOnce(() => new Promise((_r, j) => { refuse = j }))
    renderPage()
    const edit = async (row: number) => {
      fireEvent.keyDown((await screen.findAllByRole('button', { name: i18nT('pages.hooksPage.more_actions') }))[row], { key: 'Enter' })
      fireEvent.click(await screen.findByRole('menuitem', { name: i18nT('pages.hooksPage.edit') }))
    }
    await edit(0)
    fireEvent.change(await screen.findByLabelText(i18nT('pages.hooksPage.timeout')), { target: { value: '301' } })
    save()
    await waitFor(() => expect(field('pages.hooksPage.timeout')).toBeDisabled())
    await edit(1)
    await waitFor(() => expect(field('pages.hooksPage.hook_name')).toHaveValue('second hook'))
    fireEvent.change(field('pages.hooksPage.hook_name'), { target: { value: 'second hook, renamed' } })
    save()
    await waitFor(() => expect(updateHook).toHaveBeenCalledTimes(2))
    await waitFor(() => expect(screen.queryByLabelText(i18nT('pages.hooksPage.hook_name'))).toBeNull())
    await edit(0)
    await waitFor(() => expect(field('pages.hooksPage.timeout')).toBeDisabled())
    await act(async () => { refuse(new Error('timeout out of range')) })
    expect(await screen.findByText('timeout out of range')).toBeInTheDocument()
    expect(field('pages.hooksPage.timeout')).toBeEnabled()
  })

  it('a scope save refetches the hook and is refused when another tab changed its scope', async () => {
    STORED.scope_bot = 'reviewer'
    STORED.scope_folder = '/srv/a'
    await openEdit()
    hooks.mockImplementation(async () => ({ hooks: [{ ...STORED, scope_bot: '' }] }))
    fireEvent.change(field('pages.hooksPage.scope_folder'), { target: { value: '' } })
    save()
    expect(await screen.findByText(i18nT('pages.hooksPage.changed_elsewhere_refused'))).toBeInTheDocument()
    expect(updateHook).not.toHaveBeenCalled()
    expect(field('pages.hooksPage.scope_folder')).toHaveValue('')
  })

  it('a reopen after a refused scope save shows the scope it reread, and saves from it', async () => {
    STORED.scope_folder = '/srv/a'
    await openEdit()
    hooks.mockImplementation(async () => ({ hooks: [{ ...STORED, scope_folder: '/srv/b' }] }))
    fireEvent.change(field('pages.hooksPage.scope_folder'), { target: { value: '/srv/c' } })
    save()
    expect(await screen.findByText(i18nT('pages.hooksPage.changed_elsewhere_refused'))).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.hooksPage.cancel') }))
    fireEvent.keyDown(await screen.findByRole('button', { name: i18nT('pages.hooksPage.more_actions') }), { key: 'Enter' })
    fireEvent.click(await screen.findByRole('menuitem', { name: i18nT('pages.hooksPage.edit') }))
    await waitFor(() => expect(field('pages.hooksPage.scope_folder')).toHaveValue('/srv/b'))
    fireEvent.change(field('pages.hooksPage.scope_folder'), { target: { value: '/srv/c' } })
    save()
    await waitFor(() => expect(updateHook).toHaveBeenCalledWith('h1', { scope_bot: '', scope_folder: '/srv/c' }))
  })

  it.each(['scope_folder', 'matcher'])('a %s reread that lands after Cancel sends nothing and leaves the reopened draft open', async key => {
    let reread: (v: unknown) => void = () => {}
    await openEdit()
    hooks.mockImplementationOnce(() => new Promise(r => { reread = r }))
    fireEvent.change(field(`pages.hooksPage.${key}`), { target: { value: '/srv/a' } })
    save()
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.hooksPage.cancel') }))
    fireEvent.keyDown(await screen.findByRole('button', { name: i18nT('pages.hooksPage.more_actions') }), { key: 'Enter' })
    fireEvent.click(await screen.findByRole('menuitem', { name: i18nT('pages.hooksPage.edit') }))
    fireEvent.change(await screen.findByLabelText(i18nT('pages.hooksPage.hook_name')), { target: { value: 'typed after reopening' } })
    await act(async () => { reread({ hooks: [{ ...STORED }] }) })
    expect(updateHook).not.toHaveBeenCalled()
    expect(field('pages.hooksPage.hook_name')).toHaveValue('typed after reopening')
  })

  it('dismissing one hook\'s failed update leaves another hook\'s failure on screen', async () => {
    EXTRA.push({ ...STORED, id: 'h2', name: 'second hook' })
    updateHook.mockRejectedValueOnce(new Error('first refused')).mockRejectedValueOnce(new Error('second refused'))
    renderPage()
    const edit = async (row: number) => {
      fireEvent.keyDown((await screen.findAllByRole('button', { name: i18nT('pages.hooksPage.more_actions') }))[row], { key: 'Enter' })
      fireEvent.click(await screen.findByRole('menuitem', { name: i18nT('pages.hooksPage.edit') }))
    }
    await edit(0)
    fireEvent.change(await screen.findByLabelText(i18nT('pages.hooksPage.timeout')), { target: { value: '301' } })
    save()
    expect(await screen.findByText('first refused')).toBeInTheDocument()
    await edit(1)
    await waitFor(() => expect(field('pages.hooksPage.hook_name')).toHaveValue('second hook'))
    fireEvent.change(field('pages.hooksPage.timeout'), { target: { value: '302' } })
    save()
    await waitFor(() => expect(updateHook).toHaveBeenCalledTimes(2))
    fireEvent.click(within(screen.getByTestId('hooks-error')).getByRole('button', { name: i18nT('components.errorNotice.dismiss') }))
    expect(await screen.findByText('second refused')).toBeInTheDocument()
    expect(screen.queryByText('first refused')).toBeNull()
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
    // The update's success starts the list read: the same chain as a toggle's.
    await waitFor(() => expect(hooks.mock.calls.length).toBeGreaterThan(reads), { timeout: 5000 })
    expect(field('pages.hooksPage.hook_name')).toHaveValue('second hook')
  })

  const clearBot = () => pick('pages.hooksPage.scope_bot', i18nT('pages.hooksPage.scope_folder_chats', { folder: '/srv/a' }))
  const typeFolder = (value: string) => async () => { fireEvent.change(field('pages.hooksPage.scope_folder'), { target: { value } }) }
  it.each([
    ['a folder-only clear', typeFolder(''), { scope_bot: 'reviewer', scope_folder: '' }],
    ['a folder edit', typeFolder('/srv/b'), { scope_bot: 'reviewer', scope_folder: '/srv/b' }],
    ['a bot-only clear', clearBot, { scope_bot: '', scope_folder: '/srv/a' }],
    ['a bot clear and folder edit', async () => { await clearBot(); await typeFolder('/srv/b')() }, { scope_bot: '', scope_folder: '/srv/b' }],
  ])('%s sends the bot and folder together, so two tabs cannot combine into every chat', async (_what, edit, sent) => {
    STORED.scope_bot = 'reviewer'
    STORED.scope_folder = '/srv/a'
    await openEdit()
    await edit()
    save()
    await waitFor(() => expect(updateHook).toHaveBeenCalledTimes(1))
    expect(updateHook).toHaveBeenCalledWith('h1', sent)
  })

  it('a folder edit is refused, draft kept, when another tab removed the bot', async () => {
    STORED.scope_bot = 'reviewer'
    await openEdit()
    hooks.mockImplementation(async () => ({ hooks: [{ ...STORED, scope_bot: '' }] }))
    fireEvent.change(field('pages.hooksPage.scope_folder'), { target: { value: '/srv/a' } })
    save()
    expect(await screen.findByText(i18nT('pages.hooksPage.changed_elsewhere_refused'))).toBeInTheDocument()
    expect(updateHook).not.toHaveBeenCalled()
    expect(field('pages.hooksPage.scope_folder')).toHaveValue('/srv/a')
  })

  it.each(['scope_folder', 'matcher'])('a %s save on a hook deleted elsewhere says so, drops its row, and keeps the draft until closed', async key => {
    await openEdit()
    hooks.mockImplementation(async () => ({ hooks: [] }))
    fireEvent.change(field(`pages.hooksPage.${key}`), { target: { value: '/srv/a' } })
    save()
    expect(await screen.findByText(i18nT('pages.hooksPage.deleted_elsewhere_refused'))).toBeInTheDocument()
    expect(updateHook).not.toHaveBeenCalled()
    await waitFor(() => expect(screen.queryByRole('button', { name: i18nT('pages.hooksPage.more_actions') })).toBeNull())
    expect(field(`pages.hooksPage.${key}`)).toHaveValue('/srv/a')
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.hooksPage.cancel') }))
    await waitFor(() => expect(screen.queryByLabelText(i18nT('pages.hooksPage.command'))).toBeNull())
  })

  it('deleting the hook being edited closes its editor, as before', async () => {
    await openEdit()
    hooks.mockImplementation(async () => ({ hooks: [] }))
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.hooksPage.delete') }))
    fireEvent.click(await screen.findByRole('button', { name: i18nT('pages.hooksPage.confirm_delete_hook') }))
    await waitFor(() => expect(screen.queryByLabelText(i18nT('pages.hooksPage.command'))).toBeNull())
  })

  it('a hook reopened before the post-save refresh lands opens on what was saved', async () => {
    await openEdit()
    hooks.mockImplementation(() => new Promise(() => {}))
    fireEvent.change(field('pages.hooksPage.command'), { target: { value: 'make test' } })
    save()
    await waitFor(() => expect(screen.queryByLabelText(i18nT('pages.hooksPage.command'))).toBeNull())
    fireEvent.keyDown(screen.getByRole('button', { name: i18nT('pages.hooksPage.more_actions') }), { key: 'Enter' })
    fireEvent.click(await screen.findByRole('menuitem', { name: i18nT('pages.hooksPage.edit') }))
    expect(await screen.findByLabelText(i18nT('pages.hooksPage.command'))).toHaveValue('make test')
  })

  it('a hook reopened before the post-save refresh opens on the hook the server stored', async () => {
    await openEdit()
    hooks.mockImplementation(() => new Promise(() => {}))
    updateHook.mockResolvedValue({ ok: true, hook: { ...STORED, scope_folder: '/srv/repo' } })
    fireEvent.change(field('pages.hooksPage.scope_folder'), { target: { value: '~/repo' } })
    hooks.mockImplementationOnce(async () => ({ hooks: [STORED] }))
    save()
    await waitFor(() => expect(screen.queryByLabelText(i18nT('pages.hooksPage.command'))).toBeNull())
    fireEvent.keyDown(screen.getByRole('button', { name: i18nT('pages.hooksPage.more_actions') }), { key: 'Enter' })
    fireEvent.click(await screen.findByRole('menuitem', { name: i18nT('pages.hooksPage.edit') }))
    expect(await screen.findByLabelText(i18nT('pages.hooksPage.scope_folder'))).toHaveValue('/srv/repo')
  })

  it('deleting a hook clears its failed update from the page', async () => {
    await openEdit()
    updateHook.mockRejectedValue(new Error('timeout out of range'))
    fireEvent.change(field('pages.hooksPage.command'), { target: { value: 'make test' } })
    save()
    expect(await screen.findByText('timeout out of range')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.hooksPage.cancel') }))
    hooks.mockImplementation(() => new Promise(() => {}))
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.hooksPage.delete') }))
    fireEvent.click(await screen.findByRole('button', { name: i18nT('pages.hooksPage.confirm_delete_hook') }))
    await waitFor(() => expect(screen.queryByText('timeout out of range')).toBeNull())
  })

  it.each([['changed', { ...STORED, event: 'UserPromptSubmit' }], ['deleted', null]])('after a refusal (%s elsewhere) Save stays off and the notice stays up until the form closes', async (_kind, row) => {
    await openEdit()
    hooks.mockImplementation(async () => ({ hooks: row ? [row] : [] }))
    fireEvent.change(field('pages.hooksPage.matcher'), { target: { value: '*deploy*' } })
    save()
    const notice = await screen.findByTestId('hook-save-refused')
    const saveBtn = screen.getByRole('button', { name: i18nT('pages.hooksPage.save') })
    // Off by aria-disabled, never native disabled, which would drop a keyboard user's focus.
    expect(saveBtn).toHaveAttribute('aria-disabled', 'true')
    expect(saveBtn).not.toBeDisabled()
    expect(within(notice).queryByRole('button')).toBeNull()
    const reads = hooks.mock.calls.length
    fireEvent.click(saveBtn)
    expect(hooks.mock.calls.length).toBe(reads)
    expect(updateHook).not.toHaveBeenCalled()
    expect(field('pages.hooksPage.matcher')).toHaveValue('*deploy*')
  })

  it('a reread that fails leaves the notice closable and Save on, so the Save can be retried', async () => {
    await openEdit()
    hooks.mockRejectedValueOnce(new Error('offline'))
    fireEvent.change(field('pages.hooksPage.matcher'), { target: { value: '*deploy*' } })
    save()
    const notice = await screen.findByTestId('hook-save-refused')
    expect(notice).toHaveTextContent('offline')
    expect(within(notice).getByRole('button')).toBeInTheDocument()
    const saveBtn = screen.getByRole('button', { name: i18nT('pages.hooksPage.save') })
    await waitFor(() => expect(saveBtn).not.toHaveAttribute('aria-disabled'))
    save()
    await waitFor(() => expect(updateHook).toHaveBeenCalledTimes(1))
  })

  it('a hook deleted here leaves the list before its refresh lands, so it cannot be reopened', async () => {
    await openEdit()
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.hooksPage.cancel') }))
    hooks.mockImplementation(() => new Promise(() => {}))
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.hooksPage.delete') }))
    fireEvent.click(await screen.findByRole('button', { name: i18nT('pages.hooksPage.confirm_delete_hook') }))
    await waitFor(() => expect(screen.queryByRole('button', { name: i18nT('pages.hooksPage.more_actions') })).toBeNull())
  })

  it('a reread that lands after a newer refresh of the same row refetches instead of showing the older row', async () => {
    let reread: (v: unknown) => void = () => {}
    await openEdit()
    hooks.mockImplementationOnce(() => new Promise(r => { reread = r }))
    fireEvent.change(field('pages.hooksPage.matcher'), { target: { value: '*deploy*' } })
    save()
    hooks.mockImplementation(async () => ({ hooks: [{ ...STORED, enabled: false }] }))
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.hooksPage.disable_hook') }))
    expect(await enabledAgain()).toBeInTheDocument()
    await act(async () => { reread({ hooks: [{ ...STORED, event: 'UserPromptSubmit' }] }) })
    expect(await screen.findByText(i18nT('pages.hooksPage.changed_elsewhere_refused'))).toBeInTheDocument()
    expect(await enabledAgain()).toBeInTheDocument()
    expect(updateHook).not.toHaveBeenCalled()
  })

  it('a refresh that drops a hook deleted elsewhere keeps its open draft', async () => {
    EXTRA.push({ ...STORED, id: 'h2', name: 'second hook' })
    renderPage()
    fireEvent.keyDown((await screen.findAllByRole('button', { name: i18nT('pages.hooksPage.more_actions') }))[0], { key: 'Enter' })
    fireEvent.click(await screen.findByRole('menuitem', { name: i18nT('pages.hooksPage.edit') }))
    fireEvent.change(await screen.findByLabelText(i18nT('pages.hooksPage.command')), { target: { value: 'make test' } })
    hooks.mockImplementation(async () => ({ hooks: [{ ...STORED, id: 'h2', name: 'second hook', enabled: false }] }))
    fireEvent.click(screen.getAllByRole('button', { name: i18nT('pages.hooksPage.disable_hook') })[1])
    expect(await enabledAgain()).toBeInTheDocument()
    expect(field('pages.hooksPage.command')).toHaveValue('make test')
  })

  it('a grouped save is refused when a refresh during its reread already shows a moved field', async () => {
    let reread: (v: unknown) => void = () => {}
    await openEdit()
    hooks.mockImplementationOnce(() => new Promise(r => { reread = r }))
    fireEvent.change(field('pages.hooksPage.matcher'), { target: { value: '*deploy*' } })
    save()
    hooks.mockImplementation(async () => ({ hooks: [{ ...STORED, event: 'UserPromptSubmit', enabled: false }] }))
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.hooksPage.disable_hook') }))
    expect(await enabledAgain()).toBeInTheDocument()
    await act(async () => { reread({ hooks: [{ ...STORED }] }) })
    expect(await screen.findByText(i18nT('pages.hooksPage.changed_elsewhere_refused'))).toBeInTheDocument()
    expect(updateHook).not.toHaveBeenCalled()
  })

  it('a grouped save whose hook a refresh removed during its reread says it was deleted and sends nothing', async () => {
    EXTRA.push({ ...STORED, id: 'h2', name: 'second hook' })
    let reread: (v: unknown) => void = () => {}
    renderPage()
    fireEvent.keyDown((await screen.findAllByRole('button', { name: i18nT('pages.hooksPage.more_actions') }))[0], { key: 'Enter' })
    fireEvent.click(await screen.findByRole('menuitem', { name: i18nT('pages.hooksPage.edit') }))
    hooks.mockImplementationOnce(() => new Promise(r => { reread = r }))
    fireEvent.change(await screen.findByLabelText(i18nT('pages.hooksPage.matcher')), { target: { value: '*deploy*' } })
    save()
    hooks.mockImplementation(async () => ({ hooks: [{ ...STORED, id: 'h2', name: 'second hook', enabled: false }] }))
    fireEvent.click(screen.getAllByRole('button', { name: i18nT('pages.hooksPage.disable_hook') })[1])
    expect(await enabledAgain()).toBeInTheDocument()
    await act(async () => { reread({ hooks: [{ ...STORED }, { ...STORED, id: 'h2', name: 'second hook' }] }) })
    expect(await screen.findByText(i18nT('pages.hooksPage.deleted_elsewhere_refused'))).toBeInTheDocument()
    expect(updateHook).not.toHaveBeenCalled()
  })

  it('a list refresh still in flight cannot land over a refused save\'s reread', async () => {
    EXTRA.push({ ...STORED, id: 'h2', name: 'second hook' })
    let older: (v: unknown) => void = () => {}
    renderPage()
    fireEvent.keyDown((await screen.findAllByRole('button', { name: i18nT('pages.hooksPage.more_actions') }))[0], { key: 'Enter' })
    fireEvent.click(await screen.findByRole('menuitem', { name: i18nT('pages.hooksPage.edit') }))
    await screen.findByLabelText(i18nT('pages.hooksPage.matcher'))
    const moved = { ...STORED, event: 'UserPromptSubmit' }
    hooks.mockImplementationOnce(() => new Promise(r => { older = r }))
    hooks.mockImplementation(async () => ({ hooks: [moved, { ...STORED, id: 'h2', name: 'second hook', enabled: false }] }))
    fireEvent.click(screen.getAllByRole('button', { name: i18nT('pages.hooksPage.disable_hook') })[1])
    await listReads(2)
    fireEvent.change(field('pages.hooksPage.matcher'), { target: { value: '*deploy*' } })
    save()
    expect(await screen.findByText(i18nT('pages.hooksPage.changed_elsewhere_refused'))).toBeInTheDocument()
    await act(async () => { older({ hooks: [{ ...STORED }, { ...STORED, id: 'h2', name: 'second hook' }] }) })
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.hooksPage.cancel') }))
    fireEvent.keyDown((await screen.findAllByRole('button', { name: i18nT('pages.hooksPage.more_actions') }))[0], { key: 'Enter' })
    fireEvent.click(await screen.findByRole('menuitem', { name: i18nT('pages.hooksPage.edit') }))
    fireEvent.change(await screen.findByLabelText(i18nT('pages.hooksPage.matcher')), { target: { value: '*deploy*' } })
    save()
    await waitFor(() => expect(updateHook).toHaveBeenCalledWith('h1', { event: 'UserPromptSubmit', matcher: '*deploy*', matcher_mode: 'glob' }))
  })

  it('a reread that lands after Cancel leaves another hook\'s refresh to land', async () => {
    EXTRA.push({ ...STORED, id: 'h2', name: 'second hook' })
    let reread: (v: unknown) => void = () => {}
    let refreshed: (v: unknown) => void = () => {}
    renderPage()
    fireEvent.keyDown((await screen.findAllByRole('button', { name: i18nT('pages.hooksPage.more_actions') }))[0], { key: 'Enter' })
    fireEvent.click(await screen.findByRole('menuitem', { name: i18nT('pages.hooksPage.edit') }))
    hooks.mockImplementationOnce(() => new Promise(r => { reread = r }))
    fireEvent.change(await screen.findByLabelText(i18nT('pages.hooksPage.matcher')), { target: { value: '*deploy*' } })
    save()
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.hooksPage.cancel') }))
    hooks.mockImplementationOnce(() => new Promise(r => { refreshed = r }))
    fireEvent.click(screen.getAllByRole('button', { name: i18nT('pages.hooksPage.disable_hook') })[1])
    await listReads(3)
    await act(async () => { reread({ hooks: [{ ...STORED, event: 'UserPromptSubmit' }, { ...STORED, id: 'h2', name: 'second hook' }] }) })
    await act(async () => { refreshed({ hooks: [{ ...STORED }, { ...STORED, id: 'h2', name: 'second hook', enabled: false }] }) })
    expect(await enabledAgain()).toBeInTheDocument()
    expect(updateHook).not.toHaveBeenCalled()
  })

  it('a grouped save is refused when a field it also sends moved, so another tab\'s command survives', async () => {
    await openEdit()
    hooks.mockImplementation(async () => ({ hooks: [{ ...STORED, command: 'make lint' }] }))
    fireEvent.change(field('pages.hooksPage.matcher'), { target: { value: '*deploy*' } })
    fireEvent.change(field('pages.hooksPage.command'), { target: { value: 'make test' } })
    save()
    expect(await screen.findByText(i18nT('pages.hooksPage.changed_elsewhere_refused'))).toBeInTheDocument()
    expect(updateHook).not.toHaveBeenCalled()
  })

  it('a refused save takes only its own hook from the reread, so other rows keep what the list shows', async () => {
    EXTRA.push({ ...STORED, id: 'h2', name: 'second hook' })
    renderPage()
    fireEvent.keyDown((await screen.findAllByRole('button', { name: i18nT('pages.hooksPage.more_actions') }))[0], { key: 'Enter' })
    fireEvent.click(await screen.findByRole('menuitem', { name: i18nT('pages.hooksPage.edit') }))
    await screen.findByLabelText(i18nT('pages.hooksPage.command'))
    hooks.mockImplementationOnce(async () => ({ hooks: [{ ...STORED, event: 'UserPromptSubmit' }, { ...STORED, id: 'h2', name: 'an older second hook' }] }))
    fireEvent.change(field('pages.hooksPage.matcher'), { target: { value: '*deploy*' } })
    save()
    expect(await screen.findByText(i18nT('pages.hooksPage.changed_elsewhere_refused'))).toBeInTheDocument()
    expect(screen.getAllByText('second hook').length).toBeGreaterThan(0)
    expect(screen.queryByText('an older second hook')).toBeNull()
  })

  it.each([['/srv/a', '/srv/a '], [' /srv/a ', ' /srv/a  ']])('a folder %j only padded with more spaces is not sent', async (stored, typed) => {
    STORED.scope_folder = stored
    await openEdit()
    fireEvent.change(field('pages.hooksPage.scope_folder'), { target: { value: typed } })
    save()
    await waitFor(() => expect(screen.queryByLabelText(i18nT('pages.hooksPage.command'))).toBeNull())
    expect(updateHook).not.toHaveBeenCalled()
  })

  const openRow = async (row: number) => {
    fireEvent.keyDown((await screen.findAllByRole('button', { name: i18nT('pages.hooksPage.more_actions') }))[row], { key: 'Enter' })
    fireEvent.click(await screen.findByRole('menuitem', { name: i18nT('pages.hooksPage.edit') }))
  }
  it('another hook opened during a grouped save\'s reread opens once that save is sent', async () => {
    EXTRA.push({ ...STORED, id: 'h2', name: 'second hook' })
    let reread: (v: unknown) => void = () => {}
    renderPage()
    await openRow(0)
    hooks.mockImplementationOnce(() => new Promise(r => { reread = r }))
    fireEvent.change(await screen.findByLabelText(i18nT('pages.hooksPage.matcher')), { target: { value: '*deploy*' } })
    save()
    await openRow(1)
    expect(field('pages.hooksPage.matcher')).toHaveValue('*deploy*')
    await act(async () => { reread({ hooks: [{ ...STORED }, { ...STORED, id: 'h2', name: 'second hook' }] }) })
    await waitFor(() => expect(updateHook).toHaveBeenCalledWith('h1', { event: 'Stop', matcher: '*deploy*', matcher_mode: 'glob' }))
    await waitFor(() => expect(field('pages.hooksPage.hook_name')).toHaveValue('second hook'))
  })

  it('deleting the hook during its grouped save\'s reread sends no update, even when the reread still lists it', async () => {
    let reread: (v: unknown) => void = () => {}
    await openEdit()
    hooks.mockImplementationOnce(() => new Promise(r => { reread = r }))
    fireEvent.change(field('pages.hooksPage.matcher'), { target: { value: '*deploy*' } })
    save()
    hooks.mockImplementation(async () => ({ hooks: [] }))
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.hooksPage.delete') }))
    fireEvent.click(await screen.findByRole('button', { name: i18nT('pages.hooksPage.confirm_delete_hook') }))
    await waitFor(() => expect(screen.queryByLabelText(i18nT('pages.hooksPage.command'))).toBeNull())
    await act(async () => { reread({ hooks: [{ ...STORED }] }) })
    expect(updateHook).not.toHaveBeenCalled()
  })

  it('another hook opened during a grouped save\'s reread waits while that save is refused, so its draft stays', async () => {
    EXTRA.push({ ...STORED, id: 'h2', name: 'second hook' })
    let reread: (v: unknown) => void = () => {}
    renderPage()
    await openRow(0)
    hooks.mockImplementationOnce(() => new Promise(r => { reread = r }))
    fireEvent.change(await screen.findByLabelText(i18nT('pages.hooksPage.matcher')), { target: { value: '*deploy*' } })
    save()
    await openRow(1)
    await act(async () => { reread({ hooks: [{ ...STORED, event: 'UserPromptSubmit' }, { ...STORED, id: 'h2', name: 'second hook' }] }) })
    expect(await screen.findByText(i18nT('pages.hooksPage.changed_elsewhere_refused'))).toBeInTheDocument()
    expect(field('pages.hooksPage.hook_name')).toHaveValue('lint on stop')
    expect(field('pages.hooksPage.matcher')).toHaveValue('*deploy*')
    expect(updateHook).not.toHaveBeenCalled()
  })

  it('a reread cancelled on a hook cannot release a newer save of the same hook or its waiting switch', async () => {
    EXTRA.push({ ...STORED, id: 'h2', name: 'second hook' })
    let first: (v: unknown) => void = () => {}
    let second: (v: unknown) => void = () => {}
    const both = { hooks: [{ ...STORED }, { ...STORED, id: 'h2', name: 'second hook' }] }
    renderPage()
    await openRow(0)
    hooks.mockImplementationOnce(() => new Promise(r => { first = r }))
    fireEvent.change(await screen.findByLabelText(i18nT('pages.hooksPage.matcher')), { target: { value: '*a*' } })
    save()
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.hooksPage.cancel') }))
    await openRow(0)
    hooks.mockImplementationOnce(() => new Promise(r => { second = r }))
    fireEvent.change(await screen.findByLabelText(i18nT('pages.hooksPage.matcher')), { target: { value: '*b*' } })
    save()
    await openRow(1)
    await act(async () => { first(both) })
    expect(field('pages.hooksPage.matcher')).toHaveValue('*b*')
    await act(async () => { second(both) })
    await waitFor(() => expect(field('pages.hooksPage.hook_name')).toHaveValue('second hook'))
    expect(updateHook).toHaveBeenCalledTimes(1)
    expect(updateHook).toHaveBeenCalledWith('h1', { event: 'Stop', matcher: '*b*', matcher_mode: 'glob' })
  })

  it('a grouped save whose page closed during its reread still sends when the reread is clean', async () => {
    let reread: (v: unknown) => void = () => {}
    const { unmount } = renderPage()
    await openRow(0)
    hooks.mockImplementationOnce(() => new Promise(r => { reread = r }))
    fireEvent.change(await screen.findByLabelText(i18nT('pages.hooksPage.matcher')), { target: { value: '*deploy*' } })
    save()
    unmount()
    await act(async () => { reread({ hooks: [{ ...STORED }] }) })
    await waitFor(() => expect(updateHook).toHaveBeenCalledWith('h1', { event: 'Stop', matcher: '*deploy*', matcher_mode: 'glob' }))
  })

  it('a rename of a tool hook stored with another matcher mode sends glob, as the form shows it', async () => {
    const tool = { ...STORED, event: 'PreToolUse', matcher: '*fs_write*', matcher_mode: 'regex' }
    hooks.mockImplementation(async () => ({ hooks: [tool] }))
    await openEdit()
    fireEvent.change(field('pages.hooksPage.hook_name'), { target: { value: 'guard writes' } })
    save()
    await waitFor(() => expect(updateHook).toHaveBeenCalledTimes(1))
    expect(updateHook).toHaveBeenCalledWith('h1', { name: 'guard writes', event: 'PreToolUse', matcher: '*fs_write*', matcher_mode: 'glob' })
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
