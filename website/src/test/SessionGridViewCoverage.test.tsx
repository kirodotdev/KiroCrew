/**
 * Coverage for SessionGridView — Kiro Crew's native in-place "terminal split"
 * chat surface.
 *
 * The view is thin glue over useSessionGrid, and the parts worth pinning down are
 * exactly the glue: seeding on entry, the three collapse rules (0 leaves → leave,
 * 1 session → hand back to single chat, 1 placeholder → leave), the ⌘D/Ctrl+D
 * split binding and its modifier guards, healing a restored layout against the
 * live slot list, the slot-focus intent signal, per-leaf rendering (session /
 * terminal / picker), and the PlaceholderPane picker itself (search, sort,
 * occupied-slot exclusion, create, fork, split, close).
 *
 * ChatPane is stubbed: it is a full live chat surface of its own with its own
 * tests, and the only contract this view has with it is the six props it passes.
 * The split renderer (SessionGridLayout) and the grid state hook stay REAL so the
 * tree transforms are exercised end to end.
 */
import { describe, it, expect, vi, beforeEach, afterEach, onTestFinished } from 'vitest'
import { screen, waitFor, fireEvent, within, act } from '@testing-library/react'
import SessionGridView from '../components/SessionGridView'
import PaneDim from '../components/PaneDim'
import { loadChatConfig, saveChatConfig } from '../pages/chat/ChatSettings'
import { renderWithProviders, createConnectedTestStore } from './helpers'
import { fetchSlots, sseConnected, sseDisconnected, sseSlots, sseSlotsPartial, addSlotOptimistic } from '../store/dashboardSlice'
import type { ChatSlot } from '../types'
import { api, ApiError } from '../api/client'
import { emitSlotFocused } from '../hooks/useWebSocket'
import type { GridNode, SplitDir } from '../hooks/useSessionGrid'
import { pressMouse } from './mousePress'

vi.mock('../api/client')

vi.mock('../hooks/useWebSocket', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../hooks/useWebSocket')>()
  return { ...actual, emitSlotFocused: vi.fn() }
})

// A live ChatPane mounts the whole per-slot composer (ChatInput, model/agent
// pickers, message store wiring). This view only ever hands it six props, so the
// stub surfaces each callback as its own button and echoes the focused flag.
vi.mock('../components/ChatPane', () => ({
  default: ({
    slotKey,
    focused,
    pushToTalk,
    onFocus,
    onRemove,
    onSplitRight,
    onSplitDown,
    onOpenFull,
    leading,
    onFileOpen,
    onFolderOpen,
    noSignIn,
  }: {
    slotKey: string
    focused?: boolean
    pushToTalk?: boolean
    onFocus?: () => void
    onRemove?: () => void
    onSplitRight?: () => void
    onSplitDown?: () => void
    onOpenFull?: (slot: string, anchorTs?: string, anchorMid?: string) => void
    leading?: { inset?: boolean; control?: React.ReactNode }
    onFileOpen?: (path: string, opts?: { line?: number; endLine?: number }) => void
    onFolderOpen?: (path: string) => void
    noSignIn?: boolean
  }) => (
    <div data-testid={`pane-${slotKey}`} data-no-sign-in={noSignIn ? 'yes' : 'no'} data-focused={focused ? 'yes' : 'no'} data-ptt={pushToTalk ? 'yes' : 'no'} data-leading={leading ? (leading.inset ? 'inset' : 'control') : 'none'}>
      {leading?.control}
      {focused !== undefined && <PaneDim dimmed={!focused} />}
      <button type="button" aria-label={`focus ${slotKey}`} onClick={onFocus} />
      <button type="button" aria-label={`remove ${slotKey}`} onClick={onRemove} />
      <button type="button" aria-label={`right ${slotKey}`} onClick={onSplitRight} />
      <button type="button" aria-label={`down ${slotKey}`} onClick={onSplitDown} />
      <button type="button" aria-label={`open full ${slotKey}`} onClick={() => onOpenFull?.(slotKey, 'ts-1', 'mid-1')} />
      <button type="button" aria-label={`open file ${slotKey}`} onClick={() => onFileOpen?.('/tmp/report.pdf')} />
      <button type="button" aria-label={`open folder ${slotKey}`} onClick={() => onFolderOpen?.('/tmp/evidence/')} />
    </div>
  ),
}))

const STORE_KEY = 'mc-split-layouts'

type Slot = {
  key: string
  title?: string
  running?: boolean
  pending_approval?: boolean
  needs_input?: boolean
  messages?: number
  agent?: string
  last_activity_ts?: string
  crew_root?: string
}

const leaf = (id: string, slot?: string): GridNode =>
  slot ? { type: 'leaf', id, kind: 'session', slot } : { type: 'leaf', id, kind: 'placeholder' }

const splitOf = (children: GridNode[]): GridNode => ({
  type: 'split',
  id: 'split-root',
  dir: 'col',
  children,
  sizes: children.map(() => 1 / children.length),
})

/** Persist a layout under `anchor` so useSessionGrid restores it instead of seeding. */
const seedStore = (anchor: string, tree: GridNode) => {
  localStorage.setItem(STORE_KEY, JSON.stringify({ [anchor]: tree }))
}

/** Seed every endpoint the view (and its picker) can reach. */
let seededSlots: Slot[] = []
function seedApi(slots: Slot[] = []) {
  seededSlots = slots
  const m = vi.mocked(api)
  m.chatSlots = vi.fn().mockResolvedValue(slots)
  m.createChatSlot = vi.fn().mockResolvedValue({ key: 'created-1' })
  m.forkChatSlot = vi.fn().mockResolvedValue({ ok: true, key: 'forked-1' })
  return m
}

function renderGrid(seedSlot?: string | null, leading?: { inset?: boolean; control?: React.ReactNode }, onFileOpen?: (path: string, opts?: { line?: number; endLine?: number; slot?: string | null }) => void, seedDir?: SplitDir, onFolderOpen?: (path: string, opts?: { slot?: string | null }) => void) {
  const onClose = vi.fn()
  const onCollapse = vi.fn()
  // The list the socket keeps in the store, which the view reads.
  const store = createConnectedTestStore()
  store.dispatch(sseSlots(seededSlots as unknown as ChatSlot[]))
  const utils = renderWithProviders(
    <SessionGridView onClose={onClose} onCollapse={onCollapse} seedSlot={seedSlot} seedDir={seedDir} leading={leading} onFileOpen={onFileOpen} onFolderOpen={onFolderOpen} />,
    { store },
  )
  return { ...utils, onClose, onCollapse }
}

/** Every placeholder picker pane currently mounted (outer pane element). */
function pickers(): HTMLElement[] {
  return screen.queryAllByPlaceholderText('Search sessions…').map((input) => {
    const pane = input.parentElement?.parentElement
    if (!pane) throw new Error('picker pane element not found')
    return pane as HTMLElement
  })
}

