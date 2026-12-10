/**
 * A canvas surface on the Artifacts page: reading a record per section, the
 * stickers drawn over each section, the section menu's items, and adopting the
 * companion chat as the board's conductor.
 */
import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactElement, ReactNode } from 'react'
import type { SurfaceRecord } from '../api/client/surfaces'
import type { Shape } from '../components/canvas/canvasModel'

const artifactSurfaces = vi.fn()
const createSurface = vi.fn()
const appendSurfaceEntry = vi.fn()
const sendChat = vi.fn()
const chatSlotDetail = vi.fn()
vi.mock('../api/client', () => ({
  api: {
    sendChat: (...a: unknown[]) => sendChat(...a),
    chatSlotDetail: (...a: unknown[]) => chatSlotDetail(...a),
    artifactSurfaces: (...a: unknown[]) => artifactSurfaces(...a),
    createSurface: (...a: unknown[]) => createSurface(...a),
    appendSurfaceEntry: (...a: unknown[]) => appendSurfaceEntry(...a),
  },
}))

const model = await import('../components/canvas/surface/surfaceModel')
const { default: SurfaceOverlay } = await import('../components/canvas/surface/SurfaceOverlay')
const { default: CanvasContextMenu } = await import('../components/canvas/CanvasContextMenu')
const { useCanvasSurface } = await import('../components/canvas/surface/useCanvasSurface')
const { default: SurfaceConductorBar } = await import('../components/canvas/surface/SurfaceConductorBar')
const { useCanvasSurfaceUi } = await import('../components/canvas/surface/useCanvasSurfaceUi')

const section = (id: string, x: number, y: number, w: number, h: number, text = ''): Shape =>
  ({ id, kind: 'section', x, y, w, h, text, color: 'smoke' })

const record = (extra: Partial<SurfaceRecord> = {}): SurfaceRecord => ({
  id: 'srf_0123456789abcdef',
  target: { adapter: 'canvas', artifact: 'board' },
  name: null,
  conductor: null,
  access: { default: 'allow', rules: [] },
  status: [],
  last_seq: 1,
  ...extra,
})

function wrapper({ children }: { children: ReactNode }) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return <QueryClientProvider client={qc}>{children}</QueryClientProvider>
}

afterEach(() => {
  cleanup()
  for (const m of [artifactSurfaces, createSurface, appendSurfaceEntry, sendChat, chatSlotDetail]) m.mockReset()
})

describe('a surface record, per section', () => {
  const r = record({
    status: [{ anchor: { section: 'b' }, state: 'running', label: 'Drafting', conversation: null }],
    access: { default: 'allow', rules: [{ anchor: { section: 'a' }, rule: 'deny' }] },
  })

  it('reads status per section', () => {
    expect(model.statusBySection(r).get('b')?.label).toBe('Drafting')
  })

  it('reads protection from the section rule, else the default', () => {
    expect(model.isProtected(r, 'a')).toBe(true)
    expect(model.isProtected(r, 'b')).toBe(false)
    expect(model.isProtected({ ...r, access: { default: 'deny', rules: [] } }, 'b')).toBe(true)
  })

  it('writes only the rule that differs from the default, keeping the rest', () => {
    expect(model.withProtection(r, 'a', false)).toEqual({ default: 'allow', rules: [] })
    expect(model.withProtection(r, 'b', true).rules).toEqual([
      { anchor: { section: 'a' }, rule: 'deny' },
      { anchor: { section: 'b' }, rule: 'deny' },
    ])
  })

  it('finds the innermost section under a point', () => {
    const shapes = [section('outer', 0, 0, 500, 500), section('inner', 100, 100, 100, 100)]
    expect(model.sectionAt(shapes, { x: 150, y: 150 })?.id).toBe('inner')
    expect(model.sectionAt(shapes, { x: 400, y: 400 })?.id).toBe('outer')
    expect(model.sectionAt(shapes, { x: 900, y: 900 })).toBeNull()
  })

})

