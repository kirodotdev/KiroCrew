import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, render, renderHook, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { useActiveSlotState } from '../../pages/chat/page/activeSlotState'
import { useAppSelector } from '../../store'
import AgentSwitchNoticeBanner from '../../components/AgentSwitchNoticeBanner'
import { Provider } from 'react-redux'
import { MemoryRouter, useLocation, useNavigate, useSearchParams } from 'react-router-dom'
import { createTestStore } from '../../test/helpers'
import { relayPaneOpened, setActiveId } from '../../store/instancesSlice'
import { NavigationLeaveGuardProvider, useRegisterNavigationLeaveGuard } from '../../components/NavigationLeaveGuard'
import { api, ApiError } from '../../api/client'
import * as chatActions from '../../store/chatSlice'
import { markSlotUnread } from '../../store/dashboardSlice'
import { useOpenInAppPath } from './openInAppPath'

// The crew-link hook is a unit of its own (`lib/crewDeepLink.test.tsx`); here
// only its place in the order matters, so it answers for any crew link.
const openCrewLink = vi.fn((path: string) => path.includes('crew='))
vi.mock('../../lib/crewDeepLink', async importOriginal => ({
  ...(await importOriginal<typeof import('../../lib/crewDeepLink')>()),
  useCrewDeepLink: () => openCrewLink,
}))

let open: (path: string) => void = () => {}
let here = ''
let go: ReturnType<typeof useNavigate> = () => {}

/** A page holding a draft: its guard refuses to be left. */
function Page({ guard }: { guard: (resume?: () => void) => boolean }) {
  useRegisterNavigationLeaveGuard(guard)
  open = useOpenInAppPath()
  go = useNavigate()
  const location = useLocation()
  here = location.pathname + location.search
  const notice = useAppSelector(s => s.chat.agentSwitchNotice)
  return notice ? <AgentSwitchNoticeBanner notice={notice} /> : null
}

function mount(at: string) {
  const guard = vi.fn(() => false)
  render(
    <Provider store={createTestStore()}>
      <MemoryRouter initialEntries={[at]}>
        <NavigationLeaveGuardProvider><Page guard={guard} /></NavigationLeaveGuardProvider>
      </MemoryRouter>
    </Provider>,
  )
  return guard
}