const onlyPicker = (): HTMLElement => {
  const all = pickers()
  expect(all).toHaveLength(1)
  return all[0]
}

/** The session rows inside a picker's scroll list (its last child). */
const rowsOf = (picker: HTMLElement) =>
  within(picker.lastElementChild as HTMLElement).queryAllByRole('button')

beforeEach(() => {
  localStorage.clear()
  vi.mocked(emitSlotFocused).mockClear()
  seedApi()
  vi.useFakeTimers({ shouldAdvanceTime: true })
})

afterEach(() => {
  vi.clearAllTimers()
  vi.useRealTimers()
})

describe('SessionGridView — entry seeding', () => {
  it('splits the current session in place, session pane beside a fresh picker', async () => {
    seedApi([{ key: 'a', title: 'Alpha' }])
    renderGrid('a')
    await act(async () => { await vi.advanceTimersByTimeAsync(1) })

    expect(await screen.findByTestId('pane-a')).toBeTruthy()
    expect(pickers()).toHaveLength(1)
  })

  it('divides side by side when no seed direction is given', async () => {
    renderGrid('a')

    expect(await screen.findByTestId('pane-a')).toBeTruthy()
    expect(screen.getByRole('separator').getAttribute('aria-orientation')).toBe('vertical')
  })

  it('stacks the fresh picker below the session when seeded down', async () => {
    renderGrid('a', undefined, undefined, 'down')

    expect(await screen.findByTestId('pane-a')).toBeTruthy()
    expect(pickers()).toHaveLength(1)
    expect(screen.getByRole('separator').getAttribute('aria-orientation')).toBe('horizontal')
  })

  it('focuses the fresh picker, not the seeded session pane', async () => {
    renderGrid('a')

    const pane = await screen.findByTestId('pane-a')
    expect(pane.getAttribute('data-focused')).toBe('no')
  })

  // The single-chat title row (which normally carries the sessions-sidebar
  // toggle, or clears the shell's stationary one) is not rendered in split
  // view, so exactly one pane — the geometric top-left — stands in for it.
  it('hands the leading control to the geometric top-left pane only', async () => {
    seedStore('a', {
      type: 'split',
      id: 'root-row',
      dir: 'row',
      sizes: [0.5, 0.5],
      children: [
        {
          type: 'split',
          id: 'top-col',
          dir: 'col',
          sizes: [0.5, 0.5],
          children: [leaf('l-a', 'a'), leaf('l-b', 'b')],
        },
        leaf('l-c', 'c'),
      ],
    })
    seedApi([{ key: 'a' }, { key: 'b' }, { key: 'c' }])
    renderGrid('a', { control: <button type="button" aria-label="toggle sessions" /> })
    await act(async () => { await vi.advanceTimersByTimeAsync(1) })

    expect((await screen.findByTestId('pane-a')).getAttribute('data-leading')).toBe('control')
    expect(screen.getByTestId('pane-b').getAttribute('data-leading')).toBe('none')
    expect(screen.getByTestId('pane-c').getAttribute('data-leading')).toBe('none')
    // The control is mounted once, inside that pane.
    expect(screen.getAllByRole('button', { name: 'toggle sessions' })).toHaveLength(1)
    expect(within(screen.getByTestId('pane-a')).getByRole('button', { name: 'toggle sessions' })).toBeInTheDocument()
  })

  it('reserves the shell toggle column on the top-left picker and nowhere else', async () => {
    // [a | picker] on entry: the session pane owns top-left, the picker top-right.
    renderGrid('a', { inset: true })
    await screen.findByTestId('pane-a')
    expect(screen.getByTestId('pane-a').getAttribute('data-leading')).toBe('inset')
    const pickerHeader = onlyPicker().firstElementChild as HTMLElement
    expect(pickerHeader.querySelector('[data-pane-leading-divider]')).toBeNull()
    expect(pickerHeader.className).not.toContain('pl-[44px]')
  })

  it('a top-left picker reserves the shell toggle column with the divider', async () => {
    seedStore('a', { type: 'split', id: 'root', dir: 'col', sizes: [0.5, 0.5], children: [leaf('l-p'), leaf('l-a', 'a')] })
    seedApi([{ key: 'a' }])
    renderGrid('a', { inset: true })
    await act(async () => { await vi.advanceTimersByTimeAsync(1) })
    await screen.findByTestId('pane-a')
    expect(screen.getByTestId('pane-a').getAttribute('data-leading')).toBe('none')
    const pickerHeader = onlyPicker().firstElementChild as HTMLElement
    expect(pickerHeader.className).toContain('pl-[44px]')
    expect(pickerHeader.querySelector('[data-pane-leading-divider]')).not.toBeNull()
  })

  // Ghostty-style focus cue: every pane that is not the focused one carries
  // a background-coloured overlay at --pane-dim-opacity; the focused pane's
  // overlay is at 0. Clicking a dim pane claims focus and the cue moves.
  it('dims every pane except the focused one, and follows focus', async () => {
    seedStore('a', { type: 'split', id: 'root', dir: 'col', sizes: [0.5, 0.5], children: [leaf('l-a', 'a'), leaf('l-b', 'b')] })
    seedApi([{ key: 'a' }, { key: 'b' }])
    renderGrid('a')
    await act(async () => { await vi.advanceTimersByTimeAsync(1) })
    await screen.findByTestId('pane-b')
    const dimOf = (id: string) => screen.getByTestId(`pane-${id}`).querySelector('[data-pane-dim]') as HTMLElement
    expect(dimOf('a').dataset.paneDim).toBe('off')
    expect(dimOf('a').style.opacity).toBe('0')
    expect(dimOf('b').dataset.paneDim).toBe('on')
    expect(dimOf('b').style.opacity).toBe('var(--pane-dim-opacity)')
    expect(dimOf('b').className).toContain('pointer-events-none')

    fireEvent.click(screen.getByRole('button', { name: 'focus b' }))
    await waitFor(() => expect(dimOf('b').dataset.paneDim).toBe('off'))
    expect(dimOf('a').dataset.paneDim).toBe('on')
  })

  // The "Dim inactive panes" chat setting off: no pane carries the overlay,
  // and turning it back on restores the dim on the unfocused pane live.
  it('dims no pane when the dim-inactive-panes setting is off', async () => {
    saveChatConfig({ ...loadChatConfig(), dimInactivePanes: false })
    seedStore('a', { type: 'split', id: 'root', dir: 'col', sizes: [0.5, 0.5], children: [leaf('l-a', 'a'), leaf('l-b', 'b')] })
    seedApi([{ key: 'a' }, { key: 'b' }])
    renderGrid('a')
    await act(async () => { await vi.advanceTimersByTimeAsync(1) })
    await screen.findByTestId('pane-b')
    const dimOf = (id: string) => screen.getByTestId(`pane-${id}`).querySelector('[data-pane-dim]') as HTMLElement
    expect(dimOf('a').style.opacity).toBe('0')
    expect(dimOf('b').dataset.paneDim).toBe('off')
    expect(dimOf('b').style.opacity).toBe('0')

    act(() => saveChatConfig({ ...loadChatConfig(), dimInactivePanes: true }))
    await waitFor(() => expect(dimOf('b').style.opacity).toBe('var(--pane-dim-opacity)'))
    expect(dimOf('a').style.opacity).toBe('0')
  })

  it('leaves split mode when there is no session to seed from', async () => {
    const { onClose, onCollapse } = renderGrid(null)

    await waitFor(() => expect(onClose).toHaveBeenCalled())
    expect(onCollapse).not.toHaveBeenCalled()
    // A lone placeholder is not a split, but it is still what renders until the
    // parent surface tears the view down.
    expect(pickers()).toHaveLength(1)
  })

  it('treats an omitted seedSlot the same as an explicit null', async () => {
    const { onClose } = renderGrid()

    await waitFor(() => expect(onClose).toHaveBeenCalled())
  })

  it('restores the layout persisted under the anchor instead of re-seeding', async () => {
    seedStore('a', splitOf([leaf('l-a', 'a'), leaf('l-b', 'b')]))
    seedApi([{ key: 'a' }, { key: 'b' }])
    renderGrid('a')
    await act(async () => { await vi.advanceTimersByTimeAsync(1) })

    expect(await screen.findByTestId('pane-a')).toBeTruthy()
    expect(screen.getByTestId('pane-b')).toBeTruthy()
    expect(pickers()).toHaveLength(0)
  })
})

