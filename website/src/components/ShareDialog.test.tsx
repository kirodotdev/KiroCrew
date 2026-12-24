import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { afterEach, describe, expect, it } from 'vitest'
import { server } from '../../integration/mocks/server'
import { renderWithProviders } from '../test/helpers'
import { ShareDialogHost, openShareDialog } from './ShareDialog'
import { emailsIn } from './SharePeoplePicker'
import type { ConnectedServer, SharedOnServer, ShareSuggestion } from '../api/client'

const A: ConnectedServer = { id: 'ps-aaaaaaaaaaaa', url: 'https://a.example.com', name: 'A', signedIn: true, member: { name: 'Ada', email: 'ada@example.com' } }
const B: ConnectedServer = { ...A, id: 'ps-bbbbbbbbbbbb', url: 'https://b.example.com', name: 'B' }

const PEOPLE: ShareSuggestion[] = [
  { type: 'member', id: 'm-bea', name: 'Bea Brown', email: 'bea@corp.example' },
  { type: 'group', id: 'okta:design', name: 'okta:design', email: '' },
]

function answers(servers: ConnectedServer[], share: SharedOnServer | null, puts: unknown[] = [], deletes: string[] = []) {
  server.use(
    http.get('*/api/connected-servers/shares/people', ({ request }) => {
      const q = (new URL(request.url).searchParams.get('q') ?? '').toLowerCase()
      return HttpResponse.json({ people: PEOPLE.filter(p => `${p.name} ${p.email} ${p.id}`.toLowerCase().includes(q)) })
    }),
    http.get('*/api/connected-servers', () => HttpResponse.json({ servers })),
    http.get('*/api/connected-servers/shares', () => HttpResponse.json({ enabled: true, folders: [], sessions: [] })),
    http.get('*/api/connected-servers/shares/one', () => HttpResponse.json({ share })),
    http.put('*/api/connected-servers/shares/one', async ({ request }) => {
      puts.push(await request.json())
      return HttpResponse.json({ share: share ?? { serverId: A.id, serverName: 'A', folderId: 'f-aaaaaaaaaaaaaaaa', people: [] } })
    }),
    http.delete('*/api/connected-servers/shares/one', ({ request }) => {
      deletes.push(new URL(request.url).search)
      return HttpResponse.json({ stopped: true })
    }),
  )
}

afterEach(() => { act(() => { openShareDialog({ kind: 'folder', id: '', name: '' }) }) })

