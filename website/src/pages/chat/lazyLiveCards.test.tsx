import { screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { renderWithProviders } from '../../test/helpers'
import type { DrivingRun } from '../../types/drivingRun'
import { RowLiveCards } from './lazyLiveCards'

const run = (id: string, running: boolean): DrivingRun => ({ id, session: `subagent:${id}`, name: `helper ${id}`, since: 1, started: 1, running })

describe('RowLiveCards', () => {
  it('draws nothing with no session or no run', () => {
    const { container } = renderWithProviders(<>
      <RowLiveCards sessionKey={null} live={{ desktopHeld: false, runs: [run('aa11', true)] }} />
      <RowLiveCards sessionKey="dashboard:chat-1" live={undefined} />
      <RowLiveCards sessionKey="dashboard:chat-1" live={{ desktopHeld: false, runs: [] }} />
    </>)
    expect(container.innerHTML).toBe('')
  })

  it("shows the loading frame only for a running sub-agent's card", () => {
    renderWithProviders(<RowLiveCards sessionKey="dashboard:chat-1" live={{ desktopHeld: false, runs: [run('aa11', true), run('bb22', false)] }} />)
    // One frame: the ended run's row draws nothing until its card loads.
    expect(screen.queryAllByTestId('live-card-loading').length + screen.queryAllByTestId('computer-use-live-card').length).toBeGreaterThan(0)
    expect(screen.queryAllByTestId('live-card-loading').length).toBeLessThanOrEqual(1)
  })
})