describe('SessionGridView — collapse rules', () => {
  it('hands a lone surviving session back to the native single-chat surface', async () => {
    renderGrid('a')
    const picker = onlyPicker()

    fireEvent.click(within(picker).getByLabelText('Close cell'))

    await waitFor(() => expect(pickers()).toHaveLength(0))
    expect(screen.getByTestId('pane-a')).toBeTruthy()
  })

  it('reports the collapsed slot to onCollapse', async () => {
    const { onCollapse } = renderGrid('a')

    fireEvent.click(within(onlyPicker()).getByLabelText('Close cell'))

    // The grid collapsing itself is not the user opening the chat (#23564):
    // no anchor and no gesture flag.
    await waitFor(() => expect(onCollapse).toHaveBeenCalledWith('a'))
  })

  it('a pane\'s open-full click collapses as a gesture, keeping its anchor', async () => {
    const { onCollapse } = renderGrid('a')

    fireEvent.click(screen.getByLabelText('open full a'))

    expect(onCollapse).toHaveBeenCalledWith('a', 'ts-1', 'mid-1', true)
  })

  it('falls back to the loading surface once every pane is closed', async () => {
    const { onClose, onCollapse } = renderGrid('a')
    fireEvent.click(within(onlyPicker()).getByLabelText('Close cell'))
    await waitFor(() => expect(onCollapse).toHaveBeenCalledWith('a'))

    fireEvent.click(screen.getByLabelText('remove a'))

    await waitFor(() => expect(onClose).toHaveBeenCalled())
    expect(screen.getByText('Loading…')).toBeTruthy()
  })
})

describe('SessionGridView — split keybinding', () => {
  it('splits the focused pane right on Cmd+D', async () => {
    renderGrid('a')
    await screen.findByTestId('pane-a')

    fireEvent.keyDown(document, { key: 'd', metaKey: true })

    await waitFor(() => expect(pickers()).toHaveLength(2))
  })

  it('splits on Ctrl+D as well, and accepts an upper-case key', async () => {
    renderGrid('a')
    await screen.findByTestId('pane-a')

    fireEvent.keyDown(document, { key: 'D', ctrlKey: true })

    await waitFor(() => expect(pickers()).toHaveLength(2))
  })

  it('leaves Ctrl+D to the text field on a Mac, where only Cmd+D splits', async () => {
    const prev = navigator.platform
    onTestFinished(() => Object.defineProperty(navigator, 'platform', { value: prev, configurable: true }))
    Object.defineProperty(navigator, 'platform', { value: 'MacIntel', configurable: true })
    renderGrid('a')
    await screen.findByTestId('pane-a')

    const ctrlD = new KeyboardEvent('keydown', { key: 'd', ctrlKey: true, bubbles: true, cancelable: true })
    document.dispatchEvent(ctrlD)

    expect(ctrlD.defaultPrevented).toBe(false)
    expect(pickers()).toHaveLength(1)

    fireEvent.keyDown(document, { key: 'd', metaKey: true })

    await waitFor(() => expect(pickers()).toHaveLength(2))
  })

  it.each([
    ['no modifier', { key: 'd' }],
    ['Shift held', { key: 'd', metaKey: true, shiftKey: true }],
    ['Alt held', { key: 'd', metaKey: true, altKey: true }],
    ['another key', { key: 'k', metaKey: true }],
  ])('ignores a keydown with %s', async (_label, init) => {
    renderGrid('a')
    await screen.findByTestId('pane-a')

    fireEvent.keyDown(document, init)

    expect(pickers()).toHaveLength(1)
  })

  it('is inert once the grid holds no panes at all', async () => {
    const { onClose, onCollapse } = renderGrid('a')
    fireEvent.click(within(onlyPicker()).getByLabelText('Close cell'))
    await waitFor(() => expect(onCollapse).toHaveBeenCalled())
    fireEvent.click(screen.getByLabelText('remove a'))
    await waitFor(() => expect(onClose).toHaveBeenCalled())

    fireEvent.keyDown(document, { key: 'd', metaKey: true })

    expect(screen.getByText('Loading…')).toBeTruthy()
    expect(pickers()).toHaveLength(0)
  })

  it('stops splitting after unmount', async () => {
    const { unmount } = renderGrid('a')
    await screen.findByTestId('pane-a')

    unmount()
    fireEvent.keyDown(document, { key: 'd', metaKey: true })

    expect(pickers()).toHaveLength(0)
  })
})

