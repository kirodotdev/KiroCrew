/**
 * The shell's Run-in-terminal receiver (shell/runInTerminalShellBridge.tsx).
 *
 * Pins the behavior #10708 adds: a request with no scope (a code block outside
 * every chat, on any route) opens ONE dock terminal in the selected session's
 * project, the shell stands down while a host that answers unscoped requests
 * itself (the chat page) is mounted, it never answers another host's scope,
 * and a failed run shows a dismiss-only notice.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, renderHook, act, screen, within, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useRef, type ReactNode } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

const term = vi.hoisted(() => ({ unsub: vi.fn(), atLimit: false }))
const cfg = vi.hoisted(() => ({ fail: false }))
vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return {
    ...actual,
    api: { ...actual.api, kirocrewConfig: () => (cfg.fail ? Promise.reject(new Error('down')) : Promise.resolve({})) },
  }
})
vi.mock('../utils/terminalRegistry', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../utils/terminalRegistry')>()),
  // `atLimit` stands in for the gateway refusing the shell at its ceiling.
  onTerminalReady: (_id: string, _ready: () => void, failed?: () => void) => {
    if (term.atLimit) failed?.()
    return term.unsub
  },
  isTerminalAtLimit: () => term.atLimit,
}))

import { RunInTerminalShellNotice, useRunInTerminalShellBridge } from '../shell/runInTerminalShellBridge'

function RunInTerminalShellBridge({ cwd, hasDock = true }: { cwd: string | undefined; hasDock?: boolean }) {
  const { error, dismiss } = useRunInTerminalShellBridge(() => cwd, hasDock)
  return <RunInTerminalShellNotice error={error} onDismiss={dismiss} />
}
import { useRunInTerminalBridge, useRunInTerminalRefs } from '../hooks/useRunInTerminalBridge'
import { __resetBottomTerminal, addTab, closeBottomTerminal, useBottomTerminal } from '../hooks/useBottomTerminal'
import { takeSkipFocusOnShow } from '../utils/terminalQuietShow'

/** Make `isTouchDevice()` answer `touch` for the rest of the test. */
function stubPointer(touch: boolean) {
  vi.stubGlobal('matchMedia', (query: string) => ({
    matches: touch && (query === '(pointer: coarse)' || query === '(hover: none)'),
    media: query, addEventListener() {}, removeEventListener() {},
  }))
}

function client() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  // A settled config read with reuse off: the run path, not the copy path.
  qc.setQueryData(['kirocrewConfig'], {})
  return qc
}

const run = (detail: Record<string, unknown>) => act(() => {
  window.dispatchEvent(new CustomEvent('mc:run-in-terminal', { detail }))
})

/** A stand-in for the chat page: a host that answers unscoped requests. */
function UnscopedHost({ qc }: { qc: QueryClient }) {
  const cwdRef = useRef<string | undefined>('/chat-project')
  useRunInTerminalBridge({ queryClient: qc, showActionError: () => {}, cwdRef, acceptUnscoped: true, ...useRunInTerminalRefs() })
  return null
}

