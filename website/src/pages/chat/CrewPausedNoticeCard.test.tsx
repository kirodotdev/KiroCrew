import { describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'

import CrewPausedNoticeCard from './CrewPausedNoticeCard'
import { turnOffCrewModeAsLts } from '../../test/crewModeOff'

describe('CrewPausedNoticeCard', () => {
  it('renders nothing in a build without conductor mode (LTS)', () => {
    turnOffCrewModeAsLts()
    const { container } = render(<CrewPausedNoticeCard stopped={2} />)
    expect(container).toBeEmptyDOMElement()
  })

  it("says on a Bot's thread that the bot was paused and resumes from its profile", () => {
    render(<CrewPausedNoticeCard stopped={2} bot />)
    expect(screen.getByTestId('crew-paused-notice-text').textContent)
      .toBe('You paused this bot. 2 workers stopped. Resume from its profile.')
  })

  it("shows a Bot's row in a build without conductor mode too", () => {
    turnOffCrewModeAsLts()
    render(<CrewPausedNoticeCard stopped={1} bot />)
    expect(screen.getByTestId('crew-paused-notice-text').textContent)
      .toBe('You paused this bot. 1 worker stopped. Resume from its profile.')
  })

  it('says how many crew members the pause stopped', () => {
    render(<CrewPausedNoticeCard stopped={2} />)
    expect(screen.getByTestId('crew-paused-notice-card')).toBeInTheDocument()
    const text = screen.getByTestId('crew-paused-notice-text').textContent ?? ''
    expect(text).toMatch(/2/)
    expect(text).not.toMatch(/conductor_mode_paused_notice/)
  })
})
