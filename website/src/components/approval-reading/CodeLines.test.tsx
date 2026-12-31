import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { CodeLines, placeTip } from './CodeLines'
import { PreviewHostCtx } from './preview'

const device = vi.hoisted(() => ({ touch: false }))
vi.mock('../../hooks/useIsTouchDevice', () => ({ useIsTouchDevice: () => device.touch }))

describe('CodeLines', () => {
  it('keeps a flag whole and lets a path break at its slashes, without changing the text', () => {
    const text = 'tar -czf /tmp/a-b/c.tgz'
    render(<QueryClientProvider client={new QueryClient()}><CodeLines lines={[{ n: 1, indent: false, segs: [{ t: text }] }]} /></QueryClientProvider>)
    const line = screen.getByTestId('approval-line')
    expect(line.textContent).toBe(text)
    expect([...line.querySelectorAll('.whitespace-nowrap')].map(w => w.textContent)).toEqual(['-czf', 'a-b/'])
    expect(line.querySelectorAll('wbr')).toHaveLength(3)
  })
})

const box = (left: number, top: number, width: number, height: number) =>
  ({ left, top, width, height, right: left + width, bottom: top + height }) as DOMRect

/** jsdom lays nothing out, so each element is given its box. */
function el(rect: DOMRect, rects: DOMRect[] = [rect]) {
  const node = document.createElement('div')
  node.getBoundingClientRect = () => rect
  node.getClientRects = () => rects as unknown as DOMRectList
  return node
}

function place(part: DOMRect[], tipWidth: number, cardBottom = 600) {
  const card = el(box(0, 0, 300, cardBottom))
  card.style.overflowY = 'auto'
  const row = el(box(10, 100, 280, 20))
  const tip = el(box(0, 0, tipWidth, 24))
  card.append(row)
  document.body.append(card)
  placeTip(row, el(part[0], part), tip)
  card.remove()
  return [tip.style.left, tip.style.top]
}

describe('placeTip', () => {
  it('sits under the part', () => {
    expect(place([box(110, 100, 40, 20)], 100)).toEqual(['100px', '22px'])
  })

  it('stays inside the card for a part at the right edge', () => {
    expect(place([box(260, 100, 30, 20)], 100)).toEqual(['180px', '22px'])
  })

  it('goes under the last line of a part that wraps', () => {
    expect(place([box(200, 100, 90, 20), box(40, 120, 50, 20)], 100)).toEqual(['30px', '42px'])
  })

  it('goes above the part when the card would cut it off below', () => {
    expect(place([box(110, 100, 40, 20)], 100, 130)).toEqual(['100px', '-26px'])
  })
})

const parts = () => screen.getAllByTestId('approval-part')
const tipText = () => screen.queryByRole('tooltip')?.textContent ?? ''

function draw(segs: { t: string; k?: string; p?: string }[], host: { onFileOpen: (p: string) => void } | null = null) {
  return render(
    <QueryClientProvider client={new QueryClient()}>
      <PreviewHostCtx.Provider value={host && { slot: 's1', ...host }}><CodeLines lines={[{ n: 1, segs }]} /></PreviewHostCtx.Provider>
    </QueryClientProvider>,
  )
}

describe('a part of a line', () => {
  afterEach(() => { cleanup(); device.touch = false; vi.unstubAllGlobals() })

  it('shows its meaning on hover, on Enter and on click, and closes on Escape', () => {
    draw([{ t: 'cat', k: 'p.cat' }])
    fireEvent.mouseEnter(parts()[0])
    expect(tipText()).not.toBe('')
    fireEvent.mouseLeave(parts()[0])
    expect(tipText()).toBe('')
    for (const key of ['Enter', ' ']) {
      fireEvent.keyDown(parts()[0], { key })
      expect(tipText()).not.toBe('')
      fireEvent.keyDown(parts()[0], { key: 'Escape' })
      expect(tipText()).toBe('')
    }
    fireEvent.click(parts()[0])
    expect(tipText()).not.toBe('')
    fireEvent.blur(parts()[0])
    expect(tipText()).toBe('')
  })

  it('opens a path from the keyboard, and keeps the popover for one with nothing to open', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(null, { status: 404, headers: { 'X-Path-Kind': 'missing' } })))
    const onFileOpen = vi.fn()
    draw([{ t: 'notes.txt', p: '/w/notes.txt' }], { onFileOpen })
    fireEvent.keyDown(parts()[0], { key: 'Enter' })
    await waitFor(() => expect(tipText()).toContain('does not exist'))
    expect(onFileOpen).not.toHaveBeenCalled()
  })

  it('on touch, shows the file first and opens it from the button', async () => {
    device.touch = true
    vi.stubGlobal('fetch', vi.fn(async (_url: string, init?: RequestInit) =>
      init?.method === 'HEAD' ? new Response(null, { status: 200, headers: { 'X-Path-Kind': 'file' } }) : new Response('one\n')))
    const onFileOpen = vi.fn()
    draw([{ t: 'notes.txt', p: '/w/notes.txt' }], { onFileOpen })
    fireEvent.focus(parts()[0])
    expect(screen.queryByRole('tooltip')).toBeNull()
    fireEvent.click(parts()[0])
    fireEvent.click(await screen.findByRole('button', { name: 'Open' }))
    await waitFor(() => expect(onFileOpen).toHaveBeenCalledWith('/w/notes.txt'))
  })

  it('on touch, gives a near miss to the closest part and ignores a far one', () => {
    device.touch = true
    draw([{ t: '|', k: 'p.cat' }, { t: ' ' }, { t: '>', k: 'p.cat' }])
    const [left, right] = parts()
    left.getClientRects = () => [box(0, 0, 8, 20)] as unknown as DOMRectList
    right.getClientRects = () => [box(100, 0, 8, 20)] as unknown as DOMRectList
    const line = screen.getByTestId('approval-line')
    fireEvent.click(line, { clientX: 400, clientY: 10 })
    expect(screen.queryByRole('tooltip')).toBeNull()
    fireEvent.click(line, { clientX: 90, clientY: 10 })
    expect(right.getAttribute('aria-describedby')).not.toBeNull()
    expect(left.getAttribute('aria-describedby')).toBeNull()
  })
})
