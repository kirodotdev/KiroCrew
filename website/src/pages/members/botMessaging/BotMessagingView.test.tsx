/**
 * Bot messaging's channel pane: mentions carry the Bot's id, a failed send keeps the
 * draft and says so, a failed read says so, at most two reaction buttons sit in a
 * row, and the details drawer fits a narrow pane.
 */
import { useState } from 'react'
import { describe, it, expect, onTestFinished, beforeEach, afterEach, vi } from 'vitest'
import { render, screen, act, waitFor, cleanup, fireEvent, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'

import { ApiError } from '../../../api/apiError'
import { api } from '../../../api/client'
import { PREVIEW_BOT_MESSAGING } from '../../../utils/previewFlags'
import { OLDER_LANDING_SETTLE_MS } from '../../chat/pagination'
import { TIMELINE_PAGE, botMessagingApi, type Conversation, type Msg } from './botMessagingApi'
import { ChannelPane, InfoPanel, NewChannelDialog } from './BotMessagingView'
import { BotMessagingColumn } from './BotMessagingColumn'
import { RosterChannelRows } from './BotMessagingRosterChannels'
import { botMessagingView, setBotMessagingDraft, setBotMessagingSendFailed, useOpenChannel } from './useBotMessaging'

const TEAM: Conversation = {
  id: 'team', kind: 'channel', name: 'team', members: ['owner', 'momo'], unread: 0, listen: { momo: 'mentions' },
}
const OPS: Conversation = { ...TEAM, id: 'ops', name: 'ops' }
const msg = (reacts: Msg['reacts']): Msg => ({ id: 7, by: 'momo', ts: 1500, text: 'hi', reacts })
/** Momo's message as the server gives it while the owner has not read it. */
const unreadMsg = (): Msg => ({ ...msg({}), unread: true })

function renderIn(node: React.ReactNode) {
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter>{node}</MemoryRouter>
    </QueryClientProvider>,
  )
}
const renderPane = () => renderIn(<ChannelPane bot="momo" channelId="team" />)

beforeEach(() => {
  // Its one switch: MCP events stays off.
  localStorage.setItem(PREVIEW_BOT_MESSAGING, '1')
  // The machine owner's tab: bot messaging shows to no one else.
  vi.spyOn(api, 'viewerOwnerOk').mockResolvedValue(true)
  vi.spyOn(botMessagingApi, 'listUsers').mockResolvedValue({
    me: 'owner', users: { owner: { name: 'Owner', kind: 'person' }, momo: { name: 'Momo Helper', kind: 'bot' } },
  })
  vi.spyOn(botMessagingApi, 'listConversations').mockResolvedValue([TEAM])
  vi.spyOn(botMessagingApi, 'listMessages').mockResolvedValue([msg({})])
  vi.spyOn(botMessagingApi, 'getStatus').mockResolvedValue({ server: 'bot-messaging', connected: true, seq: 1, lastDeliveryMs: 1, lastError: null })
  vi.spyOn(botMessagingApi, 'subscribe').mockReturnValue(() => {})
})

afterEach(() => {
  botMessagingView.close()
  // A New channel dialog a test left open covers the next test's pane: nothing
  // under it counts as shown, so that test's read mark never goes.
  botMessagingView.setNewOpen(false)
  cleanup()
  // After cleanup: no box is mounted to hear it. A draft outlives its box by design.
  for (const id of ['team', 'ops']) {
    setBotMessagingDraft(id, '')
    setBotMessagingSendFailed(id, false)
  }
  localStorage.clear()
  vi.restoreAllMocks()
})

const LABEL: Record<string, string> = { 'thumbs-up': 'thumbs up', eyes: 'eyes', tada: 'party popper' }

/** Open the message's reaction picker and pick *name* from it. */
async function react(name: string) {
  const trigger = screen.getByRole('button', { name: 'React' })
  await act(async () => { fireEvent.pointerDown(trigger, { button: 0, ctrlKey: false, pointerType: 'mouse' }) })
  const item = await screen.findByRole('menuitem', { name: `React with ${LABEL[name] ?? name}` })
  await act(async () => { fireEvent.click(item) })
}

async function typeInBox(text: string) {
  const box = await screen.findByTestId('bot-messaging-input')
  fireEvent.change(box, { target: { value: text, selectionStart: text.length } })
  return box as HTMLTextAreaElement
}

