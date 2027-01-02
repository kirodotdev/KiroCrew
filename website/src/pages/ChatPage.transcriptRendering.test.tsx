/**
 * The page's transcript row rendering (pages/chat/page/transcriptRendering.tsx),
 * driven directly: which turn items draw nothing, the content-column wrapper every
 * drawn row gets, the tool-group approval routing, and the off-screen measurement
 * farm's rows (same wrappers, measured with the farm flag up only while it builds).
 */
import { afterEach, describe, it, expect, onTestFinished, vi } from 'vitest'
import { act, cleanup, render as renderDom, renderHook, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider, defaultScheduler, notifyManager, useQuery } from '@tanstack/react-query'
import { Children, isValidElement, type ReactElement, type ReactNode } from 'react'

vi.mock('../api/client', () => ({
  api: {
    artifactSessionDocs: vi.fn(async () => ({ docs: [] })),
    kasLoginStatus: vi.fn(),
    chatSlotEnvironment: vi.fn(async () => ({ profile: null })),
    projectGit: vi.fn(),
    workflowEngine: vi.fn(async () => ({ engine: 'crew', backend: '' })),
    kasState: vi.fn(),
    kasChatRuns: vi.fn(),
  },
}))

vi.mock('./chat/shared-crew/queuedAdmissionRow', async importOriginal => {
  const real = await importOriginal<typeof import('./chat/shared-crew/queuedAdmissionRow')>()
  return { ...real, queuedLabelRow: vi.fn(real.queuedLabelRow) }
})

import { api, type KasLoginStatus } from '../api/client'
import { queuedLabelRow } from './chat/shared-crew/queuedAdmissionRow'
import { ApiError } from '../api/apiError'
import { loadChatConfig } from './chat/ChatSettings'
import type { DisplayItem, TurnItem } from './chat/types'
import type { ChatMessage, ChatSlot } from '../types'
import { useTranscriptRendering } from './chat/page/transcriptRendering'
import { UserMessage, AssistantMessage } from './chat'
import { KIRO_SIGN_IN_NOTICE_POLL_MS } from '../components/KiroSignInNotice'
import { __resetGatewayConnectedForTests, setGatewayConnected } from '../utils/errorReport'
import ForkPointMarker from './chat/ForkPointMarker'
import { slotEnvironmentQueryKey } from '../components/sessionEnvironmentHooks'
import { i18nT } from '../i18n/t'
import { kasRow } from '../test/kasFixtures'
import { namedCeiling } from '../test/namedCeiling'

/** The engine probe, then the live state, then the chat's own run list: the reads these waits follow. */
const stateRead = () => namedCeiling('KAS_STATE_READ', 5000)

type Props = Parameters<typeof useTranscriptRendering>[0]

const msg = (role: string, content: string, ts: string, meta?: Record<string, unknown>) =>
  ({ role, content, ts, cls: '', ...(meta ? { meta } : {}) }) as unknown as ChatMessage

function props(over: Partial<Props> = {}): Props {
  const fn = () => vi.fn()
  return {
    embedded: false, mode: '', popout: false, filteredSlots: [], connected: true, activeSlot: 'slot-a',
    voiceRecoverySlot: null, appToolCallIds: new Set(), mcpAppPanel: false, messages: [], messagesRef: { current: [] },
    slotRunning: false, toolDisclosure: {}, setToolDisclosureFor: fn(), activityOpen: false,
    slotHasMore: false, slotOldestIndex: 0, cursorIsForActiveSlot: true, loadingOlder: false, chatConfig: loadChatConfig(),
    activeSlotRemoteBound: false, automationId: undefined, setAutomationOpen: fn(), handleArtifactOpen: vi.fn(async () => undefined),
    handleFileOpen: fn() as never, handleFolderOpen: fn(), handleOpenDiff: fn(), handleSubagentPanelOpen: fn(), sessionTitles: new Map(),
    handleFork: vi.fn(async () => false), highlightTs: null, landedTs: null, jumpMid: null, selectSessionTab: fn(), linkPreviewsOn: false, socialShareOn: false,
    connectionsUiOn: false, planTaskId: '', showRefusedPress: fn(), decideRow: vi.fn(async () => undefined),
    revealAppInPanel: fn(), lastTextIdx: -1, regenerateIdx: -1, regenerating: false, handleRegenerate: fn(), replacingMids: new Set<string>(), continuable: false, continuing: false,
    freshSession: { phase: 'idle' } as never, handleContinue: fn(), handleFreshSession: fn(), interrupted: false, openDefaultModelSetting: fn(),
    openKiroSignIn: fn(), openMemberCapabilities: fn(), openModelPickerFromError: fn(), openTurnLimitSetting: fn(), quoteWholeMessage: fn(),
    setProject: vi.fn(async () => undefined), openProjectPickerFromError: fn(), projectLocked: false,
    handleAsk: undefined, handleQuote: fn(), handleEditResend: fn(), editLast: null, farmPassRef: { current: false }, handleEditConsumed: fn(),
    renderUserContentCb: () => <span />, transcriptHot: false, toggleAct: fn(), handleSpeak: fn(), handleApplyPlan: vi.fn(async () => true),
    renderedDisplayItems: [], rowsShown: true, stableMsgKey: (m: ChatMessage) => String(m.ts), handleLoadEarlier: fn(), isPinned: () => false,
    handleJumpToQuote: fn(), handleTogglePinForMessage: fn(), handleSteerAction: fn(),
    steerActionPending: {}, steerActionRefusals: {}, steerActionRequestFailures: {},
    ...over,
  }
}

