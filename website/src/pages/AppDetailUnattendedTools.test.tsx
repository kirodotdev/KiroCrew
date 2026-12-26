/**
 * The "Approved to run without asking you" card: hidden for an App with no approved
 * unattended tool (every App before `turns.unattended`), one plain line per approved
 * tool, and the same words the trust prompt used. A tool that still waits for the owner
 * is not shown, and the card states when the approval applies rather than claiming the
 * tools run now.
 */
import { render, screen } from '@testing-library/react'
import type { ReactNode } from 'react'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it } from 'vitest'

import AppDetailUnattendedTools, { approvedUnattended } from './AppDetailUnattendedTools'
import { crewApiScopeLine } from '../components/appstore/crewApiScopes'
import { i18nT } from '../i18n/t'

const wrap = (children: ReactNode) => <MemoryRouter>{children}</MemoryRouter>

describe('AppDetailUnattendedTools', () => {
  it('renders nothing for an App with no approved unattended tool', () => {
    for (const approved of [undefined, [], ['responses:write', 'bots:chat'], ['turns.unattended:'], 'turns.unattended:fs_read']) {
      const { container, unmount } = render(wrap(<AppDetailUnattendedTools approved={approved} />))
      expect(container.textContent, JSON.stringify(approved)).toBe('')
      unmount()
    }
  })

  it('lists each approved tool once, in the trust prompt words, and no scope', () => {
    render(wrap(<AppDetailUnattendedTools approved={['responses:write', 'turns.unattended:fs_read', 'turns.unattended:@tracker/list_issues', 'turns.unattended:fs_read']} />))
    const rows = screen.getByTestId('app-unattended-tools-list').querySelectorAll('li')
    expect(rows).toHaveLength(2)
    expect(rows[0].textContent).toBe(crewApiScopeLine('turns.unattended:fs_read') + 'fs_read')
    expect(rows[1].textContent).toBe(crewApiScopeLine('turns.unattended:@tracker/list_issues') + '@tracker/list_issues')
    expect(screen.getByText(i18nT('pages.appDetailPage.unattended_title'))).toBeTruthy()
    expect(screen.getByText('They run without asking only while this App and its Crew API access are on.')).toBeTruthy()
    const card = screen.getByTestId('app-unattended-tools')
    expect(card.querySelectorAll('p')).toHaveLength(1)
    expect(card.textContent).not.toContain('waits for you to approve')
    expect(card.textContent).not.toContain('Turn this App off')
  })

  it('lets long MCP tool descriptions shrink and wrap', () => {
    const entry = `turns.unattended:@tracker/${'a'.repeat(128)}`
    render(wrap(<AppDetailUnattendedTools approved={[entry]} />))
    expect(screen.getByText(crewApiScopeLine(entry))).toHaveClass('min-w-0', '[overflow-wrap:anywhere]')
  })

  it('reads only unattended entries', () => {
    expect(approvedUnattended(['turns.unattended:grep', 'github:run', 7, 'turns.unattended:grep'])).toEqual(['turns.unattended:grep'])
  })
})
