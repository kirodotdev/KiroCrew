/* The Bot editor's Writing style section: the owner's own description of how they
 * write, up to three example lines, and the switch that lets the Bot rewrite a
 * draft the owner sends under their own name in that style. It reads and writes
 * by the Bot's roster slug, keeps Save off while a value is outside its limits,
 * cannot turn on on a Shared Crew, deletes only after one confirm, and shows a
 * teammate only that the machine owner keeps it. Every text here is synthetic. */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { i18nT } from '../i18n/t'

const H = vi.hoisted(() => ({
  api: {
    members: vi.fn(),
    memberWritingStyle: vi.fn(),
    saveMemberWritingStyle: vi.fn(),
    deleteMemberWritingStyle: vi.fn(),
  },
}))

vi.mock('../api/client', () => ({ api: H.api, ApiError: class ApiError extends Error {} }))

import CrewWritingStyleCard from '../components/crew/CrewWritingStyleCard'

const EXAMPLE = 'Hi [name], can we move the review to Thursday? The draft needs one more pass.'

function style(over: Partial<{ enabled: boolean; profile: string; examples: string[]; shared: boolean }> = {}) {
  return {
    slug: 'oncall-x1',
    enabled: false,
    profile: '',
    examples: [] as string[],
    shared: false,
    limits: { profile_max_chars: 2000, examples_max: 3, example_min_chars: 40, example_max_chars: 280 },
    ...over,
  }
}

function mount(onDirtyChange = vi.fn()) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={qc}>
      <CrewWritingStyleCard member="oncall" onDirtyChange={onDirtyChange} />
    </QueryClientProvider>,
  )
  return onDirtyChange
}

// The section waits on a chain of two queries: the roster resolves the Bot's slug,
// and only then is the writing-style query enabled. A wait across both is given an
// explicit ceiling rather than Testing Library's 1 s default.
const CHAINED_QUERY_TIMEOUT_MS = 5_000

async function editable() {
  const profile = await screen.findByTestId('next-writing-style-profile')
  // Roster -> writing-style query: the field stays disabled until the second resolves.
  await waitFor(() => expect(profile).not.toBeDisabled(), { timeout: CHAINED_QUERY_TIMEOUT_MS })
  return profile
}

const toggle = () => screen.getByRole('switch', { name: i18nT('crewEditorNext.writing_style_switch_label') })

beforeEach(() => {
  H.api.members.mockReset().mockResolvedValue({ members: [{ name: 'oncall', slug: 'oncall-x1' }] })
  H.api.memberWritingStyle.mockReset().mockResolvedValue(style())
  H.api.saveMemberWritingStyle.mockReset().mockResolvedValue({ ok: true })
  H.api.deleteMemberWritingStyle.mockReset().mockResolvedValue({ ok: true, removed: true })
})