function render(over: Partial<Props> = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>
  const p = props(over)
  const { result } = renderHook(() => useTranscriptRendering(p), { wrapper })
  return { result, p }
}

const el = (node: ReactNode) => {
  expect(isValidElement(node)).toBe(true)
  return node as ReactElement<{ className?: string; style?: { maxWidth?: string }; children?: ReactNode; [k: string]: unknown }>
}


describe('renderTurnItem', () => {
  it('draws nothing for a hidden tool completion and for a hidden invisible-only assistant row', () => {
    const { result } = render()
    const done: TurnItem = { kind: 'single', msg: msg('tool', '✅ done', 't1'), idx: 0 }
    expect(result.current.renderTurnItem(done, 0)).toBeNull()
    const invisible: TurnItem = { kind: 'single', msg: msg('assistant', '\u200B', 't2'), idx: 1 }
    expect(result.current.renderTurnItem(invisible, 0)).toBeNull()
  })

  it('wraps a drawn row in the content column, keyed by the turn lead', () => {
    const { result } = render()
    const row = el(result.current.renderTurnItem({ kind: 'single', msg: msg('user', 'hello', 't3'), idx: 2 }, 0))
    expect(row.props.className).toBe('px-4 mx-auto w-full py-1 empty:hidden')
    expect(row.props.style?.maxWidth).toBe('var(--mc-content-width, 900px)')
    expect(row.props['data-content-column']).toBe('')
    expect(row.key).toContain('t3')
  })

  it('draws a permissions-only group as an empty wrapper', () => {
    const { result } = render()
    const group: TurnItem = { kind: 'group', msgs: [msg('permission', 'p', 't4')], startIdx: 3 }
    expect(el(result.current.renderTurnItem(group, 0)).props.children).toBeNull()
  })

  it('decides a group approval through the newest unresolved permission row, and a group with none names no row', async () => {
    const { result, p } = render()
    const pending = { approval_id: 'ap-1', mid: 'm-6' }
    const withId: TurnItem = {
      kind: 'group', startIdx: 4,
      msgs: [msg('tool', '🔧 a', 't5'), msg('permission', 'p', 't6', pending)],
    }
    const group = el(el(result.current.renderTurnItem(withId, 0)).props.children)
    expect(group.props.pendingPermCount).toBe(1)
    expect(group.props.count).toBe(1)
    await (group.props.onApprove as (a: string) => Promise<void>)('approve')
    // Bound to the row the group shows, never a bare id or a bare slot.
    expect(p.decideRow).toHaveBeenCalledTimes(1)
    expect(p.decideRow).toHaveBeenCalledWith(pending, 'approve')

    const noId: TurnItem = { kind: 'group', startIdx: 6, msgs: [msg('tool', '🔧 b', 't7')] }
    await (el(el(result.current.renderTurnItem(noId, 0)).props.children).props.onApprove as (a: string) => Promise<void>)('approve')
    expect(p.decideRow).toHaveBeenLastCalledWith(undefined, 'approve')
  })
})

/** The first element under `node` whose type is `type`, walking `props.children`. */
function findByType(node: ReactNode, type: unknown): ReactElement<Record<string, unknown>> | null {
  if (Array.isArray(node)) {
    for (const child of node) { const hit = findByType(child, type); if (hit) return hit }
    return null
  }
  if (!isValidElement(node)) return null
  const e = node as ReactElement<Record<string, unknown>>
  if (e.type === type) return e
  return findByType(e.props.children as ReactNode, type)
}

