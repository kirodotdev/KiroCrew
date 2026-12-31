import { describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'
import { CardChart } from './CardChart'

describe('CardChart', () => {
  it('tells passed from failed by sign and word, not by colour alone', () => {
    render(<CardChart chart={{ type: 'checks', rows: [{ name: 'License scan', state: 'bad', note: 'no file' }, { name: 'Build', state: 'ok' }] }} />)
    const [bad, ok] = screen.getAllByRole('listitem')
    expect(bad.textContent).toBe('License scan: Failed. no file')
    expect(ok.textContent).toBe('Build: Passed. ')
    const sign = (li: HTMLElement) => li.querySelector('svg')!.innerHTML
    expect(sign(bad)).not.toBe(sign(ok))
  })

  it('puts a note under its name where the card is narrow', () => {
    render(<CardChart chart={{ type: 'checks', rows: [{ name: 'License scan', state: 'bad', note: 'no file' }] }} />)
    expect(screen.getByRole('list')).toHaveClass('@container')
    expect(screen.getByText('no file')).toHaveClass('@max-[250px]:col-start-2', '@max-[250px]:col-span-2')
  })

  it('shows a long name whole, wrapped only where a word ends', () => {
    const lines = (c: HTMLElement, name: string) => {
      const el = [...c.querySelectorAll<HTMLElement>('span')].find(e => e.textContent?.startsWith(name) && e.querySelector('wbr'))
      expect(el).toHaveClass('break-keep', 'wrap-break-word')
      return el?.innerHTML.replace(/<span.*/, '').split('<wbr>')
    }
    const name = '每天夜里的数据导入'
    const words = [...new Intl.Segmenter('zh', { granularity: 'word' }).segment(name)].map(w => w.segment)
    expect(lines(render(<CardChart chart={{ type: 'timeline', rows: [{ name, from: '09:00', to: '11:00' }] }} />).container, name)).toEqual(words)
    expect(lines(render(<CardChart chart={{ type: 'checks', rows: [{ name, state: 'ok' }] }} />).container, name)).toEqual(words)
    expect(lines(render(<CardChart chart={{ type: 'checks', rows: [{ name: 'customer_orders_export', state: 'ok' }] }} />).container, 'customer')).toEqual(['customer_', 'orders_', 'export'])
    // No name in any chart is cut.
    expect(document.querySelector('.truncate, .line-clamp-1, .line-clamp-2')).toBeNull()
  })

  it('keeps a bar level with the middle of its name, however many lines that takes', () => {
    const { container } = render(<CardChart chart={{ type: 'timeline', rows: [{ name: 'Nightly data import', from: '09:00', to: '11:00' }] }} />)
    const bar = container.querySelector('[data-bar]')
    expect(bar).toHaveClass('top-1/2', '-translate-y-1/2')
    expect(bar?.parentElement).toHaveClass('min-h-[28px]')
    expect(bar?.parentElement?.className).not.toMatch(/(^| )h-/)
  })

  it('says which values are over the limit as it is now', () => {
    const { container } = render(<CardChart chart={{ type: 'scale', unit: 'MB', limit: 10, to: 50, values: [4, 14] }} />)
    expect(container.querySelector('p')?.textContent).toBe('4 MB, 14 MB (Over the current limit)')
    for (const text of ['Limit now: 10 MB', 'New limit: 50 MB', 'Over the current limit']) expect(screen.getByText(text)).toBeInTheDocument()
  })

  it('never reads a value over the limit as the limit itself', () => {
    const { container } = render(<CardChart chart={{ type: 'scale', unit: 's', limit: 0.0002, values: [0.0003] }} />)
    expect(container.querySelector('p')?.textContent).toBe('0.0003 s (Over the current limit)')
    expect(screen.getByText('Limit now: 0.0002 s')).toBeInTheDocument()
    expect([...container.querySelectorAll('.bg-danger.absolute')].map(p => p.textContent)).toEqual(['0.0003', '0.0003'])
    expect(screen.getAllByText('0.0004 s')).toHaveLength(2)
    const near = render(<CardChart chart={{ type: 'scale', limit: 10, to: 10.00002, values: [1 / 3, 10.00001] }} />).container
    expect(near.querySelector('p')?.textContent).toBe('0.33333, 10.00001 (Over the current limit)')
    expect(screen.getByText('New limit: 10.00002')).toBeInTheDocument()
  })

  it('puts a value just over the limit on its own row', () => {
    const pills = (c: HTMLElement) => [...c.querySelector('[aria-hidden]')!.querySelectorAll<HTMLElement>('.rounded-full.absolute')].map(p => [p.textContent, p.style.top])
    expect(pills(render(<CardChart chart={{ type: 'scale', limit: 100, values: [99, 101] }} />).container)).toEqual([['99', '8px'], ['101', '30px']])
    expect(pills(render(<CardChart chart={{ type: 'scale', limit: 100, values: [20, 190] }} />).container).map(p => p[1])).toEqual(['8px', '8px'])
    // Long ones stay whole inside the frame: held in by half their own width, not by a fixed 12 px.
    const [[, top], [text]] = pills(render(<CardChart chart={{ type: 'scale', unit: 'requests', limit: 999_000, values: [998_000, 999_999] }} />).container)
    expect([top, text]).toEqual(['8px', '999,999'])
  })

  it('names the clash once, where the overlap starts', () => {
    render(<CardChart chart={{ type: 'timeline', rows: [{ name: 'A', from: '09:00', to: '11:00' }, { name: 'B', from: '10:00', to: '10:30' }] }} />)
    expect(screen.getAllByText(/^Clash at/).map(e => e.textContent)).toEqual(['Clash at 10:00'])
  })

  it('has no legend for what is not there', () => {
    render(<CardChart chart={{ type: 'scale', limit: 10, values: [4] }} />)
    expect(screen.queryByText(/After|Over/)).toBeNull()
  })

  it('draws the clash filled and the free slot as an outline', () => {
    const { container } = render(<CardChart chart={{ type: 'timeline', rows: [{ name: 'Backup', from: '23:00', to: '00:40' }, { name: 'Deploy', from: '23:00', to: '23:30', move_to: '02:00' }] }} />)
    expect([...container.querySelectorAll('[data-bar]')].map(b => b.getAttribute('data-bar'))).toEqual(['plain', 'clash', 'free'])
    expect(screen.getByText('Clash at 23:00')).toBeInTheDocument()
    expect(screen.getByText('Free at 02:00')).toBeInTheDocument()
  })
})