describe('SessionGridView — healing a restored layout', () => {
  it('drops panes whose session disappeared while away', async () => {
    seedStore('a', splitOf([leaf('l-a', 'a'), leaf('l-b', 'b')]))
    seedApi([{ key: 'a' }])
    const { onCollapse } = renderGrid('a')

    await waitFor(() => expect(onCollapse).toHaveBeenCalledWith('a'))
    expect(screen.queryByTestId('pane-b')).toBeNull()
  })

  it('keeps every pane when the whole layout is still live', async () => {
    seedStore('a', splitOf([leaf('l-a', 'a'), leaf('l-b', 'b')]))
    seedApi([{ key: 'a' }, { key: 'b' }])
    const { onCollapse, onClose } = renderGrid('a')
    await act(async () => { await vi.advanceTimersByTimeAsync(1) })

    expect(screen.getByTestId('pane-a')).toBeTruthy()
    expect(screen.getByTestId('pane-b')).toBeTruthy()
    expect(onCollapse).not.toHaveBeenCalled()
    expect(onClose).not.toHaveBeenCalled()
  })

  it('does not prune against an empty slot list', async () => {
    seedStore('a', splitOf([leaf('l-a', 'a'), leaf('l-b', 'b')]))
    seedApi([])
    const { onClose } = renderGrid('a')
    await act(async () => { await vi.advanceTimersByTimeAsync(1) })
    expect(screen.getByTestId('pane-a')).toBeTruthy()
    expect(screen.getByTestId('pane-b')).toBeTruthy()
    expect(onClose).not.toHaveBeenCalled()
  })

  it('does not prune against a row the store holds before the list loads', async () => {
    seedStore('a', splitOf([leaf('l-a', 'a'), leaf('l-b', 'b')]))
    seedApi([])
    const { store, onCollapse } = renderGrid('a')
    await act(async () => { store.dispatch(addSlotOptimistic({ key: 'a' } as unknown as ChatSlot)) })
    expect(screen.getByTestId('pane-b')).toBeTruthy()
    await act(async () => { store.dispatch(sseSlots([{ key: 'a' }, { key: 'b' }] as unknown as ChatSlot[])) })
    expect(screen.getByTestId('pane-b')).toBeTruthy()
    expect(onCollapse).not.toHaveBeenCalled()
  })

  it('waits for a list the gateway labels complete before pruning', async () => {
    seedStore('a', splitOf([leaf('l-a', 'a'), leaf('l-b', 'b')]))
    seedApi([])
    const { store, onCollapse } = renderGrid('a')
    await act(async () => {
      store.dispatch(sseSlotsPartial(true))
      store.dispatch(sseSlots([{ key: 'a' }] as unknown as ChatSlot[]))
    })
    expect(screen.getByTestId('pane-b')).toBeTruthy()
    await act(async () => {
      store.dispatch(sseSlotsPartial(false))
      store.dispatch(sseSlots([{ key: 'a' }, { key: 'b' }] as unknown as ChatSlot[]))
    })
    expect(screen.getByTestId('pane-b')).toBeTruthy()
    expect(onCollapse).not.toHaveBeenCalled()
  })

  it.each([
    ['closes before its first list', true],
    ['never opens', false],
  ])('does not prune against an HTTP list when the socket %s', async (_name, opened) => {
    seedStore('a', splitOf([leaf('l-a', 'a'), leaf('l-b', 'b')]))
    seedApi([])
    const { store, onCollapse } = renderGrid('a')
    await act(async () => {
      if (opened) store.dispatch(sseConnected())
      store.dispatch(fetchSlots.fulfilled([{ key: 'a' }] as unknown as ChatSlot[], 'r1'))
      store.dispatch(sseDisconnected(null))
    })
    expect(screen.getByTestId('pane-b')).toBeTruthy()
    expect(onCollapse).not.toHaveBeenCalled()
  })

  it('does not prune against a list read over HTTP before the socket sent its own', async () => {
    seedStore('a', splitOf([leaf('l-a', 'a'), leaf('l-b', 'b')]))
    seedApi([])
    const { store, onCollapse } = renderGrid('a')
    await act(async () => {
      store.dispatch(sseConnected())
      store.dispatch(fetchSlots.fulfilled([{ key: 'a' }] as unknown as ChatSlot[], 'r1'))
    })
    expect(screen.getByTestId('pane-b')).toBeTruthy()
    await act(async () => {
      store.dispatch(sseSlotsPartial(false))
      store.dispatch(sseSlots([{ key: 'a' }, { key: 'b' }] as unknown as ChatSlot[]))
    })
    expect(screen.getByTestId('pane-b')).toBeTruthy()
    expect(onCollapse).not.toHaveBeenCalled()
  })
})

describe('SessionGridView — slot-focus intent signal', () => {
  it('emits a blur frame while a placeholder holds focus', async () => {
    renderGrid('a')
    await screen.findByTestId('pane-a')

    expect(vi.mocked(emitSlotFocused).mock.calls.at(-1)).toEqual([null])
  })

  it('emits the pane slot once a session pane takes focus', async () => {
    renderGrid('a')
    await screen.findByTestId('pane-a')

    fireEvent.click(screen.getByLabelText('focus a'))

    await waitFor(() => expect(vi.mocked(emitSlotFocused).mock.calls.at(-1)).toEqual(['a']))
    expect(screen.getByTestId('pane-a').getAttribute('data-focused')).toBe('yes')
  })

  it('emits the restored layout first pane on entry', async () => {
    seedStore('a', splitOf([leaf('l-a', 'a'), leaf('l-b', 'b')]))
    seedApi([{ key: 'a' }, { key: 'b' }])
    renderGrid('a')
    await act(async () => { await vi.advanceTimersByTimeAsync(1) })

    await waitFor(() => expect(vi.mocked(emitSlotFocused).mock.calls.at(-1)).toEqual(['a']))
  })
})

describe('SessionGridView — dictation key ownership', () => {
  const ptt = (slot: string) => screen.getByTestId(`pane-${slot}`).getAttribute('data-ptt')

  it('arms the key on the focused pane only, and moves it with focus', async () => {
    seedStore('a', splitOf([leaf('l-a', 'a'), leaf('l-b', 'b')]))
    seedApi([{ key: 'a' }, { key: 'b' }])
    renderGrid('a')
    await act(async () => { await vi.advanceTimersByTimeAsync(1) })
    await screen.findByTestId('pane-b')

    fireEvent.click(screen.getByLabelText('focus a'))
    await waitFor(() => expect(ptt('a')).toBe('yes'))
    expect(ptt('b')).toBe('no')

    fireEvent.click(screen.getByLabelText('focus b'))
    await waitFor(() => expect(ptt('b')).toBe('yes'))
    expect(ptt('a')).toBe('no')
  })

  it('arms no pane while a placeholder holds focus', async () => {
    renderGrid('a')
    await screen.findByTestId('pane-a')
    fireEvent.click(screen.getByLabelText('focus a'))
    await waitFor(() => expect(ptt('a')).toBe('yes'))

    pressMouse(onlyPicker())

    await waitFor(() => expect(ptt('a')).toBe('no'))
  })
})