describe('editing a message while a Kiro Workflows run it started goes on', () => {
  afterEach(() => {
    vi.mocked(api.workflowEngine).mockReset()
    vi.mocked(api.kasState).mockReset()
  })

  const asked = msg('user', 'run it', '2026-10-16T09:59:00Z', { mid: 'm-ask' })
  const guardOf = (result: ReturnType<typeof render>['result']) =>
    findByType(result.current.renderTurnItem({ kind: 'single', msg: asked, idx: 0 }, 0), UserMessage)?.props.editBlockedReason

  it('stays refused after Kiro Workflows is turned off, until the run ends', async () => {
    // Given: the switch off, and a gateway that still holds a live run of this chat, started from that message
    vi.mocked(api.workflowEngine).mockResolvedValueOnce({ engine: 'crew', backend: 'kas', kas_backend: true, kas_workflows: false, kas_held_runs: true })
    vi.mocked(api.kasState).mockResolvedValueOnce({ runs: [kasRow({ slotKey: 'slot-a' })], approvals: [], revision: 1 })
    // When: the page draws the message
    const { result } = render()
    // Then: its edit is refused with the reason, and only the live state was read
    await waitFor(() => expect(guardOf(result)).toBe(i18nT('pages.chat.userMessage.edit_blocked_workflow')), stateRead())
    expect(api.kasChatRuns).not.toHaveBeenCalled()
  })
})

describe('message row handlers', () => {
  const user = msg('user', 'question', 'r1', { mid: 'm-user' })
  const reply = msg('assistant', 'answer', 'r2', { mid: 'm-reply' })

  function mount() {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>
    const first = props({ lastTextIdx: 1, regenerateIdx: 1, messages: [user, reply], messagesRef: { current: [user, reply] } })
    const hook = renderHook((p: Props) => useTranscriptRendering(p), { wrapper, initialProps: first })
    const rows = () => ({
      user: findByType(hook.result.current.renderMessage(0, user), UserMessage)!,
      reply: findByType(hook.result.current.renderMessage(1, reply), AssistantMessage)!,
    })
    return { hook, first, rows }
  }

  it('keeps every row handler identity when a chunk flush rebuilds the page callbacks', () => {
    const { hook, first, rows } = mount()
    const before = rows()
    // A flush replaces `messages`, which mints new handleEditResend and
    // handleRegenerate; the pin and quote sources may change with it.
    hook.rerender({
      ...first, messages: [user, reply], handleEditResend: vi.fn(), handleRegenerate: vi.fn(),
      quoteWholeMessage: vi.fn(), handleTogglePinForMessage: vi.fn(), handleJumpToQuote: vi.fn(),
    })
    const after = rows()
    for (const key of ['onEditResend', 'onTogglePin', 'onQuoteMessage', 'onJumpToQuote']) {
      expect(after.user.props[key], key).toBeTypeOf('function')
      expect(after.user.props[key], key).toBe(before.user.props[key])
    }
    for (const key of ['onTogglePin', 'onQuoteMessage', 'onRegenerate']) {
      expect(after.reply.props[key], key).toBeTypeOf('function')
      expect(after.reply.props[key], key).toBe(before.reply.props[key])
    }
  })

  it('calls the latest page callback with the row it was made for', () => {
    const { hook, first, rows } = mount()
    const latest = {
      handleEditResend: vi.fn(), handleRegenerate: vi.fn(), quoteWholeMessage: vi.fn(),
      handleTogglePinForMessage: vi.fn(), handleJumpToQuote: vi.fn(),
    }
    hook.rerender({ ...first, ...latest })
    const { user: u, reply: r } = rows()
    ;(u.props.onTogglePin as () => void)()
    ;(r.props.onTogglePin as () => void)()
    ;(u.props.onQuoteMessage as (s: string) => void)('shown')
    ;(r.props.onQuoteMessage as (s: string) => void)('shown reply')
    ;(u.props.onEditResend as (i: number, ts: string, c: string) => void)(0, 'r1', 'edited')
    ;(u.props.onJumpToQuote as (q: unknown) => void)({ ts: 'r0' })
    ;(r.props.onRegenerate as () => void)()
    expect(latest.handleTogglePinForMessage.mock.calls).toEqual([['m-user', 'r1', 'user', 'question'], ['m-reply', 'r2', 'assistant', 'answer']])
    expect(latest.quoteWholeMessage.mock.calls).toEqual([['user', 'shown', 'r1', 'm-user'], ['assistant', 'shown reply', 'r2', 'm-reply']])
    expect(latest.handleEditResend).toHaveBeenCalledWith(0, 'r1', 'edited')
    expect(latest.handleJumpToQuote).toHaveBeenCalledWith({ ts: 'r0' })
    expect(latest.handleRegenerate).toHaveBeenCalledTimes(1)
    expect(first.handleTogglePinForMessage).not.toHaveBeenCalled()
  })

  it('forks with the earlier messages and opens the model picker only on the chat the fork opened', async () => {
    const { hook, first, rows } = mount()
    const handleFork = vi.fn(async () => true)
    const openModelPickerFromError = vi.fn()
    hook.rerender({ ...first, handleFork, openModelPickerFromError })
    const forkWithModel = () => (rows().reply.props.onForkWithModel as (i: number, mid?: string) => Promise<void>)(1, 'm-reply')
    await forkWithModel()
    expect(handleFork).toHaveBeenCalledWith(1, 'm-reply', 'head')
    expect(openModelPickerFromError).toHaveBeenCalledTimes(1)
    // The person opened another chat while the fork ran: the picker would act on that one.
    handleFork.mockResolvedValueOnce(false)
    await forkWithModel()
    expect(handleFork).toHaveBeenCalledTimes(2)
    expect(openModelPickerFromError).toHaveBeenCalledTimes(1)
  })

  it('gives a replaced row object handlers over its new content', () => {
    const { hook, first, rows } = mount()
    const before = rows().user
    const edited = msg('user', 'question, edited', 'r1', { mid: 'm-user' })
    const row = findByType(hook.result.current.renderMessage(0, edited), UserMessage)!
    expect(row.props.onTogglePin).not.toBe(before.props.onTogglePin)
    ;(row.props.onTogglePin as () => void)()
    expect(first.handleTogglePinForMessage).toHaveBeenCalledWith('m-user', 'r1', 'user', 'question, edited')
  })
})