describe('the overlay', () => {
  const shapes = [section('a', 0, 0, 300, 200, 'Intro'), section('b', 0, 400, 300, 200), section('c', 0, 800, 300, 200)]
  const view = { place: (s: Shape) => ({ x: s.x, y: s.y, w: s.w, h: s.h }), point: (p: { x: number; y: number }) => p }
  const r = record({
    status: [{ anchor: { section: 'b' }, state: 'running', label: 'Drafting', conversation: null }],
    access: { default: 'allow', rules: [{ anchor: { section: 'a' }, rule: 'deny' }] },
  })

  it('draws a lock and the status over sections', () => {
    render(<SurfaceOverlay record={r} shapes={shapes} view={view} />)
    expect(screen.getAllByTestId('surface-section-row').map(x => x.dataset.sectionId)).toEqual(['a', 'b'])
    expect(screen.getAllByTestId('surface-lock')).toHaveLength(1)
    expect(screen.getByTestId('surface-status').textContent).toContain('Drafting')
  })

  it('shows an unknown state by its own name', () => {
    const odd = record({ status: [{ anchor: { section: 'c' }, state: 'paused', label: null, conversation: null }] })
    render(<SurfaceOverlay record={odd} shapes={shapes} view={view} />)
    expect(screen.getByTestId('surface-status').textContent).toBe('paused')
  })
})

describe('the section menu items', () => {
  it('draws the host items as a last group and closes after one is picked', () => {
    const onSelect = vi.fn()
    const onClose = vi.fn()
    render(
      <CanvasContextMenu x={0} y={0} bounds={{ w: 999, h: 999 }} hasSelection={false} canEdit={false} canPaste={false} anyLocked={false}
        onAction={() => {}} onClose={onClose}
        extra={[{ id: 'one', label: 'Protect from agents', onSelect }, { id: 'two', label: 'Off', disabled: true, onSelect: () => {} }]} />,
    )
    const group = screen.getByTestId('canvas-context-menu-extra')
    fireEvent.click(screen.getByText('Protect from agents'))
    expect(onSelect).toHaveBeenCalledOnce()
    expect(onClose).toHaveBeenCalledOnce()
    expect((group.querySelectorAll('button')[1] as HTMLButtonElement).disabled).toBe(true)
  })
})

const companion = (extra: Partial<{ slotKey: string | null; chatOpen: boolean }> = {}) => ({
  slotKey: 'chat-1', chatOpen: false, create: vi.fn().mockResolvedValue('chat-new'), openChat: vi.fn(), closeChat: vi.fn(), ...extra,
})

describe('the surface flows', () => {
  it('creates the surface adopting the companion chat in one request', async () => {
    artifactSurfaces.mockResolvedValue({ surfaces: [] })
    createSurface.mockResolvedValue({ surface: record({ conductor: { conversation: 'chat-1', agent: 'kirocrew' } }) })
    const { result } = renderHook(() => useCanvasSurface('board', true), { wrapper })
    await waitFor(() => expect(result.current.loading).toBe(false))
    let out: string | null = null
    await act(async () => { out = await result.current.adopt('chat-1') })
    expect(createSurface).toHaveBeenCalledWith('board', { adopt: 'chat-1' })
    expect(out).toBe('chat-1')
    expect(appendSurfaceEntry).not.toHaveBeenCalled()
    expect(result.current.surface?.conductor?.conversation).toBe('chat-1')
  })

  it('adopts through the conductor entry on a surface that exists already', async () => {
    const made = record()
    artifactSurfaces.mockResolvedValue({ surfaces: [made] })
    appendSurfaceEntry.mockResolvedValue({ surface: record({ conductor: { conversation: 'chat-1', agent: 'kirocrew' } }) })
    const { result } = renderHook(() => useCanvasSurface('board', true), { wrapper })
    await waitFor(() => expect(result.current.surface).not.toBeNull())
    await act(async () => { await result.current.adopt('chat-1') })
    expect(appendSurfaceEntry).toHaveBeenCalledWith(made.id, {
      type: 'surface/conductor_set', data: { conversation: 'chat-1', agent: 'kirocrew' }, adopt: true,
    })
    expect(createSurface).not.toHaveBeenCalled()
  })

  it('adopts once for two quick sends', async () => {
    artifactSurfaces.mockResolvedValue({ surfaces: [] })
    createSurface.mockResolvedValue({ surface: record({ conductor: { conversation: 'chat-1', agent: 'kirocrew' } }) })
    const { result } = renderHook(() => useCanvasSurface('board', true), { wrapper })
    await waitFor(() => expect(result.current.loading).toBe(false))
    await act(async () => { await Promise.all([result.current.adopt('chat-1'), result.current.adopt('chat-1')]) })
    expect(createSurface).toHaveBeenCalledOnce()
  })

  it('writes nothing when the companion chat already conducts the board', async () => {
    artifactSurfaces.mockResolvedValue({ surfaces: [record({ conductor: { conversation: 'chat-1', agent: 'kirocrew' } })] })
    const { result } = renderHook(() => useCanvasSurface('board', true), { wrapper })
    await waitFor(() => expect(result.current.surface).not.toBeNull())
    let key: string | null = null
    await act(async () => { key = await result.current.adopt('chat-1') })
    expect(key).toBe('chat-1')
    expect(createSurface).not.toHaveBeenCalled()
    expect(appendSurfaceEntry).not.toHaveBeenCalled()
  })

  it('offers only the conductor in the dock, and nothing without a companion', async () => {
    artifactSurfaces.mockResolvedValue({ surfaces: [] })
    const { result } = renderHook(() => useCanvasSurfaceUi({ slug: 'board', isCurrent: true, shapes: [], companion: companion() }), { wrapper })
    expect(result.current.hostTools.map(t => t.id)).toEqual(['conductor'])
    const bare = renderHook(() => useCanvasSurfaceUi({ slug: 'board', isCurrent: true, shapes: [] }), { wrapper })
    expect(bare.result.current.hostTools).toEqual([])
  })

  it('protects a section with an access entry and reports a refused write', async () => {
    artifactSurfaces.mockResolvedValue({ surfaces: [record()] })
    appendSurfaceEntry.mockRejectedValue(new Error('refused'))
    const { result } = renderHook(() => useCanvasSurface('board', true), { wrapper })
    await waitFor(() => expect(result.current.surface).not.toBeNull())
    await act(async () => { await result.current.setProtected('a', true) })
    expect(appendSurfaceEntry.mock.calls[0][1]).toEqual({
      type: 'access/set',
      data: { default: 'allow', rules: [{ anchor: { section: 'a' }, rule: 'deny' }] },
    })
    expect(result.current.error).toBe('refused')
  })

  it('reads nothing for a past version', () => {
    renderHook(() => useCanvasSurface('board', false), { wrapper })
    expect(artifactSurfaces).not.toHaveBeenCalled()
  })
})

