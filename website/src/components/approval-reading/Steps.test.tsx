import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { MoreBelow } from './MoreBelow'
import { Steps } from './Steps'
import { headline } from './words'
import type { ApprovalReading, ReadingStep } from './types'

const step: ReadingStep = {
  title: { k: 's.run_script', a: { name: 'clean.sh' } },
  lines: [],
  bad: true,
  scripts: [{ name: 'clean.sh', blocks: [{ title: { k: 's.define', a: { name: 'quiet' } }, lines: [] }, { title: { k: 's.define', a: { name: 'gone' } }, lines: [], bad: true }] }],
}

describe('approval reading', () => {
  it('puts what a script removes above its code', () => {
    render(<Steps steps={[step]} />)
    expect(screen.getAllByTestId('approval-script-loss')).toHaveLength(1)
    expect(screen.getByTestId('approval-script-loss').textContent).toContain('gone')
  })

  it("shows a script step's warnings", () => {
    const warned: ReadingStep = { ...step, scripts: [{ name: 'a.py', blocks: [{ title: { k: 's.define', a: { name: 'x' } }, lines: [], notes: [{ k: 's.path_changed', a: { name: 'PATH' }, tone: 'warn' }] }] }] }
    render(<Steps steps={[warned]} />)
    expect(screen.getByText(/PATH/)).toBeTruthy()
  })

  it('names the verb once for the whole list', () => {
    const reading = { ok: true, steps: [], losses: [{ noun: 'server', count: 1 }, { noun: 'firewall_group', count: 1 }] } as unknown as Extract<ApprovalReading, { ok: true }>
    expect(headline(reading)).toBe('Delete 1 server and 1 firewall group')
  })
})

describe('more below', () => {
  /** A clipping box that ends at *edge*, around a reading that ends at 500. */
  const layout = (edge: () => number) => vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(function (this: Element) {
    return { top: 0, bottom: this.getAttribute('data-clip') === null ? 500 : edge() } as DOMRect
  })
  const card = <div data-clip="" style={{ overflowY: 'auto' }}><div><MoreBelow /></div></div>

  it('shows only while a clipping box cuts the reading off', () => {
    let edge = 200
    const spy = layout(() => edge)
    try {
      render(card)
      expect(screen.getByTestId('approval-more-below')).toBeTruthy()
      edge = 600
      act(() => { fireEvent.scroll(document) })
      expect(screen.queryByTestId('approval-more-below')).toBeNull()
    } finally {
      spy.mockRestore()
    }
  })

  it('measures again when content elsewhere changes', async () => {
    let edge = 600
    const spy = layout(() => edge)
    try {
      render(card)
      expect(screen.queryByTestId('approval-more-below')).toBeNull()
      edge = 200
      // Deep inside a neighbour, as a disclosure behind a boxless wrapper would be.
      const neighbour = document.body.appendChild(document.createElement('div'))
      neighbour.appendChild(document.createElement('div')).setAttribute('data-open', '')
      await waitFor(() => expect(screen.getByTestId('approval-more-below')).toBeTruthy())
      neighbour.remove()
    } finally {
      spy.mockRestore()
    }
  })
})
