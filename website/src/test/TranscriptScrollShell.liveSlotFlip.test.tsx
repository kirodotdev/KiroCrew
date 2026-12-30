/**
 * A layout flip (the top-down setting, or the phone gate that turns it off)
 * swaps which wrapper holds the live slot. The shell keys the live wrapper so
 * React moves it between the leading and trailing positions instead of
 * re-creating it: a re-created wrapper remounts every live-slot member and
 * drops its state, such as a half-written survey answer.
 */
import { describe, it, expect } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import React, { useEffect, useState } from 'react'
import TranscriptScrollShell from '../pages/chat/TranscriptScrollShell'
import { initI18n } from '../i18n'

initI18n('en')

const ref = () => ({ current: null as HTMLDivElement | null })

function StatefulLiveMember({ mounts }: { mounts: { count: number } }) {
  const [text, setText] = useState('')
  useEffect(() => {
    mounts.count += 1
  }, [mounts])
  return <input aria-label="Feedback" data-testid="live-input" value={text} onChange={(e) => setText(e.target.value)} />
}

function setup() {
  const mounts = { count: 0 }
  const scrollerRef = ref()
  const virt = { topSentinelRef: ref(), bottomSentinelRef: ref(), leadingRef: ref(), trailingRef: ref(), offsetBefore: 0, offsetAfter: 0 }
  // Same swap ChatTranscriptView makes: the live slot goes above the rows in
  // the top-down layout and below them otherwise, and the header spacer
  // shows only in the bottom layout.
  const liveSlot = <><StatefulLiveMember mounts={mounts} /></>
  const historySlot = <><div data-testid="history" /></>
  const shell = (topDown: boolean) => (
    <TranscriptScrollShell
      scrollerRef={scrollerRef}
      onScroll={() => {}}
      virt={virt}
      headerSpacer={!topDown}
      liveEdgeAtTop={topDown}
      aboveRows={topDown ? liveSlot : historySlot}
      belowRows={topDown ? historySlot : liveSlot}
    >
      <div data-testid="rows" />
    </TranscriptScrollShell>
  )
  return { mounts, scrollerRef, virt, shell }
}

function expectLayout(scroller: HTMLDivElement, virt: ReturnType<typeof setup>['virt'], topDown: boolean) {
  const input = screen.getByTestId('live-input')
  const history = screen.getByTestId('history')
  const kids = Array.from(scroller.children)
  const topIdx = kids.indexOf(virt.topSentinelRef.current!)
  const bottomIdx = kids.indexOf(virt.bottomSentinelRef.current!)
  const trailing = scroller.querySelector('[data-vc-trailing]') as HTMLElement
  expect(virt.trailingRef.current).toBe(trailing)
  expect(kids.indexOf(trailing)).toBeGreaterThan(bottomIdx)
  if (topDown) {
    const leading = scroller.querySelector('[data-vc-leading]') as HTMLElement
    expect(leading).toBeTruthy()
    expect(virt.leadingRef.current).toBe(leading)
    expect(leading.contains(input)).toBe(true)
    expect(trailing.contains(history)).toBe(true)
    expect(kids.indexOf(leading)).toBeLessThan(topIdx)
  } else {
    expect(scroller.querySelector('[data-vc-leading]')).toBeNull()
    expect(virt.leadingRef.current).toBeNull()
    expect(trailing.contains(input)).toBe(true)
    // History sits bare above the top sentinel, as before the top-down layout.
    expect(history.parentElement).toBe(scroller)
    expect(kids.indexOf(history)).toBeLessThan(topIdx)
  }
}

describe('TranscriptScrollShell live slot across a layout flip', () => {
  it.each([
    ['bottom layout first', false],
    ['top-down layout first', true],
  ])('keeps the live member mounted with its state (%s)', (_name, startTopDown) => {
    const { mounts, scrollerRef, virt, shell } = setup()
    const { rerender } = render(shell(startTopDown))
    expectLayout(scrollerRef.current!, virt, startTopDown)
    fireEvent.change(screen.getByTestId('live-input'), { target: { value: 'half-written answer' } })

    rerender(shell(!startTopDown))
    expectLayout(scrollerRef.current!, virt, !startTopDown)
    rerender(shell(startTopDown))
    expectLayout(scrollerRef.current!, virt, startTopDown)

    expect(mounts.count).toBe(1)
    expect((screen.getByTestId('live-input') as HTMLInputElement).value).toBe('half-written answer')
  })
})