describe('SessionGridView — leaf rendering', () => {
  it('renders the Phase 2 notice for a terminal leaf', async () => {
    seedStore(
      'a',
      splitOf([
        leaf('l-a', 'a'),
        { type: 'leaf', id: 'l-t', kind: 'terminal', termId: 'pty-1' },
        leaf('l-b', 'b'),
      ]),
    )
    seedApi([{ key: 'a' }, { key: 'b' }])
    renderGrid('a')
    await act(async () => { await vi.advanceTimersByTimeAsync(1) })

    expect(await screen.findByText('Terminal pane — coming in Phase 2')).toBeTruthy()
  })

  it('renders a picker for a session leaf that carries no slot', async () => {
    seedStore(
      'a',
      splitOf([leaf('l-a', 'a'), { type: 'leaf', id: 'l-x', kind: 'session' }, leaf('l-b', 'b')]),
    )
    seedApi([{ key: 'a' }, { key: 'b' }])
    renderGrid('a')
    await act(async () => { await vi.advanceTimersByTimeAsync(1) })

    await screen.findByTestId('pane-a')
    expect(pickers()).toHaveLength(1)
  })

  it('splits a session pane right and down from its own controls', async () => {
    renderGrid('a')
    await screen.findByTestId('pane-a')

    fireEvent.click(screen.getByLabelText('right a'))
    await waitFor(() => expect(pickers()).toHaveLength(2))

    fireEvent.click(screen.getByLabelText('down a'))
    await waitFor(() => expect(pickers()).toHaveLength(3))
  })
})

describe('SessionGridView — per-pane file opener (#9921)', () => {
  // Every pane shares ONE host opener, but each pane owns a different session.
  // The view must stamp the opened tab with the pane's OWN slot so a file opened
  // from a non-focused pane binds to that pane's chat, not the host's active one.
  it('stamps a file opened in a pane with that pane\'s slot', async () => {
    seedStore('a', splitOf([leaf('l-a', 'a'), leaf('l-b', 'b')]))
    seedApi([{ key: 'a' }, { key: 'b' }])
    const onFileOpen = vi.fn()
    renderGrid('a', undefined, onFileOpen)
    await act(async () => { await vi.advanceTimersByTimeAsync(1) })
    await screen.findByTestId('pane-b')

    fireEvent.click(screen.getByLabelText('open file b'))

    expect(onFileOpen).toHaveBeenCalledWith('/tmp/report.pdf', { slot: 'b' })
  })

  it('binds each pane to its own slot, not a shared one', async () => {
    seedStore('a', splitOf([leaf('l-a', 'a'), leaf('l-b', 'b')]))
    seedApi([{ key: 'a' }, { key: 'b' }])
    const onFileOpen = vi.fn()
    renderGrid('a', undefined, onFileOpen)
    await act(async () => { await vi.advanceTimersByTimeAsync(1) })
    await screen.findByTestId('pane-b')

    fireEvent.click(screen.getByLabelText('open file a'))
    fireEvent.click(screen.getByLabelText('open file b'))

    expect(onFileOpen).toHaveBeenNthCalledWith(1, '/tmp/report.pdf', { slot: 'a' })
    expect(onFileOpen).toHaveBeenNthCalledWith(2, '/tmp/report.pdf', { slot: 'b' })
  })

  // A folder a pane's reply names opens through the host's folder opener with
  // that pane's slot, as a file does (#35014). Without it the pane's folder
  // chip fell back to the OS reveal, which a headless gateway answers by
  // copying the path.
  it('stamps a folder opened in a pane with that pane\'s slot', async () => {
    seedStore('a', splitOf([leaf('l-a', 'a'), leaf('l-b', 'b')]))
    seedApi([{ key: 'a' }, { key: 'b' }])
    const onFolderOpen = vi.fn()
    renderGrid('a', undefined, undefined, undefined, onFolderOpen)
    await act(async () => { await vi.advanceTimersByTimeAsync(1) })
    await screen.findByTestId('pane-b')

    fireEvent.click(screen.getByLabelText('open folder b'))

    expect(onFolderOpen).toHaveBeenCalledWith('/tmp/evidence/', { slot: 'b' })
  })

  it('renders a pane without an opener when the host supplies none', async () => {
    seedApi([{ key: 'a' }])
    renderGrid('a')
    await act(async () => { await vi.advanceTimersByTimeAsync(1) })
    const pane = await screen.findByTestId('pane-a')
    // The stub's open-file button is inert (onFileOpen undefined); clicking it
    // must not throw. Pinning that the pane still renders is enough.
    fireEvent.click(within(pane).getByLabelText('open file a'))
    expect(pane).toBeTruthy()
  })
})