describe('fork into a new folder', () => {
  const reply = msg('assistant', 'answer', 'w1', { mid: 'm-w' })
  const slot = { key: 'slot-a', project: '/work/repo', messages: 1, running: false } as ChatSlot

  afterEach(() => { cleanup(); vi.mocked(api.projectGit).mockReset() })

  async function mountWith(git: Record<string, unknown>) {
    vi.mocked(api.projectGit).mockResolvedValue(git as never)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>
    const handleFork = vi.fn(async () => true)
    const p = props({ filteredSlots: [slot], messages: [reply], messagesRef: { current: [reply] }, handleFork, forkWorktreeSupported: true })
    const hook = renderHook((pp: Props) => useTranscriptRendering(pp), { wrapper, initialProps: p })
    // The probe runs once the chat is known to run here, so this also waits for that read.
    await waitFor(() => expect(client.getQueryData(['project-git', '/work/repo'])).toEqual(git))
    const forkInWorktree = () => findByType(hook.result.current.renderMessage(0, reply), AssistantMessage)!.props.onForkInWorktree
    return { client, forkInWorktree, handleFork, hook }
  }
  const repoRoot = { path: '/work/repo', repo: true, isRepoRoot: true }

  it('is offered for a repository root, names its folder and the one that holds it, passes the folder whose changed files it counts, and forks with the earlier messages into a worktree', async () => {
    const { forkInWorktree, handleFork, hook } = await mountWith(repoRoot)
    await waitFor(() => expect(forkInWorktree()).toBeTypeOf('function'))
    expect(findByType(hook.result.current.renderMessage(0, reply), AssistantMessage)!.props.forkWorktreeName).toBe('repo')
    expect(findByType(hook.result.current.renderMessage(0, reply), AssistantMessage)!.props.forkWorktreeParent).toBe('/work')
    expect(findByType(hook.result.current.renderMessage(0, reply), AssistantMessage)!.props.forkWorktreeProject).toBe('/work/repo')
    await (forkInWorktree() as (i: number, mid?: string) => Promise<boolean>)(0, 'm-w')
    expect(handleFork).toHaveBeenCalledWith(0, 'm-w', 'head', undefined, true)
  })

  it('is offered only once the gateway says its fork route takes worktree', async () => {
    // An older route ignores the field and forks in this chat's folder.
    vi.mocked(api.projectGit).mockResolvedValue(repoRoot as never)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>
    const p = props({ filteredSlots: [slot], messages: [reply], messagesRef: { current: [reply] }, handleFork: vi.fn(async () => true) })
    const hook = renderHook((pp: Props) => useTranscriptRendering(pp), { wrapper, initialProps: p })
    const forkInWorktree = () => findByType(hook.result.current.renderMessage(0, reply), AssistantMessage)!.props.onForkInWorktree
    await waitFor(() => expect(client.getQueryState(slotEnvironmentQueryKey('slot-a'))?.status).toBe('success'))
    expect(forkInWorktree()).toBeUndefined()
    expect(api.projectGit).not.toHaveBeenCalled()
    hook.rerender({ ...p, forkWorktreeSupported: true })
    await waitFor(() => expect(forkInWorktree()).toBeTypeOf('function'))
  })

  it.each([
    ['a folder inside a repository', { path: '/work/repo', repo: true, repoRoot: '/work', isRepoRoot: false }],
    ['a folder outside git', { path: '/work/repo', repo: false }],
  ])('is withdrawn once the project reads as %s', async (_name, git) => {
    const { client, forkInWorktree } = await mountWith(repoRoot)
    await waitFor(() => expect(forkInWorktree()).toBeTypeOf('function'))
    vi.mocked(api.projectGit).mockResolvedValue(git as never)
    await act(async () => { await client.refetchQueries({ queryKey: ['project-git', '/work/repo'] }) })
    await waitFor(() => expect(forkInWorktree()).toBeUndefined())
  })
})

