/**
 * The "Not given" card: a Crew API scope the owner left unticked at install shows as
 * off, with a button that gives it, offered only while the App is on.
 */
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import AppDetailCrewApiNotGiven, { CrewApiGivenBox, permissionsCardHasRows } from './AppDetailCrewApiNotGiven'
import { api } from '../api/client'
import { crewApiScopeLine } from '../components/appstore/crewApiScopes'
import { i18nT } from '../i18n/t'

const BASE = { appName: 'notes-desk', label: 'Notes Desk', approved: ['responses:write', 'bots:chat'], onChanged: () => {} }

afterEach(() => { vi.restoreAllMocks() })

describe('AppDetailCrewApiNotGiven', () => {
  it('renders nothing when the owner left nothing unticked', () => {
    for (const declined of [undefined, []]) {
      const { container, unmount } = render(<AppDetailCrewApiNotGiven {...BASE} enabled declined={declined} />)
      expect(container.textContent).toBe('')
      unmount()
    }
  })

  it('says the scope is off and gives it on the owner\'s click', async () => {
    const enable = vi.spyOn(api, 'enableApp').mockResolvedValue({} as never)
    const onChanged = vi.fn()
    render(<AppDetailCrewApiNotGiven {...BASE} onChanged={onChanged} enabled declined={['chats:write']} />)
    expect(screen.getByTestId('not-given-crew-api')).toHaveTextContent('chats:write')
    fireEvent.click(screen.getByTestId('not-given-turn-on'))
    await waitFor(() => expect(onChanged).toHaveBeenCalled())
    expect(enable).toHaveBeenCalledWith('notes-desk', false, { api: [], events: [], crewApi: ['chats:write'] })
  })

  it('names on the button what it gives, and says beside it, not in the info button, how to take it back', () => {
    render(<AppDetailCrewApiNotGiven {...BASE} enabled declined={['chats:write']} />)
    expect(screen.getByTestId('not-given-turn-on')).toHaveTextContent(i18nT('pages.appDetailPage.crew_api_declined_turn_on'))
    expect(i18nT('pages.appDetailPage.crew_api_declined_turn_on')).toBe('Let it open chats')
    const back = screen.getByTestId('not-given-take-back')
    expect(back).toHaveTextContent(i18nT('pages.appDetailPage.crew_api_declined_take_back'))
    expect(back.parentElement).toBe(screen.getByTestId('not-given-turn-on').parentElement)
    const info = within(screen.getByTestId('app-crew-api-not-given')).getByRole('button', { name: i18nT('components.infoTip.more_information') })
    expect(info).not.toHaveAccessibleDescription(expect.stringContaining(i18nT('pages.appDetailPage.crew_api_declined_take_back')))
  })

  it('keeps why it is off in the title\'s info button, reachable by keyboard, tap and reader', () => {
    render(<AppDetailCrewApiNotGiven {...BASE} enabled declined={['chats:write']} />)
    const why = i18nT('pages.appDetailPage.crew_api_declined_note', { name: 'Notes Desk' })
    const card = screen.getByTestId('app-crew-api-not-given')
    expect(screen.queryByText(why)).not.toBeInTheDocument()
    const info = within(card).getByRole('button', { name: i18nT('components.infoTip.more_information') })
    expect(info.closest('[data-testid="not-given-title"]')).toHaveTextContent(i18nT('pages.appDetailPage.crew_api_declined_title'))
    expect(info).toHaveAccessibleDescription(why)
    fireEvent.focus(info)
    expect(screen.getByRole('tooltip')).toHaveTextContent(why)
    fireEvent.blur(info)
    expect(screen.queryByRole('tooltip')).toBeNull()
    fireEvent.click(info)
    expect(screen.getByRole('tooltip')).toHaveTextContent(why)
  })

  it('asks for the App to be on first while it is off', () => {
    render(<AppDetailCrewApiNotGiven {...BASE} enabled={false} declined={['chats:write']} />)
    expect(screen.queryByTestId('not-given-turn-on')).toBeNull()
    expect(screen.queryByTestId('not-given-take-back')).toBeNull()
    expect(screen.getByTestId('app-crew-api-not-given')).toHaveTextContent(i18nT('pages.appDetailPage.crew_api_declined_needs_on'))
  })

  it('lists on the Permissions card what was given, and no card when nothing was', () => {
    render(<CrewApiGivenBox approved={['responses:write', 'chats:write', 'turns.unattended:fs_read']} />)
    const rows = within(screen.getByTestId('given-crew-api')).getAllByRole('listitem')
    expect(rows.map(row => row.textContent)).toEqual([
      crewApiScopeLine('responses:write', true) + 'responses:write',
      crewApiScopeLine('chats:write', true) + 'chats:write',
    ])
    expect(permissionsCardHasRows({ crewApi: ['chats:write'] }, [])).toBe(false)
    expect(permissionsCardHasRows({ crewApi: ['chats:write'] }, ['turns.unattended:fs_read'])).toBe(false)
    expect(permissionsCardHasRows({ crewApi: ['chats:write'] }, ['chats:write'])).toBe(true)
    expect(permissionsCardHasRows({ crewApi: [], storage: true }, [])).toBe(true)
  })

  it('shows the error when giving it fails, with the agent hand-off', async () => {
    vi.spyOn(api, 'enableApp').mockRejectedValue(new Error('refused'))
    render(<AppDetailCrewApiNotGiven {...BASE} enabled declined={['chats:write']} />)
    fireEvent.click(screen.getByTestId('not-given-turn-on'))
    const notice = await screen.findByRole('alert')
    expect(notice).toHaveTextContent('refused')
    expect(notice).toHaveTextContent(i18nT('components.askAgent.ask_the_agent'))
  })

  it('hands the page an approval the gateway stored but did not put in effect', async () => {
    const held = 'The approval is saved but not in effect yet.'
    vi.spyOn(api, 'enableApp').mockResolvedValue({ ok: true, warnings: [held], approval_held: held } as never)
    const onApprovalHeld = vi.fn()
    const onChanged = vi.fn()
    render(<AppDetailCrewApiNotGiven {...BASE} onChanged={onChanged} onApprovalHeld={onApprovalHeld} enabled declined={['chats:write']} />)
    fireEvent.click(screen.getByTestId('not-given-turn-on'))
    await waitFor(() => expect(onChanged).toHaveBeenCalled())
    expect(onApprovalHeld).toHaveBeenCalledWith(held)
  })

  it('hands the page a backend that did not start and the other warnings, without the held line', async () => {
    const held = 'The approval is saved but not in effect yet.'
    vi.spyOn(api, 'enableApp').mockResolvedValue({
      ok: true, backend_refused: 'a shell launcher', warnings: [held, 'the hook failed'], approval_held: held,
    } as never)
    const onActionNotice = vi.fn()
    render(<AppDetailCrewApiNotGiven {...BASE} onActionNotice={onActionNotice} enabled declined={['chats:write']} />)
    fireEvent.click(screen.getByTestId('not-given-turn-on'))
    await waitFor(() => expect(onActionNotice).toHaveBeenCalled())
    const notice = onActionNotice.mock.calls[0][0] as string
    expect(notice).toContain(i18nT('pages.appsPage.backend_refused_notice', { name: 'Notes Desk', reason: 'a shell launcher' }))
    expect(notice).toContain(i18nT('pages.appsPage.action_warnings_enabled', { name: 'Notes Desk', warnings: 'the hook failed' }))
    expect(notice).not.toContain(held)
  })

  it('clears the page notice on a reply with nothing to say', async () => {
    vi.spyOn(api, 'enableApp').mockResolvedValue({ ok: true } as never)
    const onActionNotice = vi.fn()
    render(<AppDetailCrewApiNotGiven {...BASE} onActionNotice={onActionNotice} enabled declined={['chats:write']} />)
    fireEvent.click(screen.getByTestId('not-given-turn-on'))
    await waitFor(() => expect(onActionNotice).toHaveBeenCalledWith(''))
  })

  it('clears a held notice on an approval that is in effect', async () => {
    vi.spyOn(api, 'enableApp').mockResolvedValue({ ok: true } as never)
    const onApprovalHeld = vi.fn()
    render(<AppDetailCrewApiNotGiven {...BASE} onApprovalHeld={onApprovalHeld} enabled declined={['chats:write']} />)
    fireEvent.click(screen.getByTestId('not-given-turn-on'))
    await waitFor(() => expect(onApprovalHeld).toHaveBeenCalledWith(''))
  })
})
