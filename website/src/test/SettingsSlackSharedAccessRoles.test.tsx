/**
 * Settings ▸ Slack ▸ Share Slack access: each listed person has a role and a name
 * the owner sets here, and shows the permission lines saved for them. A change to
 * Member goes through a confirm; a list that does not load whole is marked and
 * shows none of its lines.
 *
 * Seams: the shared-access calls are spied on the real `api` object.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'

import { renderWithProviders } from './helpers'
import { api, type SlackSharedAccessData, type SlackSharedUser } from '../api/client'
import { ApiError } from '../api/apiError'
import { SlackSharedAccess } from '../pages/settings/SlackSharedAccess'

afterEach(() => {
  vi.restoreAllMocks()
})

const LIMITS = { name: 80, person_lines: 5, person_chars: 500, everyone_lines: 5, everyone_chars: 400 }

const ANA: SlackSharedUser = {
  user_id: 'U0ANA00001', name: '', confirmed: true, reason: 'listed',
  role: 'member', stored_name: 'Ana', lines: [], lines_ok: true,
}
const SAM: SlackSharedUser = {
  user_id: 'U0SAM00002', name: '', confirmed: true, reason: 'listed',
  role: 'guest', stored_name: 'Sam (docs)', lines: ['may ask for PRs in the docs repo'], lines_ok: true,
}

function data(over: Partial<SlackSharedAccessData> = {}): SlackSharedAccessData {
  return {
    enabled: true,
    verify_with_slack: false,
    users: [ANA, SAM],
    read_only: false,
    everyone: { lines: ['may ask questions about the code'], ok: true },
    limits: LIMITS,
    ...over,
  }
}

function refusal(code: string, status = 400): ApiError {
  return new ApiError(status, 'x', JSON.stringify({ code }))
}

describe('Share Slack access: roles, names and lines', () => {
  it('shows each person’s role, name and lines, and the lines for everyone', async () => {
    vi.spyOn(api, 'getSlackSharedAccess').mockResolvedValue(data())
    renderWithProviders(<SlackSharedAccess />)

    expect(await screen.findByRole('combobox', { name: 'Role for Ana' })).toHaveValue('member')
    expect(screen.getByRole('combobox', { name: 'Role for Sam (docs)' })).toHaveValue('guest')
    expect(screen.getByRole('textbox', { name: 'Name for U0ANA00001' })).toHaveValue('Ana')
    expect(screen.getByRole('textbox', { name: 'Name for U0SAM00002' })).toHaveValue('Sam (docs)')

    const sams = screen.getByRole('list', { name: 'May ask for' })
    expect(within(sams).getAllByRole('listitem').map(li => li.textContent)).toEqual(['may ask for PRs in the docs repo'])
    expect(screen.getByText('1 of 5 lines, 32 of 500 characters')).toBeInTheDocument()
    const everyone = screen.getByRole('list', { name: 'Everyone on the list may ask for' })
    expect(within(everyone).getAllByRole('listitem').map(li => li.textContent)).toEqual(['may ask questions about the code'])
    expect(screen.getByText('1 of 5 lines, 32 of 400 characters')).toBeInTheDocument()
    // Roles act now, on memory only: the page says what a role decides, beside the role controls.
    expect(screen.getByText("Member lets the agent look up your saved memory and save lessons under that person's name. Guest does not. Either way, anyone on the list can still reach your memory through the agent's other tools, as the warning above says.")).toBeInTheDocument()
    expect(screen.queryByText(/Names and roles are saved here/)).toBeNull()
  })

  it('makes someone a member only after a confirm, and a cancel sends nothing', async () => {
    vi.spyOn(api, 'getSlackSharedAccess').mockResolvedValue(data())
    const set = vi.spyOn(api, 'setSlackSharedPerson').mockResolvedValue({ ok: true, user_id: SAM.user_id, role: 'member', stored_name: 'Sam (docs)' })
    renderWithProviders(<SlackSharedAccess />)
    const user = userEvent.setup()
    const role = await screen.findByRole('combobox', { name: 'Role for Sam (docs)' })

    await user.selectOptions(role, 'member')
    const dialog = await screen.findByRole('dialog', { name: 'Make “Sam (docs)” a member?' })
    expect(dialog).toHaveTextContent("For a member, the agent can look up your saved memory, notes of your other chats included, list your lessons, and save a lesson under the member's name. The role changes nothing else.")
    expect(dialog).not.toHaveTextContent('Once roles take effect')
    await user.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    expect(set).not.toHaveBeenCalled()
    expect(role).toHaveValue('guest')

    await user.selectOptions(role, 'member')
    await user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Make member' }))
    await waitFor(() => expect(set).toHaveBeenCalledWith('U0SAM00002', { role: 'member' }))
  })

  it('makes someone a guest with no confirm', async () => {
    vi.spyOn(api, 'getSlackSharedAccess').mockResolvedValue(data())
    const set = vi.spyOn(api, 'setSlackSharedPerson').mockResolvedValue({ ok: true, user_id: ANA.user_id, role: 'guest', stored_name: 'Ana' })
    renderWithProviders(<SlackSharedAccess />)
    const user = userEvent.setup()
    await user.selectOptions(await screen.findByRole('combobox', { name: 'Role for Ana' }), 'guest')
    await waitFor(() => expect(set).toHaveBeenCalledWith('U0ANA00001', { role: 'guest' }))
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('saves a changed name on Enter or on leaving the field, trimmed, and an unchanged one never', async () => {
    vi.spyOn(api, 'getSlackSharedAccess').mockResolvedValue(data())
    const set = vi.spyOn(api, 'setSlackSharedPerson').mockResolvedValue({ ok: true, user_id: ANA.user_id, role: 'member', stored_name: 'Ana Lopez' })
    renderWithProviders(<SlackSharedAccess />)
    const user = userEvent.setup()
    const ana = await screen.findByRole('textbox', { name: 'Name for U0ANA00001' })

    await user.click(ana)
    await user.tab()
    expect(set).not.toHaveBeenCalled()

    await user.clear(ana)
    await user.type(ana, ' Ana Lopez {Enter}')
    await waitFor(() => expect(set).toHaveBeenCalledWith('U0ANA00001', { name: 'Ana Lopez' }))

    const sam = screen.getByRole('textbox', { name: 'Name for U0SAM00002' })
    await waitFor(() => expect(sam).toBeEnabled())
    await user.clear(sam)
    await user.tab()
    await waitFor(() => expect(set).toHaveBeenCalledWith('U0SAM00002', { name: '' }))
  })

  it('keeps the name field disabled until the saved name has been read back', async () => {
    let resolveRead!: (value: SlackSharedAccessData) => void
    const read = new Promise<SlackSharedAccessData>(resolve => { resolveRead = resolve })
    const get = vi.spyOn(api, 'getSlackSharedAccess')
      .mockResolvedValueOnce(data())
      .mockReturnValue(read)
    const set = vi.spyOn(api, 'setSlackSharedPerson').mockResolvedValue({ ok: true, user_id: ANA.user_id, role: 'member', stored_name: 'Ana Lopez' })
    renderWithProviders(<SlackSharedAccess />)
    const user = userEvent.setup()
    const ana = await screen.findByRole('textbox', { name: 'Name for U0ANA00001' })

    await user.clear(ana)
    await user.type(ana, ' Ana Lopez {Enter}')
    await waitFor(() => expect(set).toHaveBeenCalledWith('U0ANA00001', { name: 'Ana Lopez' }))
    await waitFor(() => expect(get).toHaveBeenCalledTimes(2))
    expect(ana).toBeDisabled()

    resolveRead(data({ users: [{ ...ANA, stored_name: 'Ana Lopez' }, SAM] }))
    await waitFor(() => {
      expect(ana).toBeEnabled()
      expect(ana).toHaveValue('Ana Lopez')
    })
  })

  it('marks a list that does not load whole and shows none of its lines', async () => {
    vi.spyOn(api, 'getSlackSharedAccess').mockResolvedValue(data({
      users: [ANA, { ...SAM, lines: [], lines_ok: false }],
      everyone: { lines: [], ok: false },
    }))
    renderWithProviders(<SlackSharedAccess />)
    await screen.findByRole('combobox', { name: 'Role for Ana' })
    // Through the shared error notice, naming the file to fix.
    const notices = screen.getAllByText("Fix routing/slack-permissions.json in the Kiro Crew data folder. Until then, none of this list's lines apply.")
    expect(notices).toHaveLength(2)
    for (const notice of notices) expect(notice.closest('[role="status"]')).not.toBeNull()
    expect(screen.queryByRole('list', { name: 'May ask for' })).toBeNull()
    expect(screen.queryByText(/of 5 lines/)).toBeNull()
  })

  it('shows no role for the owner’s own ID or from a gateway that sends none', async () => {
    vi.spyOn(api, 'getSlackSharedAccess').mockResolvedValue({
      enabled: false,
      read_only: false,
      users: [
        { user_id: 'U0OWNER001', name: '', confirmed: false, reason: 'owner' },
        { user_id: 'U0FRIEND01', name: 'Ada', confirmed: true, reason: 'ok' },
      ],
    })
    renderWithProviders(<SlackSharedAccess />)
    expect(await screen.findByText('Ada')).toBeInTheDocument()
    expect(screen.queryByRole('combobox')).toBeNull()
    expect(screen.queryByRole('textbox', { name: /^Name for/ })).toBeNull()
    expect(screen.queryByText(/Names and roles are saved here/)).toBeNull()
  })

  it('shows the role as text on a remote session, with nothing to change', async () => {
    vi.spyOn(api, 'getSlackSharedAccess').mockResolvedValue(data({ read_only: true }))
    renderWithProviders(<SlackSharedAccess />)
    expect(await screen.findByText('Member')).toBeInTheDocument()
    expect(screen.getByText('Guest')).toBeInTheDocument()
    expect(screen.getByText('Sam (docs)')).toBeInTheDocument()
    expect(screen.queryByRole('combobox')).toBeNull()
    expect(screen.queryByRole('textbox', { name: /^Name for/ })).toBeNull()
  })

  it('says what a name may hold when the server refuses one, and keeps the typed name to fix', async () => {
    vi.spyOn(api, 'getSlackSharedAccess').mockResolvedValue(data())
    vi.spyOn(api, 'setSlackSharedPerson').mockRejectedValue(refusal('invalid_name'))
    renderWithProviders(<SlackSharedAccess />)
    const user = userEvent.setup()
    const ana = await screen.findByRole('textbox', { name: 'Name for U0ANA00001' })
    await user.clear(ana)
    await user.type(ana, 'everyone{Enter}')
    const text = 'Use one line of up to 80 characters with a letter or a digit, without any of < > &, and not the word “everyone”.'
    // In Ana's row, under her name field, and nowhere else.
    expect(await within(ana.closest('li')!).findByText(text)).toBeInTheDocument()
    expect(screen.getAllByText(text)).toHaveLength(1)
    const sam = screen.getByRole('textbox', { name: 'Name for U0SAM00002' })
    expect(within(sam.closest('li')!).queryByText(text)).toBeNull()
    expect(ana).toHaveValue('everyone')
  })

  it('takes a row’s refusal away once the owner edits that name again', async () => {
    vi.spyOn(api, 'getSlackSharedAccess').mockResolvedValue(data())
    vi.spyOn(api, 'setSlackSharedPerson').mockRejectedValue(refusal('invalid_name'))
    renderWithProviders(<SlackSharedAccess />)
    const user = userEvent.setup()
    const ana = await screen.findByRole('textbox', { name: 'Name for U0ANA00001' })
    await user.clear(ana)
    await user.type(ana, 'everyone{Enter}')
    const row = ana.closest('li')!
    expect(await within(row).findByText(/not the word “everyone”/)).toBeInTheDocument()
    await waitFor(() => expect(ana).toBeEnabled())
    await user.type(ana, '!')
    expect(within(row).queryByText(/not the word “everyone”/)).toBeNull()
  })

  it('names the file to fix when the saved names and roles cannot be read', async () => {
    vi.spyOn(api, 'getSlackSharedAccess').mockResolvedValue(data())
    vi.spyOn(api, 'setSlackSharedPerson').mockRejectedValue(refusal('record_unreadable', 409))
    renderWithProviders(<SlackSharedAccess />)
    const user = userEvent.setup()
    const role = await screen.findByRole('combobox', { name: 'Role for Ana' })
    await user.selectOptions(role, 'guest')
    // In the row of the person whose role was changed.
    expect(await within(role.closest('li')!).findByText('Fix or delete routing/slack-people.json in the Kiro Crew data folder, then try again. Until then, everyone on the list counts as a guest.')).toBeInTheDocument()
  })
})
