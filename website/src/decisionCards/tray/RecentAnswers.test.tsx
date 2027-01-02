import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, renderHook, screen, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, useLocation } from 'react-router-dom'
import '../../i18n/all'
import { recentAnswersQuery, type RecentAnswer } from '../../api/decisionCards'
import { NavigationLeaveGuardProvider, useRegisterNavigationLeaveGuard, type NavigationLeaveGuard } from '../../components/NavigationLeaveGuard'
import { clearMessageJump, hasMessageJumpFor, usePendingMessageJump } from '../../lib/pendingMessageJump'
import { RecentAnswers } from './RecentAnswers'

vi.mock('../BotFace', () => ({ BotFace: () => null, useBots: () => (b: { owner_name: string }) => ({ seed: b.owner_name, name: `${b.owner_name} Bot` }) }))

const row = (over: Partial<RecentAnswer>): RecentAnswer => ({ slot: 'member-ada', owner_name: 'Ada', title: 'Ship it?', how: 'picked', answer: 'Ship', ts: '2026-12-01T00:00:00+00:00', mid: 'm1', waiting: false, ...over })
const Where = () => <output data-testid="where">{useLocation().pathname + useLocation().search}</output>
const onGo = vi.fn()
const Page = ({ guard }: { guard: NavigationLeaveGuard }) => { useRegisterNavigationLeaveGuard(guard); return null }

function show(answers: RecentAnswer[] | Error, guard: NavigationLeaveGuard = () => true) {
  const read = vi.spyOn(recentAnswersQuery, 'queryFn').mockImplementation(() => (answers instanceof Error ? Promise.reject(answers) : Promise.resolve(answers)))
  render(<QueryClientProvider client={new QueryClient()}><MemoryRouter><NavigationLeaveGuardProvider><Page guard={guard} /><RecentAnswers reduced onGo={onGo} /><Where /></NavigationLeaveGuardProvider></MemoryRouter></QueryClientProvider>)
  return read
}
const press = () => fireEvent.click(screen.getByRole('button', { name: 'Recently answered' }))

describe('the cards answered last', () => {
  beforeEach(() => { onGo.mockClear(); clearMessageJump(null) })
  afterEach(cleanup)

  it('reads nothing until the clock is pressed, and again at each opening', async () => {
    const read = show([row({})])
    expect(read).not.toHaveBeenCalled()
    press()
    await screen.findByText('Ship it?')
    press()
    press()
    await screen.findByText('Ship it?')
    expect(read).toHaveBeenCalledTimes(2)
  })

  it('keeps the last list up while a later opening reads, then shows the new one', async () => {
    const read = show([row({})])
    press()
    await screen.findByText('Ship it?')
    press()
    let answer: (rows: RecentAnswer[]) => void = () => {}
    read.mockImplementation(() => new Promise(done => { answer = done }))
    press()
    expect(screen.getByText('Ship it?')).toBeVisible()
    answer([row({ title: 'Rename it?', mid: 'm2' })])
    expect(await screen.findByText('Rename it?')).toBeVisible()
    expect(screen.queryByText('Ship it?')).toBeNull()
  })

  it('says how each was answered, and which one still waits', async () => {
    show([row({ waiting: true, ts: '', mid: '' }), row({ title: 'Who?', how: 'typed', answer: '', mid: 'm2' }), row({ title: 'Merge?', how: 'declined', answer: '', mid: 'm3' })])
    press()
    const lines = await screen.findAllByTestId('decision-recent-answer')
    expect(lines.map(l => l.textContent)).toEqual([
      expect.stringMatching(/^Ship it\?Ship·Ada BotWaiting$/), expect.stringMatching(/^Who\?Written reply·Ada Bot\S/), expect.stringMatching(/^Merge\?Not answered·Ada Bot\S/),
    ])
  })

  it.each([['at the answer', {}, { ts: '2026-12-01T00:00:00+00:00', mid: 'm1' }], ['at its end while the answer waits', { waiting: true, ts: '', mid: '' }, { ts: '' }]])('a press opens the Bot\u2019s chat %s', async (_, over, to) => {
    show([row(over)])
    press()
    const line = await screen.findByTestId('decision-recent-answer')
    expect(line).toHaveAttribute('title', 'Open chat with Ada Bot')
    fireEvent.click(line)
    expect(screen.getByTestId('where')).toHaveTextContent('/members?member=Ada')
    expect(renderHook(() => usePendingMessageJump()).result.current).toEqual({ slotKey: 'member-ada', ...to })
    expect(onGo).toHaveBeenCalledOnce()
    expect(screen.queryByTestId('decision-recent-panel')).toBeNull()
  })

  it('asks a page with unsaved work first: nothing moves until it lets go', async () => {
    let letGo: (() => void) | undefined
    show([row({})], resume => { letGo = resume; return false })
    press()
    fireEvent.click(await screen.findByTestId('decision-recent-answer'))
    expect(screen.getByTestId('where')).toHaveTextContent(/^\/$/)
    expect(hasMessageJumpFor('member-ada')).toBe(false)
    expect(onGo).not.toHaveBeenCalled()
    expect(screen.getByTestId('decision-recent-panel')).toBeVisible()
    act(() => letGo?.())
    expect(screen.getByTestId('where')).toHaveTextContent('/members?member=Ada')
    expect(hasMessageJumpFor('member-ada')).toBe(true)
    expect(onGo).toHaveBeenCalledOnce()
  })

  it.each([['none yet', [], 'No recent answers.'], ['a read that failed', new Error('x'), 'Your recent answers could not be loaded. Close this list and open it again.']])('says so with %s', async (_, answers, words) => {
    show(answers)
    press()
    expect(await within(await screen.findByTestId('decision-recent-panel')).findByText(words)).toBeVisible()
    expect(screen.queryAllByRole('alert')).toHaveLength(answers instanceof Error ? 1 : 0)
  })

})