describe('renderFarmItem', () => {
  const items: DisplayItem[] = [
    { kind: 'turn', complete: true, items: [{ kind: 'single', msg: msg('user', 'q', 'f1'), idx: 0 }] },
    { kind: 'group', startIdx: 1, msgs: [msg('permission', 'p', 'f2')] },
    { kind: 'group', startIdx: 2, msgs: [msg('tool', '🔧 c', 'f3')] },
    { kind: 'single', msg: msg('assistant', 'a', 'f4'), idx: 3 },
  ]

  it('mirrors the transcript row wrappers, with default disclosure, and lowers the farm flag after each build', async () => {
    const farmPassRef = { current: false }
    const { result, p } = render({ renderedDisplayItems: items, farmPassRef })
    expect(result.current.renderFarmItem(99)).toBeNull()

    const turn = el(result.current.renderFarmItem(0))
    expect(turn.props.disclosureKey).toBe('farm-0')
    expect(turn.props.disclosure).toBeUndefined()
    expect(turn.props.renderItem).toBe(result.current.renderTurnItem)
    expect(farmPassRef.current).toBe(false)

    const drawn = (i: number) => Children.toArray(el(result.current.renderFarmItem(i)).props.children as ReactNode)
    expect(drawn(1)).toEqual([])

    expect(drawn(2)).toHaveLength(1)
    const group = el(drawn(2)[0])
    expect(group.props.disclosureKey).toBe('farm-ctg-2')
    // The farm replica names no row, so a press on it could only be refused.
    await (group.props.onApprove as (a: string) => Promise<void>)('approve')
    expect(p.decideRow).toHaveBeenCalledWith(undefined, 'approve')
    expect(group.props.activityOpen).toBe(false)

    const single = el(result.current.renderFarmItem(3))
    expect(single.props.className).toBe('px-4 mx-auto w-full py-1 empty:hidden')
    expect(farmPassRef.current).toBe(false)
  })

  it('gives a reply that draws nothing no padding, as its row has when it only holds a sub-agent\'s card', () => {
    const quiet = { kind: 'single', msg: msg('assistant', '\u200b', 't9'), idx: 0 } as DisplayItem
    const { result } = render({ renderedDisplayItems: [quiet] })
    expect(el(result.current.renderFarmItem(0)).props.className).toBe('px-4 mx-auto w-full  empty:hidden')
  })
})

describe('the jump mark on a run of messages that share a ts', () => {
  const first = msg('assistant', 'first twin', 'same', { mid: 'm-1' })
  const second = msg('assistant', 'second twin', 'same', { mid: 'm-2' })
  const third = msg('assistant', 'third twin', 'same', { mid: 'm-3' })
  const markOf = (node: ReactNode): { target: unknown; cls: string } => {
    const scope = el(node)
    // The row comes first; a fork-point marker may follow it as a sibling.
    const children = scope.props.children as ReactNode
    const row = el(Array.isArray(children) ? children[0] : children)
    return { target: row.props['data-jump-target'], cls: String(row.props.className ?? '') }
  }

  it('marks only the message whose mid the jump carried', () => {
    const msgs = [first, second, third]
    const { result } = render({ messages: msgs, messagesRef: { current: msgs }, landedTs: 'same', jumpMid: 'm-2' })
    const marks = msgs.map((m, i) => markOf(result.current.renderMessage(i, m)))
    expect(marks.map(m => m.target)).toEqual([undefined, 'same', undefined])
    expect(marks.map(m => m.cls.includes('animate-msg-landed'))).toEqual([false, true, false])
  })

  it('marks every row of that ts when the jump carried no mid', () => {
    const msgs = [first, second]
    const { result } = render({ messages: msgs, messagesRef: { current: msgs }, highlightTs: 'same', jumpMid: null })
    const marks = msgs.map((m, i) => markOf(result.current.renderMessage(i, m)))
    expect(marks.map(m => m.target)).toEqual(['same', 'same'])
  })
})

describe('the project switch on a project-changed row', () => {
  afterEach(() => {
    cleanup()
    vi.mocked(api.chatSlotEnvironment).mockReset().mockImplementation(async () => ({ profile: null }) as never)
  })
  it('is offered only once the chat is confirmed local: withheld while the placement is unread and on a remote environment', async () => {
    const row = msg('error', 'project_identity_changed: x', 'p1', { code: 'project_identity_changed', member: 'reviewer', project: '/work/p' })
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    let settle: (v: { profile: null }) => void = () => {}
    vi.mocked(api.chatSlotEnvironment).mockImplementationOnce(() => new Promise((r) => { settle = r }) as never)
    const p = props({ messages: [row], messagesRef: { current: [row] } })
    function Row() { return <>{useTranscriptRendering(p).renderMessage(0, row)}</> }
    renderDom(<QueryClientProvider client={client}><Row /></QueryClientProvider>)
    await waitFor(() => expect(api.chatSlotEnvironment).toHaveBeenCalled())
    expect(screen.queryByTestId('error-card-switch-project')).toBeNull()
    await act(async () => { settle({ profile: null }) })
    await waitFor(() => expect(screen.getByTestId('error-card-switch-project')).toBeInTheDocument())
    vi.mocked(api.chatSlotEnvironment).mockResolvedValue({ profile: 'devbox', profiles: [] } as never)
    await client.refetchQueries()
    await waitFor(() => expect(screen.queryByTestId('error-card-switch-project')).toBeNull())
  })
})