describe('the conductor bar', () => {
  it('creates the conductor on the first message, sends to it and shows its reply', async () => {
    sendChat.mockResolvedValue({ ok: true })
    chatSlotDetail.mockResolvedValue({ running: false, messages: [{ role: 'user', content: 'hi', cls: '' }, { role: 'assistant', content: 'On it', cls: '' }] })
    const ensure = vi.fn().mockResolvedValue('cond-1')
    render(wrapper({ children: <SurfaceConductorBar conversation={null} ensure={ensure} onOpenFull={() => {}} onClose={() => {}} /> }))
    fireEvent.change(screen.getByTestId('surface-conductor-input'), { target: { value: 'Plan Q1' } })
    await act(async () => { fireEvent.click(screen.getByTestId('surface-conductor-send')) })
    expect(ensure).toHaveBeenCalledOnce()
    expect(sendChat.mock.calls[0].slice(0, 2)).toEqual(['Plan Q1', 'cond-1'])
  })

  it('shows only a status, not the reply, while the conductor works', async () => {
    chatSlotDetail.mockResolvedValue({ running: true, messages: [{ role: 'assistant', content: 'Drafted the intro', cls: '' }] })
    render(wrapper({ children: <SurfaceConductorBar conversation="cond-1" ensure={vi.fn()} onOpenFull={() => {}} onClose={() => {}} /> }))
    await waitFor(() => expect(screen.getByTestId('surface-conductor-status').textContent).toContain('Working'))
    expect(screen.queryByText('Drafted the intro')).toBeNull()
  })

  it('offers to open the conversation when a tool waits for permission', async () => {
    chatSlotDetail.mockResolvedValue({ running: true, messages: [{ role: 'permission', content: 'Run shell?', cls: JSON.stringify({ request_id: 'r1' }) }] })
    const onOpenFull = vi.fn()
    render(wrapper({ children: <SurfaceConductorBar conversation="cond-1" ensure={vi.fn()} onOpenFull={onOpenFull} onClose={() => {}} /> }))
    const status = await screen.findByRole('button', { name: /Needs your OK/ })
    fireEvent.click(status)
    expect(onOpenFull).toHaveBeenCalledWith('cond-1')
  })
})

