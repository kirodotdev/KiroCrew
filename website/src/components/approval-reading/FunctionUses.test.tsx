import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render as draw, screen, fireEvent } from '@testing-library/react'
import type { ReactElement } from 'react'
import { describe, expect, it } from 'vitest'
import { Steps } from './Steps'
import type { ReadingStep } from './types'

const render = (ui: ReactElement) => draw(<QueryClientProvider client={new QueryClient()}>{ui}</QueryClientProvider>)

const def = (uses: ReadingStep['uses']): ReadingStep => ({ title: { k: 's.function_all' }, lines: [{ n: 1, segs: [{ t: 'q() { "$@" &>/dev/null; }' }] }], uses })
const call: ReadingStep = { title: { k: 'p.ls', q: 'all' }, lines: [{ n: 2, segs: [{ t: 'q ls' }] }] }

describe('a function that only runs what it is given', () => {
  it('lights the row of its use', () => {
    render(<Steps steps={[def([{ text: 'q ls', step: 1 }]), call]} />)
    expect(screen.getByText('List files, output hidden')).toBeTruthy()
    const chip = screen.getByText('q ls', { selector: 'code' })
    expect(document.querySelectorAll('[data-lit]')).toHaveLength(0)
    fireEvent.mouseEnter(chip)
    expect(document.querySelectorAll('[data-lit]')).toHaveLength(1)
    fireEvent.mouseLeave(chip)
    expect(document.querySelectorAll('[data-lit]')).toHaveLength(0)
  })

  it('counts several uses and says when there is none', () => {
    render(<Steps steps={[def([{ text: 'q ls', step: 1 }, { text: 'q ls', step: 1 }]), def([])]} />)
    expect(screen.getByText('Used 2 times below')).toBeTruthy()
    expect(screen.getByText('Not used here')).toBeTruthy()
  })

  it('keeps what is written out beside a variable', () => {
    render(<Steps steps={[{ title: { k: 's.delete_tree', a: { path: '/, $X, /srv/$Y' } }, lines: [], bad: true }]} />)
    expect(screen.getByText(/delete \/, \(name set while it runs\), \/srv\/\(name set/)).toBeTruthy()
  })

  it('never quotes a shell variable in a sentence', () => {
    render(<Steps steps={[{ title: { k: 's.delete_tree', a: { path: '$DIR' } }, lines: [], bad: true }]} />)
    expect(screen.getByText(/Permanently delete \(name set while it runs\)/)).toBeTruthy()
  })
})
