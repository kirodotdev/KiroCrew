/**
 * The "Bots this app can reach" card: hidden for an app with no Bot scope, a
 * checkbox per Bot, a scope the owner has not approved marked, and Save storing
 * exactly the ticked list.
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import type { ReactNode } from 'react'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const api = vi.hoisted(() => ({
  members: vi.fn(),
  getAppBotGrants: vi.fn(),
  setAppBotGrants: vi.fn(),
  getAppBotMemory: vi.fn(),
  setAppBotMemory: vi.fn(),
}))
vi.mock('../api/client', () => ({ api }))

import AppDetailBotGrants from './AppDetailBotGrants'
import { MEMBERS_ROSTER_QUERY_KEY } from '../api/membersQuery'
import { newQueryClient } from '../api/queryClient'
import { i18nT } from '../i18n/t'
import { PREVIEW_BOT_CHAT_APP_TOOLS, setPreviewFlag } from '../utils/previewFlags'

function wrap(children: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return <MemoryRouter><QueryClientProvider client={client}>{children}</QueryClientProvider></MemoryRouter>
}

beforeEach(() => {
  // Nothing else clears these mocks, so calls and answers from an earlier test would carry in.
  vi.resetAllMocks()
  api.members.mockResolvedValue({
    members: [
      { name: 'code-reviewer', slug: 'code-reviewer', display_name: 'Reviewer' },
      { name: 'writer', slug: 'writer' },
    ],
  })
  api.getAppBotGrants.mockResolvedValue({ bots: ['writer'], declaredScopes: ['read', 'wake'], scopes: ['read'] })
  api.getAppBotMemory.mockResolvedValue({ memory: 'read' })
  api.setAppBotGrants.mockImplementation(async (_name: string, bots: string[]) => ({ bots, declaredScopes: ['read', 'wake'], scopes: ['read'] }))
})

describe('AppDetailBotGrants', () => {
  it('renders nothing for an app that declares no Bot scope', () => {
    const { container } = render(wrap(<AppDetailBotGrants appName="notes" declared={undefined} />))
    expect(container.textContent).toBe('')
    expect(api.getAppBotGrants).not.toHaveBeenCalled()
  })

  it('shows the Bot list for an app whose Crew API scopes use Bots, and none for other scopes', async () => {
    const { unmount } = render(wrap(<AppDetailBotGrants appName="notes" declared={undefined} crewApi={['responses:write']} />))
    expect(api.getAppBotGrants).not.toHaveBeenCalled()
    unmount()
    render(wrap(<AppDetailBotGrants appName="notes" declared={undefined} crewApi={['responses:write', 'bots:chat']} />))
    expect(await screen.findByRole('checkbox', { name: 'writer' })).toBeInTheDocument()
    expect(screen.getByTestId('bots-scope-crew-api')).toHaveTextContent(i18nT('pages.appDetailPage.bots_scope_crew_api'))
  })

  it('shows the ticked list, marks an unapproved scope, and saves the new ticks', async () => {
    render(wrap(<AppDetailBotGrants appName="notes" declared={['read', 'wake']} />))
    const writer = await screen.findByRole('checkbox', { name: 'writer' })
    await waitFor(() => expect(writer).toBeChecked())
    const reviewer = screen.getByRole('checkbox', { name: 'Reviewer' })
    expect(reviewer).not.toBeChecked()
    expect(screen.getAllByText(/not approved/)).toHaveLength(1)

    fireEvent.click(reviewer)
    fireEvent.click(screen.getByRole('button', { name: 'Save bot access' }))
    await waitFor(() => expect(api.setAppBotGrants).toHaveBeenCalledWith('notes', ['writer', 'code-reviewer']))
    expect(await screen.findByRole('status')).toHaveTextContent('Saved.')
  })

  const CREATES = ['bots:chat', 'bots:create']
  const text = (key: string) => i18nT(`pages.appDetailPage.${key}`)
  const boxes = () => screen.getAllByRole('checkbox').map(box => box.getAttribute('aria-label'))

  it('lists a Bot the app made in a read-only group, with no checkbox', async () => {
    api.getAppBotGrants.mockResolvedValue({ bots: ['writer'], appCreatedBots: ['code-reviewer'], declaredScopes: [], scopes: [] })
    render(wrap(<AppDetailBotGrants appName="notes" declared={undefined} crewApi={CREATES} />))
    const group = await screen.findByRole('region', { name: text('bots_made_title') })
    expect(group).toHaveTextContent('Reviewer')
    expect(group).toHaveTextContent(text('bots_made_hint'))
    expect(within(group).queryByRole('checkbox')).toBeNull()
    expect(boxes()).toEqual(['writer'])
    expect(screen.getByText(text('bots_pick_hint_made'))).toBeInTheDocument()
    expect(screen.queryByText(text('bots_pick_hint'))).toBeNull()
  })

  it('keeps the checkbox of a Bot the app made when permissions.bots needs the tick', async () => {
    api.getAppBotGrants.mockResolvedValue({ bots: [], appCreatedBots: ['code-reviewer'], declaredScopes: ['read'], scopes: ['read'] })
    render(wrap(<AppDetailBotGrants appName="notes" declared={['read']} crewApi={CREATES} />))
    const group = await screen.findByTestId('bots-made-by-app')
    expect(group).toHaveTextContent('Reviewer')
    expect(group).toHaveTextContent(text('bots_made_hint'))
    const reviewer = screen.getByRole('checkbox', { name: 'Reviewer' })
    expect(reviewer).not.toBeChecked()
    fireEvent.click(reviewer)
    fireEvent.click(screen.getByRole('button', { name: 'Save bot access' }))
    await waitFor(() => expect(api.setAppBotGrants).toHaveBeenCalledWith('notes', ['code-reviewer']))
    expect(await screen.findByRole('status')).toHaveTextContent('Saved.')
  })

  it('shows a Bot that is both made by the app and ticked in both places, so the tick can go', async () => {
    api.getAppBotGrants.mockResolvedValue({ bots: ['code-reviewer', 'writer'], appCreatedBots: ['code-reviewer'], declaredScopes: [], scopes: [] })
    render(wrap(<AppDetailBotGrants appName="notes" declared={undefined} crewApi={CREATES} />))
    const group = await screen.findByTestId('bots-made-by-app')
    expect(group).toHaveTextContent('Reviewer')
    expect(group).toHaveTextContent(text('bots_made_hint'))
    const reviewer = screen.getByRole('checkbox', { name: 'Reviewer' })
    expect(reviewer).toBeChecked()
    fireEvent.click(reviewer)
    // Unticked but not saved: the box stays, so the owner can change their mind.
    expect(screen.getByRole('checkbox', { name: 'Reviewer' })).not.toBeChecked()
    api.getAppBotGrants.mockResolvedValue({ bots: ['writer'], appCreatedBots: ['code-reviewer'], declaredScopes: [], scopes: [] })
    fireEvent.click(screen.getByRole('button', { name: 'Save bot access' }))
    await waitFor(() => expect(api.setAppBotGrants).toHaveBeenCalledWith('notes', ['writer']))
    await waitFor(() => expect(boxes()).toEqual(['writer']))
    expect(screen.getByTestId('bots-made-by-app')).toHaveTextContent('Reviewer')
  })

  it('has no hint and no Save when the app made every Bot', async () => {
    api.getAppBotGrants.mockResolvedValue({ bots: [], appCreatedBots: ['code-reviewer', 'writer'], declaredScopes: [], scopes: [] })
    render(wrap(<AppDetailBotGrants appName="notes" declared={undefined} crewApi={CREATES} />))
    await screen.findByTestId('bots-made-by-app')
    expect(screen.queryByRole('checkbox')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Save bot access' })).toBeNull()
    expect(screen.queryByText(text('bots_pick_hint_made'))).toBeNull()
    expect(screen.queryByText(text('bots_none'))).toBeNull()
  })

  it('has no group while the server names none, as for a paused, expired or revoked grant', async () => {
    api.getAppBotGrants.mockResolvedValue({ bots: [], appCreatedBots: [], declaredScopes: [], scopes: [] })
    render(wrap(<AppDetailBotGrants appName="notes" declared={undefined} crewApi={CREATES} />))
    await waitFor(() => expect(boxes()).toEqual(['Reviewer', 'writer']))
    expect(screen.queryByTestId('bots-made-by-app')).toBeNull()
    expect(screen.getByText(text('bots_pick_hint'))).toBeInTheDocument()
  })

  it.each(['roster', 'app'])('names a Bot the app made after the page opened, once the %s changed', async (changed) => {
    const client = newQueryClient()
    render(<MemoryRouter><QueryClientProvider client={client}><AppDetailBotGrants appName="notes" declared={undefined} crewApi={['bots:chat', 'bots:create']} /></QueryClientProvider></MemoryRouter>)
    const reviewer = await screen.findByRole('checkbox', { name: 'Reviewer' })
    await waitFor(() => expect(reviewer).toBeEnabled())
    expect(screen.getByText(i18nT('pages.appDetailPage.bots_pick_hint'))).toBeInTheDocument()
    fireEvent.click(reviewer)
    api.getAppBotGrants.mockResolvedValue({ bots: ['writer'], appCreatedBots: ['writer'], declaredScopes: [], scopes: [] })
    if (changed === 'roster') await client.invalidateQueries({ queryKey: MEMBERS_ROSTER_QUERY_KEY })
    else window.dispatchEvent(new Event('mc:apps-changed'))
    expect(await screen.findByTestId('bots-made-by-app')).toHaveTextContent('writer')
    expect(reviewer).toBeChecked()
  })

  it('names the first Bot as the roster shows it, not by its config key', async () => {
    api.members.mockResolvedValue({
      members: [
        { name: 'mate', slug: 'mate' },
        { name: 'writer', slug: 'writer' },
      ],
    })
    render(wrap(<AppDetailBotGrants appName="notes" declared={['read', 'wake']} />))
    const first = await screen.findByRole('checkbox', { name: i18nT('components.assistantWelcome.default_name') })
    expect(first).toHaveAttribute('id', 'bot-grant-notes-mate')
    expect(screen.queryByRole('checkbox', { name: 'mate' })).toBeNull()
    expect(screen.getByText(i18nT('components.assistantWelcome.default_name'))).toBeInTheDocument()
  })

  it('shows the display name a Bot has, trimmed, even for the first Bot', async () => {
    api.members.mockResolvedValue({ members: [{ name: 'mate', slug: 'mate', display_name: ' Scout ' }] })
    render(wrap(<AppDetailBotGrants appName="notes" declared={['read']} />))
    expect(await screen.findByRole('checkbox', { name: 'Scout' })).toBeInTheDocument()
  })

  it('sorts the first Bot by the name it shows', async () => {
    api.members.mockResolvedValue({
      members: [
        { name: 'writer', slug: 'writer' },
        { name: 'mate', slug: 'mate' },
        { name: 'cat', slug: 'cat' },
      ],
    })
    render(wrap(<AppDetailBotGrants appName="notes" declared={['read']} />))
    await screen.findByRole('checkbox', { name: i18nT('components.assistantWelcome.default_name') })
    expect(screen.getAllByRole('checkbox').map(box => box.getAttribute('aria-label'))).toEqual([i18nT('components.assistantWelcome.default_name'), 'cat', 'writer'])
  })

  it('saves the first Bot by its slug, not its shown name', async () => {
    api.members.mockResolvedValue({ members: [{ name: 'mate', slug: 'mate' }] })
    api.getAppBotGrants.mockResolvedValue({ bots: [], declaredScopes: ['read'], scopes: ['read'] })
    render(wrap(<AppDetailBotGrants appName="notes" declared={['read']} />))
    const first = await screen.findByRole('checkbox', { name: i18nT('components.assistantWelcome.default_name') })
    await waitFor(() => expect(first).toBeEnabled())
    fireEvent.click(first)
    fireEvent.click(screen.getByRole('button', { name: 'Save bot access' }))
    await waitFor(() => expect(api.setAppBotGrants).toHaveBeenCalledWith('notes', ['mate']))
  })

  it('with no Bots, links to New bot and shows no Save', async () => {
    api.members.mockResolvedValue({ members: [] })
    api.getAppBotGrants.mockResolvedValue({ bots: [], declaredScopes: ['read'], scopes: ['read'] })
    render(wrap(<AppDetailBotGrants appName="notes" declared={['read']} />))
    expect(await screen.findByText('You have no bots yet.')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'New bot' })).toHaveAttribute('href', '/members?create=1')
    expect(screen.queryByRole('button', { name: 'Save bot access' })).toBeNull()
  })

  it('says the tools scope waits on its preview, with a link, only while the preview is off', async () => {
    setPreviewFlag(PREVIEW_BOT_CHAT_APP_TOOLS, false)
    const { unmount } = render(wrap(<AppDetailBotGrants appName="notes" declared={['read', 'tools']} />))
    const note = await screen.findByTestId('bots-scope-tools-preview-off')
    expect(note).toHaveTextContent("Off until you turn on App tools in bot chats.")
    expect(screen.getByRole('link', { name: 'App tools in bot chats' })).toHaveAttribute('href', '/settings/developer/feature-previews')
    unmount()
    setPreviewFlag(PREVIEW_BOT_CHAT_APP_TOOLS, true)
    render(wrap(<AppDetailBotGrants appName="notes" declared={['read', 'tools']} />))
    await screen.findByRole('checkbox', { name: 'writer' })
    expect(screen.queryByTestId('bots-scope-tools-preview-off')).toBeNull()
    setPreviewFlag(PREVIEW_BOT_CHAT_APP_TOOLS, false)
  })
  // A failed roster read with nothing cached re-reads every 30s, and the
  // re-read clears `error` while it runs: the notice and its text hold through it.
  it('keeps the read failure notice and its message up while the failed roster re-reads', async () => {
    api.members.mockRejectedValue(new Error('Members request failed (HTTP 500)'))
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(<MemoryRouter><QueryClientProvider client={client}><AppDetailBotGrants appName="notes" declared={['read']} /></QueryClientProvider></MemoryRouter>)
    expect(await screen.findByText('Members request failed (HTTP 500)', {}, { timeout: 5000 })).toBeInTheDocument()

    api.members.mockImplementation(() => new Promise<never>(() => {}))
    const calls = api.members.mock.calls.length
    void client.refetchQueries({ queryKey: MEMBERS_ROSTER_QUERY_KEY })
    await waitFor(() => expect(api.members.mock.calls.length).toBe(calls + 1))
    expect(client.getQueryState(MEMBERS_ROSTER_QUERY_KEY)?.fetchStatus).toBe('fetching')
    expect(screen.getByText('Members request failed (HTTP 500)')).toBeInTheDocument()
    client.clear()
  })
})

describe('AppDetailBotGrants Bot memory', () => {
  it('shows the Bot memory choice only for a bots:chat grant', async () => {
    const { unmount } = render(wrap(<AppDetailBotGrants appName="notes" declared={undefined} crewApi={['bots:read']} />))
    expect(await screen.findByRole('checkbox', { name: 'writer' })).toBeInTheDocument()
    expect(screen.queryByTestId('app-bot-memory')).toBeNull()
    expect(api.getAppBotMemory).not.toHaveBeenCalled()
    unmount()
    render(wrap(<AppDetailBotGrants appName="notes" declared={undefined} crewApi={['bots:chat']} />))
    expect(await screen.findByTestId('app-bot-memory')).toBeInTheDocument()
    await waitFor(() => expect(api.getAppBotMemory).toHaveBeenCalledWith('notes'))
  })
})