describe('Bot messaging channel pane', () => {
  it('with Ctrl/Cmd+Enter as the send key, a plain Return posts nothing; Ctrl+Enter posts', async () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ sendOnEnter: 'ctrl-enter' }))
    onTestFinished(() => { localStorage.removeItem('mc-chat-config') })
    const post = vi.spyOn(botMessagingApi, 'postMessage').mockResolvedValue({ id: 9, by: 'owner', ts: 2, text: 'draft', reacts: {} })
    renderPane()
    await screen.findByText('hi')
    const box = await typeInBox('draft')
    await act(async () => { fireEvent.keyDown(box, { key: 'Enter' }) })
    expect(post).not.toHaveBeenCalled()
    await act(async () => { fireEvent.keyDown(box, { key: 'Enter', ctrlKey: true }) })
    expect(post).toHaveBeenCalledWith('team', 'draft')
    // The reads the send starts again settle before the test ends.
    await act(async () => {})
  })

  it('posts a channel message as typed: an indented first line keeps its indentation', async () => {
    const post = vi.spyOn(botMessagingApi, 'postMessage').mockResolvedValue({ id: 9, by: 'owner', ts: 2, text: 'x', reacts: {} })
    renderPane()
    await screen.findByText('hi')
    const box = await typeInBox('    npm run build')
    await act(async () => { fireEvent.keyDown(box, { key: 'Enter' }) })
    expect(post).toHaveBeenCalledWith('team', '    npm run build')
    await act(async () => {})
  })

  it('with Ctrl/Cmd+Enter as the new-line key, Ctrl+Enter adds a line and posts nothing; Return posts', async () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ sendOnEnter: 'enter-ctrl-newline' }))
    onTestFinished(() => { localStorage.removeItem('mc-chat-config') })
    const post = vi.spyOn(botMessagingApi, 'postMessage').mockResolvedValue({ id: 9, by: 'owner', ts: 2, text: 'draft', reacts: {} })
    renderPane()
    await screen.findByText('hi')
    const box = await typeInBox('draft')
    box.setSelectionRange(5, 5)
    await act(async () => { fireEvent.keyDown(box, { key: 'Enter', ctrlKey: true }) })
    await act(async () => { fireEvent.keyDown(box, { key: 'Enter', metaKey: true }) })
    expect(post).not.toHaveBeenCalled()
    expect(box.value).toBe('draft\n\n')
    await act(async () => { fireEvent.keyDown(box, { key: 'Enter' }) })
    expect(post).toHaveBeenCalledWith('team', 'draft')
    await act(async () => {})
  })

  it('the composer follows the Settings > Chat spellcheck switch', async () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ spellcheck: false }))
    onTestFinished(() => { localStorage.removeItem('mc-chat-config') })
    renderPane()
    await screen.findByText('hi')
    const box = await screen.findByTestId('bot-messaging-input')
    expect(box.getAttribute('spellcheck')).toBe('false')
  })

  it('a picked mention inserts the Bot id, which is what the server matches', async () => {
    renderPane()
    await screen.findByText('hi')
    await typeInBox('@Mo')
    const list = await screen.findByTestId('bot-messaging-autocomplete')
    fireEvent.click(within(list).getByText('Momo Helper'))
    expect((screen.getByTestId('bot-messaging-input') as HTMLTextAreaElement).value).toBe('@momo ')
  })

  it('a mention picked after the caret moved off its @ query leaves the draft alone', async () => {
    renderPane()
    await screen.findByText('hi')
    const box = await typeInBox('Hey @Mo')
    const list = await screen.findByTestId('bot-messaging-autocomplete')
    // Home moved the caret with no event the list heard.
    box.setSelectionRange(0, 0)
    fireEvent.click(within(list).getByText('Momo Helper'))
    expect(box.value).toBe('Hey @Mo')
    expect(screen.queryByTestId('bot-messaging-autocomplete')).toBeNull()
    // A caret moved back to the query's end reopens it, and the pick completes it.
    box.setSelectionRange(7, 7)
    fireEvent.select(box)
    fireEvent.click(within(await screen.findByTestId('bot-messaging-autocomplete')).getByText('Momo Helper'))
    expect(box.value).toBe('Hey @momo ')
  })

  it('a mention picked inside its @token replaces the whole token', async () => {
    renderPane()
    await screen.findByText('hi')
    const box = await typeInBox('@momx please check')
    // The caret between "@mo" and "mx": the list offers Momo for "mo".
    box.setSelectionRange(3, 3)
    fireEvent.select(box)
    fireEvent.click(within(await screen.findByTestId('bot-messaging-autocomplete')).getByText('Momo Helper'))
    expect(box.value).toBe('@momo please check')
  })

  it('the picker offers no mention glued to a word, which the server would not hear', async () => {
    renderPane()
    await screen.findByText('hi')
    await typeInBox('ping@Mo')
    expect(screen.queryByTestId('bot-messaging-autocomplete')).toBeNull()
    await typeInBox('確認して@Mo')
    expect(await screen.findByTestId('bot-messaging-autocomplete')).toBeInTheDocument()
  })

  it('the timeline marks a mention only where the server hears one', async () => {
    vi.spyOn(botMessagingApi, 'listMessages').mockResolvedValue([{ ...msg({}), text: 'ping@momo then @momo' }])
    renderPane()
    const chips = await screen.findAllByTestId('bot-messaging-mention')
    expect(chips.map((c) => c.textContent)).toEqual(['@momo'])
    expect(chips[0].previousSibling?.textContent).toBe('ping@momo then ')
  })

  it('a mention list that shrinks under its highlight still completes a current Bot', async () => {
    const two = { me: 'owner', users: { owner: { name: 'Owner', kind: 'person' as const }, momo: { name: 'Momo Helper', kind: 'bot' as const }, mona: { name: 'Mona', kind: 'bot' as const } } }
    vi.spyOn(botMessagingApi, 'listUsers').mockResolvedValue(two)
    const both = { ...TEAM, members: ['owner', 'momo', 'mona'] }
    const conv = vi.spyOn(botMessagingApi, 'listConversations').mockResolvedValue([both])
    let live: () => void = () => {}
    vi.spyOn(botMessagingApi, 'subscribe').mockImplementation(cb => { live = cb; return () => {} })
    renderPane()
    await screen.findByText('hi')
    const box = await typeInBox('@mo')
    await within(await screen.findByTestId('bot-messaging-autocomplete')).findByText('Mona')
    fireEvent.keyDown(box, { key: 'ArrowDown' })
    // The highlighted Bot leaves the channel in another tab.
    conv.mockResolvedValue([{ ...TEAM, members: ['owner', 'momo'] }])
    await act(async () => { live() })
    await waitFor(() => expect(within(screen.getByTestId('bot-messaging-autocomplete')).queryByText('Mona')).toBeNull())
    fireEvent.keyDown(box, { key: 'Enter' })
    expect(box.value).toBe('@momo ')
  })

  it('a picked mention leaves the caret right after it', async () => {
    renderPane()
    await screen.findByText('hi')
    const box = await typeInBox('@Mo please')
    box.setSelectionRange(3, 3)
    fireEvent.select(box)
    fireEvent.click(within(await screen.findByTestId('bot-messaging-autocomplete')).getByText('Momo Helper'))
    expect(box.value).toBe('@momo please')
    await waitFor(() => expect(box.selectionStart).toBe('@momo '.length))
  })

  it('a failed send keeps the draft and says so; a later send clears it', async () => {
    const post = vi.spyOn(botMessagingApi, 'postMessage').mockRejectedValueOnce(new Error('offline'))
    renderPane()
    // The box on screen each time: the pane can mount a new one as its history loads.
    const box = () => screen.getByTestId('bot-messaging-input') as HTMLTextAreaElement
    await screen.findByText('hi')
    await typeInBox('hello')
    await act(async () => { fireEvent.keyDown(box(), { key: 'Enter' }) })
    expect(await screen.findByTestId('bot-messaging-send-error')).toHaveTextContent('Not sent. Your message is still in the box.')
    await waitFor(() => expect(box().value).toBe('hello'))
    post.mockResolvedValueOnce(msg({}))
    await act(async () => { fireEvent.keyDown(box(), { key: 'Enter' }) })
    await waitFor(() => expect(box().value).toBe(''))
    expect(screen.queryByTestId('bot-messaging-send-error')).toBeNull()
  })

  it('a send the server refuses says why, and the draft stays to shorten', async () => {
    const tooLong = new ApiError(400, 'text is 9000 characters; the most is 8000', '{"error":{"code":"invalid_request"}}')
    vi.spyOn(botMessagingApi, 'postMessage').mockRejectedValueOnce(tooLong)
    renderPane()
    await screen.findByText('hi')
    await typeInBox('long log')
    await act(async () => { fireEvent.keyDown(screen.getByTestId('bot-messaging-input'), { key: 'Enter' }) })
    const notice = await screen.findByTestId('bot-messaging-send-error')
    expect(notice).toHaveTextContent('Not sent. Your message is still in the box.')
    expect(notice).toHaveTextContent('text is 9000 characters; the most is 8000')
    await waitFor(() => expect((screen.getByTestId('bot-messaging-input') as HTMLTextAreaElement).value).toBe('long log'))
  })

  it('a draft survives a switch to another channel and back, and goes once sent', async () => {
    vi.spyOn(botMessagingApi, 'listConversations').mockResolvedValue([TEAM, OPS])
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const pane = (id: string) => (
      <QueryClientProvider client={client}>
        <MemoryRouter><ChannelPane bot="momo" channelId={id} /></MemoryRouter>
      </QueryClientProvider>
    )
    const input = () => screen.getByTestId('bot-messaging-input') as HTMLTextAreaElement
    const { rerender } = render(pane('team'))
    await screen.findByText('hi')
    await typeInBox('half a thought')
    await act(async () => { rerender(pane('ops')) })
    await screen.findByText('hi')
    expect(input().value).toBe('')
    await act(async () => { rerender(pane('team')) })
    await screen.findByText('hi')
    expect(input().value).toBe('half a thought')
    vi.spyOn(botMessagingApi, 'postMessage').mockResolvedValue(msg({}))
    await act(async () => { fireEvent.keyDown(input(), { key: 'Enter' }) })
    await waitFor(() => expect(input().value).toBe(''))
    await act(async () => { rerender(pane('ops')) })
    await act(async () => { rerender(pane('team')) })
    await screen.findByText('hi')
    expect(input().value).toBe('')
  })

  it('a message sent while its channel is left does not come back as its draft', async () => {
    vi.spyOn(botMessagingApi, 'listConversations').mockResolvedValue([TEAM, OPS])
    let land: (m: Msg) => void = () => {}
    vi.spyOn(botMessagingApi, 'postMessage').mockImplementation(() => new Promise<Msg>(r => { land = r }))
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const pane = (id: string) => (
      <QueryClientProvider client={client}>
        <MemoryRouter><ChannelPane bot="momo" channelId={id} /></MemoryRouter>
      </QueryClientProvider>
    )
    const input = () => screen.getByTestId('bot-messaging-input') as HTMLTextAreaElement
    const { rerender } = render(pane('team'))
    await screen.findByText('hi')
    await typeInBox('on its way')
    await act(async () => { fireEvent.keyDown(input(), { key: 'Enter' }) })
    await act(async () => { rerender(pane('ops')) })
    await act(async () => { land(msg({})) })
    await act(async () => { rerender(pane('team')) })
    await screen.findByText('hi')
    expect(input().value).toBe('')
  })

  it('a box reopened while its send is in flight is empty, and a failed send comes back', async () => {
    vi.spyOn(botMessagingApi, 'listConversations').mockResolvedValue([TEAM, OPS])
    let fail: (e: Error) => void = () => {}
    vi.spyOn(botMessagingApi, 'postMessage').mockImplementation(() => new Promise<Msg>((_r, reject) => { fail = reject }))
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const pane = (id: string) => (
      <QueryClientProvider client={client}>
        <MemoryRouter><ChannelPane bot="momo" channelId={id} /></MemoryRouter>
      </QueryClientProvider>
    )
    const input = () => screen.getByTestId('bot-messaging-input') as HTMLTextAreaElement
    const { rerender } = render(pane('team'))
    await screen.findByText('hi')
    await typeInBox('in flight')
    await act(async () => { fireEvent.keyDown(input(), { key: 'Enter' }) })
    await act(async () => { rerender(pane('ops')) })
    await act(async () => { rerender(pane('team')) })
    await screen.findByText('hi')
    // Still sending: nothing to send twice.
    expect(input().value).toBe('')
    await act(async () => { fail(new Error('offline')) })
    await waitFor(() => expect(input().value).toBe('in flight'))
  })

  it('a create that answers after its dialog was closed leaves the new draft alone', async () => {
    let answer: (c: Conversation) => void = () => {}
    vi.spyOn(botMessagingApi, 'createChannel').mockImplementation(() => new Promise<Conversation>(r => { answer = r }))
    await act(async () => { renderIn(<NewChannelDialog bot={null} />) })
    await act(async () => { botMessagingView.setNewOpen(true) })
    const nameBox = () => screen.getByPlaceholderText('e.g. review') as HTMLInputElement
    fireEvent.change(nameBox(), { target: { value: 'first' } })
    await act(async () => { screen.getByTestId('bot-messaging-create').click() })
    await act(async () => { screen.getByRole('button', { name: 'Cancel' }).click() })
    await act(async () => { botMessagingView.setNewOpen(true) })
    fireEvent.change(nameBox(), { target: { value: 'second' } })
    await act(async () => { answer({ ...TEAM, id: 'first', name: 'first' }) })
    expect(nameBox().value).toBe('second')
    let open: string | null = 'unset'
    function Probe() { open = useOpenChannel(); return null }
    await act(async () => { renderIn(<Probe />) })
    expect(open).toBeNull()
    await act(async () => { botMessagingView.setNewOpen(false) })
  })

  it('an owner with no person name shows a translated You, not the server\'s English', async () => {
    vi.spyOn(botMessagingApi, 'listUsers').mockResolvedValue({
      me: 'owner', users: { owner: { name: '', kind: 'person' }, momo: { name: 'Momo Helper', kind: 'bot' } },
    })
    vi.spyOn(botMessagingApi, 'listMessages').mockResolvedValue([{ id: 9, by: 'owner', ts: 1500, text: 'from me', reacts: {} }])
    renderPane()
    await screen.findByText('from me')
    expect((await screen.findAllByText('You')).length).toBeGreaterThan(0)
  })

  it('a send that failed while its channel was away still says so on return', async () => {
    vi.spyOn(botMessagingApi, 'listConversations').mockResolvedValue([TEAM, OPS])
    let fail: (e: Error) => void = () => {}
    vi.spyOn(botMessagingApi, 'postMessage').mockImplementation(() => new Promise<Msg>((_r, reject) => { fail = reject }))
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const pane = (id: string) => (
      <QueryClientProvider client={client}>
        <MemoryRouter><ChannelPane bot="momo" channelId={id} /></MemoryRouter>
      </QueryClientProvider>
    )
    const { rerender } = render(pane('team'))
    await screen.findByText('hi')
    const box = await typeInBox('lost?')
    await act(async () => { fireEvent.keyDown(box, { key: 'Enter' }) })
    await act(async () => { rerender(pane('ops')) })
    await act(async () => { fail(new Error('offline')) })
    expect(screen.queryByTestId('bot-messaging-send-error')).toBeNull()
    await act(async () => { rerender(pane('team')) })
    expect(await screen.findByTestId('bot-messaging-send-error')).toBeInTheDocument()
  })

  it('Create is off while its request is out, so a double click makes one channel', async () => {
    let answer: (c: Conversation) => void = () => {}
    const create = vi.spyOn(botMessagingApi, 'createChannel').mockImplementation(() => new Promise<Conversation>(r => { answer = r }))
    await act(async () => { renderIn(<NewChannelDialog bot={null} />) })
    await act(async () => { botMessagingView.setNewOpen(true) })
    fireEvent.change(screen.getByPlaceholderText('e.g. review'), { target: { value: 'once' } })
    const button = screen.getByTestId('bot-messaging-create')
    await act(async () => { button.click() })
    expect(button).toBeDisabled()
    await act(async () => { button.click() })
    expect(create).toHaveBeenCalledTimes(1)
    await act(async () => { answer({ ...TEAM, id: 'once', name: 'once' }) })
    expect(screen.queryByTestId('bot-messaging-create-error')?.textContent ?? '').toBe('')
  })

  it.each([
    ['name_taken', 'That name is taken. Pick another one.'],
    ['bad_name', 'Use at least one letter or number.'],
  ])('a refused name says which fix it needs (%s)', async (code, text) => {
    vi.spyOn(botMessagingApi, 'createChannel').mockRejectedValue(new Error(code))
    await act(async () => { renderIn(<NewChannelDialog bot={null} />) })
    await act(async () => { botMessagingView.setNewOpen(true) })
    fireEvent.change(screen.getByPlaceholderText('e.g. review'), { target: { value: 'launch' } })
    await act(async () => { screen.getByTestId('bot-messaging-create').click() })
    expect(await screen.findByTestId('bot-messaging-create-error')).toHaveTextContent(text)
  })

  it('Create stays off while the Bot list loads', async () => {
    vi.spyOn(botMessagingApi, 'listUsers').mockImplementation(() => new Promise(() => {}))
    const create = vi.spyOn(botMessagingApi, 'createChannel')
    await act(async () => { renderIn(<NewChannelDialog bot="momo" />) })
    await act(async () => { botMessagingView.setNewOpen(true) })
    fireEvent.change(screen.getByPlaceholderText('e.g. review'), { target: { value: 'early' } })
    expect(screen.getByTestId('bot-messaging-new-bot-empty')).toHaveTextContent('Loading…')
    expect(screen.getByTestId('bot-messaging-create')).toBeDisabled()
    await act(async () => { screen.getByTestId('bot-messaging-create').click() })
    expect(create).not.toHaveBeenCalled()
  })

  it('the pickers list the Bots and people once loaded', async () => {
    await act(async () => { renderIn(<NewChannelDialog bot={null} />) })
    await act(async () => { botMessagingView.setNewOpen(true) })
    const dialog = await screen.findByTestId('bot-messaging-new-dialog')
    expect(await within(dialog).findByText('Momo Helper')).toBeInTheDocument()
    expect(within(dialog).getByText('Owner')).toBeInTheDocument()
    expect(within(dialog).queryByTestId('bot-messaging-new-bot-empty')).toBeNull()
  })

  it('a picker label is never bare: loading, then none, each says so', async () => {
    // The resolver exists before render, whenever the owner check lets the read start.
    let answer: (u: Awaited<ReturnType<typeof botMessagingApi.listUsers>>) => void = () => {}
    const users = new Promise<Awaited<ReturnType<typeof botMessagingApi.listUsers>>>(r => { answer = r })
    vi.spyOn(botMessagingApi, 'listUsers').mockReturnValue(users)
    await act(async () => { renderIn(<NewChannelDialog bot={null} />) })
    await act(async () => { botMessagingView.setNewOpen(true) })
    expect(await screen.findByTestId('bot-messaging-new-bot-empty')).toHaveTextContent('Loading…')
    expect(screen.getByTestId('bot-messaging-new-person-empty')).toHaveTextContent('Loading…')
    await act(async () => { answer({ me: 'owner', users: {} }) })
    await waitFor(() => { expect(screen.getByTestId('bot-messaging-new-bot-empty')).toHaveTextContent('No bots yet.') })
    expect(screen.getByTestId('bot-messaging-new-person-empty')).toHaveTextContent('Nobody else to add.')
  })

  it('with only the owner, the people picker shows the owner by name and says there is no one to add', async () => {
    vi.spyOn(botMessagingApi, 'listUsers').mockResolvedValue({ me: 'owner', users: { owner: { name: '', kind: 'person' } } })
    await act(async () => { renderIn(<NewChannelDialog bot={null} />) })
    await act(async () => { botMessagingView.setNewOpen(true) })
    // Wait for the loaded line: the same row reads "Loading…" first.
    expect(await screen.findByText('Nobody else to add.')).toHaveAttribute('data-testid', 'bot-messaging-new-person-empty')
    // An empty name is the owner's on a machine-named host: its row still reads "You".
    expect(screen.getByRole('checkbox', { name: 'You' })).toBeDisabled()
  })

  it('a failed refresh of a loaded Bot list keeps the pickers and what is picked', async () => {
    const users = vi.spyOn(botMessagingApi, 'listUsers')
    let poll: () => void = () => {}
    vi.spyOn(botMessagingApi, 'subscribe').mockImplementation(cb => { poll = cb; return () => {} })
    await act(async () => { renderIn(<><NewChannelDialog bot={null} /><ul><RosterChannelRows /></ul></>) })
    await act(async () => { botMessagingView.setNewOpen(true) })
    const momo = await screen.findByRole('checkbox', { name: 'Momo Helper' })
    await act(async () => { fireEvent.click(momo) })
    users.mockRejectedValue(new Error('offline'))
    await act(async () => { poll(); await new Promise(r => { setTimeout(r, 0) }) })
    expect(await screen.findByTestId('bot-messaging-new-users-error')).toHaveTextContent('offline')
    expect(screen.getByRole('checkbox', { name: 'Momo Helper' })).toBeChecked()
  })

  it('a failed Bot list says why in place of the pickers', async () => {
    vi.spyOn(botMessagingApi, 'listUsers').mockRejectedValue(new Error('bot messaging is starting'))
    await act(async () => { renderIn(<NewChannelDialog bot={null} />) })
    await act(async () => { botMessagingView.setNewOpen(true) })
    const notice = await screen.findByTestId('bot-messaging-new-users-error')
    expect(notice).toHaveTextContent('Could not load the bots and people.')
    expect(notice).toHaveTextContent('bot messaging is starting')
    expect(screen.queryByText('Add bots')).toBeNull()
  })

  it('with no Bot list loaded after a failure, Create stays off', async () => {
    vi.spyOn(botMessagingApi, 'listUsers').mockRejectedValue(new Error('bot messaging is starting'))
    await act(async () => { renderIn(<NewChannelDialog bot={null} />) })
    await act(async () => { botMessagingView.setNewOpen(true) })
    await screen.findByTestId('bot-messaging-new-users-error')
    fireEvent.change(screen.getByPlaceholderText('e.g. review'), { target: { value: 'ops' } })
    expect(screen.getByTestId('bot-messaging-create')).toBeDisabled()
  })

  it('a new message still shows while the people list hangs', async () => {
    let poll: () => void = () => {}
    vi.spyOn(botMessagingApi, 'subscribe').mockImplementation(cb => { poll = cb; return () => {} })
    vi.spyOn(botMessagingApi, 'listUsers').mockImplementation(() => new Promise(() => {}))
    const reply: Msg = { id: 8, by: 'momo', ts: 1600, text: 'a new reply from momo', reacts: {} }
    const list = vi.spyOn(botMessagingApi, 'listMessages').mockResolvedValue([msg({})])
    renderPane()
    expect(await screen.findByText('hi')).toBeInTheDocument()
    list.mockResolvedValue([msg({}), reply])
    await act(async () => { poll(); await new Promise(r => { setTimeout(r, 0) }) })
    expect(await screen.findByText('a new reply from momo')).toBeInTheDocument()
  })

  it('a failed read says so', async () => {
    vi.spyOn(botMessagingApi, 'listMessages').mockRejectedValue(new Error('offline'))
    renderPane()
    expect(await screen.findByTestId('bot-messaging-read-error')).toHaveTextContent('Could not load this channel.')
  })

  it('a failed reaction says so', async () => {
    vi.spyOn(botMessagingApi, 'addReaction').mockRejectedValue(new Error('offline'))
    renderPane()
    await screen.findByText('hi')
    await react('thumbs-up')
    expect(await screen.findByTestId('bot-messaging-action-error')).toBeInTheDocument()
  })

  it('past two reactions, one stays in the row and the rest go behind one menu', async () => {
    vi.spyOn(botMessagingApi, 'listMessages').mockResolvedValue([msg({ eyes: ['owner'], tada: ['momo'], thanks: ['momo'] })])
    renderPane()
    await screen.findByText('hi')
    expect(screen.getAllByTestId('bot-messaging-reaction')).toHaveLength(1)
    // One menu beside the reactions, and the hover bar's one labelled picker.
    expect(screen.getAllByTestId('bot-messaging-reaction-more')).toHaveLength(2)
  })

  it('a reaction button and its menu entry say which reaction, not only the count', async () => {
    vi.spyOn(botMessagingApi, 'listMessages').mockResolvedValue([msg({ eyes: ['owner'], tada: ['momo'], thanks: ['momo'] })])
    renderPane()
    await screen.findByText('hi')
    expect(screen.getByRole('button', { name: 'eyes, 1' })).toHaveAttribute('aria-pressed', 'true')
    const more = screen.getAllByTestId('bot-messaging-reaction-more')[0]
    await act(async () => { fireEvent.pointerDown(more, { button: 0, ctrlKey: false, pointerType: 'mouse' }) })
    expect(await screen.findByRole('menuitem', { name: /party popper · 1/ })).toBeInTheDocument()
  })

  it('the details drawer is no wider than its pane', async () => {
    renderPane()
    await screen.findByText('hi')
    await act(async () => { screen.getByRole('button', { name: 'Channel details' }).click() })
    const drawer = await screen.findByTestId('bot-messaging-info')
    expect(drawer.className).toContain('w-full')
    expect(drawer.className).toContain('max-w-[340px]')
  })

  it('no member can be removed until the user list says which one is the owner', async () => {
    vi.spyOn(botMessagingApi, 'listUsers').mockImplementation(() => new Promise(() => {}))
    renderPane()
    await screen.findByText('hi')
    await act(async () => { screen.getByRole('button', { name: 'Channel details' }).click() })
    await screen.findByTestId('bot-messaging-info')
    expect(screen.queryAllByTestId('bot-messaging-remove-member')).toEqual([])
  })

  it('the owner\'s own row offers no remove once the user list is in', async () => {
    renderPane()
    await screen.findByText('hi')
    await act(async () => { screen.getByRole('button', { name: 'Channel details' }).click() })
    await waitFor(() => expect(screen.getAllByTestId('bot-messaging-remove-member')).toHaveLength(1))
    expect(screen.getByTestId('bot-messaging-remove-member')).toHaveAccessibleName('Remove Momo Helper')
  })

  it('a reaction with no glyph shows its own name, never another reaction', async () => {
    vi.spyOn(botMessagingApi, 'listMessages').mockResolvedValue([msg({ thumbsdown: ['momo'] })])
    renderPane()
    expect(await screen.findByTestId('bot-messaging-reaction-name')).toHaveTextContent(':thumbsdown:')
  })

  it('a failed channel list says so in the Bot list', async () => {
    vi.spyOn(botMessagingApi, 'listConversations').mockRejectedValue(new Error('offline'))
    renderIn(<ul><RosterChannelRows /></ul>)
    expect(await screen.findByTestId('bot-messaging-roster-error')).toHaveTextContent('Could not load the channels.')
  })

  it('with no Bot picked (a team view), an opened channel still gets its pane', async () => {
    act(() => { botMessagingView.openChannel('team') })
    renderIn(<BotMessagingColumn bot="" botLabel=""><div>thread</div></BotMessagingColumn>)
    expect(await screen.findByText('hi')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Close' })).toBeInTheDocument()
  })

  it('a channel with no Bot in it offers no listen setting for the picked Bot', async () => {
    const solo: Conversation = { ...TEAM, id: 'solo', name: 'solo', members: ['owner'], listen: {} }
    vi.spyOn(botMessagingApi, 'listConversations').mockResolvedValue([solo])
    act(() => { botMessagingView.openChannel('solo') })
    // Rendered inside act: the user and channel reads settle before the asserts.
    await act(async () => { renderIn(<BotMessagingColumn bot="momo" botLabel="Momo Helper"><div>thread</div></BotMessagingColumn>) })
    await screen.findByText('hi')
    await act(async () => { screen.getByRole('button', { name: 'Channel details' }).click() })
    await screen.findByTestId('bot-messaging-info')
    expect(screen.queryByText('Listens to')).toBeNull()
    expect(screen.queryByText('Momo Helper in this channel')).toBeNull()
    // Closed here, inside act: the afterEach close would re-render outside it.
    await act(async () => { botMessagingView.close() })
    cleanup()
  })

  it('the covered Bot chat is inert while a channel is open over it', async () => {
    await act(async () => { renderIn(<BotMessagingColumn bot="momo" botLabel="Momo Helper"><button type="button">thread send</button></BotMessagingColumn>) })
    // Shown once the owner check answers (bot messaging is the owner's alone).
    const covered = await screen.findByTestId('bot-messaging-covered')
    expect(covered).not.toHaveAttribute('inert')
    await act(async () => { botMessagingView.openChannel('team') })
    await screen.findByText('hi')
    expect(covered).toHaveAttribute('inert')
    expect(covered).toContainElement(screen.getByText('thread send'))
    await act(async () => { botMessagingView.close() })
    expect(covered).not.toHaveAttribute('inert')
    cleanup()
  })

  it('a reaction that fails after a switch shows no error in the next channel', async () => {
    vi.spyOn(botMessagingApi, 'listConversations').mockResolvedValue([TEAM, OPS])
    let fail: (e: Error) => void = () => {}
    vi.spyOn(botMessagingApi, 'addReaction').mockImplementation(() => new Promise<void>((_r, reject) => { fail = reject }))
    await act(async () => { renderIn(<BotMessagingColumn bot="momo" botLabel="Momo Helper"><span /></BotMessagingColumn>) })
    await act(async () => { botMessagingView.openChannel('team') })
    await screen.findByText('hi')
    await react('thumbs-up')
    await act(async () => { botMessagingView.openChannel('ops') })
    await screen.findByText('hi')
    await act(async () => { fail(new Error('offline')) })
    expect(screen.queryByTestId('bot-messaging-action-error')?.textContent ?? '').toBe('')
    cleanup()
  })

  it('a channel left open reads as closed once bot messaging is off', async () => {
    act(() => { botMessagingView.openChannel('team') })
    let open: string | null = 'unset'
    function Probe() { open = useOpenChannel(); return null }
    renderIn(<Probe />)
    await waitFor(() => expect(open).toBe('team'))
    cleanup()
    localStorage.removeItem(PREVIEW_BOT_MESSAGING)
    renderIn(<Probe />)
    expect(open).toBeNull()
  })

  it('a Shared Crew teammate, whom the routes refuse, gets no bot messaging', async () => {
    vi.spyOn(api, 'viewerOwnerOk').mockResolvedValue(false)
    act(() => { botMessagingView.openChannel('team') })
    let open: string | null = 'unset'
    function Probe() { open = useOpenChannel(); return null }
    renderIn(<Probe />)
    await waitFor(() => expect(api.viewerOwnerOk).toHaveBeenCalled())
    expect(open).toBeNull()
  })

  it('bot messaging stays off while the owner check is out, and when it fails', async () => {
    const check = vi.spyOn(api, 'viewerOwnerOk').mockImplementation(() => new Promise(() => {}))
    act(() => { botMessagingView.openChannel('team') })
    let open: string | null = 'unset'
    function Probe() { open = useOpenChannel(); return null }
    renderIn(<Probe />)
    await waitFor(() => expect(check).toHaveBeenCalled())
    expect(open).toBeNull()
    cleanup()
    check.mockRejectedValue(new Error('offline'))
    renderIn(<Probe />)
    await waitFor(() => expect(check).toHaveBeenCalledTimes(2))
    await act(async () => {})
    expect(open).toBeNull()
  })

  it('an arrow key an IME is using moves its candidates, not the mention highlight', async () => {
    renderPane()
    await screen.findByText('hi')
    const box = await typeInBox('@')
    await screen.findByTestId('bot-messaging-autocomplete')
    // fireEvent answers false when the handler cancelled the key.
    let kept = true
    await act(async () => { kept = fireEvent.keyDown(box, { key: 'ArrowDown', keyCode: 229, isComposing: true }) })
    expect(kept).toBe(true) // the IME's: left alone
    await act(async () => { kept = fireEvent.keyDown(box, { key: 'ArrowDown' }) })
    expect(kept).toBe(false) // the picker's: taken
  })

  it('an Enter that commits an IME candidate does not send', async () => {
    const post = vi.spyOn(botMessagingApi, 'postMessage').mockResolvedValue(msg({}))
    renderPane()
    const box = await typeInBox('nihao')
    fireEvent.compositionStart(box)
    await act(async () => { fireEvent.keyDown(box, { key: 'Enter', keyCode: 229, isComposing: true }) })
    expect(post).not.toHaveBeenCalled()
    expect(box.value).toBe('nihao')
  })

  it('a Ctrl+Enter that commits an IME candidate in the new-line mode leaves the draft to the IME', async () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ sendOnEnter: 'enter-ctrl-newline' }))
    onTestFinished(() => { localStorage.removeItem('mc-chat-config') })
    const post = vi.spyOn(botMessagingApi, 'postMessage').mockResolvedValue(msg({}))
    renderPane()
    const box = await typeInBox('nihao')
    fireEvent.compositionStart(box)
    await act(async () => { fireEvent.keyDown(box, { key: 'Enter', ctrlKey: true, keyCode: 229, isComposing: true }) })
    expect(post).not.toHaveBeenCalled()
    expect(box.value).toBe('nihao')
  })

  it('an edit made while a message is sending stays in the box', async () => {
    let finish: (m: Msg) => void = () => {}
    vi.spyOn(botMessagingApi, 'postMessage').mockImplementation(() => new Promise(r => { finish = r }))
    renderPane()
    const box = await typeInBox('first')
    await act(async () => { fireEvent.keyDown(box, { key: 'Enter' }) })
    fireEvent.change(box, { target: { value: 'second', selectionStart: 6 } })
    await act(async () => { finish(msg({})) })
    expect(box.value).toBe('second')
  })

  it('an unread channel is marked read only once its history shows, and a failed mark says so', async () => {
    vi.spyOn(botMessagingApi, 'listConversations').mockResolvedValue([{ ...TEAM, unread: 2 }])
    vi.spyOn(botMessagingApi, 'listMessages').mockRejectedValue(new Error('offline'))
    const mark = vi.spyOn(botMessagingApi, 'markRead').mockRejectedValue(new Error('offline'))
    renderPane()
    await screen.findByTestId('bot-messaging-read-error')
    expect(mark).not.toHaveBeenCalled()
    cleanup()
    vi.spyOn(botMessagingApi, 'listMessages').mockResolvedValue([unreadMsg()])
    renderPane()
    expect(await screen.findByTestId('bot-messaging-mark-read-error')).toBeInTheDocument()
    // Up to the newest message on screen, not whatever arrived since.
    expect(mark).toHaveBeenCalledWith('team', 7)
  })

  it('a reply that lands while the tab is hidden is marked read only once the owner is back', async () => {
    vi.spyOn(botMessagingApi, 'listConversations').mockResolvedValue([{ ...TEAM, unread: 1 }])
    vi.spyOn(botMessagingApi, 'listMessages').mockResolvedValue([unreadMsg()])
    const mark = vi.spyOn(botMessagingApi, 'markRead').mockResolvedValue(undefined)
    const hidden = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden')
    renderPane()
    await screen.findByText('hi')
    expect(mark).not.toHaveBeenCalled()
    hidden.mockReturnValue('visible')
    await act(async () => { document.dispatchEvent(new Event('visibilitychange')) })
    await waitFor(() => expect(mark).toHaveBeenCalledWith('team', 7))
  })

  it('unread messages above the latest page are loaded before the channel is marked read', async () => {
    const rows = (from: number, to: number): Msg[] => Array.from({ length: to - from + 1 }, (_, k) => ({ id: from + k, by: 'momo', ts: 1500 + k, text: `m${from + k}`, reacts: {}, unread: true }))
    vi.spyOn(botMessagingApi, 'listConversations').mockResolvedValue([{ ...TEAM, unread: 250 }])
    const list = vi.spyOn(botMessagingApi, 'listMessages').mockImplementation(async (_id, before) => (before ? rows(52, 100) : rows(101, 300)))
    const mark = vi.spyOn(botMessagingApi, 'markRead').mockResolvedValue(undefined)
    renderPane()
    await screen.findByText('m300')
    // 250 unread, 200 loaded: the 50 above are not shown, so nothing is marked.
    const older = screen.getByTestId('bot-messaging-show-older')
    expect(older).toHaveTextContent('Show older unread messages')
    expect(mark).not.toHaveBeenCalled()
    await act(async () => { fireEvent.click(older) })
    expect(list).toHaveBeenCalledWith('team', 101, TIMELINE_PAGE)
    await screen.findByText('m52')
    await waitFor(() => expect(mark).toHaveBeenCalledWith('team', 300))
    // A short page: nothing is left above it.
    expect(screen.queryByTestId('bot-messaging-show-older')).toBeNull()
  })

  it('an empty page above takes the Show older control away', async () => {
    const rows = (from: number, to: number): Msg[] => Array.from({ length: to - from + 1 }, (_, k) => ({ id: from + k, by: 'momo', ts: 1500 + k, text: `m${from + k}`, reacts: {} }))
    const list = vi.spyOn(botMessagingApi, 'listMessages').mockImplementation(async (_id, before) => (before ? [] : rows(1, 200)))
    renderPane()
    await screen.findByText('m200')
    await act(async () => { fireEvent.click(screen.getByTestId('bot-messaging-show-older')) })
    await waitFor(() => expect(screen.queryByTestId('bot-messaging-show-older')).toBeNull())
    expect(list.mock.calls.filter(([, before]) => before)).toHaveLength(1)
  })

  it('a full page that opens on the channel\'s creation is the whole history', async () => {
    const created: Msg = { id: 1, by: 'owner', ts: 1400, text: '', reacts: {}, system: true, event: { type: 'channel.created', member: 'owner' } }
    const posts = Array.from({ length: TIMELINE_PAGE - 1 }, (_, k): Msg => ({ id: 2 + k, by: 'momo', ts: 1500 + k, text: `m${2 + k}`, reacts: {} }))
    const list = vi.spyOn(botMessagingApi, 'listMessages').mockResolvedValue([created, ...posts])
    renderPane()
    await screen.findByText(`m${TIMELINE_PAGE}`)
    expect(screen.queryByTestId('bot-messaging-show-older')).toBeNull()
    expect(list.mock.calls.filter(([, before]) => before)).toHaveLength(0)
  })

  it('a reaction waits until the people read says who the reader is', async () => {
    let users: (v: Awaited<ReturnType<typeof botMessagingApi.listUsers>>) => void = () => {}
    const real = await botMessagingApi.listUsers()
    vi.spyOn(botMessagingApi, 'listUsers').mockImplementation(() => new Promise(r => { users = r }))
    vi.spyOn(botMessagingApi, 'listMessages').mockResolvedValue([msg({ eyes: ['p-joe'] })])
    const add = vi.spyOn(botMessagingApi, 'addReaction').mockResolvedValue(undefined)
    renderPane()
    const chip = await screen.findByTestId('bot-messaging-reaction')
    expect(chip).toBeDisabled()
    // The pickers wait too: a pick they took now would be dropped.
    for (const more of screen.getAllByTestId('bot-messaging-reaction-more')) expect(more).toBeDisabled()
    await act(async () => { fireEvent.click(chip) })
    expect(add).not.toHaveBeenCalled()
    await act(async () => { users(real) })
    await waitFor(() => expect(screen.getByTestId('bot-messaging-reaction')).not.toBeDisabled())
    for (const more of screen.getAllByTestId('bot-messaging-reaction-more')) expect(more).not.toBeDisabled()
  })

  it('a reaction on a row from a page above can be taken back', async () => {
    const rows = (from: number, to: number): Msg[] => Array.from({ length: to - from + 1 }, (_, k) => ({ id: from + k, by: 'momo', ts: 1500 + k, text: `m${from + k}`, reacts: { eyes: ['p-joe'] } }))
    vi.spyOn(botMessagingApi, 'listMessages').mockImplementation(async (_id, before) => (before ? rows(11, 50) : rows(51, 100)))
    const add = vi.spyOn(botMessagingApi, 'addReaction').mockResolvedValue(undefined)
    const remove = vi.spyOn(botMessagingApi, 'removeReaction').mockResolvedValue(undefined)
    renderPane()
    await screen.findByText('m100')
    await act(async () => { fireEvent.click(screen.getByTestId('bot-messaging-show-older')) })
    const row = (await screen.findByText('m11')).closest('[data-testid="bot-messaging-message"]') as HTMLElement
    const chip = () => within(row).getByTestId('bot-messaging-reaction')
    await act(async () => { fireEvent.click(chip()) })
    expect(add).toHaveBeenCalledWith('team', 11, 'eyes')
    // The page above is not read again, yet the row shows the reader's choice.
    await waitFor(() => expect(chip()).toHaveAttribute('aria-pressed', 'true'))
    expect(chip()).toHaveTextContent('2')
    await act(async () => { fireEvent.click(chip()) })
    expect(remove).toHaveBeenCalledWith('team', 11, 'eyes')
  })

  it('a page of join lines alone still holds its place when the page above lands', async () => {
    const joins = Array.from({ length: TIMELINE_PAGE }, (_, k): Msg => ({ id: 51 + k, by: 'owner', ts: 1500 + k, text: '', reacts: {}, system: true, event: { type: 'member.added', member: 'momo', by: 'owner' } }))
    const posts = Array.from({ length: 40 }, (_, k): Msg => ({ id: 11 + k, by: 'momo', ts: 1400 + k, text: `m${11 + k}`, reacts: {} }))
    vi.spyOn(botMessagingApi, 'listMessages').mockImplementation(async (_id, before) => (before ? posts : joins))
    const isPane = (el: HTMLElement) => el.dataset.testid === 'bot-messaging-messages'
    vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockImplementation(function (this: HTMLElement) { return isPane(this) ? 500 : 0 })
    let top = 0
    const rect = (y: number) => ({ top: y, bottom: y + 100, left: 0, right: 0, width: 0, height: 100, x: 0, y, toJSON: () => ({}) }) as DOMRect
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
      if (isPane(this) || !this.dataset.rowId) return rect(0)
      const all = [...screen.getByTestId('bot-messaging-messages').querySelectorAll('[data-row-id]')]
      return rect(all.indexOf(this) * 100 - top)
    })
    renderPane()
    await waitFor(() => expect(screen.getAllByTestId('bot-messaging-system')).toHaveLength(TIMELINE_PAGE))
    const pane = screen.getByTestId('bot-messaging-messages')
    Object.defineProperty(pane, 'scrollTop', { configurable: true, get: () => top, set: (v: number) => { top = v } })
    await act(async () => { fireEvent.click(screen.getByTestId('bot-messaging-show-older')) })
    await screen.findByText('m11')
    // 40 rows (4000px) landed above the first join line, which stays at the top.
    expect(top).toBe(4000)
  })

  it('opening reads one page, and a page landing above holds the rows in view still', async () => {
    const rows = (from: number, to: number): Msg[] => Array.from({ length: to - from + 1 }, (_, k) => ({ id: from + k, by: 'momo', ts: 1500 + k, text: `m${from + k}`, reacts: {} }))
    const list = vi.spyOn(botMessagingApi, 'listMessages').mockImplementation(async (_id, before) => (before ? rows(11, 50) : rows(51, 100)))
    // 100px rows: the pane's content is as tall as the rows it holds.
    const isPane = (el: HTMLElement) => el.dataset.testid === 'bot-messaging-messages'
    vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get').mockImplementation(function (this: HTMLElement) {
      return isPane(this) ? this.querySelectorAll('[data-msg-id]').length * 100 : 0
    })
    vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockImplementation(function (this: HTMLElement) { return isPane(this) ? 500 : 0 })
    // Each row sits 100px below the one before it, moved up by the pane's scroll.
    let top = 0
    const rect = (y: number) => ({ top: y, bottom: y + 100, left: 0, right: 0, width: 0, height: 100, x: 0, y, toJSON: () => ({}) }) as DOMRect
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
      if (isPane(this) || !this.dataset.rowId) return rect(0)
      const all = [...screen.getByTestId('bot-messaging-messages').querySelectorAll('[data-row-id]')]
      return rect(all.indexOf(this) * 100 - top)
    })
    renderPane()
    await screen.findByText('m100')
    expect(list).toHaveBeenCalledWith('team', undefined, TIMELINE_PAGE)
    expect(list.mock.calls.filter(([, before]) => before)).toHaveLength(0)
    const pane = screen.getByTestId('bot-messaging-messages')
    Object.defineProperty(pane, 'scrollTop', { configurable: true, get: () => top, set: (v: number) => { top = v } })
    await act(async () => { top = 300; fireEvent.scroll(pane) })
    await act(async () => { fireEvent.click(screen.getByTestId('bot-messaging-show-older')) })
    expect(list).toHaveBeenCalledWith('team', 51, TIMELINE_PAGE)
    await screen.findByText('m11')
    // 40 rows (4000px) landed above: the row that was 300px down is 4300px down now.
    expect(top).toBe(4300)
    // A short page: the start is reached, and the bar is gone.
    expect(screen.queryByTestId('bot-messaging-show-older')).toBeNull()
  })

  it('a climb to the top loads the page above by the transcript\'s walk, and a failed page is retried from the bar', async () => {
    const rows = (from: number, to: number): Msg[] => Array.from({ length: to - from + 1 }, (_, k) => ({ id: from + k, by: 'momo', ts: 1500 + k, text: `m${from + k}`, reacts: {} }))
    let fail = true
    const list = vi.spyOn(botMessagingApi, 'listMessages').mockImplementation(async (_id, before) => {
      if (!before) return rows(51, 100)
      if (fail) throw new Error('offline')
      return rows(11, 50)
    })
    // A tall pane, scrolled to its top with the earlier bar in view.
    const isPane = (el: HTMLElement) => el.dataset.testid === 'bot-messaging-messages'
    vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockImplementation(function (this: HTMLElement) { return isPane(this) ? 500 : 0 })
    vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get').mockImplementation(function (this: HTMLElement) { return isPane(this) ? 5000 : 0 })
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
      const bottom = isPane(this) ? 500 : 0
      return { top: 0, bottom, left: 0, right: 0, width: 0, height: bottom, x: 0, y: 0, toJSON: () => ({}) } as DOMRect
    })
    // The walk's clock: it judges "settled" and "still climbing" by Date.now(), so
    // the test moves it on by hand and the runner's load cannot age a gesture out.
    vi.useFakeTimers({ toFake: ['Date'] })
    onTestFinished(() => { vi.useRealTimers() })
    renderPane()
    await screen.findByText('m100')
    const pane = screen.getByTestId('bot-messaging-messages')
    const older = () => list.mock.calls.filter(([, before]) => before).length
    expect(older()).toBe(0)
    // A wheel up at the top of the channel as it opened (no scroll event yet): the
    // walk reads the page above once the pane has been still a moment, which fails.
    await act(async () => { fireEvent.wheel(pane, { deltaY: -100 }) })
    vi.setSystemTime(Date.now() + OLDER_LANDING_SETTLE_MS)
    expect(await screen.findByTestId('bot-messaging-older-error', {}, { timeout: 3000 })).toBeInTheDocument()
    expect(older()).toBe(1)
    fail = false
    await act(async () => { fireEvent.click(screen.getByTestId('bot-messaging-show-older')) })
    await screen.findByText('m11')
  }, 15000)

  it('one poll serves every read on screen', async () => {
    const subscribe = vi.spyOn(botMessagingApi, 'subscribe').mockReturnValue(() => {})
    renderPane()
    await screen.findByText('hi')
    expect(subscribe).toHaveBeenCalledTimes(1)
  })

  it('a new post keeps the row at the top of the first page on screen', async () => {
    const rows = (from: number, to: number): Msg[] => Array.from({ length: to - from + 1 }, (_, k) => ({ id: from + k, by: 'momo', ts: 1500 + k, text: `m${from + k}`, reacts: {} }))
    let latest = rows(11, 60)
    vi.spyOn(botMessagingApi, 'listMessages').mockImplementation(async (_id, before) => (before ? rows(1, 10) : latest))
    let live: () => void = () => {}
    vi.spyOn(botMessagingApi, 'subscribe').mockImplementation(cb => { live = cb; return () => {} })
    renderPane()
    await screen.findByText('m11')
    // One new post moves the latest page on to rows 12-61: row 11 stays.
    latest = rows(12, 61)
    await act(async () => { live() })
    await screen.findByText('m61')
    expect(screen.getByText('m11')).toBeInTheDocument()
    expect(screen.getByTestId('bot-messaging-show-older')).toBeInTheDocument()
  })

  it('an older page asked for before the timeline started over is dropped', async () => {
    const rows = (from: number, to: number): Msg[] => Array.from({ length: to - from + 1 }, (_, k) => ({ id: from + k, by: 'momo', ts: 1500 + k, text: `m${from + k}`, reacts: {} }))
    let latest = rows(51, 100)
    let answer: (page: Msg[]) => void = () => {}
    vi.spyOn(botMessagingApi, 'listMessages').mockImplementation((_id, before) => (
      before ? new Promise<Msg[]>(r => { answer = r }) : Promise.resolve(latest)
    ))
    let live: () => void = () => {}
    vi.spyOn(botMessagingApi, 'subscribe').mockImplementation(cb => { live = cb; return () => {} })
    renderPane()
    await screen.findByText('m100')
    await act(async () => { fireEvent.click(screen.getByTestId('bot-messaging-show-older')) })
    // While it is out, the latest page skips past the held rows, then moves on once.
    latest = rows(151, 200)
    await act(async () => { live() })
    await screen.findByText('m200')
    latest = rows(152, 201)
    await act(async () => { live() })
    await screen.findByText('m201')
    // The page asked for above row 51 lands: it belongs to rows no longer held.
    const created: Msg = { id: 1, by: 'owner', ts: 1400, text: '', reacts: {}, system: true, event: { type: 'channel.created', member: 'owner' } }
    await act(async () => { answer([created, ...rows(2, 50)]) })
    expect(screen.queryByText('m50')).toBeNull()
    expect(screen.getByText('m151')).toBeInTheDocument()
    expect(screen.getByTestId('bot-messaging-show-older')).toBeInTheDocument()
  })

  it('an older page still out across a switch away and back is dropped', async () => {
    const rows = (from: number, to: number): Msg[] => Array.from({ length: to - from + 1 }, (_, k) => ({ id: from + k, by: 'momo', ts: 1500 + k, text: `m${from + k}`, reacts: {} }))
    vi.spyOn(botMessagingApi, 'listConversations').mockResolvedValue([TEAM, OPS])
    let latest = rows(51, 100)
    let answer: (page: Msg[]) => void = () => {}
    vi.spyOn(botMessagingApi, 'listMessages').mockImplementation((id, before) => (
      id !== 'team' ? Promise.resolve([msg({})]) : before ? new Promise<Msg[]>(r => { answer = r }) : Promise.resolve(latest)
    ))
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const pane = (id: string) => (
      <QueryClientProvider client={client}>
        <MemoryRouter><ChannelPane bot="momo" channelId={id} /></MemoryRouter>
      </QueryClientProvider>
    )
    const { rerender } = render(pane('team'))
    await screen.findByText('m100')
    await act(async () => { fireEvent.click(screen.getByTestId('bot-messaging-show-older')) })
    await act(async () => { rerender(pane('ops')) })
    await screen.findByText('hi')
    // Back on team, whose latest page moved on far past the rows held before.
    latest = rows(201, 250)
    await act(async () => { await client.invalidateQueries() })
    await act(async () => { rerender(pane('team')) })
    await screen.findByText('m250')
    await act(async () => { answer(rows(1, 50)) })
    expect(screen.queryByText('m50')).toBeNull()
    expect(screen.getByText('m201')).toBeInTheDocument()
  })

  it('new posts keep the rows between the latest page and the pages above', async () => {
    const rows = (from: number, to: number): Msg[] => Array.from({ length: to - from + 1 }, (_, k) => ({ id: from + k, by: 'momo', ts: 1500 + k, text: `m${from + k}`, reacts: {} }))
    let latest = rows(101, 300)
    vi.spyOn(botMessagingApi, 'listMessages').mockImplementation(async (_id, before) => (before ? rows(51, 100) : latest))
    let live: () => void = () => {}
    vi.spyOn(botMessagingApi, 'subscribe').mockImplementation(cb => { live = cb; return () => {} })
    renderPane()
    await screen.findByText('m300')
    await act(async () => { fireEvent.click(screen.getByTestId('bot-messaging-show-older')) })
    await screen.findByText('m51')
    // Ten new posts: the latest page moves on, rows 101-110 stay on screen.
    latest = rows(111, 310)
    await act(async () => { live() })
    await screen.findByText('m310')
    expect(screen.getByText('m105')).toBeInTheDocument()
    expect(screen.getByText('m51')).toBeInTheDocument()
    // More than a page at once: the loaded pages no longer join it, so they go and
    // Show older is back, rather than a gap the read mark could cross.
    latest = rows(601, 800)
    await act(async () => { live() })
    await screen.findByText('m800')
    await waitFor(() => expect(screen.queryByText('m51')).toBeNull())
    expect(screen.getByTestId('bot-messaging-show-older')).toBeInTheDocument()
  })

  it('an older page that answers after the latest page skipped ahead is not joined across the gap', async () => {
    const rows = (from: number, to: number): Msg[] => Array.from({ length: to - from + 1 }, (_, k) => ({ id: from + k, by: 'momo', ts: 1500 + k, text: `m${from + k}`, reacts: {} }))
    let latest = rows(101, 300)
    let answer: (page: Msg[]) => void = () => {}
    vi.spyOn(botMessagingApi, 'listMessages').mockImplementation((_id, before) => (
      before ? new Promise<Msg[]>(r => { answer = r }) : Promise.resolve(latest)
    ))
    let live: () => void = () => {}
    vi.spyOn(botMessagingApi, 'subscribe').mockImplementation(cb => { live = cb; return () => {} })
    renderPane()
    await screen.findByText('m300')
    await act(async () => { fireEvent.click(screen.getByTestId('bot-messaging-show-older')) })
    // While it is out, more than a page arrives: row 301 is in neither read.
    latest = rows(302, 501)
    await act(async () => { live() })
    await screen.findByText('m501')
    await act(async () => { answer(rows(1, 100)) })
    expect(screen.queryByText('m50')).toBeNull()
    expect(screen.getByTestId('bot-messaging-show-older')).toBeInTheDocument()
  })

  it('an edit seen on the latest page stays once that row leaves it', async () => {
    const rows = (from: number, to: number): Msg[] => Array.from({ length: to - from + 1 }, (_, k) => ({ id: from + k, by: 'momo', ts: 1500 + k, text: `m${from + k}`, reacts: {} }))
    let latest = rows(101, 300)
    vi.spyOn(botMessagingApi, 'listMessages').mockImplementation(async (_id, before) => (before ? rows(51, 100) : latest))
    let live: () => void = () => {}
    vi.spyOn(botMessagingApi, 'subscribe').mockImplementation(cb => { live = cb; return () => {} })
    renderPane()
    await screen.findByText('m300')
    await act(async () => { fireEvent.click(screen.getByTestId('bot-messaging-show-older')) })
    await screen.findByText('m51')
    // Row 101 is edited: same ids, same count.
    latest = [{ ...latest[0], text: 'm101 edited' }, ...latest.slice(1)]
    await act(async () => { live() })
    await screen.findByText('m101 edited')
    // A new post pushes it off the latest page; the edit stays.
    latest = [...rows(102, 300), { id: 301, by: 'momo', ts: 1801, text: 'm301', reacts: {} }]
    await act(async () => { live() })
    await screen.findByText('m301')
    expect(screen.getByText('m101 edited')).toBeInTheDocument()
  })

  it('a page that answers late does not undo an edit shown meanwhile', async () => {
    const rows = (from: number, to: number): Msg[] => Array.from({ length: to - from + 1 }, (_, k) => ({ id: from + k, by: 'momo', ts: 1500 + k, text: `m${from + k}`, reacts: {} }))
    let latest = rows(201, 400)
    let answer: (page: Msg[]) => void = () => {}
    let asks = 0
    vi.spyOn(botMessagingApi, 'listMessages').mockImplementation((_id, before) => {
      if (!before) return Promise.resolve(latest)
      asks += 1
      return asks === 1 ? Promise.resolve(rows(1, 200)) : new Promise<Msg[]>(r => { answer = r })
    })
    let live: () => void = () => {}
    vi.spyOn(botMessagingApi, 'subscribe').mockImplementation(cb => { live = cb; return () => {} })
    renderPane()
    await screen.findByText('m400')
    await act(async () => { fireEvent.click(screen.getByTestId('bot-messaging-show-older')) })
    await screen.findByText('m1')
    // A second page above is asked for and left out while row 201 is edited and
    // then pushed off the latest page.
    await act(async () => { fireEvent.click(screen.getByTestId('bot-messaging-show-older')) })
    latest = [{ ...latest[0], text: 'm201 edited' }, ...latest.slice(1)]
    await act(async () => { live() })
    await screen.findByText('m201 edited')
    latest = [...rows(202, 400), { id: 401, by: 'momo', ts: 1901, text: 'm401', reacts: {} }]
    await act(async () => { live() })
    await screen.findByText('m401')
    await act(async () => { answer([]) })
    expect(screen.getByText('m201 edited')).toBeInTheDocument()
  })

  it('a page still loading for one channel does not hold another channel\'s control', async () => {
    const rows = (from: number, to: number): Msg[] => Array.from({ length: to - from + 1 }, (_, k) => ({ id: from + k, by: 'momo', ts: 1500 + k, text: `m${from + k}`, reacts: {} }))
    vi.spyOn(botMessagingApi, 'listConversations').mockResolvedValue([TEAM, OPS])
    let fail: (e: Error) => void = () => {}
    vi.spyOn(botMessagingApi, 'listMessages').mockImplementation((id, before) => (
      before && id === 'team' ? new Promise<Msg[]>((_r, reject) => { fail = reject }) : Promise.resolve(rows(id === 'team' ? 1 : 1001, id === 'team' ? 200 : 1200))
    ))
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const pane = (id: string) => (
      <QueryClientProvider client={client}>
        <MemoryRouter><ChannelPane bot="momo" channelId={id} /></MemoryRouter>
      </QueryClientProvider>
    )
    const { rerender } = render(pane('team'))
    await screen.findByText('m200')
    await act(async () => { fireEvent.click(screen.getByTestId('bot-messaging-show-older')) })
    await act(async () => { rerender(pane('ops')) })
    await screen.findByText('m1200')
    expect(screen.getByTestId('bot-messaging-show-older')).not.toBeDisabled()
    await act(async () => { fail(new Error('offline')) })
    expect(screen.queryByTestId('bot-messaging-older-error')?.textContent ?? '').toBe('')
  })

  it('older unread messages loaded above are not read until the pane shows them', async () => {
    const rows = (from: number, to: number): Msg[] => Array.from({ length: to - from + 1 }, (_, k) => ({ id: from + k, by: 'momo', ts: 1500 + k, text: `m${from + k}`, reacts: {}, unread: true }))
    vi.spyOn(botMessagingApi, 'listConversations').mockResolvedValue([{ ...TEAM, unread: 250 }])
    vi.spyOn(botMessagingApi, 'listMessages').mockImplementation(async (_id, before) => (before ? rows(52, 100) : rows(101, 300)))
    const mark = vi.spyOn(botMessagingApi, 'markRead').mockResolvedValue(undefined)
    // 100px rows by id from 52, in a 100px pane scrolled to its end (row 300).
    const isPane = (el: HTMLElement) => el.dataset.testid === 'bot-messaging-messages'
    vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get').mockImplementation(function (this: HTMLElement) { return isPane(this) ? 25000 : 0 })
    vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockImplementation(function (this: HTMLElement) { return isPane(this) ? 100 : 0 })
    vi.spyOn(HTMLElement.prototype, 'offsetTop', 'get').mockImplementation(function (this: HTMLElement) { return this.dataset.msgId ? (Number(this.dataset.msgId) - 52) * 100 : 0 })
    vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockImplementation(function (this: HTMLElement) { return this.dataset.msgId ? 100 : 0 })
    renderPane()
    await screen.findByText('m300')
    const pane = screen.getByTestId('bot-messaging-messages')
    let top = 24900
    Object.defineProperty(pane, 'scrollTop', { configurable: true, get: () => top, set: (v: number) => { top = v } })
    await act(async () => { fireEvent.scroll(pane) })
    await act(async () => { fireEvent.click(screen.getByTestId('bot-messaging-show-older')) })
    await screen.findByText('m52')
    // Loaded, not shown: the pane still shows only the newest row.
    await act(async () => { fireEvent.scroll(pane) })
    expect(mark).not.toHaveBeenCalled()
    await act(async () => {
      pane.scrollTop = 0
      fireEvent.scroll(pane)
    })
    // Only the unbroken run from the oldest unread one: 52, not past rows never shown.
    await waitFor(() => expect(mark).toHaveBeenCalledWith('team', 52))
    expect(mark).not.toHaveBeenCalledWith('team', 300)
  })

  it('a jump to the end reads no reply that join and leave rows keep out of view', async () => {
    const system = (id: number): Msg => ({ id, by: 'owner', ts: 1500 + id, text: '', reacts: {}, system: true, event: { type: 'member.added', member: 'momo', by: 'owner' } })
    vi.spyOn(botMessagingApi, 'listConversations').mockResolvedValue([{ ...TEAM, unread: 1 }])
    vi.spyOn(botMessagingApi, 'listMessages').mockResolvedValue([
      { id: 1, by: 'owner', ts: 1000, text: 'first', reacts: {}, unread: false },
      { id: 2, by: 'momo', ts: 1100, text: 'the reply', reacts: {}, unread: true },
      ...Array.from({ length: 10 }, (_, k) => system(3 + k)),
    ])
    const mark = vi.spyOn(botMessagingApi, 'markRead').mockResolvedValue(undefined)
    // Two 100px message rows, then 1000px of join rows, in a 100px pane.
    const isPane = (el: HTMLElement) => el.dataset.testid === 'bot-messaging-messages'
    vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get').mockImplementation(function (this: HTMLElement) { return isPane(this) ? 1200 : 0 })
    vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockImplementation(function (this: HTMLElement) { return isPane(this) ? 100 : 0 })
    vi.spyOn(HTMLElement.prototype, 'offsetTop', 'get').mockImplementation(function (this: HTMLElement) { return this.dataset.msgId ? (Number(this.dataset.msgId) - 1) * 100 : 0 })
    vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockImplementation(function (this: HTMLElement) { return this.dataset.msgId ? 100 : 0 })
    renderPane()
    await screen.findByText('the reply')
    const pane = screen.getByTestId('bot-messaging-messages')
    let top = 0
    Object.defineProperty(pane, 'scrollTop', { configurable: true, get: () => top, set: (v: number) => { top = v } })
    await act(async () => { fireEvent.scroll(pane) })
    await act(async () => { fireEvent.click(screen.getByTestId('bot-messaging-new-below')) })
    expect(mark).not.toHaveBeenCalledWith('team', 2)
  })

  it('a jump to the newest reply reads no reply it skipped', async () => {
    const rows = (from: number, to: number): Msg[] => Array.from({ length: to - from + 1 }, (_, k) => ({ id: from + k, by: 'momo', ts: 1500 + k, text: `m${from + k}`, reacts: {}, unread: true }))
    vi.spyOn(botMessagingApi, 'listConversations').mockResolvedValue([{ ...TEAM, unread: 10 }])
    vi.spyOn(botMessagingApi, 'listMessages').mockResolvedValue(rows(1, 10))
    const mark = vi.spyOn(botMessagingApi, 'markRead').mockResolvedValue(undefined)
    // 100px rows in a 100px pane: one reply on screen at a time.
    const isPane = (el: HTMLElement) => el.dataset.testid === 'bot-messaging-messages'
    vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get').mockImplementation(function (this: HTMLElement) { return isPane(this) ? 1000 : 0 })
    vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockImplementation(function (this: HTMLElement) { return isPane(this) ? 100 : 0 })
    vi.spyOn(HTMLElement.prototype, 'offsetTop', 'get').mockImplementation(function (this: HTMLElement) { return this.dataset.msgId ? (Number(this.dataset.msgId) - 1) * 100 : 0 })
    vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockImplementation(function (this: HTMLElement) { return this.dataset.msgId ? 100 : 0 })
    renderPane()
    await screen.findByText('m10')
    const pane = screen.getByTestId('bot-messaging-messages')
    let top = 0
    Object.defineProperty(pane, 'scrollTop', { configurable: true, get: () => top, set: (v: number) => { top = v } })
    await act(async () => { fireEvent.scroll(pane) })
    await waitFor(() => expect(mark).toHaveBeenCalledWith('team', 1))
    await act(async () => { fireEvent.click(screen.getByTestId('bot-messaging-new-below')) })
    // Replies 2-9 were never on screen: the mark stays at 1.
    expect(mark).not.toHaveBeenCalledWith('team', 10)
  })

  it('an unread reply below the fold is marked read only once the pane reaches it', async () => {
    vi.spyOn(botMessagingApi, 'listConversations').mockResolvedValue([{ ...TEAM, unread: 1 }])
    vi.spyOn(botMessagingApi, 'listMessages').mockResolvedValue([
      { id: 1, by: 'owner', ts: 1000, text: 'first', reacts: {}, unread: false },
      { id: 2, by: 'momo', ts: 2000, text: 'below the fold', reacts: {}, unread: true },
    ])
    const mark = vi.spyOn(botMessagingApi, 'markRead').mockResolvedValue()
    // A 100px pane over two 100px rows: only the first is in view at the top.
    const box = (el: Element, k: 'scrollHeight' | 'clientHeight') =>
      (el as HTMLElement).dataset.testid === 'bot-messaging-messages' ? (k === 'scrollHeight' ? 200 : 100) : 0
    vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get').mockImplementation(function (this: HTMLElement) { return box(this, 'scrollHeight') })
    vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockImplementation(function (this: HTMLElement) { return box(this, 'clientHeight') })
    vi.spyOn(HTMLElement.prototype, 'offsetTop', 'get').mockImplementation(function (this: HTMLElement) { return (Number(this.dataset.msgId || 1) - 1) * 100 })
    vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockImplementation(function (this: HTMLElement) { return this.dataset.msgId ? 100 : 0 })
    renderPane()
    await screen.findByText('below the fold')
    // The unread reply has not been shown: nothing to mark yet.
    expect(mark).not.toHaveBeenCalled()
    const pane = screen.getByTestId('bot-messaging-messages')
    // jsdom keeps no scroll position: this pane's is a plain value here.
    let top = 0
    Object.defineProperty(pane, 'scrollTop', { configurable: true, get: () => top, set: (v: number) => { top = v } })
    await act(async () => {
      pane.scrollTop = 100
      fireEvent.scroll(pane)
    })
    await waitFor(() => expect(mark).toHaveBeenCalledWith('team', 2))
  })

  it('a reply that lands while the phone roster drawer covers the pane is not marked read', async () => {
    vi.spyOn(botMessagingApi, 'listConversations').mockResolvedValue([{ ...TEAM, unread: 1 }])
    let land: (m: Msg[]) => void = () => {}
    vi.spyOn(botMessagingApi, 'listMessages').mockImplementation(() => new Promise<Msg[]>(r => { land = r }))
    const mark = vi.spyOn(botMessagingApi, 'markRead').mockResolvedValue()
    let uncover: () => void = () => {}
    function Harness() {
      const [covered, setCovered] = useState(true)
      uncover = () => setCovered(false)
      return <ChannelPane bot="momo" channelId="team" covered={covered} />
    }
    renderIn(<Harness />)
    await screen.findByTestId('bot-messaging-conversation')
    await act(async () => { land([unreadMsg()]) })
    await screen.findByText('hi')
    expect(mark).not.toHaveBeenCalled()
    await act(async () => { uncover() })
    await waitFor(() => expect(mark).toHaveBeenCalled())
  })

  it('a reply that lands while the New channel dialog covers the pane is not marked read', async () => {
    vi.spyOn(botMessagingApi, 'listConversations').mockResolvedValue([{ ...TEAM, unread: 1 }])
    let land: (m: Msg[]) => void = () => {}
    vi.spyOn(botMessagingApi, 'listMessages').mockImplementation(() => new Promise<Msg[]>(r => { land = r }))
    const mark = vi.spyOn(botMessagingApi, 'markRead').mockResolvedValue()
    renderPane()
    await screen.findByTestId('bot-messaging-conversation')
    await act(async () => { botMessagingView.setNewOpen(true) })
    await act(async () => { land([unreadMsg()]) })
    await screen.findByText('hi')
    expect(mark).not.toHaveBeenCalled()
    await act(async () => { botMessagingView.setNewOpen(false) })
    await waitFor(() => expect(mark).toHaveBeenCalled())
  })

  it('a reply that lands while the details drawer covers the pane is not marked read', async () => {
    vi.spyOn(botMessagingApi, 'listConversations').mockResolvedValue([{ ...TEAM, unread: 1 }])
    let land: (m: Msg[]) => void = () => {}
    vi.spyOn(botMessagingApi, 'listMessages').mockImplementation(() => new Promise<Msg[]>(r => { land = r }))
    const mark = vi.spyOn(botMessagingApi, 'markRead').mockResolvedValue()
    renderPane()
    const details = await screen.findByRole('button', { name: 'Channel details' })
    await act(async () => { details.click() })
    await screen.findByTestId('bot-messaging-info')
    await act(async () => { land([unreadMsg()]) })
    await screen.findByText('hi')
    expect(mark).not.toHaveBeenCalled()
    await act(async () => { screen.getByTestId('bot-messaging-info-close').click() })
    await waitFor(() => expect(mark).toHaveBeenCalledWith('team', 7))
  })

  it('each Bot row sets that Bot\'s listen mode, whichever Bot the drawer was opened from', async () => {
    const set = vi.spyOn(botMessagingApi, 'setListenMode').mockResolvedValue()
    await act(async () => { renderIn(<InfoPanel channelId="team" bot="someone-else" />) })
    const control = await screen.findByTestId('bot-messaging-member-listen')
    expect(control).toHaveValue('mentions')
    await act(async () => { fireEvent.change(control, { target: { value: 'all' } }) })
    expect(set).toHaveBeenCalledWith('team', 'momo', 'all')
  })

  it('a connected server with no delivery yet shows no delay', async () => {
    vi.spyOn(botMessagingApi, 'getStatus').mockResolvedValue({ server: 'bot-messaging', connected: true, seq: 1, lastDeliveryMs: null, lastError: null })
    renderPane()
    const details = await screen.findByRole('button', { name: 'Channel details' })
    await act(async () => { details.click() })
    const status = await screen.findByTestId('bot-messaging-status')
    expect(status).toHaveTextContent('Connected · nothing delivered yet')
    expect(status).not.toHaveTextContent('0 ms')
  })

  it('the details show this channel\'s delivery, not another channel\'s', async () => {
    vi.spyOn(botMessagingApi, 'getStatus').mockResolvedValue({
      server: 'bot-messaging', connected: true, seq: 3, lastDeliveryMs: 120, lastError: 'session closed',
      sessions: [{ bot: 'momo', channel: 'elsewhere', session: 'dashboard:x', pending: 1, lastDeliveryMs: 120, lastDeliveryAt: 1000, lastError: 'session closed' }],
    })
    renderPane()
    const details = await screen.findByRole('button', { name: 'Channel details' })
    await act(async () => { details.click() })
    const status = await screen.findByTestId('bot-messaging-status')
    expect(status).toHaveTextContent('Connected · nothing delivered yet')
    expect(screen.queryByTestId('bot-messaging-delivery-error')).toBeNull()
  })

  it('the mention list is capped and scrolls, so every match stays reachable', async () => {
    renderPane()
    await screen.findByText('hi')
    await typeInBox('@Mo')
    const list = await screen.findByTestId('bot-messaging-autocomplete')
    expect(list.className).toContain('overflow-y-auto')
    expect(list.className).toMatch(/max-h-/)
  })

  it('a reaction is drawn as the emoji it names, and labelled by its name', async () => {
    vi.spyOn(botMessagingApi, 'listMessages').mockResolvedValue([msg({ tada: ['momo'] })])
    renderPane()
    const glyph = await screen.findByTestId('bot-messaging-reaction-emoji')
    expect(glyph).toHaveTextContent('\u{1F389}')
    await act(async () => { fireEvent.pointerDown(screen.getByRole('button', { name: 'React' }), { button: 0, ctrlKey: false, pointerType: 'mouse' }) })
    const item = await screen.findByRole('menuitem', { name: 'React with party popper' })
    expect(within(item).getByTestId('bot-messaging-reaction-emoji')).toHaveTextContent('\u{1F389}')
  })

  it('a reaction named after an object property shows as its name, not a crash', async () => {
    // JSON.parse keeps "__proto__" as an own key, as a response body would.
    const reacts = JSON.parse('{"constructor": ["momo"], "__proto__": ["momo"]}') as Msg['reacts']
    vi.spyOn(botMessagingApi, 'listMessages').mockResolvedValue([msg(reacts)])
    renderPane()
    await screen.findByText('hi')
    const names = (await screen.findAllByTestId('bot-messaging-reaction-name')).map(n => n.textContent)
    expect(names).toContain(':constructor:')
  })

  it('a pane not scrolled to its end says new messages are below, and goes there', async () => {
    vi.spyOn(botMessagingApi, 'listMessages').mockResolvedValue([
      { id: 1, by: 'owner', ts: 1000, text: 'first', reacts: {} },
      { id: 2, by: 'momo', ts: 2000, text: 'second', reacts: {} },
    ])
    const box = (el: Element, k: 'scrollHeight' | 'clientHeight') =>
      (el as HTMLElement).dataset.testid === 'bot-messaging-messages' ? (k === 'scrollHeight' ? 200 : 100) : 0
    vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get').mockImplementation(function (this: HTMLElement) { return box(this, 'scrollHeight') })
    vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockImplementation(function (this: HTMLElement) { return box(this, 'clientHeight') })
    renderPane()
    await screen.findByText('second')
    const pill = await screen.findByTestId('bot-messaging-new-below')
    expect(pill).toHaveTextContent('New messages below')
    // jsdom keeps no scroll position: this pane's is a plain value here.
    let top = 0
    Object.defineProperty(screen.getByTestId('bot-messaging-messages'), 'scrollTop', {
      configurable: true, get: () => top, set: (v: number) => { top = v },
    })
    await act(async () => { pill.click() })
    expect(screen.getByTestId('bot-messaging-messages').scrollTop).toBe(200)
    await waitFor(() => expect(screen.queryByTestId('bot-messaging-new-below')).toBeNull())
  })

  it('a membership line is worded on the page from what happened', async () => {
    vi.spyOn(botMessagingApi, 'listMessages').mockResolvedValue([
      { id: 3, by: 'system', ts: 1, text: '', reacts: {}, system: true, event: { type: 'member.added', member: 'momo', by: 'owner' } },
    ])
    renderPane()
    expect(await screen.findByTestId('bot-messaging-system')).toHaveTextContent('Owner added Momo Helper to #team')
  })

  it('a refused read mark is not sent again until a newer message shows', async () => {
    vi.spyOn(botMessagingApi, 'listConversations').mockResolvedValue([{ ...TEAM, unread: 2 }])
    vi.spyOn(botMessagingApi, 'listMessages').mockResolvedValue([unreadMsg()])
    const mark = vi.spyOn(botMessagingApi, 'markRead').mockRejectedValue(new Error('owner is not a member'))
    renderPane()
    await screen.findByTestId('bot-messaging-mark-read-error')
    // The failure refetches everything; the same message on screen sends no second mark.
    await waitFor(() => expect(vi.mocked(botMessagingApi.listMessages).mock.calls.length).toBeGreaterThan(1))
    expect(mark).toHaveBeenCalledTimes(1)
  })

  // #56006: the channel list (its unread count) is read before the timeline, so a
  // reply can land between the two. What is unread comes with the rows themselves.
  it('a reply that lands after the channel list was read stays unread until its own row shows', async () => {
    // One reply was unread when the list was read; a second landed before the rows were.
    vi.spyOn(botMessagingApi, 'listConversations').mockResolvedValue([{ ...TEAM, unread: 1 }])
    vi.spyOn(botMessagingApi, 'listMessages').mockResolvedValue([
      { id: 1, by: 'owner', ts: 1000, text: 'question', reacts: {}, unread: false },
      { id: 2, by: 'momo', ts: 1100, text: 'first reply', reacts: {}, unread: true },
      { id: 3, by: 'momo', ts: 1200, text: 'second reply', reacts: {}, unread: true },
    ])
    const mark = vi.spyOn(botMessagingApi, 'markRead').mockResolvedValue()
    // Three 100px rows in a 100px pane: one row on screen at a time.
    const isPane = (el: HTMLElement) => el.dataset.testid === 'bot-messaging-messages'
    vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get').mockImplementation(function (this: HTMLElement) { return isPane(this) ? 300 : 0 })
    vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockImplementation(function (this: HTMLElement) { return isPane(this) ? 100 : 0 })
    vi.spyOn(HTMLElement.prototype, 'offsetTop', 'get').mockImplementation(function (this: HTMLElement) { return this.dataset.msgId ? (Number(this.dataset.msgId) - 1) * 100 : 0 })
    vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockImplementation(function (this: HTMLElement) { return this.dataset.msgId ? 100 : 0 })
    renderPane()
    await screen.findByText('second reply')
    const pane = screen.getByTestId('bot-messaging-messages')
    let top = 0
    Object.defineProperty(pane, 'scrollTop', { configurable: true, get: () => top, set: (v: number) => { top = v } })
    // Straight to the end: the second reply shows, the first never did. A run cut
    // by the list's count of 1 is the second reply alone, and marks both read.
    await act(async () => {
      pane.scrollTop = 200
      fireEvent.scroll(pane)
    })
    expect(mark).not.toHaveBeenCalled()
    await act(async () => {
      pane.scrollTop = 100
      fireEvent.scroll(pane)
    })
    await waitFor(() => expect(mark).toHaveBeenCalledWith('team', 3))
    expect(mark).toHaveBeenCalledTimes(1)
  })

  it('rows that say nothing is unread are not marked read, whatever the count says', async () => {
    // The list still counts a reply that the rows, read after it, say is read.
    vi.spyOn(botMessagingApi, 'listConversations').mockResolvedValue([{ ...TEAM, unread: 1 }])
    vi.spyOn(botMessagingApi, 'listMessages').mockResolvedValue([{ ...msg({}), unread: false }])
    const mark = vi.spyOn(botMessagingApi, 'markRead').mockResolvedValue()
    renderPane()
    await screen.findByText('hi')
    await act(async () => {})
    expect(mark).not.toHaveBeenCalled()
  })

  it('rows that are all unread are marked read once shown, with a count still at 0', async () => {
    // TEAM's count is 0: the list was read before either reply landed.
    vi.spyOn(botMessagingApi, 'listMessages').mockResolvedValue([
      { id: 2, by: 'momo', ts: 1100, text: 'first reply', reacts: {}, unread: true },
      { id: 3, by: 'momo', ts: 1200, text: 'second reply', reacts: {}, unread: true },
    ])
    const mark = vi.spyOn(botMessagingApi, 'markRead').mockResolvedValue()
    renderPane()
    await waitFor(() => expect(mark).toHaveBeenCalledWith('team', 3))
  })

  it('a full page of unread rows is not marked read until the newest read row above it is loaded', async () => {
    const rows = (from: number, to: number, unread: boolean): Msg[] => Array.from({ length: to - from + 1 }, (_, k) => ({ id: from + k, by: 'momo', ts: 1500 + k, text: `m${from + k}`, reacts: {}, unread }))
    // The count is the page's 200 rows, but row 100, above the page, is unread too.
    vi.spyOn(botMessagingApi, 'listConversations').mockResolvedValue([{ ...TEAM, unread: 200 }])
    vi.spyOn(botMessagingApi, 'listMessages').mockImplementation(async (_id, before) => (before ? [...rows(51, 99, false), ...rows(100, 100, true)] : rows(101, 300, true)))
    const mark = vi.spyOn(botMessagingApi, 'markRead').mockResolvedValue()
    renderPane()
    await screen.findByText('m300')
    await act(async () => {})
    // Every row loaded is unread and a page is left above: the oldest unread one may be there.
    const older = screen.getByTestId('bot-messaging-show-older')
    expect(older).toHaveTextContent('Show older unread messages')
    expect(mark).not.toHaveBeenCalled()
    await act(async () => { fireEvent.click(older) })
    await screen.findByText('m51')
    await waitFor(() => expect(mark).toHaveBeenCalledWith('team', 300))
  })

  it('rows kept from a page above ask for no second mark once the newest row is read', async () => {
    // The mark lands: the next read of the latest page says so. Rows 52-100 left
    // that page, are not read again, and so keep the unread they came with.
    let read = false
    const rows = (from: number, to: number): Msg[] => Array.from({ length: to - from + 1 }, (_, k) => ({ id: from + k, by: 'momo', ts: 1500 + k, text: `m${from + k}${read ? ' seen' : ''}`, reacts: {}, unread: !read }))
    vi.spyOn(botMessagingApi, 'listMessages').mockImplementation(async (_id, before) => (before ? rows(52, 100) : rows(101, 300)))
    const mark = vi.spyOn(botMessagingApi, 'markRead').mockImplementation(async () => { read = true })
    renderPane()
    await screen.findByText('m300')
    await act(async () => { fireEvent.click(screen.getByTestId('bot-messaging-show-older')) })
    await screen.findByText('m52')
    await waitFor(() => expect(mark).toHaveBeenCalledWith('team', 300))
    // The mark refetches: the latest page is back with its rows read.
    await screen.findByText('m300 seen')
    await act(async () => {})
    expect(mark).toHaveBeenCalledTimes(1)
  })

  it('rows with no unread kept beside rows that carry it leave the count in charge', async () => {
    // The server gained the field while the page was open: the page above was read
    // after, the latest page before. Rows 1-2 say nothing, and are unread too.
    const rows = (from: number, to: number, unread?: boolean): Msg[] => Array.from({ length: to - from + 1 }, (_, k) => ({ id: from + k, by: 'momo', ts: 1500 + k, text: `m${from + k}`, reacts: {}, ...(unread === undefined ? {} : { unread }) }))
    vi.spyOn(botMessagingApi, 'listConversations').mockResolvedValue([{ ...TEAM, unread: 202 }])
    vi.spyOn(botMessagingApi, 'listMessages').mockImplementation(async (_id, before) => (before ? rows(1, 2) : rows(3, 202, true)))
    const mark = vi.spyOn(botMessagingApi, 'markRead').mockResolvedValue()
    // 100px rows by id from 1, in a pane that holds 200 of them.
    const isPane = (el: HTMLElement) => el.dataset.testid === 'bot-messaging-messages'
    vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get').mockImplementation(function (this: HTMLElement) { return isPane(this) ? 20200 : 0 })
    vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockImplementation(function (this: HTMLElement) { return isPane(this) ? 20000 : 0 })
    vi.spyOn(HTMLElement.prototype, 'offsetTop', 'get').mockImplementation(function (this: HTMLElement) { return this.dataset.msgId ? (Number(this.dataset.msgId) - 1) * 100 : 0 })
    vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockImplementation(function (this: HTMLElement) { return this.dataset.msgId ? 100 : 0 })
    renderPane()
    await screen.findByText('m202')
    const pane = screen.getByTestId('bot-messaging-messages')
    let top = 200
    Object.defineProperty(pane, 'scrollTop', { configurable: true, get: () => top, set: (v: number) => { top = v } })
    await act(async () => { fireEvent.scroll(pane) })
    await act(async () => { fireEvent.click(screen.getByTestId('bot-messaging-show-older')) })
    await screen.findByText('m1')
    // Rows 3-202 are on screen, rows 1-2 are above it: a run that stopped at the
    // rows with no field would be marked read, and rows 1-2 with it.
    await act(async () => { fireEvent.scroll(pane) })
    expect(mark).not.toHaveBeenCalled()
    await act(async () => {
      pane.scrollTop = 0
      fireEvent.scroll(pane)
    })
    await waitFor(() => expect(mark).toHaveBeenCalledWith('team', 202))
  })

  it('a server that sends no unread with its rows has its channel marked read by the count', async () => {
    // An older server: the rows carry no `unread`, so the list's count says how many are.
    vi.spyOn(botMessagingApi, 'listConversations').mockResolvedValue([{ ...TEAM, unread: 1 }])
    const mark = vi.spyOn(botMessagingApi, 'markRead').mockResolvedValue()
    renderPane()
    await waitFor(() => expect(mark).toHaveBeenCalledWith('team', 7))
  })

  it('the reaction buttons stay reachable by keyboard and say what they do', async () => {
    renderPane()
    await screen.findByText('hi')
    const bar = screen.getByTestId('bot-messaging-message-actions')
    expect(bar.className).not.toMatch(/(^|\s)hidden(\s|$)/)
    const picker = within(bar).getByRole('button', { name: 'React' })
    expect(picker).toHaveTextContent('React')  // a visible label, not a bare icon
    picker.focus()
    expect(picker).toHaveFocus()
    // Each reaction in it is named beside its glyph.
    await act(async () => { fireEvent.pointerDown(picker, { button: 0, ctrlKey: false, pointerType: 'mouse' }) })
    // By a name a person says, not the stored key: "React with party popper", never "tada".
    for (const label of ['thumbs up', 'eyes', 'party popper']) {
      expect(await screen.findByRole('menuitem', { name: `React with ${label}` })).toBeInTheDocument()
    }
  })

  it('an error notice offers no hand-off while the message box holds unsent text', async () => {
    vi.spyOn(botMessagingApi, 'addReaction').mockRejectedValue(new Error('offline'))
    renderPane()
    await screen.findByText('hi')
    await react('thumbs-up')
    const notice = await screen.findByTestId('bot-messaging-action-error')
    const withHandoff = within(notice).queryAllByRole('button').length
    await typeInBox('not sent yet')
    await waitFor(() => expect(within(screen.getByTestId('bot-messaging-action-error')).queryAllByRole('button').length).toBeLessThan(withHandoff))
  })
})

