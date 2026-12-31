import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { MoreBelow } from './MoreBelow'
import { Steps } from './Steps'
import { confirmText } from './words'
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

  const plain: ReadingStep = { title: { k: 's.define', a: { name: 'first' } }, lines: [] }

  it("boxes each step's command and leaves its words outside", () => {
    render(<Steps steps={[plain, { ...plain, title: { k: 's.define', a: { name: 'second' } } }]} />)
    const boxes = screen.getAllByTestId('approval-code')
    expect(boxes).toHaveLength(2)
    for (const box of boxes) {
      expect(box.className.split(' ')).toContain('border')
      expect(box.textContent).toBe('')
    }
    // Unprefixed classes are the stacked layout: no surface around a step's words.
    const list = screen.getAllByTestId('approval-step')[0].parentElement!
    expect(list.className.split(' ').filter(c => /^(bg-|border)/.test(c))).toEqual([])
  })

  it('marks only the deleting step, with its title for the cue', () => {
    render(<Steps steps={[plain, step]} />)
    const rows = screen.getAllByTestId('approval-step')
    expect(rows.map(li => li.getAttribute('data-bad') !== null)).toEqual([false, true])
    expect(rows[1].parentElement).toBe(rows[0].parentElement)
    expect(rows.some(li => li.className.includes('border-l'))).toBe(false)
  })

  it('names the verb once for the whole list', () => {
    const reading = { ok: true, steps: [], losses: [{ noun: 'server', count: 1 }, { noun: 'firewall_group', count: 1 }] } as unknown as Extract<ApprovalReading, { ok: true }>
    expect(confirmText(reading)).toBe('delete 1 server and 1 firewall group')
  })
})

describe('more below', () => {
  /** A clipping box that ends at *edge*, around a reading that ends at 500. */
  const layout = (edge: () => number) => vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(function (this: Element) {
    return { top: 0, bottom: this.getAttribute('data-clip') === null ? 500 : edge() } as DOMRect
  })
  const card = <div data-clip="" style={{ overflowY: 'auto' }}><div><MoreBelow /></div></div>

  it('stays out of sight while it would cover the view switch', () => {
    let edge = 40
    const spy = vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(function (this: Element) {
      if (this.hasAttribute('data-reading-head')) return { top: 0, bottom: 30 } as DOMRect
      return { top: 0, bottom: this.getAttribute('data-clip') === null ? 500 : edge } as DOMRect
    })
    const head = <div data-clip="" style={{ overflowY: 'auto' }}><div><div data-reading-head="" /><MoreBelow /></div></div>
    try {
      const { unmount } = render(head)
      expect(screen.getByTestId('approval-more-below').className).toContain('invisible')
      unmount()
      edge = 200
      render(head)
      expect(screen.getByTestId('approval-more-below').className).not.toContain('invisible')
    } finally {
      spy.mockRestore()
    }
  })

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

  it('moves on by part of a page, not to the end', () => {
    const spy = layout(() => 200)
    try {
      const { container } = render(card)
      const box = container.querySelector<HTMLElement>('[data-clip]')!
      Object.defineProperties(box, { scrollHeight: { value: 900 }, clientHeight: { value: 200 } })
      const scrollBy = vi.fn()
      box.scrollBy = scrollBy
      fireEvent.click(screen.getByTestId('approval-more-below'))
      expect(scrollBy).toHaveBeenCalledWith({ top: 160 })
    } finally {
      spy.mockRestore()
    }
  })

  it('names a hidden line with no description as one down there', () => {
    const spy = vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(function (this: Element) {
      if (this.hasAttribute('data-warn')) return { top: 300, bottom: 360 } as DOMRect
      return { top: 0, bottom: this.hasAttribute('data-clip') ? 200 : 500 } as DOMRect
    })
    try {
      render(<div data-clip="" style={{ overflowY: 'auto' }}><div><div data-warn="No description for this line" /><div data-warn="Uses the network" /><MoreBelow /></div></div>)
      expect(screen.getByTestId('approval-more-below').textContent).toBe('More below · A line there has no explanation')
    } finally {
      spy.mockRestore()
    }
  })

  it('brings the losing step into view, clear of the bar', () => {
    const spy = vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(function (this: Element) {
      if (this.hasAttribute('data-bad')) return { top: 300, bottom: 360 } as DOMRect
      return { top: 0, bottom: this.hasAttribute('data-clip') ? 200 : 500 } as DOMRect
    })
    const scrollIntoView = vi.fn()
    Element.prototype.scrollIntoView = scrollIntoView
    try {
      render(<div data-clip="" style={{ overflowY: 'auto' }}><div><Steps steps={[step]} /><MoreBelow /></div></div>)
      const cue = screen.getByTestId('approval-more-below')
      // A real button, named by the loss it leads to.
      expect(cue.tagName).toBe('BUTTON')
      expect(cue.textContent).toBe(`More below · ${screen.getByTestId('approval-step').getAttribute('data-bad')}`)
      fireEvent.click(cue)
      const losing = screen.getByTestId('approval-step')
      expect(scrollIntoView.mock.contexts).toEqual([losing])
      expect(scrollIntoView).toHaveBeenCalledWith({ block: 'nearest' })
      // Without the margin the bar sits on the step it just brought up.
      expect(losing.className).toContain('scroll-mb-12')
    } finally {
      delete (Element.prototype as { scrollIntoView?: unknown }).scrollIntoView
      spy.mockRestore()
    }
  })

  it('measures again for a change in its own box, and not for one elsewhere', async () => {
    let edge = 600
    const spy = layout(() => edge)
    const nextFrame = () => act(() => new Promise<void>(done => { requestAnimationFrame(() => done()) }))
    const outside = document.body.appendChild(document.createElement('div'))
    try {
      const { container } = render(card)
      edge = 200
      spy.mockClear()
      outside.appendChild(document.createElement('div'))
      await nextFrame()
      expect(spy).not.toHaveBeenCalled()
      // Deep inside a sibling, as a disclosure behind a boxless wrapper would be.
      const sibling = document.createElement('div')
      sibling.appendChild(document.createElement('div'))
      container.querySelector('[data-clip]')!.append(sibling)
      await waitFor(() => expect(screen.getByTestId('approval-more-below')).toBeTruthy())
    } finally {
      outside.remove()
      spy.mockRestore()
    }
  })
})
