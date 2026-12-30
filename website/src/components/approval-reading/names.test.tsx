import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render as draw, screen } from '@testing-library/react'
import type { ReactElement } from 'react'
import { describe, expect, it } from 'vitest'
import { Steps } from './Steps'

const render = (ui: ReactElement) => draw(<QueryClientProvider client={new QueryClient()}>{ui}</QueryClientProvider>)

describe('a name in a line', () => {
  it('keeps what is written out beside a variable', () => {
    render(<Steps steps={[{ title: { k: 's.delete_tree', a: { path: '/, $X, /srv/$Y' } }, lines: [], bad: true }]} />)
    expect(screen.getByText(/delete \/, something named only when it runs \(X\), and \/srv\/\(a value named/)).toBeTruthy()
  })

  it('never quotes a shell variable in a sentence', () => {
    render(<Steps steps={[{ title: { k: 's.delete_tree', a: { path: '$DIR' } }, lines: [], bad: true }]} />)
    expect(screen.getByText(/Permanently delete something named only when it runs \(DIR\)/)).toBeTruthy()
  })
  it('words a name that could not be written out', () => {
    render(<Steps steps={[
      { title: { k: 'd.find', a: { what: '\u0001ext .log', path: '\u0001here' } }, lines: [] },
      { title: { k: 'd.copy_to', a: { path: '\u0001many 4', to: '\u0001long' } }, lines: [] },
    ]} />)
    expect(screen.getByText('Find .log files in this folder')).toBeTruthy()
    expect(screen.getByText('Copy 4 items (listed below) to a long name (shown below)')).toBeTruthy()
  })
})
