import { describe, expect, it } from 'vitest'
import { render, screen, within } from '@testing-library/react'

import CrewPausedNoticeCard from './CrewPausedNoticeCard'
import { turnOffCrewModeAsLts } from '../../test/crewModeOff'

const shown = () => screen.getByTestId('crew-paused-notice-text')
const lines = () => Array.from(shown().querySelectorAll('p'), p => p.textContent)

describe('CrewPausedNoticeCard', () => {
  it('renders nothing in a build without conductor mode (LTS)', () => {
    turnOffCrewModeAsLts()
    const { container } = render(<CrewPausedNoticeCard meta={{ stopped: 2 }} />)
    expect(container).toBeEmptyDOMElement()
  })

  it("says on a Bot's thread that the bot was paused and resumes from its profile", () => {
    render(<CrewPausedNoticeCard meta={{ stopped: 2, bot: true }} />)
    expect(shown().textContent)
      .toBe('You paused this bot. 2 workers stopped. Resume from its profile.')
  })

  it.each([
    ['revoked', 'The remote credential "laptop" that woke this bot was revoked.'],
    ['paused', 'The remote credential "laptop" that woke this bot was paused.'],
    ['expired', 'The remote credential "laptop" that woke this bot expired.'],
    ['', 'The remote credential "laptop" that woke this bot has ended.'],
  ])('names the credential whose end paused the bot, and how it ended: %s', (why, said) => {
    render(<CrewPausedNoticeCard meta={{ stopped: 1, bot: true, credential_ended: true, credential: 'laptop', why }} />)
    expect(lines()).toEqual([said, 'This bot is now paused. 1 worker stopped. Resume from its profile.'])
  })

  it('shows a credential name as text alone', () => {
    render(<CrewPausedNoticeCard meta={{ stopped: 0, bot: true, credential_ended: true, credential: '<b>x</b> [y](http://z)', why: '' }} />)
    expect(lines()[0]).toContain('"<b>x</b> [y](http://z)"')
    expect(shown().querySelector('b, a')).toBeNull()
  })

  it('names what the end of a credential dropped, each by what it was, and folds a long list', () => {
    const items = ['turn', 'worker', 'message', 'report', 'message', 'message', 'report']
      .map((kind, n) => ({ kind, text: n === 1 ? '' : `piece ${n}` }))
    render(<CrewPausedNoticeCard meta={{ stopped: 0, bot: true, dropped: 9, items, credential: 'laptop', why: 'revoked' }} />)
    expect(lines()).toEqual([
      'The remote credential "laptop" that woke this bot was revoked.',
      "This bot's unfinished work was dropped: 9 in all. Tell the bot again if you still want it.",
      'Not listed here: 2 more.',
    ])
    const rows = within(shown()).getAllByRole('listitem', { hidden: true }).map(li => li.textContent)
    expect(rows).toEqual([
      'Stopped turnpiece 0', 'Stopped worker turn', 'Message not runpiece 2', 'Report not readpiece 3',
      'Message not runpiece 4', 'Message not runpiece 5', 'Report not readpiece 6',
    ])
    const more = shown().querySelector('details')
    expect(more?.open).toBe(false)
    expect(more?.querySelector('summary')?.textContent).toBe('Show 2 more')
    expect(more?.querySelectorAll('li')).toHaveLength(2)
  })

  it('draws a stop for dropped work and a pause for a pause', () => {
    const icon = (meta: Record<string, unknown>) => {
      const { container, unmount } = render(<CrewPausedNoticeCard meta={{ stopped: 0, bot: true, ...meta }} />)
      const drawn = container.querySelector('svg')?.getAttribute('class') ?? ''
      unmount()
      return drawn
    }
    expect(icon({ dropped: 1 })).toContain('lucide-circle-stop')
    expect(icon({ credential_ended: true })).toContain('lucide-pause')
  })

  it('says what Resume itself dropped', () => {
    render(<CrewPausedNoticeCard meta={{ stopped: 0, bot: true, dropped: 1, at_resume: true, items: [{ kind: 'message', text: 'late' }] }} />)
    expect(lines()).toEqual(['What came in while this bot was paused, and you did not type, was dropped: 1 in all. Tell the bot again if you still want it.'])
  })

  it("shows a Bot's row in a build without conductor mode too", () => {
    turnOffCrewModeAsLts()
    render(<CrewPausedNoticeCard meta={{ stopped: 1, bot: true }} />)
    expect(shown().textContent)
      .toBe('You paused this bot. 1 worker stopped. Resume from its profile.')
  })

  it('says how many crew members the pause stopped', () => {
    render(<CrewPausedNoticeCard meta={{ stopped: 2 }} />)
    expect(screen.getByTestId('crew-paused-notice-card')).toBeInTheDocument()
    const text = shown().textContent ?? ''
    expect(text).toMatch(/2/)
    expect(text).not.toMatch(/conductor_mode_paused_notice/)
  })
})
