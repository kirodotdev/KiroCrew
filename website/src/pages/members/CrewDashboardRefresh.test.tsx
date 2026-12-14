import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { i18nT } from '../../i18n/t'
import { timeAgo } from '../../utils/timeAgo'
import { RUNNING_LATCH_MS } from '../../hooks/useLatchedRunning'
import CrewDashboardRefresh, { CrewDashboardUpdated, lastWrittenAt, REFRESH_START_WAIT_MS } from './CrewDashboardRefresh'

type Outcome = 'sent' | 'off' | 'refused' | 'failed' | 'unknown'

const request = () => i18nT('pages.membersPage.dashboard_refresh_request')

function mount(props: { onSend?: (text: string) => Promise<Outcome>; onAct?: (text: string) => void }) {
  const onRefused = vi.fn()
  const onUnsure = vi.fn()
  const view = (running: boolean) => (
    <CrewDashboardRefresh scope="ada" name="Ada" running={running} onSend={props.onSend} onAct={props.onAct} onRefused={onRefused} onUnsure={onUnsure} />
  )
  const { rerender } = render(view(false))
  return { onRefused, onUnsure, setRunning: (running: boolean) => rerender(view(running)), button: () => screen.getByTestId('crew-dashboard-refresh') }
}

afterEach(() => {
  vi.useRealTimers()
})

describe('CrewDashboardRefresh', () => {
  it('sends the refresh request at once with one-click send on, and shows progress until that turn ends', async () => {
    vi.useFakeTimers()
    let deliver: (outcome: Outcome) => void = () => {}
    const onSend = vi.fn(() => new Promise<Outcome>((resolve) => { deliver = resolve }))
    const onAct = vi.fn()
    const { button, setRunning } = mount({ onSend, onAct })
    fireEvent.click(button())
    expect(onSend.mock.calls).toEqual([[request()]])
    expect(button()).toHaveAttribute('aria-busy', 'true')
    expect(button()).toHaveAccessibleName('Ada is updating this page…')
    await act(async () => deliver('sent'))
    setRunning(true)
    // A second click while the turn runs sends nothing more.
    fireEvent.click(button())
    expect(onSend).toHaveBeenCalledTimes(1)
    setRunning(false)
    // The thread reads idle for a beat between tool calls, so progress outlasts it.
    act(() => { vi.advanceTimersByTime(RUNNING_LATCH_MS - 1) })
    expect(button()).toHaveAttribute('aria-busy', 'true')
    act(() => { vi.advanceTimersByTime(1) })
    expect(button()).not.toHaveAttribute('aria-busy')
    expect(button()).toHaveAccessibleName('Refresh: send Ada a message asking for an updated page')
    expect(onAct).not.toHaveBeenCalled()
  })

  it('puts the request in the chat box when one-click send is off, and says so before the click', () => {
    const onAct = vi.fn()
    const { button } = mount({ onAct })
    expect(button()).toHaveAccessibleName('Refresh: put a message asking Ada for an updated page in your chat box')
    fireEvent.click(button())
    expect(onAct.mock.calls).toEqual([[request()]])
    expect(button()).not.toHaveAttribute('aria-busy')
  })

  it.each([
    ['refused', true],
    ['failed', true],
    ['off', false],
  ] as const)('puts a %s request in the chat box', async (outcome, failed) => {
    const onAct = vi.fn()
    const { button, onRefused, onUnsure } = mount({ onSend: vi.fn().mockResolvedValue(outcome), onAct })
    await act(async () => { fireEvent.click(button()) })
    expect(onAct.mock.calls).toEqual([[request()]])
    expect(onRefused.mock.calls).toEqual([[failed]])
    expect(onUnsure).not.toHaveBeenCalled()
    expect(button()).not.toHaveAttribute('aria-busy')
  })

  it('reports a send of unknown delivery without putting it in the chat box', async () => {
    const onAct = vi.fn()
    const { button, onRefused, onUnsure } = mount({ onSend: vi.fn().mockResolvedValue('unknown'), onAct })
    await act(async () => { fireEvent.click(button()) })
    expect(onUnsure.mock.calls).toEqual([[request()]])
    expect(onAct).not.toHaveBeenCalled()
    expect(onRefused).not.toHaveBeenCalled()
  })

  it('stops showing progress when the thread never reports the turn', async () => {
    vi.useFakeTimers()
    const { button } = mount({ onSend: vi.fn().mockResolvedValue('sent') })
    await act(async () => { fireEvent.click(button()) })
    act(() => { vi.advanceTimersByTime(REFRESH_START_WAIT_MS - 1) })
    expect(button()).toHaveAttribute('aria-busy', 'true')
    act(() => { vi.advanceTimersByTime(1) })
    expect(button()).not.toHaveAttribute('aria-busy')
  })

  it('says when the bot last wrote the page, and nothing when it never has', () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-12-07T12:00:00Z'))
    const writtenAt = Date.parse('2026-12-07T11:57:00Z')
    const { unmount } = render(
      <>
        <CrewDashboardUpdated id="updated" writtenAt={writtenAt} />
        <CrewDashboardRefresh scope="ada" name="Ada" running={false} describedBy="updated" onAct={vi.fn()} onRefused={vi.fn()} onUnsure={vi.fn()} />
      </>,
    )
    const line = i18nT('pages.membersPage.notes_updated', { when: timeAgo(writtenAt / 1000) })
    expect(screen.getByTestId('crew-dashboard-updated')).toHaveTextContent(line)
    expect(screen.getByTestId('crew-dashboard-refresh')).toHaveAccessibleDescription(line)
    unmount()
    render(<CrewDashboardUpdated id="updated" writtenAt={0} />)
    expect(screen.queryByTestId('crew-dashboard-updated')).toBeNull()
  })

  it('reads the newest write time from a page read', () => {
    expect(lastWrittenAt({ written_at: { a: '2026-12-07T10:00:00+00:00', b: '2026-12-07T11:00:00+00:00' } }))
      .toBe(Date.parse('2026-12-07T11:00:00Z'))
    expect(lastWrittenAt({ written_at: {} })).toBe(0)
    expect(lastWrittenAt(null)).toBe(0)
  })
})
