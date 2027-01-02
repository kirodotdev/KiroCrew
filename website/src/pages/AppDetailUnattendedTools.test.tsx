/**
 * The "Tools without asking" card: hidden for an App with no approved
 * unattended tool (every App before `turns.unattended`), one plain line per approved
 * tool under the work it was approved for. A tool that still waits for the owner
 * is not shown, and the card states when the approval applies rather than claiming the
 * tools run now.
 */
import { fireEvent, render, screen, within } from '@testing-library/react'
import { i18next } from '../i18n/all'
import type { ReactNode } from 'react'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it } from 'vitest'

import AppDetailUnattendedTools, { approvedUnattended } from './AppDetailUnattendedTools'
import { ownBotsAskAgainHow } from './AppDetailOwnBotNames'
import { unattendedAction } from '../components/appstore/crewApiScopes'
import { i18nT } from '../i18n/t'

const wrap = (children: ReactNode) => <MemoryRouter>{children}</MemoryRouter>
const APP = { label: 'Ledger Lens', enabled: true }
const CHATS = 'turns.unattended:fs_read'
const BOTS = 'turns.unattended.bots:fs_read'
const RUNS = 'Runs without asking in work it gives its own Bots'

describe('AppDetailUnattendedTools', () => {
  it('renders nothing for an App with no approved unattended tool', () => {
    for (const approved of [undefined, [], ['responses:write', 'bots:chat'], ['turns.unattended:'], 'turns.unattended:fs_read']) {
      const { container, unmount } = render(wrap(<AppDetailUnattendedTools {...APP} approved={approved} />))
      expect(container.textContent, JSON.stringify(approved)).toBe('')
      unmount()
    }
  })

  it('lists each approved tool once, in plain words, and no scope', () => {
    render(wrap(<AppDetailUnattendedTools {...APP} approved={['responses:write', 'turns.unattended:fs_read', 'turns.unattended:@tracker/list_issues', 'turns.unattended:fs_read']} />))
    const rows = screen.getByTestId('app-unattended-tools-list').querySelectorAll('li')
    expect(rows).toHaveLength(2)
    expect(rows[0].textContent).toBe(unattendedAction('fs_read') + 'fs_read')
    expect(rows[1].textContent).toBe(unattendedAction('@tracker/list_issues') + '@tracker/list_issues')
    expect(screen.getByText(i18nT('pages.appDetailPage.unattended_title'))).toBeTruthy()
    expect(screen.getByText('Tools run without asking only while this App is on and its access is not paused or taken back.')).toBeTruthy()
    const card = screen.getByTestId('app-unattended-tools')
    expect(card.querySelectorAll('p')).toHaveLength(1)
    expect(card.textContent).not.toContain('waits for you to approve')
    expect(card.textContent).not.toContain('Turn this App off')
  })

  it('lets long MCP tool descriptions shrink and wrap', () => {
    const tool = `@tracker/${'a'.repeat(128)}`
    render(wrap(<AppDetailUnattendedTools {...APP} approved={[`turns.unattended:${tool}`]} />))
    expect(screen.getByText(unattendedAction(tool))).toHaveClass('min-w-0', '[overflow-wrap:anywhere]')
  })

  it('groups the tools by the work they were approved for', () => {
    render(wrap(<AppDetailUnattendedTools {...APP} approved={['turns.unattended:fs_read', 'turns.unattended:grep', 'turns.unattended.bots:fs_read']} />))
    const tools = (name: string) => [...screen.getByRole('region', { name }).querySelectorAll('code')].map(c => c.textContent)
    expect(tools('Runs without asking in the chats it starts')).toEqual(['fs_read', 'grep'])
    expect(tools(RUNS)).toEqual(['fs_read'])
  })

  it('shows no heading for work with no approved tool', () => {
    render(wrap(<AppDetailUnattendedTools {...APP} approved={['turns.unattended.bots:grep']} />))
    expect(screen.getAllByRole('heading', { level: 4 }).map(h => h.textContent)).toEqual([RUNS])
  })

  it('reads only unattended entries', () => {
    expect(approvedUnattended(['turns.unattended:grep', 'github:run', 7, 'turns.unattended:grep'])).toEqual(['turns.unattended:grep'])
  })

  describe("making the Bots' part ask again", () => {
    const HOW = 'To make its Bots ask again, press “Disable” under the app’s name on this page. That turns the whole App off.'
    const bots = () => screen.getByRole('region', { name: RUNS })

    it('names each button by the label that button shows', async () => {
      try {
        for (const language of ['ja', 'ko', 'bn']) {
          await i18next.changeLanguage(language)
          const onPage = i18nT('pages.appDetailPage.disable')
          const inLibrary = i18nT('components.appstore.installedAppCard.disable')
          expect(onPage, language).not.toBe(inLibrary)
          expect(ownBotsAskAgainHow(), language).toContain(onPage)
          expect(ownBotsAskAgainHow(true), language).toContain(inLibrary)
        }
      } finally {
        await i18next.changeLanguage('en')
      }
    })

    it("names Library's menu where the page has no Disable button", () => {
      render(wrap(<AppDetailUnattendedTools {...APP} approved={[BOTS]} offInLibrary />))
      expect(bots()).toHaveTextContent('To make its Bots ask again, open Library and press “Disable” in the app’s menu. That turns the whole App off.')
    })

    it('leaves the unreadable error to the approval notice when that one shows it', () => {
      const { container } = render(wrap(<AppDetailUnattendedTools {...APP} approved={[]} unknown unreadableSaidAbove />))
      expect(container.textContent).toBe('')
    })

    it("has no button of its own, and says in the Bots' group how to stop it", () => {
      render(wrap(<AppDetailUnattendedTools {...APP} approved={[CHATS, BOTS]} />))
      expect(screen.queryByRole('button')).toBeNull()
      expect(bots()).toHaveTextContent(HOW)
      expect(screen.getAllByText(HOW)).toHaveLength(1)
    })

    it('says nothing about it without a part for Bots, or while the App is off', () => {
      const { unmount } = render(wrap(<AppDetailUnattendedTools {...APP} approved={[CHATS]} />))
      expect(screen.queryByText(HOW)).toBeNull()
      unmount()
      render(wrap(<AppDetailUnattendedTools {...APP} enabled={false} approved={[CHATS, BOTS]} />))
      expect(screen.queryByText(HOW)).toBeNull()
    })

    const APP_WITH_BOTS = { ...APP, unknown: true, declared: { crewApi: ['turns.unattended:fs_read'], members: true } }

    it('lists no Bot tool while the approval cannot be read, and says they ask', () => {
      render(wrap(<AppDetailUnattendedTools {...APP_WITH_BOTS} approved={[]} />))
      expect(screen.getByRole('alert')).toHaveTextContent('Could not read what you approved for Ledger Lens. Open this page again in a moment.')
      expect(screen.queryByRole('region', { name: RUNS })).toBeNull()
      expect(screen.getByText('Until your approvals can be read, its Bots cannot use them to skip asking.')).toBeInTheDocument()
      expect(screen.queryByRole('button', { name: /Disable|again/ })).toBeNull()
    })

    it('says nothing of Bots for an App that can have no such part', () => {
      for (const declared of [undefined, { crewApi: ['turns.unattended:fs_read'] }, { crewApi: ['responses:write'], members: true }]) {
        const { unmount } = render(wrap(<AppDetailUnattendedTools {...APP} approved={[]} unknown declared={declared} />))
        expect(screen.getByRole('alert')).toHaveTextContent('Could not read what you approved')
        expect(screen.queryByText(/its Bots cannot use them/)).toBeNull()
        unmount()
      }
    })

    it('no heading or line says that a listed tool always asks', () => {
      render(wrap(<AppDetailUnattendedTools {...APP} approved={[BOTS, 'turns.unattended.bots:grep']} />))
      expect([...bots().querySelectorAll('code')].map(c => c.textContent)).toEqual(['fs_read', 'grep'])
      expect(screen.getByTestId('app-unattended-tools')).not.toHaveTextContent(/asks? you (first|before)|always ask/i)
    })
  })

  it('says nothing is in effect while the App is off, and only then', () => {
    const off = 'This app is off, so none of this is in effect now.'
    const { rerender } = render(wrap(<AppDetailUnattendedTools {...APP} approved={[CHATS, BOTS]} />))
    expect(screen.queryByText(off)).toBeNull()
    expect(screen.getByText(/Tools run without asking only while/)).toBeInTheDocument()
    rerender(wrap(<AppDetailUnattendedTools {...APP} enabled={false} approved={[CHATS, BOTS]} />))
    expect(screen.getByText(off)).toBeInTheDocument()
    expect(screen.queryByText(/Tools run without asking only while/)).toBeNull()
  })

  describe('naming the Bots the App made', () => {
    const names = () => screen.getByTestId('own-bot-names')
    const card = (ownBots?: string[] | null, more: object = { approved: [CHATS, BOTS] }) => render(wrap(<AppDetailUnattendedTools {...APP} ownBots={ownBots} {...more} />))

    it('says whose Bots it covers, names them, then that later ones are covered too', () => {
      card(['Scout', 'Night Writer'])
      expect(names()).toHaveTextContent(/^Its Bots are the ones Ledger Lens created\. Bots you created are not among them\.\s*Scout\s*Night Writer\s*Any Bot Ledger Lens creates later is covered too\.$/)
      expect([...names().querySelectorAll('li')].map(li => li.textContent)).toEqual(['Scout', 'Night Writer'])
    })

    it('folds the rest behind a button that says how many', () => {
      card(['A1', 'A2', 'A3', 'A4', 'A5', 'A6', 'A7'])
      expect(names()).not.toHaveTextContent('A6')
      const more = screen.getByRole('button', { name: '2 more' })
      expect(more).toHaveAttribute('aria-expanded', 'false')
      fireEvent.click(more)
      expect(names()).toHaveTextContent('A7')
      fireEvent.click(screen.getByRole('button', { name: 'Show less' }))
      expect(names()).not.toHaveTextContent('A6')
    })

    it('says it has made none, and that the first one is covered', () => {
      card([])
      expect(names()).toHaveTextContent(/^Its Bots are the ones Ledger Lens created\. Bots you created are not among them\.\s*It has not created any yet\. The first one it creates is covered, and so is every later one\.$/)
    })

    it('says they could not be read, never that there are none', () => {
      card(null)
      expect(names()).toHaveTextContent(/Could not read which Bots it has created so far\. An approval covers all of them, and any it creates later\./)
      expect(names()).not.toHaveTextContent('not created any')
      expect(within(names()).getByRole('alert')).toHaveTextContent('Could not read which Bots')
      expect(within(names()).getByRole('button', { name: 'Ask the agent' })).toBeInTheDocument()
    })

    it('says nothing to a reader the gateway sent no names, or with no part for Bots', () => {
      card(undefined)
      expect(screen.queryByTestId('own-bot-names')).toBeNull()
      card(['Scout'], { approved: [CHATS] })
      expect(screen.queryByTestId('own-bot-names')).toBeNull()
    })

    it('shows a name as plain text and in full, a long word broken across lines', () => {
      const name = '<b>Your Bots</b> ' + 'x'.repeat(300)
      card([name])
      const chip = names().querySelector('li')!
      expect(chip.textContent).toBe(name)
      expect(chip.querySelector('b')).toBeNull()
      expect(chip).toHaveClass('max-w-full', '[overflow-wrap:anywhere]')
      expect(chip).not.toHaveClass('truncate')
    })

  })
})