describe('a signed-out row on the dashboard and in an embed or popout frame (#34690)', () => {
  const user = msg('user', 'What can you do for me today?', 'k1')
  const signedOut = msg('error', 'Not signed in to Kiro.', 'k2', { mid: 'm-out', kind: 'auth_required', notice: 'kas_signed_out' })
  const signedIn: KasLoginStatus = {
    authenticated: true, provider: 'Google', identity: 'social', transport: 'device',
    expires_at: '2099-01-01T00:00:00Z', expired: false, has_refresh_token: true, refresh_rejected: false, usable: true,
  }
  const readFailed = () => new ApiError(500, 'Could not read the stored sign-in.', '{"error":"Could not read the stored sign-in.","code":"token_store_failed"}')

  afterEach(() => {
    vi.useRealTimers()
    cleanup()
    window.history.replaceState(null, '', '/')
  })

  function renderRow(over: Partial<Props>, path: string) {
    window.history.replaceState(null, '', path)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const rows = [user, signedOut]
    const p = props({ interrupted: true, continuable: true, messages: rows, messagesRef: { current: rows }, ...over })
    function Row() {
      const row = useTranscriptRendering(p).renderMessage(1, signedOut)
      // The row's read as this same render saw it, so a test can wait on a
      // drawn failure before asserting what the row left out.
      const read = useQuery({ queryKey: ['kas-login', 'm-out'], queryFn: api.kasLoginStatus, enabled: false })
      return <><span data-testid="row-read" data-status={read.status} />{row}</>
    }
    renderDom(<QueryClientProvider client={client}><Row /></QueryClientProvider>)
    return client
  }

  it('withdraws Resume and shows the failure once a later sign-in read fails', async () => {
    const status = vi.mocked(api.kasLoginStatus)
    status.mockResolvedValue(signedIn)
    const client = renderRow({ embedded: true }, '/embed/chat/s1')

    await waitFor(() => expect(screen.getByTestId('error-card-continue')).toBeInTheDocument())
    expect(screen.queryByTestId('error-card-sign-in-check-failed')).toBeNull()

    status.mockRejectedValue(readFailed())
    await client.refetchQueries({ queryKey: ['kas-login'] })
    await waitFor(() => expect(screen.getByTestId('error-card-sign-in-check-failed')).toBeInTheDocument())
    expect(screen.queryByTestId('error-card-continue')).toBeNull()
  })

  it('leaves a failed read on the dashboard to the app-level notice, keeping Sign in and withdrawing Resume', async () => {
    const status = vi.mocked(api.kasLoginStatus)
    status.mockRejectedValue(readFailed())
    renderRow({ embedded: false, popout: false }, '/chat/s1')

    await waitFor(() => expect(screen.getByTestId('row-read')).toHaveAttribute('data-status', 'error'))
    expect(screen.getByTestId('error-card-sign-in')).toBeInTheDocument()
    expect(screen.queryByTestId('error-card-continue')).toBeNull()
    expect(screen.queryByTestId('error-card-sign-in-check-failed')).toBeNull()
  })

  it('leaves a failed read in a chat embedded in a dashboard page to the app-level notice', async () => {
    vi.mocked(api.kasLoginStatus).mockRejectedValue(readFailed())
    renderRow({ embedded: true }, '/artifacts/doc-1')

    await waitFor(() => expect(screen.getByTestId('row-read')).toHaveAttribute('data-status', 'error'))
    expect(screen.queryByTestId('error-card-sign-in-check-failed')).toBeNull()
    expect(screen.queryByTestId('error-card-continue')).toBeNull()
  })

  it('leaves a read that failed while the gateway was down to the offline state, then re-reads once it is back', async () => {
    const status = vi.mocked(api.kasLoginStatus)
    status.mockRejectedValue(new TypeError('Failed to fetch'))
    setGatewayConnected(false)
    onTestFinished(() => __resetGatewayConnectedForTests())
    renderRow({ embedded: true }, '/embed/chat/s1')

    await waitFor(() => expect(screen.getByTestId('row-read')).toHaveAttribute('data-status', 'error'))
    expect(screen.queryByTestId('error-card-sign-in-check-failed')).toBeNull()
    expect(screen.queryByTestId('error-card-continue')).toBeNull()

    status.mockResolvedValue(signedIn)
    act(() => setGatewayConnected(true))
    expect(await screen.findByTestId('error-card-continue')).toBeInTheDocument()
    expect(screen.queryByTestId('error-card-sign-in-check-failed')).toBeNull()
  })

  it('shows a caller who is not the owner no failure in a frame, and does not poll the refusal again', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: false })
    notifyManager.setScheduler(queueMicrotask)
    onTestFinished(() => notifyManager.setScheduler(defaultScheduler))
    const status = vi.mocked(api.kasLoginStatus)
    status.mockClear()
    const message = 'Only the dashboard owner can manage Kiro sign-in.'
    status.mockRejectedValue(new ApiError(403, message, JSON.stringify({ error: message, code: 'owner_only' })))
    const client = renderRow({ embedded: true }, '/embed/chat/s1')

    await act(() => vi.advanceTimersByTimeAsync(0))
    expect(client.getQueryState(['kas-login', 'm-out'])?.status).toBe('error')
    expect(screen.queryByTestId('error-card-sign-in-check-failed')).toBeNull()
    expect(screen.queryByTestId('error-card-continue')).toBeNull()

    await act(() => vi.advanceTimersByTimeAsync(KIRO_SIGN_IN_NOTICE_POLL_MS * 2))
    expect(status).toHaveBeenCalledTimes(1)
  })

  it('offers no Resume and reads no sign-in for a row a later request follows', async () => {
    const status = vi.mocked(api.kasLoginStatus)
    status.mockClear()
    status.mockResolvedValue(signedIn)
    const later = [user, signedOut, msg('user', 'And another thing.', 'k3')]
    renderRow({ embedded: true, messages: later, messagesRef: { current: later } }, '/embed/chat/s1')

    // An enabled query calls its fetcher while the mount commits, inside the
    // render's act, so a read that was going to happen already has.
    expect(screen.getByTestId('error-card')).toBeInTheDocument()
    expect(status).not.toHaveBeenCalled()
    expect(screen.queryByTestId('error-card-continue')).toBeNull()
  })

  it('re-reads on its own clock, so a frame signed in from elsewhere gains Resume', async () => {
    // Fake timers go on before the render so the query's interval is a fake
    // one, and no waitFor runs under them. Notifications run on microtasks, so
    // the `act` around each advance flushes the re-render.
    vi.useFakeTimers({ shouldAdvanceTime: false })
    notifyManager.setScheduler(queueMicrotask)
    onTestFinished(() => notifyManager.setScheduler(defaultScheduler))
    const status = vi.mocked(api.kasLoginStatus)
    status.mockResolvedValue({ ...signedIn, authenticated: false, usable: false })
    const client = renderRow({ embedded: true }, '/embed/chat/s1')

    await act(() => vi.advanceTimersByTimeAsync(0))
    expect(client.getQueryState(['kas-login', 'm-out'])?.status).toBe('success')
    expect(screen.queryByTestId('error-card-continue')).toBeNull()

    status.mockResolvedValue(signedIn)
    await act(() => vi.advanceTimersByTimeAsync(KIRO_SIGN_IN_NOTICE_POLL_MS))
    expect(screen.getByTestId('error-card-continue')).toBeInTheDocument()
  })
})