describe('SessionGridView — picker list', () => {
  it('excludes sessions already pinned in a pane', async () => {
    seedApi([{ key: 'a', title: 'Alpha' }, { key: 'b', title: 'Bravo' }])
    renderGrid('a')

    await waitFor(() => expect(rowsOf(onlyPicker())).toHaveLength(1))
    expect(rowsOf(onlyPicker())[0].textContent).toContain('Bravo')
  })

  it('orders approval-waiting first, then running, then most recent', async () => {
    seedApi([
      { key: 'idle', title: 'Idle one', last_activity_ts: '2026-08-01T00:00:00' },
      { key: 'run', title: 'Running one', running: true },
      { key: 'appr', title: 'Approval one', pending_approval: true },
      { key: 'stale', title: 'Older one', last_activity_ts: '2026-07-01T00:00:00' },
    ])
    renderGrid(null)

    await waitFor(() => expect(rowsOf(onlyPicker())).toHaveLength(4))
    const titles = rowsOf(onlyPicker()).map((r) => r.textContent)
    expect(titles[0]).toContain('Approval one')
    expect(titles[1]).toContain('Running one')
    expect(titles[2]).toContain('Idle one')
    expect(titles[3]).toContain('Older one')
  })

  it('ranks recency by INSTANT, not by timestamp text', async () => {
    // The test above cannot catch this: its stamps are same-shaped, so text
    // order and instant order agree and either implementation passes.
    //
    // `last_activity_ts` is the raw transcript `ts`, forwarded verbatim by
    // slot_projection, and the backend states those rows do NOT share one
    // format (`history.transcript_sort_key`). Two aware stamps under different
    // offsets separate the two orderings: `09:00+08:00` is 01:00Z and
    // `02:30+00:00` is 02:30Z, so the LATER session carries the SMALLER string
    // and a text compare lists it second. Both carry an offset, so the instants
    // are the same on any runner — no host-timezone dependency.
    const EARLIER = '2026-09-14T09:00:00+08:00'
    const LATER = '2026-09-14T02:30:00+00:00'
    expect(EARLIER.localeCompare(LATER)).toBeGreaterThan(0)
    expect(Date.parse(EARLIER)).toBeLessThan(Date.parse(LATER))

    seedApi([
      { key: 'stale', title: 'Stale one', last_activity_ts: EARLIER },
      { key: 'live', title: 'Live one', last_activity_ts: LATER },
    ])
    renderGrid(null)

    await waitFor(() => expect(rowsOf(onlyPicker())).toHaveLength(2))
    const titles = rowsOf(onlyPicker()).map((r) => r.textContent)
    expect(titles[0]).toContain('Live one')
    expect(titles[1]).toContain('Stale one')
  })

  it('ranks a session waiting on your answer with the approvals, above running', async () => {
    // Both are things the user owes the session, and this list is where a pane's
    // session gets picked — so the ones that cannot advance come first, whatever
    // their last activity says.
    seedApi([
      { key: 'run', title: 'Running one', running: true, last_activity_ts: '2026-08-02T00:00:00' },
      { key: 'ask', title: 'Asking one', needs_input: true, last_activity_ts: '2026-07-01T00:00:00' },
      { key: 'appr', title: 'Approval one', pending_approval: true },
    ])
    renderGrid(null)

    await waitFor(() => expect(rowsOf(onlyPicker())).toHaveLength(3))
    const rows = rowsOf(onlyPicker())
    expect(rows[0].textContent).toContain('Approval one')
    expect(rows[1].textContent).toContain('Asking one')
    expect(rows[2].textContent).toContain('Running one')
    // Its dot is the info one: distinct from the warn approval above it and from
    // the ok "running" below, which is the state it would otherwise be read as.
    expect(rows[1].querySelector('svg')?.getAttribute('class')).toContain('fill-info')
  })

  it('marks each row status on its dot and shows the message count', async () => {
    seedApi([
      { key: 'appr', title: 'Approval one', pending_approval: true, messages: 7 },
      { key: 'run', title: 'Running one', running: true, messages: 3 },
      { key: 'idle', title: 'Idle one' },
    ])
    renderGrid(null)

    await waitFor(() => expect(rowsOf(onlyPicker())).toHaveLength(3))
    const rows = rowsOf(onlyPicker())
    expect(rows[0].querySelector('svg')?.getAttribute('class')).toContain('fill-warn')
    expect(rows[1].querySelector('svg')?.getAttribute('class')).toContain('fill-ok')
    expect(rows[2].querySelector('svg')?.getAttribute('class')).toContain('fill-muted')
    expect(rows[0].textContent).toContain('7 msgs')
    expect(rows[2].textContent).toContain('0 msgs')
  })

  it('labels an untitled session "Untitled session", never its slot key (#20873)', async () => {
    // No title, a title equal to the key, and a named control.
    seedApi([
      { key: 'chat-9-1785440411', last_activity_ts: '2026-01-03T00:00:00Z' },
      { key: 'chat-8-1785440400', title: 'chat-8-1785440400', last_activity_ts: '2026-01-02T00:00:00Z' },
      { key: 'named-slot', title: 'Named work', last_activity_ts: '2026-01-01T00:00:00Z' },
    ])
    renderGrid('a')

    await waitFor(() => expect(rowsOf(onlyPicker())).toHaveLength(3))
    const rows = rowsOf(onlyPicker())
    expect(rows[0].textContent).toContain('Untitled session')
    expect(rows[0].textContent).not.toContain('chat-9-1785440411')
    expect(rows[1].textContent).toContain('Untitled session')
    expect(rows[1].textContent).not.toContain('chat-8-1785440400')
    expect(rows[2].textContent).toContain('Named work')

    // The key still finds the untitled row, and picking it opens that key.
    fireEvent.change(screen.getByPlaceholderText('Search sessions…'), { target: { value: '1785440411' } })
    expect(rowsOf(onlyPicker())).toHaveLength(1)
    fireEvent.click(rowsOf(onlyPicker())[0])
    expect(await screen.findByTestId('pane-chat-9-1785440411')).toBeTruthy()
  })

  it('filters by title, key and agent', async () => {
    seedApi([
      { key: 'a1', title: 'Alpha', agent: 'kirocrew' },
      { key: 'b2', title: 'Bravo', agent: 'reviewer' },
    ])
    renderGrid(null)
    await waitFor(() => expect(rowsOf(onlyPicker())).toHaveLength(2))
    const input = screen.getByPlaceholderText('Search sessions…')

    fireEvent.change(input, { target: { value: 'brav' } })
    expect(rowsOf(onlyPicker())).toHaveLength(1)

    fireEvent.change(input, { target: { value: 'a1' } })
    expect(rowsOf(onlyPicker())[0].textContent).toContain('Alpha')

    fireEvent.change(input, { target: { value: 'reviewer' } })
    expect(rowsOf(onlyPicker())[0].textContent).toContain('Bravo')
  })

  it('finds a title written in another form of the same characters', async () => {
    seedApi([
      { key: 'd1', title: 'Cafe\u0301 plans' },
      { key: 'b2', title: 'Budget' },
    ])
    renderGrid(null)
    await waitFor(() => expect(rowsOf(onlyPicker())).toHaveLength(2))
    const input = screen.getByPlaceholderText('Search sessions…')

    fireEvent.change(input, { target: { value: 'caf\u00e9' } })
    expect(rowsOf(onlyPicker())).toHaveLength(1)
    expect(rowsOf(onlyPicker())[0].textContent).toContain('plans')

    // A box holding only spaces is not a search.
    fireEvent.change(input, { target: { value: '  ' } })
    expect(rowsOf(onlyPicker())).toHaveLength(2)
  })

  it('shows the empty state when nothing matches the search', async () => {
    seedApi([{ key: 'a1', title: 'Alpha' }])
    renderGrid(null)
    await waitFor(() => expect(rowsOf(onlyPicker())).toHaveLength(1))

    fireEvent.change(screen.getByPlaceholderText('Search sessions…'), {
      target: { value: 'nothing-like-this' },
    })

    expect(screen.getByText('No matching sessions')).toBeTruthy()
    expect(rowsOf(onlyPicker())).toHaveLength(0)
  })

  it('pins the picked session into that cell', async () => {
    seedApi([{ key: 'b', title: 'Bravo' }])
    renderGrid('a')
    await waitFor(() => expect(rowsOf(onlyPicker())).toHaveLength(1))

    fireEvent.click(rowsOf(onlyPicker())[0])

    expect(await screen.findByTestId('pane-b')).toBeTruthy()
    expect(pickers()).toHaveLength(0)
  })
})

