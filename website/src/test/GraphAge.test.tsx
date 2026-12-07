import { render, screen, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { GraphAge } from '../pages/overview/memoryGraph/GraphAge'
import type { GraphLoadSteps } from '../pages/overview/memoryGraph/GraphLoading'

/** A fixed save time: the age's wording is not what these tests read. */
const SAVED_AT = 1_700_000_000_000
/** The server's catch-up as useGraphPicture words it: one current stage with its count. */
const catchUp = (count: string): GraphLoadSteps => ({
  title: 'Loading graph data', current: 'Laying out 99,999 memories',
  stages: [{ id: 'catchup', label: 'Laying out 99,999 memories', state: 'current', count, brief: count.replace(' of ', ' / ') }],
})
const age = (props: Partial<Parameters<typeof GraphAge>[0]> = {}) =>
  <GraphAge savedAt={SAVED_AT} refreshing={false} bar={null} onRefresh={() => {}} {...props} />

describe('GraphAge: the server\'s catch-up takes the age\'s place in the title row', () => {
  it('shows the stage and count on a desktop, the count with no word on a phone, both named by the full text, with no bar or row of their own', () => {
    render(age({ steps: catchUp('512 of 99,999'), bar: 512 / 99_999 }))
    const slot = screen.getByRole('progressbar', { name: 'Laying out 99,999 memories 512 of 99,999' })
    expect(slot.getAttribute('title')).toBe('Laying out 99,999 memories 512 of 99,999')
    expect(slot.getAttribute('aria-valuenow')).toBe('1')
    // The phone breakpoint is CSS: each form is in the page, one hidden by width.
    const [desktop, phone] = [...slot.children] as HTMLElement[]
    expect(desktop.className).toContain('max-md:hidden')
    expect(desktop.textContent).toBe('Laying out 99,999 memories512 of 99,999')
    expect(phone.className).toContain('md:hidden')
    expect(phone.className).not.toContain('max-md:hidden')
    expect(phone.textContent).toBe('512 / 99,999')
    expect(slot.className).toContain('tabular-nums')
    expect(screen.queryByText(/^Updated/)).toBeNull()
    expect(screen.queryByTestId('memory-graph-build')).toBeNull()
    expect(screen.getAllByRole('progressbar')).toHaveLength(1)
  })

  it('brings the age back when the catch-up ends, Refresh the same element at the row\'s end throughout', () => {
    const { rerender } = render(age({ steps: catchUp('99,998 of 99,999'), bar: 0.99 }))
    const refresh = screen.getByTestId('memory-graph-refresh')
    expect(refresh.className).toContain('ml-auto')
    rerender(age({ steps: null }))
    expect(screen.getByTestId('memory-graph-refresh')).toBe(refresh)
    expect(screen.queryByTestId('memory-graph-catch-up')).toBeNull()
    expect(within(screen.getByTestId('memory-graph-age')).getByText(/^Updated/)).toBeTruthy()
    expect(screen.queryByRole('progressbar')).toBeNull()
  })

  it('keeps the bar under the row for a read a person asked for, catch-up stage and all', () => {
    render(age({ refreshing: true, steps: catchUp('512 of 99,999'), bar: 0.2 }))
    expect(screen.queryByTestId('memory-graph-catch-up')).toBeNull()
    expect(screen.getByText(/^Updated/)).toBeTruthy()
    expect(screen.getByTestId('memory-graph-build')).toBeTruthy()
  })

  it('takes its own row under the title on a phone in every state, so the controls under it never move', () => {
    const ROW = 'max-md:basis-full'
    const { rerender } = render(age({ savedAt: SAVED_AT }))
    const group = screen.getByTestId('memory-graph-age')
    expect(group.className.split(' ')).toContain(ROW)
    // An older picture ("Updated 1 min. ago") and a catch-up in the age's place keep the same row.
    rerender(age({ savedAt: SAVED_AT - 90_000 }))
    expect(screen.getByTestId('memory-graph-age')).toBe(group)
    expect(group.className.split(' ')).toContain(ROW)
    rerender(age({ steps: catchUp('512 of 99,999'), bar: 0.01 }))
    expect(screen.getByTestId('memory-graph-age')).toBe(group)
    expect(group.className.split(' ')).toContain(ROW)
  })
})