describe('CrewWritingStyleCard', () => {
  it('starts off for a Bot with no record and saves the switch, profile and examples', async () => {
    const dirty = mount()
    const profile = await editable()
    expect(H.api.memberWritingStyle).toHaveBeenCalledWith('oncall-x1', 'oncall')
    expect(toggle()).toHaveAttribute('aria-checked', 'false')
    fireEvent.change(profile, { target: { value: 'Short and warm.' } })
    fireEvent.click(toggle())
    fireEvent.click(screen.getByTestId('next-writing-style-example-add'))
    fireEvent.change(screen.getByTestId('next-writing-style-example-0'), { target: { value: `  ${EXAMPLE}  ` } })
    // The host blocks leaving the section while a draft stands.
    expect(dirty).toHaveBeenLastCalledWith(true)
    fireEvent.click(screen.getByTestId('next-writing-style-save'))
    await waitFor(() => expect(H.api.saveMemberWritingStyle).toHaveBeenCalledWith('oncall-x1', 'oncall', {
      enabled: true,
      profile: 'Short and warm.',
      examples: [EXAMPLE],
    }))
    // Save trimmed the example; the draft still counts as saved and stops blocking.
    await waitFor(() => expect(dirty).toHaveBeenLastCalledWith(false))
  })

  it('keeps Save off while an example is outside its limits', async () => {
    mount()
    fireEvent.change(await editable(), { target: { value: 'Short.' } })
    fireEvent.click(screen.getByTestId('next-writing-style-example-add'))
    fireEvent.change(screen.getByTestId('next-writing-style-example-0'), { target: { value: 'Too short.' } })
    expect(screen.getByTestId('next-writing-style-save')).toBeDisabled()
    fireEvent.change(screen.getByTestId('next-writing-style-example-0'), { target: { value: EXAMPLE } })
    expect(screen.getByTestId('next-writing-style-save')).not.toBeDisabled()
  })

  it('offers no more than the limit of examples', async () => {
    H.api.memberWritingStyle.mockResolvedValue(style({ profile: 'Short.', examples: [EXAMPLE, EXAMPLE, EXAMPLE] }))
    mount()
    await editable()
    expect(screen.queryByTestId('next-writing-style-example-add')).toBeNull()
  })

  it('keeps the switch off on a Shared Crew and says why', async () => {
    H.api.memberWritingStyle.mockResolvedValue(style({ enabled: true, profile: 'Short.', shared: true }))
    mount()
    await editable()
    expect(toggle()).toHaveAttribute('aria-disabled', 'true')
    expect(toggle()).toHaveAttribute('aria-checked', 'false')
    expect(screen.getByText(i18nT('crewEditorNext.writing_style_shared'))).toBeInTheDocument()
  })

  it('deletes the record only after one confirm', async () => {
    H.api.memberWritingStyle.mockResolvedValue(style({ enabled: true, profile: 'Short.', examples: [EXAMPLE] }))
    mount()
    await editable()
    fireEvent.click(screen.getByTestId('next-writing-style-delete'))
    const confirm = await screen.findByRole('button', { name: i18nT('crewEditorNext.writing_style_delete') })
    expect(H.api.deleteMemberWritingStyle).not.toHaveBeenCalled()
    fireEvent.click(confirm)
    await waitFor(() => expect(H.api.deleteMemberWritingStyle).toHaveBeenCalledWith('oncall-x1', 'oncall'))
  })

  it('shows only the outcome of the latest Save or Delete', async () => {
    H.api.memberWritingStyle.mockResolvedValue(style({ profile: 'Short.', examples: [EXAMPLE] }))
    H.api.saveMemberWritingStyle.mockRejectedValueOnce(new Error('synthetic save refusal'))
    H.api.deleteMemberWritingStyle.mockRejectedValueOnce(new Error('synthetic delete refusal'))
    mount()
    fireEvent.change(await editable(), { target: { value: 'Short and warm.' } })
    const notice = () => screen.getByTestId('next-writing-style-save-error')
    fireEvent.click(screen.getByTestId('next-writing-style-save'))
    await waitFor(() => expect(notice()).toHaveTextContent('synthetic save refusal'))
    expect(notice()).toHaveTextContent(i18nT('crewEditorNext.writing_style_save_error'))

    fireEvent.click(screen.getByTestId('next-writing-style-delete'))
    fireEvent.click(await screen.findByRole('button', { name: i18nT('crewEditorNext.writing_style_delete') }))
    await waitFor(() => expect(notice()).toHaveTextContent('synthetic delete refusal'))
    expect(notice()).toHaveTextContent(i18nT('crewEditorNext.writing_style_delete_error'))
    expect(notice()).not.toHaveTextContent('synthetic save refusal')

    fireEvent.click(screen.getByTestId('next-writing-style-save'))
    await waitFor(() => expect(H.api.saveMemberWritingStyle).toHaveBeenCalledTimes(2))
    await waitFor(() => expect(screen.queryByTestId('next-writing-style-save-error')).toBeNull())
  })

  it('says Saved only for a Save, not for a Delete right after one', async () => {
    H.api.memberWritingStyle.mockResolvedValue(style({ profile: 'Short.', examples: [EXAMPLE] }))
    mount()
    fireEvent.change(await editable(), { target: { value: 'Short and warm.' } })
    const saveButton = screen.getByTestId('next-writing-style-save')
    fireEvent.click(saveButton)
    await waitFor(() => expect(saveButton).toHaveTextContent(i18nT('pages.overview.memoryTab.saved')))
    await waitFor(() => expect(screen.getByTestId('next-writing-style-delete')).not.toBeDisabled())
    fireEvent.click(screen.getByTestId('next-writing-style-delete'))
    fireEvent.click(await screen.findByRole('button', { name: i18nT('crewEditorNext.writing_style_delete') }))
    await waitFor(() => expect(H.api.deleteMemberWritingStyle).toHaveBeenCalled())
    // The Delete is now the latest write, so the label stops saying Saved at once.
    expect(saveButton).not.toHaveTextContent(i18nT('pages.overview.memoryTab.saved'))
  })

  it.each(['save', 'delete'] as const)('shows what a %s committed while the next read is still out', async (action) => {
    H.api.memberWritingStyle.mockReturnValue(new Promise(() => {}))
    H.api.memberWritingStyle.mockResolvedValueOnce(style({ enabled: true, profile: 'Short.', examples: [EXAMPLE] }))
    mount()
    const profile = await editable()
    if (action === 'save') {
      fireEvent.change(profile, { target: { value: 'Short and warm.' } })
      fireEvent.click(screen.getByTestId('next-writing-style-save'))
    } else {
      fireEvent.click(screen.getByTestId('next-writing-style-delete'))
      fireEvent.click(await screen.findByRole('button', { name: i18nT('crewEditorNext.writing_style_delete') }))
    }
    // The write succeeded and the read it triggered never answers.
    await waitFor(() => expect(H.api.memberWritingStyle).toHaveBeenCalledTimes(2))
    expect(screen.getByTestId('next-writing-style-profile')).toHaveValue(action === 'save' ? 'Short and warm.' : '')
    if (action === 'delete') expect(screen.queryByTestId('next-writing-style-delete')).toBeNull()
  })

  it('shows a teammate only that the machine owner keeps it, as the refusal', async () => {
    H.api.memberWritingStyle.mockRejectedValue(
      Object.assign(new Error('only the machine owner'), { body: JSON.stringify({ code: 'machine_owner_only' }) }),
    )
    mount()
    // Roster -> writing-style query: the owner-only view appears once the second fails.
    const notice = await screen.findByTestId('next-writing-style-owner-only', {}, { timeout: CHAINED_QUERY_TIMEOUT_MS })
    expect(notice).toHaveTextContent(i18nT('crewEditorNext.writing_style_owner_only'))
    // The server's message is the journal key that recovers the refusal's report.
    expect(notice).toHaveTextContent('only the machine owner')
    expect(notice).toHaveAttribute('role', 'alert')
    expect(screen.queryByTestId('next-writing-style-profile')).toBeNull()
  })
})