describe('SessionGridView — picker controls', () => {
  it('creates a session and pins it into the cell', async () => {
    const m = seedApi([{ key: 'a' }, { key: 'zeta', title: 'Zeta' }])
    renderGrid('a')
    // Wait for the first slot payload: the view's heal-once prune runs off it and
    // drops any session pane the list does not name (see the note on the fork test).
    await waitFor(() => expect(rowsOf(onlyPicker())).toHaveLength(1))

    fireEvent.click(within(onlyPicker()).getByRole('button', { name: 'New session' }))

    expect(await screen.findByTestId('pane-created-1')).toBeTruthy()
    expect(m.createChatSlot).toHaveBeenCalled()
  })

  it('leaves the cell empty when the created session has no key', async () => {
    const m = seedApi([{ key: 'a' }])
    m.createChatSlot = vi.fn().mockResolvedValue({})
    renderGrid('a')

    fireEvent.click(within(onlyPicker()).getByRole('button', { name: 'New session' }))

    await waitFor(() => expect(m.createChatSlot).toHaveBeenCalled())
    expect(pickers()).toHaveLength(1)
  })

  it('says why when the create is refused, instead of only stopping the spinner', async () => {
    const m = seedApi([{ key: 'a' }])
    m.createChatSlot = vi.fn().mockRejectedValue(new Error('Memory is still starting'))
    renderGrid('a')

    fireEvent.click(within(onlyPicker()).getByRole('button', { name: 'New session' }))

    expect((await screen.findByTestId('grid-create-error')).textContent).toContain('Memory is still starting')
    // The person's own New session asks for their stored start mode.
    expect(m.createChatSlot.mock.calls[0][13]).toBe(true)
  })

  it('disables the create button and shows a spinner while creating', async () => {
    const m = seedApi([{ key: 'a' }])
    let release: (v: { key?: string }) => void = () => {}
    m.createChatSlot = vi.fn().mockReturnValue(new Promise((res) => { release = res }))
    renderGrid('a')
    const create = within(onlyPicker()).getByRole('button', { name: 'New session' })

    fireEvent.click(create)

    await waitFor(() => expect((create as HTMLButtonElement).disabled).toBe(true))
    expect(onlyPicker().querySelector('.animate-spin')).toBeTruthy()
    release({ key: 'created-1' })
    expect(await screen.findByTestId('pane-created-1')).toBeTruthy()
  })

  it('forks the focused session and pins the child', async () => {
    const m = seedApi([{ key: 'a' }, { key: 'zeta', title: 'Zeta' }])
    renderGrid('a')
    // The wait is load-bearing, not politeness: the heal-once prune fires on the
    // first non-empty slot payload, and a payload that predates the fork does not
    // name the child — so a fork picked before it lands is pruned straight back out.
    await waitFor(() => expect(rowsOf(onlyPicker())).toHaveLength(1))

    fireEvent.click(within(onlyPicker()).getByRole('button', { name: 'Fork' }))

    expect(await screen.findByTestId('pane-forked-1')).toBeTruthy()
    expect(m.forkChatSlot).toHaveBeenCalledWith('a')
  })

  // The child's sidebar row sits in the source's folder, which can be collapsed;
  // the sidebar opens the path from this request without touching the filters.
  it('asks the sidebar to open the forked child\'s folder path', async () => {
    const m = seedApi([{ key: 'a' }, { key: 'zeta', title: 'Zeta' }])
    m.forkChatSlot = vi.fn().mockResolvedValue({ ok: true, key: 'forked-1', folder_id: 'fB' })
    const { store } = renderGrid('a')
    await waitFor(() => expect(rowsOf(onlyPicker())).toHaveLength(1))

    fireEvent.click(within(onlyPicker()).getByRole('button', { name: 'Fork' }))

    expect(await screen.findByTestId('pane-forked-1')).toBeTruthy()
    expect(store.getState().chat.revealRequest).toMatchObject({ kind: 'session', target: 'forked-1', openFoldersOnly: true, folderId: 'fB' })
  })

  it('leaves the cell empty when the fork is refused', async () => {
    const m = seedApi([{ key: 'a' }])
    m.forkChatSlot = vi.fn().mockResolvedValue({ ok: false, key: 'forked-1' })
    renderGrid('a')

    fireEvent.click(within(onlyPicker()).getByRole('button', { name: 'Fork' }))

    await waitFor(() => expect(m.forkChatSlot).toHaveBeenCalled())
    expect(screen.queryByTestId('pane-forked-1')).toBeNull()
  })

  // Built from the mocked client's own class: the component's `instanceof ApiError`
  // resolves against that binding, and a real instance would fail the check.
  function overCapacity() {
    const err = new ApiError(400, 'too large')
    return Object.assign(err, {
      status: 400,
      message: 'too large',
      body: JSON.stringify({ code: 'fork_corpus_too_large' }),
    })
  }

  it('routes a rejected fork to the pane notice, not a native dialog', async () => {
    const m = seedApi([{ key: 'a' }])
    m.forkChatSlot = vi.fn().mockRejectedValue(overCapacity())
    const nativeDialog = vi.spyOn(window, 'alert').mockImplementation(() => {})
    renderGrid('a')

    fireEvent.click(within(onlyPicker()).getByRole('button', { name: 'Fork' }))

    const notice = await screen.findByTestId('grid-fork-error')
    expect(notice.textContent).toContain('too large to fork whole')
    expect(nativeDialog).not.toHaveBeenCalled()
    nativeDialog.mockRestore()
  })

  it('names the pane it refused and does not tell the reader to open it', async () => {
    const m = seedApi([{ key: 'a' }])
    m.forkChatSlot = vi.fn().mockRejectedValue(overCapacity())
    renderGrid('a')
    const fork = within(onlyPicker()).getByRole('button', { name: 'Fork' })
    // Wait for the slot list: until it loads the source is unknown and keeps its key.
    await waitFor(() => expect(fork.getAttribute('title')).toBe('Fork Untitled session (child session)'))

    fireEvent.click(fork)

    const notice = await screen.findByTestId('grid-fork-error')
    // Several panes can be visible, so "This conversation" named none of them, and the
    // source is already open in a pane, so "Open it" asked for something already done.
    // The source is untitled, so it is named "Untitled session", never its key (#23084).
    expect(notice.textContent).toContain('“Untitled session”')
    expect(notice.textContent).not.toContain('“a”')
    expect(notice.textContent).not.toContain('Open it')
  })

  it.each([
    ['an untitled source', undefined, 'Untitled session'],
    ['a titled source', 'Zeta notes', 'Zeta notes'],
  ])('the Fork tooltip and the refused-fork notice name %s by its label (#23084)', async (_case, title, shown) => {
    const m = seedApi([{ key: 'a', title }])
    m.forkChatSlot = vi.fn().mockRejectedValue(overCapacity())
    renderGrid('a')
    const fork = within(onlyPicker()).getByRole('button', { name: 'Fork' })
    // Waiting on the label also waits for the slot list to load.
    await waitFor(() => expect(fork.getAttribute('title')).toBe(`Fork ${shown} (child session)`))

    fireEvent.click(fork)

    const notice = await screen.findByTestId('grid-fork-error')
    expect(notice.textContent).toContain(`“${shown}”`)
  })

  it('still shows the pane notice when the config lookup fails too', async () => {
    const m = seedApi([{ key: 'a' }])
    m.forkChatSlot = vi.fn().mockRejectedValue(overCapacity())
    m.dashboardConfig = vi.fn().mockRejectedValue(new Error('config unavailable'))
    renderGrid('a')

    fireEvent.click(within(onlyPicker()).getByRole('button', { name: 'Fork' }))

    const notice = await screen.findByTestId('grid-fork-error')
    expect(notice.textContent).toContain('too large to fork whole')
    expect(notice.textContent).not.toContain('earlier message')
    expect(notice.textContent).not.toContain('later message')
  })

  it('offers the agent hand-off on a rejected fork, which cannot destroy anything', async () => {
    const m = seedApi([{ key: 'a' }])
    m.forkChatSlot = vi.fn().mockRejectedValue(overCapacity())
    renderGrid('a')

    fireEvent.click(within(onlyPicker()).getByRole('button', { name: 'Fork' }))

    const notice = await screen.findByTestId('grid-fork-error')
    expect(within(notice).getByRole('button', { name: /ask.*agent/i })).toBeTruthy()
  })

  it('disables the fork button while no session is in the grid', async () => {
    renderGrid(null)

    const fork = within(onlyPicker()).getByRole('button', { name: 'Fork' }) as HTMLButtonElement
    expect(fork.disabled).toBe(true)
    expect(fork.getAttribute('title')).toBe('No session to fork yet')
  })

  it('names the fork source by title, falling back to its slot key when the slot list lacks it', async () => {
    seedApi([{ key: 'a', title: 'Alpha' }])
    const { unmount } = renderGrid('a')

    await waitFor(() =>
      expect(within(onlyPicker()).getByRole('button', { name: 'Fork' }).getAttribute('title')).toBe(
        'Fork Alpha (child session)',
      ),
    )

    unmount()
    localStorage.clear()
    seedApi([])
    renderGrid('a')
    expect(within(onlyPicker()).getByRole('button', { name: 'Fork' }).getAttribute('title')).toBe(
      'Fork a (child session)',
    )
  })

  it('forks the pane that holds focus, not merely the first one', async () => {
    seedStore('a', splitOf([leaf('l-a', 'a'), leaf('l-b', 'b'), leaf('l-p')]))
    seedApi([{ key: 'a', title: 'Alpha' }, { key: 'b', title: 'Bravo' }])
    renderGrid('a')
    await act(async () => { await vi.advanceTimersByTimeAsync(1) })
    await screen.findByTestId('pane-b')

    fireEvent.click(screen.getByLabelText('focus b'))

    await waitFor(() =>
      expect(within(onlyPicker()).getByRole('button', { name: 'Fork' }).getAttribute('title')).toBe(
        'Fork Bravo (child session)',
      ),
    )
  })

  it('splits the picker cell right and down from its own controls', async () => {
    renderGrid('a')
    const picker = onlyPicker()

    fireEvent.click(within(picker).getByLabelText('Split right'))
    await waitFor(() => expect(pickers()).toHaveLength(2))

    fireEvent.click(within(pickers()[0]).getByLabelText('Split down'))
    await waitFor(() => expect(pickers()).toHaveLength(3))
  })

  it('names the split chord the keyboard has in the split-right hover text', () => {
    renderGrid('a')
    expect(within(onlyPicker()).getByRole('button', { name: 'Split right' }).getAttribute('title')).toBe('Split right (Ctrl+D)')
  })

  it('focuses the picker cell it is pressed in', async () => {
    renderGrid('a')
    await screen.findByTestId('pane-a')
    fireEvent.click(screen.getByLabelText('focus a'))
    await waitFor(() => expect(screen.getByTestId('pane-a').getAttribute('data-focused')).toBe('yes'))

    pressMouse(onlyPicker())

    await waitFor(() => expect(screen.getByTestId('pane-a').getAttribute('data-focused')).toBe('no'))
  })
})