describe('useOpenInAppPath', () => {
  afterEach(() => { vi.restoreAllMocks() })

  it('does not ask the page about the address already on screen', () => {
    const guard = mount('/schedule?job=nightly')
    act(() => { open('/schedule?job=nightly') })
    expect(guard).not.toHaveBeenCalled()
    expect(here).toBe('/schedule?job=nightly')
  })

  it.each(['/settings', '/settings/about', '/apps/detail/demo-app', '/members'])('brings the local Crew forward for %s before asking the page', (target) => {
    const store = createTestStore()
    store.dispatch(setActiveId('remote-1'))
    const guard = vi.fn(() => {
      // The leave question is asked with the local Crew already on screen.
      expect(store.getState().instances.activeId).toBeNull()
      return true
    })
    render(
      <Provider store={store}>
        <MemoryRouter initialEntries={['/schedule']}>
          <NavigationLeaveGuardProvider><Page guard={guard} /></NavigationLeaveGuardProvider>
        </MemoryRouter>
      </Provider>,
    )
    act(() => { open(target) })
    expect(guard).toHaveBeenCalledTimes(1)
    expect(store.getState().instances.activeId).toBeNull()
    expect(here).toBe(target)
  })

  it('brings the local Crew forward from a relay Crew pane for an app detail link', () => {
    const store = createTestStore()
    store.dispatch(relayPaneOpened({ id: 'relay-1', name: 'Relay' }))
    const guard = vi.fn(() => {
      expect(store.getState().instances.relayActive).toBeNull()
      return true
    })
    render(
      <Provider store={store}>
        <MemoryRouter initialEntries={['/schedule']}>
          <NavigationLeaveGuardProvider><Page guard={guard} /></NavigationLeaveGuardProvider>
        </MemoryRouter>
      </Provider>,
    )
    act(() => { open('/apps/detail/demo-app') })
    expect(guard).toHaveBeenCalledTimes(1)
    expect(store.getState().instances.relayActive).toBeNull()
    expect(here).toBe('/apps/detail/demo-app')
  })

  it('hands a crew link to the crew-link handler before asking the page', () => {
    openCrewLink.mockClear()
    const guard = mount('/schedule')
    act(() => { open('/chat?crew=dev-box&crewSid=chat-3-1785870239') })
    expect(openCrewLink).toHaveBeenCalledWith('/chat?crew=dev-box&crewSid=chat-3-1785870239')
    expect(guard).not.toHaveBeenCalled()
    expect(here).toBe('/schedule')
  })

  it('fills the Remote Crew add form on the local Crew for an add link, after the page agrees', () => {
    const store = createTestStore()
    store.dispatch(setActiveId('remote-1'))
    const guard = vi.fn(() => {
      expect(store.getState().instances.activeId).toBeNull()
      return true
    })
    render(
      <Provider store={store}>
        <MemoryRouter initialEntries={['/schedule']}>
          <NavigationLeaveGuardProvider><Page guard={guard} /></NavigationLeaveGuardProvider>
        </MemoryRouter>
      </Provider>,
    )
    act(() => { open('/settings/instances?host=me%40devbox.example.com&port=5476&name=Dev%20box') })
    expect(guard).toHaveBeenCalledTimes(1)
    expect(store.getState().instances.crewForms?.addLink).toEqual({ host: 'me@devbox.example.com', port: '5476', name: 'Dev box' })
    expect(here).toBe('/settings/instances')
  })

  it('does not ask about a same-page link that only adds a fragment', () => {
    const guard = mount('/settings/display?tab=theme')
    act(() => { open('/settings/display?tab=theme#accent') })
    expect(guard).not.toHaveBeenCalled()
  })

  it('asks the page about another address, and a refusal keeps it', () => {
    const guard = mount('/schedule')
    act(() => { open('/settings/security') })
    expect(guard).toHaveBeenCalledTimes(1)
    expect(here).toBe('/schedule')
  })

  it('opens the page once the one on screen lets its draft go in its own dialog', () => {
    let discard: (() => void) | undefined
    mountWithRoster('/schedule', [], {}, resume => { discard = resume; return false })
    act(() => { open('/settings/security') })
    expect(here).toBe('/schedule')
    act(() => { discard?.() })
    expect(here).toBe('/settings/security')
  })

  it('asks when only the query differs, because a pane mounts on the query', () => {
    const guard = mount('/schedule?job=a')
    act(() => { open('/schedule?job=b') })
    expect(guard).toHaveBeenCalledTimes(1)
    expect(here).toBe('/schedule?job=a')
  })

  function mountWithRoster(at: string, openKeys: string[], chat: object = {}, guard: (resume?: () => void) => boolean = () => true) {
    const base = createTestStore().getState()
    const seeded = createTestStore({
      dashboard: { ...base.dashboard, slotsLoaded: true, slots: openKeys.map(key => ({ key, title: key })) as never },
      // The pane shows the session the address names, so a refused switch has
      // a session to go back to.
      chat: { ...base.chat, activeSlot: openKeys[0] ?? null, ...chat },
    })
    render(
      <Provider store={seeded}>
        <MemoryRouter initialEntries={[at]}>
          <NavigationLeaveGuardProvider><Page guard={guard} /></NavigationLeaveGuardProvider>
        </MemoryRouter>
      </Provider>,
    )
    return seeded
  }

  it('resumes a CLOSED session a link names, as a closed-session chip does, rather than calling it deleted', async () => {
    const detail = vi.spyOn(api, 'chatSlotDetail').mockRejectedValue(new ApiError(404, 'not found'))
    const meta = vi.spyOn(api, 'sessionMeta').mockResolvedValue({ key: 'chat-9-1785000000', title: 'Old run' })
    const resume = vi.spyOn(api, 'resumeChatSlot').mockResolvedValue({ ok: false, key: 'chat-9-1785000000' } as never)
    const resumeFromHistory = vi.spyOn(chatActions, 'resumeFromHistory')
    const store = mountWithRoster('/chat?sid=chat-1-1785000000', ['chat-1-1785000000'])
    await act(async () => { open('/chat?sid=chat-9-1785000000') })
    expect(detail).toHaveBeenCalledWith('chat-9-1785000000', expect.anything())
    expect(meta).toHaveBeenCalledWith('chat-9-1785000000')
    expect(resumeFromHistory).toHaveBeenCalledWith({ key: 'chat-9-1785000000', title: 'Old run', leaveSplit: true })
    expect(resume).toHaveBeenCalledWith('chat-9-1785000000', 'Old run')
    expect(store.getState().chat.switchSlotGone).toBeNull()
    expect(here).toBe('/chat')
    meta.mockRestore()
    resume.mockRestore()
  })

  describe('a link that names a conversation', () => {
    const shown = 'chat-1-1785000000'
    const target = 'chat-9-1785000000'
    const rows = [{ role: 'user', content: 'on screen', cls: 'msg msg-u', ts: '2026-12-14T09:00:00+00:00' }]
    /** The check, held until the test answers it, and the switch's own read. */
    function held() {
      const answers: { yes: () => void; no: (error: unknown) => void }[] = []
      const check = vi.spyOn(api, 'chatSlotPage').mockImplementation(() => new Promise((resolve, reject) => {
        answers.push({ yes: () => resolve({ messages: [], running: false } as never), no: reject })
      }))
      const read = vi.spyOn(api, 'chatSlotDetail').mockResolvedValue({ messages: [], running: false } as never)
      return { check, read, yes: (nth = 0) => act(async () => answers[nth].yes()), no: (e: unknown) => act(async () => answers[0].no(e)) }
    }
    /** `/schedule` with a chat behind it, and another chat's rows kept from an earlier visit. */
    function view() {
      const store = mountWithRoster('/schedule', [shown, target, 'chat-2-1785000000'], { messages: rows, slotMessages: { [target]: rows } })
      return { store, seen: () => { const { activeSlot, messages, slotMessages } = store.getState().chat; return { here, activeSlot, messages, slotMessages, crew: store.getState().instances.activeId } } }
    }

    it('changes nothing until the check answers, then opens that very conversation', async () => {
      const gate = held()
      const { store, seen } = view()
      const before = seen()
      act(() => { open(`/chat?sid=${target}&live=9f3a`) })
      expect(gate.check).toHaveBeenCalledWith(target, 1, undefined, '9f3a')
      expect(seen()).toEqual(before)
      expect(gate.read).not.toHaveBeenCalled()
      await gate.yes()
      expect(gate.read).toHaveBeenCalledWith(target, expect.any(Number), undefined, expect.any(AbortSignal), '9f3a')
      expect(store.getState().chat.activeSlot).toBe(target)
      expect(here).toBe('/chat')
    })

    it.each([
      ['another key', target, new ApiError(404, 'not found'), /was closed/],
      ['the key on screen', shown, new ApiError(404, 'not found'), /was closed/],
      ['a read that fails', target, new ApiError(503, 'busy'), /could not be opened/],
      ['no answer', target, new TypeError('Failed to fetch'), /could not be opened/],
    ])('says so and leaves the view as it is: %s', async (_name, key, error, said) => {
      const gate = held()
      const resume = vi.spyOn(api, 'resumeChatSlot')
      const { store, seen } = view()
      const before = seen()
      act(() => { open(`/chat?sid=${key}&live=9f3a`) })
      await gate.no(error)
      expect(store.getState().chat.agentSwitchNotice?.message).toMatch(said)
      expect(seen()).toEqual(before)
      expect(gate.read).not.toHaveBeenCalled()
      expect(resume).not.toHaveBeenCalled()
    })

    it.each([
      ['a session was picked', async (store: ReturnType<typeof mountWithRoster>) => { await store.dispatch(chatActions.switchSlot({ key: 'chat-2-1785000000', gesture: true })) }],
      ['a Remote Crew was picked', async store => { store.dispatch(setActiveId('remote-1')) }],
      ['the person went back to the chat on screen', async () => { go(`/chat?sid=${shown}`) }],
      ['another view of the same page was opened', async () => { go('/schedule?job=nightly') }],
    ])('does nothing once %s', async (_name, move) => {
      for (const end of ['yes', 'no'] as const) {
        const gate = held()
        const { store, seen } = view()
        act(() => { open(`/chat?sid=${target}&live=9f3a`) })
        await act(async () => { await move(store) })
        const after = seen()
        await (end === 'yes' ? gate.yes() : gate.no(new ApiError(404, 'not found')))
        expect(seen()).toEqual(after)
        expect(store.getState().chat.agentSwitchNotice).toBeNull()
        cleanup()
      }
    })

    /** An unread chat, with a draft on the page: `guard` answers whether it may be left. */
    function drafted(guard: (resume?: () => void) => boolean) {
      const store = mountWithRoster('/schedule', [shown, target], {}, guard)
      store.dispatch(markSlotUnread(target))
      return { store, seen: () => { const { chat, dashboard } = store.getState(); return { here, activeSlot: chat.activeSlot, unread: [...dashboard.unreadSlots] } } }
    }

    it('changes nothing when the page keeps its draft', async () => {
      const gate = held()
      const { seen } = drafted(() => false)
      const before = seen()
      expect(before.unread).toContain(target)
      act(() => { open(`/chat?sid=${target}&live=9f3a`) })
      await gate.yes()
      expect(seen()).toEqual(before)
      expect(gate.read).not.toHaveBeenCalled()
    })

    it('opens the session once a page that asks in its own dialog lets its draft go', async () => {
      const gate = held()
      let discard: (() => void) | undefined
      const { seen } = drafted(resume => { discard = resume; return false })
      act(() => { open(`/chat?sid=${target}&live=9f3a`) })
      await gate.yes()
      await act(async () => discard?.())
      expect(seen()).toMatchObject({ here: '/chat', activeSlot: target })
    })

    it('says that a session closed after the check, and never brings it back', async () => {
      const gate = held()
      gate.read.mockRejectedValueOnce(new ApiError(404, 'not found'))
      const resume = vi.spyOn(api, 'resumeChatSlot')
      const { store } = view()
      act(() => { open(`/chat?sid=${target}&live=9f3a`) })
      await gate.yes()
      expect(store.getState().chat.agentSwitchNotice?.message).toMatch(/was closed/)
      expect(resume).not.toHaveBeenCalled()
    })

    it('says over a Remote Crew that the first check failed', async () => {
      const gate = held()
      const { store } = view()
      store.dispatch(setActiveId('remote-1'))
      act(() => { open(`/chat?sid=${target}&live=9f3a`) })
      await gate.no(new ApiError(404, 'not found'))
      expect(store.getState().instances.activeId).toBeNull()
      expect(store.getState().chat.agentSwitchNotice?.message).toMatch(/was closed/)
    })

    it('opens only the newer of two links', async () => {
      const gate = held()
      const { store } = view()
      act(() => { open(`/chat?sid=${target}&live=9f3a`) })
      act(() => { open(`/chat?sid=chat-2-1785000000&live=77`) })
      expect(gate.check).toHaveBeenCalledTimes(2)
      await gate.yes(0)
      expect(store.getState().chat.activeSlot).toBe(shown)
      await gate.yes(1)
      expect(store.getState().chat.activeSlot).toBe('chat-2-1785000000')
    })
  })

  it('keeps a newer session selection when a closed-session lookup settles late', async () => {
    const closedKey = 'chat-9-1785000000'
    const openKey = 'chat-2-1785000000'
    let resolveMeta!: (row: Awaited<ReturnType<typeof api.sessionMeta>>) => void
    const pendingMeta = new Promise<Awaited<ReturnType<typeof api.sessionMeta>>>(resolve => { resolveMeta = resolve })
    const meta = vi.spyOn(api, 'sessionMeta').mockReturnValue(pendingMeta)
    const detail = vi.spyOn(api, 'chatSlotDetail')
      .mockRejectedValueOnce(new ApiError(404, 'not found'))
      .mockResolvedValue({ messages: [], running: false } as never)
    const resume = vi.spyOn(api, 'resumeChatSlot').mockResolvedValue({ ok: true, key: closedKey } as never)
    const resumeFromHistory = vi.spyOn(chatActions, 'resumeFromHistory')
    const store = mountWithRoster('/chat?sid=chat-1-1785000000', ['chat-1-1785000000', openKey])

    await act(async () => { open(`/chat?sid=${closedKey}`) })
    expect(detail).toHaveBeenCalledWith(closedKey, expect.anything())
    expect(meta).toHaveBeenCalledWith(closedKey)
    const originalRequestId = store.getState().chat.slotSwitchLatestRequestId
    await act(async () => {
      const selected = await store.dispatch(chatActions.switchSlot({ key: openKey, gesture: true, announceOnMissing: true }))
      expect(chatActions.switchSlot.fulfilled.match(selected)).toBe(true)
    })
    expect(store.getState().chat.slotSwitchLatestRequestId).not.toBe(originalRequestId)
    expect(store.getState().chat.activeSlot).toBe(openKey)

    await act(async () => { resolveMeta({ key: closedKey, title: 'Old run' }) })
    expect(resumeFromHistory).not.toHaveBeenCalled()
    expect(resume).not.toHaveBeenCalled()
    expect(store.getState().chat.activeSlot).toBe(openKey)
    expect(store.getState().chat.agentSwitchNotice).toBeNull()
    expect(store.getState().chat.switchSlotGone).toBeNull()
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('keeps a session resumed from Older Sessions when a closed-session lookup settles late', async () => {
    const closedKey = 'chat-9-1785000000'
    const pickedKey = 'chat-7-1785000000'
    let resolveMeta!: (row: Awaited<ReturnType<typeof api.sessionMeta>>) => void
    const pendingMeta = new Promise<Awaited<ReturnType<typeof api.sessionMeta>>>(resolve => { resolveMeta = resolve })
    const meta = vi.spyOn(api, 'sessionMeta').mockReturnValue(pendingMeta)
    const detail = vi.spyOn(api, 'chatSlotDetail').mockRejectedValue(new ApiError(404, 'not found'))
    const resume = vi.spyOn(api, 'resumeChatSlot').mockImplementation(async key => ({ ok: true, key }) as never)
    const store = mountWithRoster('/chat?sid=chat-1-1785000000', ['chat-1-1785000000'])

    await act(async () => { open(`/chat?sid=${closedKey}`) })
    expect(detail).toHaveBeenCalledWith(closedKey, expect.anything())
    expect(meta).toHaveBeenCalledWith(closedKey)
    await act(async () => {
      const picked = await store.dispatch(chatActions.resumeFromHistory({ key: pickedKey, title: 'Picked' }))
      expect(chatActions.resumeFromHistory.fulfilled.match(picked)).toBe(true)
    })
    expect(store.getState().chat.activeSlot).toBe(pickedKey)

    await act(async () => { resolveMeta({ key: closedKey, title: 'Old run' }) })
    expect(resume).toHaveBeenCalledTimes(1)
    expect(resume).toHaveBeenCalledWith(pickedKey, 'Picked')
    expect(store.getState().chat.activeSlot).toBe(pickedKey)
    expect(store.getState().chat.agentSwitchNotice).toBeNull()
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it("still resumes a linked closed session when the page's own create starts during the lookup", async () => {
    const closedKey = 'chat-9-1785000000'
    let resolveMeta!: (row: Awaited<ReturnType<typeof api.sessionMeta>>) => void
    const pendingMeta = new Promise<Awaited<ReturnType<typeof api.sessionMeta>>>(resolve => { resolveMeta = resolve })
    vi.spyOn(api, 'sessionMeta').mockReturnValue(pendingMeta)
    vi.spyOn(api, 'chatSlotDetail').mockRejectedValue(new ApiError(404, 'not found'))
    // The create never answers here, so only its start is in the picture.
    vi.spyOn(api, 'dashboardConfig').mockReturnValue(new Promise(() => {}) as never)
    vi.spyOn(api, 'createChatSlot').mockReturnValue(new Promise(() => {}) as never)
    const resume = vi.spyOn(api, 'resumeChatSlot').mockImplementation(async key => ({ ok: true, key }) as never)
    const store = mountWithRoster('/chat?sid=chat-1-1785000000', ['chat-1-1785000000'])

    await act(async () => { open(`/chat?sid=${closedKey}`) })
    // The chat page's own create for a list it may not open from.
    act(() => { void store.dispatch(chatActions.createSlot({ mode: '', automatic: true, crewModeDefault: true })) })
    expect(store.getState().chat.creatingSlot).toBe(true)

    await act(async () => { resolveMeta({ key: closedKey, title: 'Old run' }) })
    expect(resume).toHaveBeenCalledTimes(1)
    expect(resume).toHaveBeenCalledWith(closedKey, 'Old run')
  })

  function holdLookup() {
    let answer!: (row: Awaited<ReturnType<typeof api.sessionMeta>>) => void
    vi.spyOn(api, 'sessionMeta').mockReturnValue(new Promise(resolve => { answer = resolve }))
    return (row: Awaited<ReturnType<typeof api.sessionMeta>>) => act(async () => { answer(row) })
  }

  it("still resumes a linked closed session the chat page dropped and switched away from before the 404", async () => {
    const closedKey = 'chat-9-1785000000'
    const shownKey = 'chat-1-1785000000'
    let refuse!: (error: unknown) => void
    vi.spyOn(api, 'chatSlotDetail').mockImplementation(key => (key === closedKey
      ? new Promise((_resolve, reject) => { refuse = reject })
      : Promise.resolve({ messages: [], running: false })) as never)
    const answer = holdLookup()
    const resume = vi.spyOn(api, 'resumeChatSlot').mockImplementation(async key => ({ ok: true, key }) as never)
    const store = mountWithRoster(`/chat?sid=${shownKey}`, [shownKey, 'chat-2-1785000000'])

    act(() => { open(`/chat?sid=${closedKey}`) })
    expect(store.getState().chat.activeSlot).toBe(closedKey)
    // The chat page drops a session its list lacks, then its auto-select switches back.
    await act(async () => {
      store.dispatch(chatActions.dropActiveSlot())
      await store.dispatch(chatActions.switchSlot({ key: shownKey, automatic: true }))
    })
    await act(async () => { refuse(new ApiError(404, 'not found')) })
    expect(api.sessionMeta).toHaveBeenCalledWith(closedKey)

    await answer({ key: closedKey, title: 'Old run' })
    expect(resume).toHaveBeenCalledWith(closedKey, 'Old run')
    expect(store.getState().chat.activeSlot).toBe(closedKey)
  })

  it.each([
    ['drops the session again and its auto-select switches back', async (store: ReturnType<typeof createTestStore>, shownKey: string) => {
      store.dispatch(chatActions.dropActiveSlot())
      await store.dispatch(chatActions.switchSlot({ key: shownKey, automatic: true }))
    }],
    ['re-reads the session on screen', async (store: ReturnType<typeof createTestStore>, shownKey: string) => {
      await store.dispatch(chatActions.switchSlot(shownKey))
    }],
  ])('still resumes a linked closed session when the chat page %s during the lookup', async (_move, pageMove) => {
    const closedKey = 'chat-9-1785000000'
    const shownKey = 'chat-1-1785000000'
    vi.spyOn(api, 'chatSlotDetail')
      .mockRejectedValueOnce(new ApiError(404, 'not found'))
      .mockResolvedValue({ messages: [], running: false } as never)
    const answer = holdLookup()
    const resume = vi.spyOn(api, 'resumeChatSlot').mockImplementation(async key => ({ ok: true, key }) as never)
    const store = mountWithRoster(`/chat?sid=${shownKey}`, [shownKey, 'chat-2-1785000000'])

    await act(async () => { open(`/chat?sid=${closedKey}`) })
    expect(api.sessionMeta).toHaveBeenCalledWith(closedKey)
    await act(async () => { await pageMove(store, shownKey) })
    expect(store.getState().chat.activeSlot).toBe(shownKey)

    await answer({ key: closedKey, title: 'Old run' })
    expect(resume).toHaveBeenCalledWith(closedKey, 'Old run')
    expect(store.getState().chat.activeSlot).toBe(closedKey)
  })

  it("still resumes a linked closed session when the page's own create opens its chat during the lookup", async () => {
    const closedKey = 'chat-9-1785000000'
    const createdKey = 'chat-5-1785000000'
    vi.spyOn(api, 'chatSlotDetail').mockRejectedValue(new ApiError(404, 'not found'))
    const answer = holdLookup()
    vi.spyOn(api, 'dashboardConfig').mockResolvedValue({} as never)
    let land!: (slot: unknown) => void
    vi.spyOn(api, 'createChatSlot').mockReturnValue(new Promise(resolve => { land = resolve }) as never)
    const resume = vi.spyOn(api, 'resumeChatSlot').mockImplementation(async key => ({ ok: true, key }) as never)
    const store = mountWithRoster('/chat?sid=chat-1-1785000000', ['chat-1-1785000000'])

    await act(async () => { open(`/chat?sid=${closedKey}`) })
    // The chat page's own create for a list it may not open from.
    act(() => {
      store.dispatch(chatActions.dropActiveSlot())
      void store.dispatch(chatActions.createSlot({ mode: '', automatic: true, crewModeDefault: true }))
    })
    await act(async () => { land({ key: createdKey, title: '', messages: 0, running: false }) })
    expect(store.getState().chat.activeSlot).toBe(createdKey)

    await answer({ key: closedKey, title: 'Old run' })
    expect(resume).toHaveBeenCalledWith(closedKey, 'Old run')
    expect(store.getState().chat.activeSlot).toBe(closedKey)
  })

  it.each([['still pending', false], ['already open', true]])('keeps a New chat the person starts during a closed-session lookup, its create %s when the lookup answers', async (_when, landFirst) => {
    const closedKey = 'chat-9-1785000000'
    const createdKey = 'chat-5-1785000000'
    vi.spyOn(api, 'chatSlotDetail').mockRejectedValue(new ApiError(404, 'not found'))
    const answer = holdLookup()
    vi.spyOn(api, 'dashboardConfig').mockResolvedValue({} as never)
    let land!: (slot: unknown) => void
    vi.spyOn(api, 'createChatSlot').mockReturnValue(new Promise(resolve => { land = resolve }) as never)
    const resume = vi.spyOn(api, 'resumeChatSlot').mockImplementation(async key => ({ ok: true, key }) as never)
    const store = mountWithRoster('/chat?sid=chat-1-1785000000', ['chat-1-1785000000'])

    await act(async () => { open(`/chat?sid=${closedKey}`) })
    // What the New chat entry points send.
    act(() => { void store.dispatch(chatActions.createSlot({ mode: '', defaultFolder: true, crewModeDefault: true })) })
    const created = () => act(async () => { land({ key: createdKey, title: '', messages: 0, running: false }) })
    if (landFirst) await created()
    await answer({ key: closedKey, title: 'Old run' })
    if (!landFirst) await created()

    expect(resume).not.toHaveBeenCalled()
    expect(store.getState().chat.activeSlot).toBe(createdKey)
  })

  it("keeps a person's pending New chat when the page's own create starts after it during the lookup", async () => {
    const closedKey = 'chat-9-1785000000'
    vi.spyOn(api, 'chatSlotDetail').mockRejectedValue(new ApiError(404, 'not found'))
    const answer = holdLookup()
    vi.spyOn(api, 'dashboardConfig').mockResolvedValue({} as never)
    vi.spyOn(api, 'createChatSlot').mockReturnValue(new Promise(() => {}) as never)
    const resume = vi.spyOn(api, 'resumeChatSlot')
    const store = mountWithRoster('/chat?sid=chat-1-1785000000', ['chat-1-1785000000'])

    await act(async () => { open(`/chat?sid=${closedKey}`) })
    // The person's New chat, then the page's own create once its wait for it lapsed.
    act(() => {
      void store.dispatch(chatActions.createSlot({ mode: '', defaultFolder: true, crewModeDefault: true }))
      store.dispatch(chatActions.dropActiveSlot())
      void store.dispatch(chatActions.createSlot({ mode: '', automatic: true, crewModeDefault: true }))
    })
    await answer({ key: closedKey, title: 'Old run' })
    expect(resume).not.toHaveBeenCalled()
  })

  it("keeps a person's pending New chat when a later New chat of theirs fails during the lookup", async () => {
    const closedKey = 'chat-9-1785000000'
    vi.spyOn(api, 'chatSlotDetail').mockRejectedValue(new ApiError(404, 'not found'))
    const answer = holdLookup()
    vi.spyOn(api, 'dashboardConfig').mockResolvedValue({} as never)
    let refuse!: (error: unknown) => void
    vi.spyOn(api, 'createChatSlot')
      .mockReturnValueOnce(new Promise(() => {}) as never)
      .mockReturnValueOnce(new Promise((_resolve, reject) => { refuse = reject }) as never)
    const resume = vi.spyOn(api, 'resumeChatSlot')
    const store = mountWithRoster('/chat?sid=chat-1-1785000000', ['chat-1-1785000000'])

    await act(async () => { open(`/chat?sid=${closedKey}`) })
    act(() => {
      void store.dispatch(chatActions.createSlot({ mode: '', defaultFolder: true, crewModeDefault: true }))
      void store.dispatch(chatActions.createSlot({ mode: '', defaultFolder: true, crewModeDefault: true }))
    })
    await vi.waitFor(() => expect(api.createChatSlot).toHaveBeenCalledTimes(2))
    await act(async () => { refuse(new Error('HTTP 500')) })
    expect(store.getState().chat.foregroundCreateId).toBeNull()
    await answer({ key: closedKey, title: 'Old run' })
    expect(resume).not.toHaveBeenCalled()
  })

  it('keeps the session on screen when a later link names it during a closed-session lookup', async () => {
    const closedKey = 'chat-9-1785000000'
    const shownKey = 'chat-1-1785000000'
    vi.spyOn(api, 'chatSlotDetail')
      .mockRejectedValueOnce(new ApiError(404, 'not found'))
      .mockResolvedValue({ messages: [], running: false } as never)
    const answer = holdLookup()
    const resume = vi.spyOn(api, 'resumeChatSlot')
    const store = mountWithRoster(`/chat?sid=${shownKey}`, [shownKey])

    await act(async () => { open(`/chat?sid=${closedKey}`) })
    expect(store.getState().chat.activeSlot).toBe(shownKey)
    await act(async () => { open(`/chat?sid=${shownKey}`) })

    await answer({ key: closedKey, title: 'Old run' })
    expect(resume).not.toHaveBeenCalled()
    expect(store.getState().chat.activeSlot).toBe(shownKey)
  })

  it('keeps the session on screen when another window picks it during a closed-session lookup', async () => {
    const closedKey = 'chat-9-1785000000'
    const shownKey = 'chat-1-1785000000'
    vi.spyOn(api, 'chatSlotDetail')
      .mockRejectedValueOnce(new ApiError(404, 'not found'))
      .mockResolvedValue({ messages: [], running: false } as never)
    const answer = holdLookup()
    const resume = vi.spyOn(api, 'resumeChatSlot')
    const store = mountWithRoster(`/chat?sid=${shownKey}`, [shownKey])

    await act(async () => { open(`/chat?sid=${closedKey}`) })
    expect(store.getState().chat.activeSlot).toBe(shownKey)
    await act(async () => {
      await store.dispatch(chatActions.switchSlot({ key: shownKey, announceOnMissing: true, pick: true }))
    })

    await answer({ key: closedKey, title: 'Old run' })
    expect(resume).not.toHaveBeenCalled()
    expect(store.getState().chat.activeSlot).toBe(shownKey)
  })

  it('shows the chip failure message when a closed-session lookup rejects, without reporting deletion', async () => {
    const meta = vi.spyOn(api, 'sessionMeta').mockRejectedValue(new Error('HTTP 503'))
    const resume = vi.spyOn(api, 'resumeChatSlot')
    const detail = vi.spyOn(api, 'chatSlotDetail').mockRejectedValue(new ApiError(404, 'not found'))
    const store = mountWithRoster('/chat?sid=chat-1-1785000000', ['chat-1-1785000000'])
    const activeBefore = store.getState().chat.activeSlot
    await act(async () => { open('/chat?sid=chat-9-1785000000') })
    expect(await screen.findByText("Couldn't open chat-9-1785000000.")).toBeInTheDocument()
    expect(meta).toHaveBeenCalledWith('chat-9-1785000000')
    expect(store.getState().chat.switchSlotGone).toBeNull()
    expect(store.getState().chat.activeSlot).toBe(activeBefore)
    expect(resume).not.toHaveBeenCalled()
    expect(detail).toHaveBeenCalledTimes(1)
    expect(screen.queryByText(/was deleted/)).toBeNull()
  })

  it('shows the chip deleted notice only when the closed-session lookup confirms absence', async () => {
    vi.spyOn(api, 'sessionMeta').mockResolvedValue(null)
    const resume = vi.spyOn(api, 'resumeChatSlot')
    const detail = vi.spyOn(api, 'chatSlotDetail').mockRejectedValue(new ApiError(404, 'not found'))
    mountWithRoster('/chat?sid=chat-1-1785000000', ['chat-1-1785000000'])
    await act(async () => { open('/chat?sid=chat-9-1785000000') })
    expect(await screen.findByText(/chat-9-1785000000.*was deleted and cannot be opened/)).toBeInTheDocument()
    expect(resume).not.toHaveBeenCalled()
    expect(detail).toHaveBeenCalledTimes(1)
    expect(screen.queryByText("Couldn't open chat-9-1785000000.")).toBeNull()
  })

  it('switches an OPEN session a link names in place, with no closed-session probe', () => {
    const meta = vi.spyOn(api, 'sessionMeta')
    const store = mountWithRoster('/chat?sid=chat-1-1785000000', ['chat-1-1785000000', 'chat-2-1785000000'])
    act(() => { open('/chat?sid=chat-2-1785000000') })
    expect(meta).not.toHaveBeenCalled()
    expect(store.getState().chat.activeSlot).toBe('chat-2-1785000000')
    meta.mockRestore()
  })

  it('leaves Split View and shows the open session named by a link', async () => {
    const keys = ['chat-1-1785000000', 'chat-2-1785000000', 'chat-3-1785000000']
    const base = createTestStore().getState()
    const store = createTestStore({
      dashboard: { ...base.dashboard, slotsLoaded: true, slots: keys.map(key => ({ key, title: key })) as never },
      chat: { ...base.chat, activeSlot: keys[0] },
    })
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    vi.spyOn(api, 'chatSlotDetail').mockResolvedValue({ messages: [], running: false } as never)
    const { result, unmount } = renderHook(() => {
      const activeSlot = useAppSelector(s => s.chat.activeSlot)
      const navigate = useNavigate()
      const [searchParams] = useSearchParams()
      const state = useActiveSlotState({ activeSlot, navigate, searchParams })
      return { ...state, activeSlot, open: useOpenInAppPath() }
    }, {
      wrapper: ({ children }) => (
        <QueryClientProvider client={queryClient}>
          <Provider store={store}>
            <MemoryRouter initialEntries={[`/chat?sid=${keys[0]}`]}>
              <NavigationLeaveGuardProvider>{children}</NavigationLeaveGuardProvider>
            </MemoryRouter>
          </Provider>
        </QueryClientProvider>
      ),
    })
    try {
      act(() => { result.current.setSplitMode(true) })
      expect(result.current.splitMode).toBe(true)
      const leaveSplitSeq = store.getState().chat.leaveSplitSeq ?? 0
      await act(async () => { result.current.open(`/chat?sid=${keys[2]}`) })
      expect(store.getState().chat.leaveSplitSeq).toBe(leaveSplitSeq + 1)
      expect(result.current.splitMode).toBe(false)
      expect(result.current.activeSlot).toBe(keys[2])
    } finally {
      unmount()
      queryClient.clear()
    }
  })

  it('switches to a session the roster does not list yet when the server has it open', async () => {
    // The Crew Companion opens a session it just created before the slots
    // frame lists it: only the server's answer says whether it is open.
    const detail = vi.spyOn(api, 'chatSlotDetail').mockResolvedValue({ messages: [], running: false } as never)
    const meta = vi.spyOn(api, 'sessionMeta')
    const store = mountWithRoster('/chat?sid=chat-1-1785000000', ['chat-1-1785000000'])
    await act(async () => { open('/chat?sid=chat-9-1785000000') })
    expect(detail).toHaveBeenCalledWith('chat-9-1785000000', expect.anything())
    expect(store.getState().chat.activeSlot).toBe('chat-9-1785000000')
    expect(store.getState().chat.switchSlotGone).toBeNull()
    expect(meta).not.toHaveBeenCalled()
  })

  it('does not ask about the session already on screen', () => {
    const guard = mount('/chat?sid=chat-4-1793224442')
    act(() => { open('/chat?sid=chat-4-1793224442') })
    expect(guard).not.toHaveBeenCalled()
  })
})