describe('RunInTerminalShellBridge', () => {
  let qc: QueryClient
  let results: Array<{ reqId: string; ok: boolean }>
  const onResult = (e: Event) => { results.push((e as CustomEvent).detail) }
  const wrap = (node: ReactNode) => <QueryClientProvider client={qc}>{node}</QueryClientProvider>

  beforeEach(() => {
    __resetBottomTerminal()
    qc = client()
    results = []
    cfg.fail = false
    term.atLimit = false
    window.addEventListener('mc:run-in-terminal-result', onResult)
  })
  afterEach(() => {
    vi.unstubAllGlobals()
    window.removeEventListener('mc:run-in-terminal-result', onResult)
    act(() => { __resetBottomTerminal() })
  })

  it('opens one dock terminal in the selected project for an unscoped request', () => {
    const dock = renderHook(() => useBottomTerminal())
    render(wrap(<RunInTerminalShellBridge cwd="/proj" />))
    run({ code: 'npm test', reqId: 'r1' })
    expect(dock.result.current.tabs).toEqual([expect.objectContaining({ cwd: '/proj' })])
  })

  it('opens a new terminal without focus on a touch device, so the keyboard stays down', () => {
    stubPointer(true)
    const dock = renderHook(() => useBottomTerminal())
    render(wrap(<RunInTerminalShellBridge cwd="/proj" />))
    run({ code: 'npm test', reqId: 'r1' })
    const [tab] = dock.result.current.tabs
    expect(takeSkipFocusOnShow(tab.id)).toBe(true)
  })

  it('opens a new terminal with its usual focus on a device with a pointer', () => {
    stubPointer(false)
    const dock = renderHook(() => useBottomTerminal())
    render(wrap(<RunInTerminalShellBridge cwd="/proj" />))
    run({ code: 'npm test', reqId: 'r1' })
    const [tab] = dock.result.current.tabs
    expect(takeSkipFocusOnShow(tab.id)).toBe(false)
  })

  it('reuses a hidden terminal without focus on a touch device, and leaves an already shown one alone', () => {
    stubPointer(true)
    qc.setQueryData(['kirocrewConfig'], { dashboard: { terminal: { reuse_current: true } } })
    render(wrap(<RunInTerminalShellBridge cwd="/proj" />))
    let id = ''
    act(() => { id = addTab('/proj'); closeBottomTerminal() })
    run({ code: 'aws s3 ls', reqId: 'r1' })
    expect(takeSkipFocusOnShow(id)).toBe(true)
    // Shown already: no show follows, so nothing may linger to swallow a later one.
    run({ code: 'aws s3 ls', reqId: 'r2' })
    expect(takeSkipFocusOnShow(id)).toBe(false)
  })

  it('opens in the project selected when the request arrives, with no re-render after the switch', () => {
    const dock = renderHook(() => useBottomTerminal())
    let project: string | undefined = '/first'
    function Bridge() {
      const { error, dismiss } = useRunInTerminalShellBridge(() => project, true)
      return <RunInTerminalShellNotice error={error} onDismiss={dismiss} />
    }
    render(wrap(<Bridge />))
    project = '/second'
    run({ code: 'ls', reqId: 'r1' })
    expect(dock.result.current.tabs).toEqual([expect.objectContaining({ cwd: '/second' })])
  })

  it('starts in the server default when no project is selected', () => {
    const dock = renderHook(() => useBottomTerminal())
    render(wrap(<RunInTerminalShellBridge cwd={undefined} />))
    run({ code: 'ls', reqId: 'r1' })
    expect(dock.result.current.tabs).toHaveLength(1)
    expect(dock.result.current.tabs[0].cwd).toBeUndefined()
  })

  it('ignores a request scoped to another host and an empty command', () => {
    const dock = renderHook(() => useBottomTerminal())
    render(wrap(<RunInTerminalShellBridge cwd="/proj" />))
    run({ code: 'ls', reqId: 'r1', scope: 'some-chat' })
    run({ code: '', reqId: 'r2' })
    run({ reqId: 'r3' })
    expect(dock.result.current.tabs).toHaveLength(0)
    expect(results).toEqual([])
  })

  it('answers nothing in a window with no dock (popout, embed)', () => {
    const dock = renderHook(() => useBottomTerminal())
    render(wrap(<RunInTerminalShellBridge cwd="/proj" hasDock={false} />))
    run({ code: 'ls', reqId: 'r1' })
    expect(dock.result.current.tabs).toHaveLength(0)
    expect(results).toEqual([])
  })

  it('stands down while the chat page answers unscoped requests, and resumes when it unmounts', () => {
    const dock = renderHook(() => useBottomTerminal())
    render(wrap(<RunInTerminalShellBridge cwd="/proj" />))
    const chat = render(wrap(<UnscopedHost qc={qc} />))
    run({ code: 'ls', reqId: 'r1' })
    // Exactly one terminal for one click, and it is the chat page's.
    expect(dock.result.current.tabs).toEqual([expect.objectContaining({ cwd: '/chat-project' })])
    chat.unmount()
    run({ code: 'ls', reqId: 'r2' })
    expect(dock.result.current.tabs).toHaveLength(2)
    expect(dock.result.current.tabs[1].cwd).toBe('/proj')
  })

  it('answers ok:false and shows a dismiss-only notice when the gateway is at its terminal limit', async () => {
    const user = userEvent.setup()
    term.atLimit = true
    render(wrap(<RunInTerminalShellBridge cwd="/proj" />))
    expect(screen.queryByTestId('run-in-terminal-error')).not.toBeInTheDocument()
    run({ code: 'ls', reqId: 'r1' })
    expect(results).toEqual([{ reqId: 'r1', ok: false }])
    const notice = screen.getByTestId('run-in-terminal-error')
    expect(notice).toHaveTextContent("Couldn't run in terminal")
    expect(within(notice).queryByRole('button', { name: /ask.*agent/i })).not.toBeInTheDocument()
    await user.click(within(notice).getByRole('button', { name: /dismiss/i }))
    expect(screen.queryByTestId('run-in-terminal-error')).not.toBeInTheDocument()
  })

  it('clears the failure notice once a later run succeeds, and keeps it on another failure', () => {
    term.atLimit = true
    render(wrap(<RunInTerminalShellBridge cwd="/proj" />))
    run({ code: 'ls', reqId: 'r1' })
    expect(screen.getByTestId('run-in-terminal-error')).toBeInTheDocument()
    act(() => { window.dispatchEvent(new CustomEvent('mc:run-in-terminal-result', { detail: { reqId: 'x', ok: false } })) })
    expect(screen.getByTestId('run-in-terminal-error')).toBeInTheDocument()
    act(() => { window.dispatchEvent(new CustomEvent('mc:run-in-terminal-result', { detail: { reqId: 'r2', ok: true } })) })
    expect(screen.queryByTestId('run-in-terminal-error')).not.toBeInTheDocument()
  })

  it('names the config-read failure as beside the run, and never the reason it was not sent', async () => {
    cfg.fail = true
    term.atLimit = true
    const onRunError = vi.fn(), failing = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    renderHook(() => {
      const refs = useRunInTerminalRefs(), cwdRef = useRef<string | undefined>('/proj')
      useRunInTerminalBridge({ queryClient: failing, showActionError: () => {}, onRunError, cwdRef, acceptUnscoped: true, ...refs })
      return refs
    }, { wrapper: ({ children }) => <QueryClientProvider client={failing}>{children}</QueryClientProvider> })
    await waitFor(() => expect(failing.getQueryState(['kirocrewConfig'])?.status).toBe('error'))
    run({ code: 'npm test', reqId: 'r1' })
    expect(onRunError.mock.calls).toEqual([
      ['r1', expect.stringContaining('terminal settings'), true],
      ['r1', expect.any(String), undefined],
    ])
  })

  it.each([
    [false, true, 'the working directory of the chat it comes from'],
    [true, false, 'the chat it comes from runs on a Session Environment'],
    [true, undefined, 'where the chat it comes from runs'],
  ])('does not say "this chat" for a host outside it (ready %s, here %s)', (ready, here, told) => {
    const onRunError = vi.fn()
    renderHook(() => useRunInTerminalBridge({
      queryClient: qc, showActionError: () => {}, onRunError, elsewhere: true, acceptUnscoped: true, cwdRef: { current: '/proj' },
      readyRef: { current: ready }, runsHereRef: { current: here }, ...useRunInTerminalRefs(),
    }), { wrapper: ({ children }) => wrap(children) })
    run({ code: 'npm test', reqId: 'r1' })
    expect(onRunError).toHaveBeenCalledExactlyOnceWith('r1', expect.stringContaining(told), undefined)
    expect(onRunError.mock.calls[0][1]).not.toMatch(/this chat/i)
  })

  it('keeps the config-read failure notice when that same run succeeds', async () => {
    // A failed reuse-setting read: the run still goes to a fresh tab.
    cfg.fail = true
    qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const dock = renderHook(() => useBottomTerminal())
    render(wrap(<RunInTerminalShellBridge cwd="/proj" />))
    await waitFor(() => expect(qc.getQueryState(['kirocrewConfig'])?.status).toBe('error'))
    run({ code: 'ls', reqId: 'r1' })
    expect(dock.result.current.tabs).toHaveLength(1)
    expect(screen.getByTestId('run-in-terminal-error')).toBeInTheDocument()
    act(() => { window.dispatchEvent(new CustomEvent('mc:run-in-terminal-result', { detail: { reqId: 'r1', ok: true } })) })
    expect(screen.getByTestId('run-in-terminal-error')).toBeInTheDocument()
  })
})
