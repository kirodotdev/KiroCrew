import { afterEach, expect, it, vi } from 'vitest'
import { setViewedThreadSlot, _resetViewedThreadForTests } from '../../lib/viewedThread'
import { __resetPaneDraftsForTests, readPaneDraft } from '../../utils/chatPaneDrafts'
import { stageDashboardDraft } from './crewDashboardStage'

function showChat(slot: string) {
  setViewedThreadSlot(slot)
  const pane = document.createElement('div')
  pane.dataset.chatPane = 'focused'
  pane.dataset.paneSlot = slot
  const input = pane.appendChild(document.createElement('textarea'))
  input.dataset.composerInput = ''
  document.body.replaceChildren(pane)
  return input
}

afterEach(() => {
  document.body.replaceChildren()
  _resetViewedThreadForTests()
  __resetPaneDraftsForTests()
  vi.useRealTimers()
})

it('reveals the Bot composer that received the Dashboard draft', () => {
  vi.useFakeTimers()
  const input = showChat('member-momo')
  stageDashboardDraft('member-momo', 'Refresh the board', false)
  vi.advanceTimersToNextFrame()
  expect(readPaneDraft('member-momo').text).toBe('Refresh the board')
  expect(input).toHaveFocus()
})

it.each([false, true])('restores a late refusal to the original chat without focusing another (keep=%s)', keep => {
  vi.useFakeTimers()
  const other = showChat('member-other')
  stageDashboardDraft('member-momo', 'Refresh the board', keep)
  vi.advanceTimersToNextFrame()
  expect(readPaneDraft('member-momo').text).toBe('Refresh the board')
  expect(readPaneDraft('member-other').text).toBe('')
  expect(other).not.toHaveFocus()
})