describe('ShareDialog', () => {
  it('reads people out of what was typed', () => {
    expect(emailsIn('bea@corp.example, cy@corp.example\nnot-an-email')).toEqual(['bea@corp.example', 'cy@corp.example'])
  })

  it('shares a folder with the people typed, on the one server, without asking which', async () => {
    const puts: unknown[] = []
    answers([A], null, puts)
    renderWithProviders(<ShareDialogHost />)
    act(() => { openShareDialog({ kind: 'folder', id: 'fold-1', name: 'Website' }) })
    const dialog = await screen.findByTestId('share-dialog')
    expect(within(dialog).queryByTestId('share-server')).toBeNull()
    fireEvent.change(screen.getByTestId('share-people'), { target: { value: 'bea@corp.example, cy@corp.example' } })
    await waitFor(() => expect(screen.getByTestId('share-save')).toBeEnabled())
    fireEvent.click(screen.getByTestId('share-save'))
    await waitFor(() => expect(puts).toEqual([{
      kind: 'folder', id: 'fold-1', serverId: A.id,
      people: [{ type: 'email', id: 'bea@corp.example' }, { type: 'email', id: 'cy@corp.example' }],
    }]))
    await waitFor(() => expect(screen.queryByTestId('share-dialog')).toBeNull())
  })

  it('suggests people and groups as you type, picked with the keyboard or a click', async () => {
    const puts: unknown[] = []
    answers([A], null, puts)
    renderWithProviders(<ShareDialogHost />)
    act(() => { openShareDialog({ kind: 'folder', id: 'fold-1', name: 'Website' }) })
    const box = await screen.findByTestId('share-people')
    fireEvent.change(box, { target: { value: 'bea' } })
    const bea = await screen.findByRole('option', { name: /Bea Brown/ })
    expect(bea).toHaveAttribute('aria-selected', 'true')
    fireEvent.keyDown(box, { key: 'Enter' })
    expect(within(screen.getByTestId('share-people-list')).getByText('Bea Brown')).toBeInTheDocument()
    expect(box).toHaveValue('')
    fireEvent.change(box, { target: { value: 'des' } })
    fireEvent.click(await screen.findByRole('option', { name: /design/ }))
    // Bea is chosen already, so she is not offered again.
    fireEvent.change(box, { target: { value: 'b' } })
    await waitFor(() => expect(screen.queryByRole('option', { name: /Bea Brown/ })).toBeNull())
    fireEvent.click(screen.getByTestId('share-save'))
    await waitFor(() => expect(puts).toEqual([{
      kind: 'folder', id: 'fold-1', serverId: A.id,
      people: [{ type: 'member', id: 'm-bea' }, { type: 'group', id: 'okta:design' }],
    }]))
  })

  it('leaves the keys that finish a composed word to the input method', async () => {
    answers([A], null, [])
    renderWithProviders(<ShareDialogHost />)
    act(() => { openShareDialog({ kind: 'folder', id: 'fold-1', name: 'Website' }) })
    const box = await screen.findByTestId('share-people')
    fireEvent.compositionStart(box)
    fireEvent.change(box, { target: { value: 'bea' } })
    await screen.findByRole('option', { name: /Bea Brown/ })
    for (const key of ['Tab', 'Enter', 'Escape']) fireEvent.keyDown(box, { key, isComposing: true })
    expect(box).toHaveValue('bea')
    expect(screen.queryByTestId('share-people-list')).toBeNull()
    expect(screen.getByTestId('share-dialog')).toBeInTheDocument()
  })

  it('offers an email nobody on the server matches as itself', async () => {
    const puts: unknown[] = []
    answers([A], null, puts)
    renderWithProviders(<ShareDialogHost />)
    act(() => { openShareDialog({ kind: 'folder', id: 'fold-1', name: 'Website' }) })
    const box = await screen.findByTestId('share-people')
    fireEvent.change(box, { target: { value: 'new@corp.example' } })
    const option = await screen.findByRole('option', { name: /new@corp\.example/ })
    fireEvent.keyDown(box, { key: 'Enter' })
    expect(option).not.toBeInTheDocument()
    fireEvent.click(screen.getByTestId('share-save'))
    await waitFor(() => expect(puts).toEqual([{
      kind: 'folder', id: 'fold-1', serverId: A.id, people: [{ type: 'email', id: 'new@corp.example' }],
    }]))
  })

  it('asks which server only when more than one is signed in', async () => {
    answers([A, B], null)
    renderWithProviders(<ShareDialogHost />)
    act(() => { openShareDialog({ kind: 'session', id: 'dashboard:x', name: 'Plan' }) })
    expect(await screen.findByTestId('share-server')).toBeInTheDocument()
  })

  it('removes a person from an existing share and keeps the rest', async () => {
    const puts: unknown[] = []
    answers([A, B], {
      serverId: A.id, serverName: 'A', folderId: 'f-aaaaaaaaaaaaaaaa',
      people: [
        { type: 'member', id: 'm-bea', name: 'Bea', email: 'bea@corp.example' },
        { type: 'member', id: 'm-cy', name: 'Cy', email: 'cy@corp.example' },
      ],
    }, puts)
    renderWithProviders(<ShareDialogHost />)
    act(() => { openShareDialog({ kind: 'folder', id: 'fold-1', name: 'Website' }) })
    const list = await screen.findByTestId('share-people-list')
    expect(screen.queryByTestId('share-server')).toBeNull()
    fireEvent.click(within(list).getAllByTestId('share-person-remove')[0])
    fireEvent.click(screen.getByTestId('share-save'))
    await waitFor(() => expect(puts).toEqual([{
      kind: 'folder', id: 'fold-1', serverId: A.id, people: [{ type: 'member', id: 'm-cy' }],
    }]))
  })

  it('stops sharing only after the person confirms', async () => {
    const deletes: string[] = []
    answers([A], { serverId: A.id, serverName: 'A', folderId: 'f-aaaaaaaaaaaaaaaa', people: [] }, [], deletes)
    renderWithProviders(<ShareDialogHost />)
    act(() => { openShareDialog({ kind: 'folder', id: 'fold-1', name: 'Website' }) })
    fireEvent.click(await screen.findByTestId('share-stop'))
    expect(deletes).toEqual([])
    // The confirm's own button, above the dialog's Stop sharing.
    await waitFor(() => expect(document.querySelector('[data-guide-confirm]')).not.toBeNull())
    fireEvent.click(document.querySelector('[data-guide-confirm]') as HTMLElement)
    await waitFor(() => expect(deletes).toEqual(['?kind=folder&id=fold-1']))
  })
})