describe('fork-point marker', () => {
  const point = msg('assistant', 'answer', 'r2', { mid: 'm-reply' })
  const other = msg('user', 'later', 'r3', { mid: 'm-later' })
  const parent = { key: 'slot-a', title: 'Parent', messages: 2, running: false }
  const child = {
    key: 'slot-b', title: 'The fork', messages: 1, running: false,
    forked_from: 'dashboard:slot-a', fork_point_mid: 'm-reply', fork_point_ts: 'r2', fork_direction: 'head' as const,
  }

  it('draws under the row the fork was cut after, opening the child through the page', () => {
    const { result, p } = render({ filteredSlots: [parent, child] as never, messages: [point, other], messagesRef: { current: [point, other] } })
    const marker = findByType(result.current.renderMessage(0, point), ForkPointMarker)
    expect(marker).not.toBeNull()
    expect((marker!.props.forks as { key: string }[]).map(f => f.key)).toEqual(['slot-b'])
    expect(marker!.props.onOpen).toBe(p.selectSessionTab)
    expect(findByType(result.current.renderMessage(1, other), ForkPointMarker)).toBeNull()
  })

  it('draws under a compaction notice row the fork was cut at', () => {
    const notice = { ...msg('assistant', 'summary', 'r4', { mid: 'm-notice' }), kind: 'compaction' } as unknown as ChatMessage
    const atNotice = { ...child, fork_point_mid: 'm-notice', fork_point_ts: 'r4' }
    const { result, p } = render({ filteredSlots: [parent, atNotice] as never, messages: [point, notice], messagesRef: { current: [point, notice] } })
    const marker = findByType(result.current.renderMessage(1, notice), ForkPointMarker)
    expect(marker).not.toBeNull()
    expect((marker!.props.forks as { key: string }[]).map(f => f.key)).toEqual(['slot-b'])
    expect(marker!.props.onOpen).toBe(p.selectSessionTab)
  })

  it('draws nothing for a fork made before the point was recorded', () => {
    const legacy = { key: 'slot-b', title: 'Old fork', messages: 1, running: false, forked_from: 'dashboard:slot-a' }
    const { result } = render({ filteredSlots: [parent, legacy] as never, messages: [point], messagesRef: { current: [point] } })
    expect(findByType(result.current.renderMessage(0, point), ForkPointMarker)).toBeNull()
  })

  it('keeps the row renderer when a slot-list frame changes nothing about the forks', () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>
    const first = props({ filteredSlots: [parent, child] as never, messages: [point], messagesRef: { current: [point] } })
    const hook = renderHook((q: Props) => useTranscriptRendering(q), { wrapper, initialProps: first })
    const before = hook.result.current.renderMessage
    hook.rerender({ ...first, filteredSlots: [{ ...parent, running: true }, { ...child, messages: 4 }] as never })
    expect(hook.result.current.renderMessage).toBe(before)
    hook.rerender({ ...first, filteredSlots: [parent, { ...child, title: 'Renamed fork' }] as never })
    expect(hook.result.current.renderMessage).not.toBe(before)
  })
})

