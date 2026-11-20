/**
 * A canvas surface on the Artifacts page: reading a record per section, the
 * stickers drawn over each section, the section menu's items, and the two-write
 * flows that start a thread or the conductor.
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
const createSurfaceSlot = vi.fn()
const sendChat = vi.fn()
const chatSlotDetail = vi.fn()
vi.mock('../api/client', () => ({
  api: {
    sendChat: (...a: unknown[]) => sendChat(...a),
    chatSlotDetail: (...a: unknown[]) => chatSlotDetail(...a),
    artifactSurfaces: (...a: unknown[]) => artifactSurfaces(...a),
    createSurface: (...a: unknown[]) => createSurface(...a),
    appendSurfaceEntry: (...a: unknown[]) => appendSurfaceEntry(...a),
    createSurfaceSlot: (...a: unknown[]) => createSurfaceSlot(...a),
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
  threads: [],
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
  for (const m of [artifactSurfaces, createSurface, appendSurfaceEntry, createSurfaceSlot, sendChat, chatSlotDetail]) m.mockReset()
})

describe('a surface record, per section', () => {
  const r = record({
    threads: [
      { id: 't1', conversation: 'c1', agent: null, anchor: { section: 'a' }, lost: false, last_text: null, closed: false },
      { id: 't2', conversation: 'c2', agent: null, anchor: { section: 'a' }, lost: false, last_text: null, closed: true },
      { id: 't3', conversation: 'c3', agent: null, anchor: { block: 'x' }, lost: false, last_text: null, closed: false },
    ],
    status: [{ anchor: { section: 'b' }, state: 'running', label: 'Drafting', conversation: null }],
    access: { default: 'allow', rules: [{ anchor: { section: 'a' }, rule: 'deny' }] },
  })

  it('pins only open threads started on a point', () => {
    const pinned = record({
      threads: [
        { id: 'p1', conversation: 'c1', agent: null, anchor: { x: 10, y: 20, section: 'a' }, lost: false, last_text: null, closed: false },
        { id: 'p2', conversation: 'c2', agent: null, anchor: { x: 5, y: 5 }, lost: false, last_text: null, closed: true },
        { id: 'p3', conversation: 'c3', agent: null, anchor: { section: 'a' }, lost: false, last_text: null, closed: false },
      ],
    })
    expect(model.threadPins(pinned).map(p => [p.thread.id, p.at])).toEqual([['p1', { x: 10, y: 20 }]])
  })

  it('anchors a click to its point and the section it landed in', () => {
    expect(model.pointAnchor({ x: 10.4, y: 19.6 }, section('a', 0, 0, 50, 50))).toEqual({ x: 10, y: 20, section: 'a' })
    expect(model.pointAnchor({ x: 1, y: 2 }, null)).toEqual({ x: 1, y: 2 })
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

  it('mints a thread id the surface has not used', () => {
    const rolls = [0, 0, 0.5]
    const id = model.newThreadId(record({ threads: [{ ...r.threads[0], id: 't-000000' }] }), () => rolls.shift() ?? 0.9)
    expect(id).not.toBe('t-000000')
    expect(id).toMatch(/^t-[0-9a-z]{6}$/)
  })
})

describe('the overlay', () => {
  const shapes = [section('a', 0, 0, 300, 200, 'Intro'), section('b', 0, 400, 300, 200), section('c', 0, 800, 300, 200)]
  const view = { place: (s: Shape) => ({ x: s.x, y: s.y, w: s.w, h: s.h }), point: (p: { x: number; y: number }) => p }
  const r = record({
    threads: [
      { id: 't1', conversation: 'older', agent: null, anchor: { x: 40, y: 50, section: 'a' }, lost: false, last_text: null, closed: false },
      { id: 't2', conversation: 'newer', agent: null, anchor: { x: 400, y: 60 }, lost: false, last_text: null, closed: false },
    ],
    status: [{ anchor: { section: 'b' }, state: 'running', label: 'Drafting', conversation: null }],
    access: { default: 'allow', rules: [{ anchor: { section: 'a' }, rule: 'deny' }] },
  })

  it('draws a lock and the status over sections, and a pin per thread', () => {
    render(<SurfaceOverlay record={r} shapes={shapes} view={view} onOpenThread={() => {}} />)
    expect(screen.getAllByTestId('surface-section-row').map(x => x.dataset.sectionId)).toEqual(['a', 'b'])
    expect(screen.getAllByTestId('surface-lock')).toHaveLength(1)
    expect(screen.getByTestId('surface-status').textContent).toContain('Drafting')
    const pins = screen.getAllByTestId('surface-thread-pin')
    expect(pins.map(p => p.dataset.threadId)).toEqual(['t1', 't2'])
    expect((pins[1] as HTMLElement).style.left).toBe('400px')
  })

  it('opens a thread from its pin', () => {
    const onOpen = vi.fn()
    render(<SurfaceOverlay record={r} shapes={shapes} view={view} onOpenThread={onOpen} />)
    fireEvent.click(screen.getAllByTestId('surface-thread-pin')[1])
    expect(onOpen).toHaveBeenCalledWith('t2', 'newer')
  })

  it('shows an unknown state by its own name', () => {
    const odd = record({ status: [{ anchor: { section: 'c' }, state: 'paused', label: null, conversation: null }] })
    render(<SurfaceOverlay record={odd} shapes={shapes} view={view} onOpenThread={() => {}} />)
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
        extra={[{ id: 'one', label: 'Start thread here', onSelect }, { id: 'two', label: 'Off', disabled: true, onSelect: () => {} }]} />,
    )
    const group = screen.getByTestId('canvas-context-menu-extra')
    fireEvent.click(screen.getByText('Start thread here'))
    expect(onSelect).toHaveBeenCalledOnce()
    expect(onClose).toHaveBeenCalledOnce()
    expect((group.querySelectorAll('button')[1] as HTMLButtonElement).disabled).toBe(true)
  })
})

describe('the surface flows', () => {
  it('creates the surface with the first thread, then the tagged conversation and the entry naming it', async () => {
    artifactSurfaces.mockResolvedValue({ surfaces: [] })
    const made = record()
    createSurface.mockResolvedValue({ surface: made })
    createSurfaceSlot.mockResolvedValue({ key: 'slot-9' })
    appendSurfaceEntry.mockImplementation(async (_id: string, entry: { data: { thread: string } }) => ({
      surface: record({ threads: [{ id: entry.data.thread, conversation: 'slot-9', agent: null, anchor: { x: 1, y: 2 }, lost: false, last_text: null, closed: false }] }),
    }))
    const { result } = renderHook(() => useCanvasSurface('board', true), { wrapper })
    await waitFor(() => expect(result.current.loading).toBe(false))
    let out: { thread: string; conversation: string } | null = null
    await act(async () => { out = await result.current.startThread({ x: 1, y: 2 }, 'Thread') })
    expect(createSurface).toHaveBeenCalledWith('board')
    expect(out!.conversation).toBe('slot-9')
    expect(createSurfaceSlot).toHaveBeenCalledWith({ id: made.id, thread: out!.thread }, 'Thread')
    expect(appendSurfaceEntry).toHaveBeenCalledWith(made.id, {
      type: 'thread/opened',
      data: { thread: out!.thread, anchor: { x: 1, y: 2 }, conversation: 'slot-9' },
    })
    expect(result.current.surface?.threads).toHaveLength(1)
  })

  it('reuses the conductor the surface names instead of making another', async () => {
    artifactSurfaces.mockResolvedValue({ surfaces: [record({ conductor: { conversation: 'cond-1', agent: 'kirocrew' } })] })
    const { result } = renderHook(() => useCanvasSurface('board', true), { wrapper })
    await waitFor(() => expect(result.current.surface).not.toBeNull())
    let key: string | null = null
    await act(async () => { key = await result.current.conductor('Conductor') })
    expect(key).toBe('cond-1')
    expect(createSurfaceSlot).not.toHaveBeenCalled()
    expect(createSurface).not.toHaveBeenCalled()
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

describe('the conductor, as a bar or a sidebar', () => {
  type Props = { onOpenFull?: (key: string) => void; onClose?: () => void }
  const propsOf = (node: ReactNode) => (node as ReactElement<Props>).props

  it('hides the bar while expanded, and collapses back to it from the sidebar X', async () => {
    artifactSurfaces.mockResolvedValue({ surfaces: [record({ conductor: { conversation: 'cond-1', agent: 'kirocrew' } })] })
    const { result } = renderHook(() => useCanvasSurfaceUi({ slug: 'board', isCurrent: true, shapes: [] }), { wrapper })
    await waitFor(() => expect(result.current.overlay).toBeDefined())
    const ghost = () => result.current.hostTools.find(x => x.id === 'conductor')!
    act(() => { ghost().onToggle!() })
    expect(result.current.aboveDock).not.toBeNull()
    expect(result.current.panel).toBeNull()

    act(() => { propsOf(result.current.aboveDock).onOpenFull!('cond-1') })
    expect(result.current.aboveDock).toBeNull()
    expect(result.current.panel).not.toBeNull()
    expect(ghost().active).toBe(true)

    act(() => { propsOf(result.current.panel).onClose!() })
    expect(result.current.panel).toBeNull()
    expect(result.current.aboveDock).not.toBeNull()
  })

  it('closes the sidebar too when the ghost is turned off', async () => {
    artifactSurfaces.mockResolvedValue({ surfaces: [record({ conductor: { conversation: 'cond-1', agent: 'kirocrew' } })] })
    const { result } = renderHook(() => useCanvasSurfaceUi({ slug: 'board', isCurrent: true, shapes: [] }), { wrapper })
    await waitFor(() => expect(result.current.overlay).toBeDefined())
    const ghost = () => result.current.hostTools.find(x => x.id === 'conductor')!
    act(() => { ghost().onToggle!() })
    act(() => { propsOf(result.current.aboveDock).onOpenFull!('cond-1') })
    act(() => { ghost().onToggle!() })
    expect(result.current.panel).toBeNull()
    expect(result.current.aboveDock).toBeNull()
  })
})
