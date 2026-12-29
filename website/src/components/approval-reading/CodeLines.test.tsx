import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { CodeLines, placeTip } from './CodeLines'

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