describe('Mark as unread on a reply row (#52805)', () => {
  const first = msg('assistant', 'answer', 'r2', { mid: 'm-first' })
  const second = msg('assistant', 'same tick', 'r2', { mid: 'm-second' })

  function mount(over: Partial<Props> = {}) {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>
    const initial = props({ messages: [first, second], messagesRef: { current: [first, second] }, toggleUnreadReply: vi.fn(), ...over })
    const hook = renderHook((p: Props) => useTranscriptRendering(p), { wrapper, initialProps: initial })
    const row = (i: number, m: ChatMessage) => findByType(hook.result.current.renderMessage(i, m), AssistantMessage)!
    return { hook, initial, row }
  }

  it('hands a finished reply a toggle that names that reply, and keeps it across page re-renders', () => {
    const { hook, initial, row } = mount()
    const before = row(1, second).props.onToggleUnread as () => void
    const latest = vi.fn()
    hook.rerender({ ...initial, toggleUnreadReply: latest })
    const after = row(1, second).props.onToggleUnread as () => void
    expect(after).toBe(before)
    after()
    expect(latest.mock.calls).toEqual([['r2', 'm-second']])
    expect(initial.toggleUnreadReply).not.toHaveBeenCalled()
  })

  it('marks the one reply the mark names, by mid when two replies share a tick', () => {
    const { row } = mount({ markedReply: { ts: 'r2', mid: 'm-second' } })
    expect(row(0, first).props.markedUnread).toBe(false)
    expect(row(1, second).props.markedUnread).toBe(true)
  })

  it('marks by ts when the mark carries no mid', () => {
    const { row } = mount({ markedReply: { ts: 'r2' } })
    expect(row(0, first).props.markedUnread).toBe(true)
  })

  it('offers no toggle on a streaming reply, a reply with no ts, a peer-served chat, or a page that passes none', () => {
    const streaming = msg('streaming', 'partial', 'r4')
    expect(mount().row(2, streaming).props.onToggleUnread).toBeUndefined()
    const noTs = { role: 'assistant', content: 'no stored time', cls: '' } as unknown as ChatMessage
    expect(mount().row(2, noTs).props.onToggleUnread).toBeUndefined()
    expect(mount({ activeSlotRemoteBound: true }).row(0, first).props.onToggleUnread).toBeUndefined()
    expect(mount({ toggleUnreadReply: undefined }).row(0, first).props.onToggleUnread).toBeUndefined()
    // The control for the four cases above: the same row is offered it otherwise.
    expect(mount().row(0, first).props.onToggleUnread).toBeTypeOf('function')
  })
})

describe('the queued line on a slot-list push', () => {
  it('keeps its row when a push resends the same admission_queue_ids', () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>
    const messages = [msg('user', 'drained', 't1', { queuedEntryId: 'q-1' })]
    const slot = (ids: string[]) => ({ key: 'slot-a', admission_queued: true, admission_work_id: 'w-1', admission_queue_ids: ids }) as unknown as ChatSlot
    const { rerender } = renderHook((p: Props) => useTranscriptRendering(p), {
      wrapper, initialProps: props({ messages, filteredSlots: [slot(['q-1'])] }),
    })
    vi.mocked(queuedLabelRow).mockClear()
    rerender(props({ messages, filteredSlots: [slot(['q-1'])] }))
    expect(queuedLabelRow).not.toHaveBeenCalled()
    rerender(props({ messages, filteredSlots: [slot(['q-1', 'q-2'])] }))
    expect(queuedLabelRow).toHaveBeenCalledTimes(1)
  })
})