describe('a waiting permission', () => {
  it('is a permission row nothing has answered yet', async () => {
    const { waitingPermission } = await import('../components/canvas/surface/SurfaceConductorBar')
    const row = (cls: object, meta?: object) => ({ role: 'permission', content: '', cls: JSON.stringify(cls), ...(meta ? { meta } : {}) }) as never
    expect(waitingPermission([row({ request_id: 'r1' })])).toBe(true)
    expect(waitingPermission([row({ request_id: 'r1', resolved: 'approved' })])).toBe(false)
    expect(waitingPermission([row({ request_id: 'r1' }, { resolved: 'rejected' })])).toBe(false)
    expect(waitingPermission([{ role: 'assistant', content: 'hi', cls: '' } as never])).toBe(false)
  })
})

describe('the board chat, as a bar or the companion column', () => {
  type Props = { onOpenFull?: (key: string) => void; ensure?: () => Promise<string | null> }
  const propsOf = (node: ReactNode) => (node as ReactElement<Props>).props

  it('opens the companion column from the bar, and hides the bar while it is open', async () => {
    artifactSurfaces.mockResolvedValue({ surfaces: [record({ conductor: { conversation: 'chat-1', agent: 'kirocrew' } })] })
    const c = companion()
    const { result, rerender } = renderHook(
      ({ chatOpen }) => useCanvasSurfaceUi({ slug: 'board', isCurrent: true, shapes: [], companion: { ...c, chatOpen } }),
      { wrapper, initialProps: { chatOpen: false } },
    )
    await waitFor(() => expect(result.current.overlay).toBeDefined())
    act(() => { result.current.hostTools.find(x => x.id === 'conductor')!.onToggle!() })
    expect(result.current.aboveDock).not.toBeNull()
    act(() => { propsOf(result.current.aboveDock).onOpenFull!('chat-1') })
    expect(c.openChat).toHaveBeenCalledOnce()
    rerender({ chatOpen: true })
    expect(result.current.aboveDock).toBeNull()
    rerender({ chatOpen: false })
    expect(result.current.aboveDock).not.toBeNull()
  })

  it('lights the ghost while the chat column is open, and closes the column when turned off', async () => {
    artifactSurfaces.mockResolvedValue({ surfaces: [record({ conductor: { conversation: 'chat-1', agent: 'kirocrew' } })] })
    const c = companion({ chatOpen: true })
    const { result } = renderHook(() => useCanvasSurfaceUi({ slug: 'board', isCurrent: true, shapes: [], companion: c }), { wrapper })
    await waitFor(() => expect(result.current.overlay).toBeDefined())
    const ghost = result.current.hostTools.find(x => x.id === 'conductor')!
    expect(ghost.active).toBe(true)
    act(() => { ghost.onToggle!() })
    expect(c.closeChat).toHaveBeenCalledOnce()
    expect(result.current.aboveDock).toBeNull()
  })

  it('creates the companion chat on the first message when there is none, then adopts it', async () => {
    artifactSurfaces.mockResolvedValue({ surfaces: [] })
    createSurface.mockResolvedValue({ surface: record({ conductor: { conversation: 'chat-new', agent: 'kirocrew' } }) })
    const c = companion({ slotKey: null })
    const { result } = renderHook(() => useCanvasSurfaceUi({ slug: 'board', isCurrent: true, shapes: [], companion: c }), { wrapper })
    await waitFor(() => expect(artifactSurfaces).toHaveBeenCalled())
    act(() => { result.current.hostTools.find(x => x.id === 'conductor')!.onToggle!() })
    let key: string | null = null
    await act(async () => { key = await propsOf(result.current.aboveDock).ensure!() })
    expect(c.create).toHaveBeenCalledOnce()
    expect(createSurface).toHaveBeenCalledWith('board', { adopt: 'chat-new' })
    expect(key).toBe('chat-new')
  })

  it('adopts the companion chat when it is opened on the live board', async () => {
    artifactSurfaces.mockResolvedValue({ surfaces: [] })
    createSurface.mockResolvedValue({ surface: record({ conductor: { conversation: 'chat-1', agent: 'kirocrew' } }) })
    renderHook(() => useCanvasSurfaceUi({ slug: 'board', isCurrent: true, shapes: [], companion: companion({ chatOpen: true }) }), { wrapper })
    await waitFor(() => expect(createSurface).toHaveBeenCalledWith('board', { adopt: 'chat-1' }))
  })

  it('never adopts on a past version', async () => {
    renderHook(() => useCanvasSurfaceUi({ slug: 'board', isCurrent: false, shapes: [], companion: companion({ chatOpen: true }) }), { wrapper })
    await act(async () => {})
    expect(createSurface).not.toHaveBeenCalled()
  })
})
