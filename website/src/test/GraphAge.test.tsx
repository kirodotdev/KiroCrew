import { render, screen, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { GraphAge } from '../pages/overview/memoryGraph/GraphAge'
import type { GraphLoadSteps } from '../pages/overview/memoryGraph/GraphLoading'

/** A fixed save time: the age's wording is not what these tests read. */
const SAVED_AT = 1_700_000_000_000
/** The server's catch-up as useGraphPicture words it: one current stage, its words
 *  alone when nobody waits on it, with rows placed when a read waits on it. */
const catchUp = (count?: string): GraphLoadSteps => ({
  title: 'Loading graph data', current: 'Placing 99,999 new memories',
  stages: [{ id: 'catchup', label: 'Placing 99,999 new memories', state: 'current', ...(count ? { count } : {}) }],
})
const age = (props: Partial<Parameters<typeof GraphAge>[0]> = {}) =>
  <GraphAge savedAt={SAVED_AT} refreshing={false} bar={null} onRefresh={() => {}} {...props} />

describe('GraphAge: the server\'s catch-up takes the age\'s place in the title row', () => {
  it('shows the catch-up as its words alone, the same on a phone and a desktop: no count, no bar, never cut', () => {
    render(age({ steps: catchUp() }))
    const slot = screen.getByTestId('memory-graph-catch-up')
    expect(slot.textContent).toBe('Placing 99,999 new memories')
    // One form for every width, and no part of it hidden by a breakpoint.
    expect(slot.children).toHaveLength(0)
    expect(slot.className.split(' ')).not.toEqual(expect.arrayContaining(['hidden']))
    expect(slot.className.split(' ')).not.toContain('truncate')
    expect(slot.className.split(' ')).toContain('whitespace-normal')
    // Where the words do not fit beside Refresh, the row wraps instead of cutting them.
    expect(screen.getByTestId('memory-graph-age').className.split(' ')).toContain('flex-wrap')
    expect(screen.queryByText(/^Updated/)).toBeNull()
    expect(screen.queryByText(/ of /)).toBeNull()
    expect(screen.queryByRole('progressbar')).toBeNull()
  })

  it('brings the age back when the catch-up ends, Refresh the same element, whole, throughout', () => {
    const { rerender } = render(age({ steps: catchUp('99,998 of 99,999'), bar: 0.99 }))
    const refresh = screen.getByTestId('memory-graph-refresh')
    expect(refresh.className.split(' ')).toContain('shrink-0')
    rerender(age({ steps: null }))
    expect(screen.getByTestId('memory-graph-refresh')).toBe(refresh)
    expect(screen.queryByTestId('memory-graph-catch-up')).toBeNull()
    expect(within(screen.getByTestId('memory-graph-age')).getByText(/^Updated/)).toBeTruthy()
    expect(screen.queryByRole('progressbar')).toBeNull()
  })

  it('shows a read a person asked for in the slot with its 2 px bar, catch-up stage and all, and no stage list', () => {
    render(age({ refreshing: true, steps: catchUp('512 of 99,999'), bar: 0.2 }))
    expect(screen.queryByTestId('memory-graph-catch-up')).toBeNull()
    expect(screen.getByTestId('memory-graph-age-stage').textContent).toBe('Placing 99,999 new memories')
    expect(screen.getByTestId('memory-graph-age-count').textContent).toBe('512 of 99,999')
    expect(screen.queryByTestId('memory-graph-build')).toBeNull()
    const bar = screen.getByRole('progressbar')
    expect(bar.closest('.absolute')!.className.split(' ')).toEqual(expect.arrayContaining(['bottom-0', '[&_[role=progressbar]]:h-0.5']))
  })

  it('keeps one row of one height in every state: no line is added under it', () => {
    const { rerender } = render(age({ savedAt: SAVED_AT }))
    const group = screen.getByTestId('memory-graph-age')
    const classes = () => group.className.split(' ')
    expect(classes()).toEqual(expect.arrayContaining(['min-w-0', 'max-w-full']))
    expect(classes()).not.toContain('flex-col')
    // An older picture, a catch-up in the age's place and a read keep the same element.
    rerender(age({ savedAt: SAVED_AT - 90_000 }))
    expect(screen.getByTestId('memory-graph-age')).toBe(group)
    rerender(age({ steps: catchUp('512 of 99,999'), bar: 0.01 }))
    expect(screen.getByTestId('memory-graph-age')).toBe(group)
    rerender(age({ refreshing: true, steps: catchUp('512 of 99,999'), bar: 0.01 }))
    expect(screen.getByTestId('memory-graph-age')).toBe(group)
    expect(group.children).toHaveLength(3)
    expect(classes()).not.toContain('flex-col')
  })
})