describe('SessionGridView — Crew Mode workers (edge review R2 F4)', () => {
  it("never offers a Crew Mode worker in a pane's picker, even one waiting on approval", async () => {
    seedApi([
      { key: 'a', title: 'Alpha' },
      { key: 'root', title: 'Conductor' },
      { key: 'w', title: 'Worker', crew_root: 'root', pending_approval: true },
    ])
    renderGrid('a')
    await waitFor(() => expect(rowsOf(onlyPicker())).toHaveLength(1))
    expect(rowsOf(onlyPicker())[0].textContent).toContain('Conductor')
    expect(within(onlyPicker()).queryByText('Worker')).toBeNull()
  })
})

describe('SessionGridView — a session dropped on a pane (#36883)', () => {
  it('shows the session in that pane and focuses it, keeping every other pane and the tree', async () => {
    seedStore('a', splitOf([leaf('l-a', 'a'), leaf('l-b'), leaf('l-c', 'c')]))
    seedApi([{ key: 'a' }, { key: 'c' }, { key: 'd' }, { key: 'e' }])
    const paneDropRef: { current: ((leafId: string, slot: string) => void) | null } = { current: null }
    const { container } = renderWithProviders(
      <SessionGridView onClose={vi.fn()} onCollapse={vi.fn()} seedSlot="a" paneDropRef={paneDropRef} />,
    )
    await act(async () => { await vi.advanceTimersByTimeAsync(1) })
    await screen.findByTestId('pane-a')
    const layout = () => Array.from(container.querySelectorAll<HTMLElement>('[data-split-leaf]'),
      (el) => [el.dataset.splitLeaf, el.dataset.splitSlot ?? null])

    act(() => paneDropRef.current?.('l-b', 'd'))
    expect(layout()).toEqual([['l-a', 'a'], ['l-b', 'd'], ['l-c', 'c']])
    expect(pickers()).toHaveLength(0)

    act(() => paneDropRef.current?.('l-a', 'e'))
    expect(layout()).toEqual([['l-a', 'e'], ['l-b', 'd'], ['l-c', 'c']])
    expect(screen.queryByTestId('pane-a')).toBeNull()
    expect(screen.getByTestId('pane-e').dataset.focused).toBe('yes')
    expect(screen.getByTestId('pane-c').dataset.focused).toBe('no')
  })
})

describe('SessionGridView — Kiro sign-in on a signed-out row', () => {
  it('lets every pane offer Sign in unless the host withholds it (embedded or popout)', async () => {
    renderGrid('a')
    expect((await screen.findByTestId('pane-a')).getAttribute('data-no-sign-in')).toBe('no')
  })

  it('hands the host\u2019s noSignIn to every pane', async () => {
    renderWithProviders(<SessionGridView onClose={vi.fn()} onCollapse={vi.fn()} seedSlot="a" noSignIn />)
    expect((await screen.findByTestId('pane-a')).getAttribute('data-no-sign-in')).toBe('yes')
  })
})
