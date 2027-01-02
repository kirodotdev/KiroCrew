/**
 * Every control that writes a value of a chat holds it on the row in the same way.
 *
 * The tables drive each control with its request in hand: a list the server wrote before it
 * took the write lands while the request is on its way, and again after the answer. The rest
 * is what the hook adds to the hold itself (`store/dashboard/slotPicks.test.ts`): the order of
 * the requests, and which of them the caller hears back from.
 */
import { beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { act, cleanup, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider, onlineManager } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import type { ReactNode } from 'react'

interface Request { method: string; args: unknown[]; resolve: (answer: unknown) => void; reject: (err: Error) => void }
const requests = vi.hoisted(() => [] as Request[])
vi.mock('../api/client', () => ({
  ApiError: class ApiError extends Error {},
  api: new Proxy({}, {
    get: (_api, method: string) => (...args: unknown[]) =>
      new Promise((resolve, reject) => { requests.push({ method, args, resolve, reject }) }),
  }),
}))
// The palette reads the theme's CSS variables; three fixed colours stand in for it.
vi.mock('./useSessionPalette', () => ({ useSessionPalette: () => ({ paletteColors: ['#ff0000', '#00ff00', '#0000ff'] }) }))

import SessionColorSwatches from '../components/SessionColorSwatches'
import SessionTitleControl from '../pages/chat/SessionTitleControl'
import { useSessionRename } from '../pages/chat-sidebar/rename'
import { store } from '../store'
import { setAgentSwitchNotice } from '../store/chatSlice'
import { sseConnected, sseSlotPatch, sseSlots, sseSlotsPartial } from '../store/dashboardSlice'
import type { ChatSlot } from '../types'
import { generateSlotTitle } from './slotTitleGeneration'
import { useMoveSlotToFolder } from './useMoveSlotToFolder'
import { pinMutationKeysInFlight, useSessionActions } from './useSessionActions'
import { slotWritesSettled, useSlotPick, type SlotPickWrite } from './useSlotPick'

const CHAT = 'chat-1'

const list = (fields: Partial<ChatSlot>) => act(() => {
  store.dispatch(sseSlots([{ key: CHAT, title: 'Old', messages: 0, running: false, ...fields } as ChatSlot]))
})
const row = () => store.getState().dashboard.slots.find(slot => slot.key === CHAT)

let client: QueryClient
const wrapper = ({ children }: { children: ReactNode }) => (
  <QueryClientProvider client={client}>
    <Provider store={store}>{children}</Provider>
  </QueryClientProvider>
)
const show = (ui: ReactNode) => render(<>{ui}</>, { wrapper })
const hook = <T,>(useIt: () => T): T => renderHook(useIt, { wrapper }).result.current
const through = <T,>(useIt: () => T, write: (actions: T) => void) => {
  const actions = hook(useIt)
  act(() => write(actions))
}

/** The request to *method* that goes out next. */
async function sent(method: string): Promise<Request> {
  await waitFor(() => expect(requests.map(request => request.method)).toContain(method))
  return requests.splice(requests.findIndex(request => request.method === method), 1)[0]
}

beforeEach(() => {
  requests.length = 0
  client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  // The store outlives a test, and a chat that stays keeps what an earlier test set for it.
  store.dispatch(sseSlotPatch({ removed: [CHAT] }))
  store.dispatch(sseConnected())
  store.dispatch(sseSlotsPartial(false))
})

interface Control { had: Partial<ChatSlot>; set: Partial<ChatSlot>; method: string; perform: () => void }
const CONTROLS: [name: string, control: Control][] = [
  ['a palette colour', {
    had: { color_index: 2, color_hex: null }, set: { color_index: 0, color_hex: null }, method: 'setSlotColor',
    perform: () => {
      show(<SessionColorSwatches slotKey={CHAT} colorIndex={2} />)
      fireEvent.click(screen.getAllByRole('button')[1])
    },
  }],
  ['a custom colour', {
    had: { color_index: 2, color_hex: null }, set: { color_index: null, color_hex: '#a1b2c3' }, method: 'setSlotColorHex',
    perform: () => {
      show(<SessionColorSwatches slotKey={CHAT} colorIndex={2} />)
      fireEvent.click(screen.getByLabelText('Custom color'))
      const field = screen.getByLabelText('Hex color code')
      fireEvent.change(field, { target: { value: '#a1b2c3' } })
      fireEvent.keyDown(field, { key: 'Enter' })
    },
  }],
  ['no colour', {
    had: { color_index: null, color_hex: '#a1b2c3' }, set: { color_index: null, color_hex: null }, method: 'clearSlotColor',
    perform: () => {
      show(<SessionColorSwatches slotKey={CHAT} colorIndex={null} colorHex="#a1b2c3" />)
      fireEvent.click(screen.getByLabelText('No color'))
    },
  }],
  ['a title typed in the header', {
    had: { title: 'Old' }, set: { title: 'New' }, method: 'renameSlot',
    perform: () => {
      show(<SessionTitleControl slotKey={CHAT} title="Old" />)
      fireEvent.click(screen.getByText('Old'))
      const field = screen.getByDisplayValue('Old')
      fireEvent.change(field, { target: { value: 'New' } })
      fireEvent.blur(field)
    },
  }],
  ['a title typed in the sidebar', {
    had: { title: 'Old' }, set: { title: 'New' }, method: 'renameSlot',
    perform: () => through(() => useSessionRename({ store }), rename => rename.onRenameCommit(CHAT, 'New')),
  }],
  ['a folder', {
    had: { folder_id: '' }, set: { folder_id: 'f-1' }, method: 'setSlotFolder',
    perform: () => through(useMoveSlotToFolder, move => move(CHAT, 'f-1')),
  }],
  ['a pin', {
    had: { pinned: false }, set: { pinned: true }, method: 'setSlotPin',
    perform: () => through(useSessionActions, actions => actions.togglePin(CHAT)),
  }],
  ['a mute', {
    had: { muted: false }, set: { muted: true }, method: 'setSlotMuted',
    perform: () => through(useSessionActions, actions => actions.toggleMuted(CHAT)),
  }],
  ['a mute of the chats it opens', {
    had: { mutes_opened: false }, set: { mutes_opened: true }, method: 'setSlotMutesOpened',
    perform: () => through(useSessionActions, actions => actions.toggleMutesOpened(CHAT)),
  }],
  ['the PR and Issue chips of a chat', {
    had: { source_links_off: true }, set: { source_links_off: false }, method: 'setSlotSourceLinksOff',
    perform: () => through(useSessionActions, actions => actions.toggleSourceLinksOff(CHAT)),
  }],
]

describe('what a person sets for a chat', () => {
  it.each(CONTROLS)('%s stays over a list from before it, until a list carries it', async (_name, { had, set, method, perform }) => {
    list(had)
    perform()
    expect(row()).toMatchObject(set)
    const request = await sent(method)
    list(had)
    expect(row()).toMatchObject(set)
    await act(async () => { request.resolve({}) })
    list(had)
    expect(row()).toMatchObject(set)
    // From the list that carries it on, whatever the server sends shows.
    list(set)
    list(had)
    expect(row()).toMatchObject(had)
  })

  it.each(CONTROLS)('%s goes back when the server refuses it', async (_name, { had, set, method, perform }) => {
    list(had)
    perform()
    const request = await sent(method)
    list(had)
    expect(row()).toMatchObject(set)
    await act(async () => { request.reject(new Error('refused')) })
    expect(row()).toMatchObject(had)
  })

  it.each(CONTROLS.filter(([, { method }]) => method.includes('SlotColor')))('%s that is refused is reported, even with its menu closed', async (_name, { had, method, perform }) => {
    store.dispatch(setAgentSwitchNotice(null))
    list(had)
    perform()
    const request = await sent(method)
    cleanup()
    await act(async () => { request.reject(new Error('refused')) })
    expect(store.getState().chat.agentSwitchNotice).toEqual({ title: "Couldn't save the session color", message: 'refused', error: true })
  })

  it('keeps a generated title over a list from before its answer', async () => {
    list({ title: 'Old' })
    void generateSlotTitle(CHAT, store.dispatch)
    const request = await sent('generateTitle')
    await act(async () => { request.resolve({ title: 'Generated' }) })
    expect(row()?.title).toBe('Generated')
    list({ title: 'Old' })
    expect(row()?.title).toBe('Generated')
  })

  it('shows a moved chat in the folder the answer names', async () => {
    list({ folder_id: '' })
    through(useMoveSlotToFolder, move => move(CHAT, 'f-1'))
    const request = await sent('setSlotFolder')
    // The folder was deleted while the server was saving the move, so the chat is in none.
    await act(async () => { request.resolve({ ok: true, folder_id: '' }) })
    expect(row()?.folder_id).toBe('')
  })
})

describe('useSlotPick', () => {
  /** Write *patch*; its request goes to *method* of the mocked API. */
  const writer = () => {
    const { mutate } = hook(useSlotPick)
    return (method: string, patch: Partial<ChatSlot>, heard: Pick<SlotPickWrite, 'onSaved' | 'onRefused'> = {}) => act(() => {
      mutate({ key: CHAT, patch, send: () => new Promise((resolve, reject) => { requests.push({ method, args: [], resolve, reject }) }), ...heard })
    })
  }
  const waiting = () => requests.map(request => request.method)

  it('sends the writes of one value one at a time, in the order they were made', async () => {
    list({ title: 'Old', pinned: false })
    const write = writer()
    write('first title', { title: 'One' })
    write('second title', { title: 'Two' })
    write('pin', { pinned: true })
    await waitFor(() => expect(waiting()).toEqual(['first title', 'pin']))
    // A refusal lets the next one go as well.
    const first = await sent('first title')
    await act(async () => { first.reject(new Error('refused')) })
    await waitFor(() => expect(waiting()).toEqual(['pin', 'second title']))
    expect(row()?.title).toBe('Two')
    // One made by then waits for the second.
    write('third title', { title: 'Three' })
    await act(async () => {})
    expect(waiting()).toEqual(['pin', 'second title'])
    const second = await sent('second title')
    await act(async () => { second.resolve({}) })
    await waitFor(() => expect(waiting()).toEqual(['pin', 'third title']))
    expect(row()?.title).toBe('Three')
  })

  it('tells only the newest write of a value what came of it', async () => {
    list({ title: 'Old' })
    const write = writer()
    const heard: string[] = []
    const hears = (name: string) => ({ onSaved: () => heard.push(`${name} saved`), onRefused: (err: unknown) => heard.push(`${name} ${(err as Error).message}`) })
    write('1', { title: 'One' }, hears('1'))
    write('2', { title: 'Two' }, hears('2'))
    write('3', { title: 'Three' }, hears('3'))
    const first = await sent('1')
    await act(async () => { first.reject(new Error('refused')) })
    const second = await sent('2')
    await act(async () => { second.resolve({}) })
    expect(heard).toEqual([])
    const third = await sent('3')
    await act(async () => { third.reject(new Error('refused')) })
    expect(heard).toEqual(['3 refused'])
    // The server took the second one.
    expect(row()?.title).toBe('Two')
    write('4', { title: 'Four' }, hears('4'))
    const fourth = await sent('4')
    await act(async () => { fourth.resolve({}) })
    expect(heard).toEqual(['3 refused', '4 saved'])
  })

  it('shows the value as the server stored it, and nothing else of the answer', async () => {
    list({ title: 'Old', messages: 3 })
    writer()('title', { title: '  New  ' })
    const request = await sent('title')
    await act(async () => { request.resolve({ ok: true, title: 'New', messages: 0 }) })
    expect(row()).toMatchObject({ title: 'New', messages: 3 })
    expect(row()).not.toHaveProperty('ok')
  })

  it('sends at once while the browser reports offline: the gateway is often local', async () => {
    onlineManager.setOnline(false)
    onTestFinished(() => { onlineManager.setOnline(true) })
    list({ title: 'Old' })
    writer()('title', { title: 'New' })
    const request = await sent('title')
    await act(async () => { request.reject(new Error('unreachable')) })
    expect(row()?.title).toBe('Old')
  })

  it('settles the writes of a field with the last answer, whatever it is', async () => {
    list({ title: 'Old', pinned: false })
    const write = writer()
    write('title', { title: 'New' })
    expect(pinMutationKeysInFlight()).toEqual([])
    write('pin', { pinned: true })
    expect(pinMutationKeysInFlight()).toEqual([CHAT])
    write('unpin', { pinned: false })
    await sent('title')
    const pin = await sent('pin')
    const settled = vi.fn()
    void slotWritesSettled('pinned').then(settled)
    await act(async () => { pin.resolve({}) })
    const unpin = await sent('unpin')
    expect(settled).not.toHaveBeenCalled()
    await act(async () => { unpin.reject(new Error('refused')) })
    await waitFor(() => expect(settled).toHaveBeenCalled())
  })
})
