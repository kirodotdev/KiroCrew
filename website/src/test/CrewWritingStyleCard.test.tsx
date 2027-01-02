/* The Bot editor's Writing style section: the owner's own description of how they
 * write, up to three example lines, and the switch that lets the Bot rewrite a
 * draft the owner sends under their own name in that style. It reads and writes
 * by the Bot's roster slug, keeps Save off while a value is outside its limits,
 * cannot turn on on a Shared Crew, deletes only after one confirm, and shows a
 * teammate only that the machine owner keeps it. Every text here is synthetic. */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { onlineManager, QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { CALLER_CHANGED_EVENT } from '../api/callerChannel'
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
import { membersRosterQuery } from '../api/membersQuery'

const EXAMPLE = 'Hi [name], can we move the review to Thursday? The draft needs one more pass.'

function style(over: Partial<{ enabled: boolean; profile: string; examples: string[]; shared: boolean; revision: string }> = {}) {
  return {
    slug: 'oncall-x1',
    revision: '',
    enabled: false,
    profile: '',
    examples: [] as string[],
    shared: false,
    limits: { profile_max_chars: 2000, examples_max: 3, example_min_chars: 40, example_max_chars: 280 },
    ...over,
  }
}

const newClient = () => new QueryClient({ defaultOptions: { queries: { retry: false } } })

/** Mounts the card on *qc* and hands back its unmount, so a test can close the card
 *  and open it again on the same cache. */
function mountOn(qc: QueryClient, onDirtyChange = vi.fn()) {
  return render(
    <QueryClientProvider client={qc}>
      <CrewWritingStyleCard member="oncall" onDirtyChange={onDirtyChange} />
    </QueryClientProvider>,
  ).unmount
}

function mount(onDirtyChange = vi.fn()) {
  mountOn(newClient(), onDirtyChange)
  return onDirtyChange
}

/** What the API client fires on a sign-in in this tab or an announcement from
 *  another tab: either may carry a new caller. */
function announceCallerChange() {
  act(() => { window.dispatchEvent(new Event(CALLER_CHANGED_EVENT)) })
}

/** Queues the next read as one the test answers or refuses by hand. */
function heldRead() {
  let answer: (value: ReturnType<typeof style>) => void = () => {}
  let refuse: (error: Error) => void = () => {}
  H.api.memberWritingStyle.mockReturnValueOnce(new Promise((resolve, reject) => {
    answer = resolve
    refuse = reject
  }))
  return { answer, refuse }
}

const refusal = (code: string, message = 'only the machine owner') =>
  Object.assign(new Error(message), { body: JSON.stringify({ code }) })

/** The gateway's 409 when the record changed after this form read it. */
const staleRefusal = (revision: string) => Object.assign(
  new Error('the writing style changed after this page read it; nothing changed'),
  { body: JSON.stringify({ code: 'stale_revision', revision }) },
)

const SAVED = i18nT('pages.overview.memoryTab.saved')

// The section waits on a chain of two queries: the roster resolves the Bot's slug,
// and only then is the writing-style query enabled. A wait across both is given an
// explicit ceiling rather than Testing Library's 1 s default.
const CHAINED_QUERY_TIMEOUT_MS = 5_000

async function editable() {
  // Roster -> writing-style query: the field stays disabled until the second resolves.
  // The form mounts again once the roster gives the Bot its slug, so each check looks
  // the field up again.
  await waitFor(() => expect(screen.getByTestId('next-writing-style-profile')).not.toBeDisabled(),
    { timeout: CHAINED_QUERY_TIMEOUT_MS })
  return screen.getByTestId('next-writing-style-profile')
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
    expect(H.api.memberWritingStyle).toHaveBeenCalledWith('oncall-x1', 'oncall', expect.any(AbortSignal))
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
    }, ''))
    // Save trimmed the example; the draft still counts as saved and stops blocking.
    await waitFor(() => expect(dirty).toHaveBeenLastCalledWith(false))
  })

  it('keeps Save off while an example is outside its limits', async () => {
    mount()
    fireEvent.change(await editable(), { target: { value: 'Short.' } })
    fireEvent.click(screen.getByTestId('next-writing-style-example-add'))
    fireEvent.change(screen.getByTestId('next-writing-style-example-0'), { target: { value: 'Too short.' } })
    expect(screen.getByTestId('next-writing-style-save')).toBeDisabled()
    // The field says why, in text a screen reader reads with it, not only in its border.
    const example = screen.getByTestId('next-writing-style-example-0')
    const range = screen.getByTestId('next-writing-style-example-range-0')
    expect(example).toHaveAttribute('aria-invalid', 'true')
    expect(example).toHaveAttribute('aria-describedby', range.id)
    expect(range).toHaveTextContent(i18nT('crewEditorNext.writing_style_example_out_of_range', { used: 10, min: 40, longest: 280 }))
    fireEvent.change(screen.getByTestId('next-writing-style-example-0'), { target: { value: EXAMPLE } })
    expect(screen.getByTestId('next-writing-style-save')).not.toBeDisabled()
    expect(screen.getByTestId('next-writing-style-example-0')).not.toHaveAttribute('aria-invalid')
    expect(screen.queryByTestId('next-writing-style-example-range-0')).toBeNull()
  })

  it('keeps Save off with the switch on until a profile is written, and says why', async () => {
    mount()
    const profile = await editable()
    fireEvent.click(screen.getByTestId('next-writing-style-example-add'))
    fireEvent.change(screen.getByTestId('next-writing-style-example-0'), { target: { value: EXAMPLE } })
    // Off, a record without a profile saves as it is.
    expect(screen.getByTestId('next-writing-style-save')).not.toBeDisabled()
    fireEvent.click(toggle())
    expect(screen.getByTestId('next-writing-style-save')).toBeDisabled()
    expect(profile).toHaveAttribute('aria-invalid', 'true')
    expect(profile).toHaveAccessibleDescription(i18nT('crewEditorNext.writing_style_profile_required'))
    fireEvent.change(profile, { target: { value: '   ' } })
    expect(screen.getByTestId('next-writing-style-save')).toBeDisabled()
    fireEvent.change(profile, { target: { value: 'Short.' } })
    expect(screen.getByTestId('next-writing-style-save')).not.toBeDisabled()
    expect(screen.queryByTestId('next-writing-style-profile-required')).toBeNull()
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
    await waitFor(() => expect(H.api.deleteMemberWritingStyle).toHaveBeenCalledWith('oncall-x1', 'oncall', ''))
  })

  it('sends the revision of the record its draft was copied from, not of a later read', async () => {
    H.api.memberWritingStyle.mockResolvedValueOnce(style({ profile: 'Short.', examples: [EXAMPLE], revision: 'r1' }))
    // Another tab saved after the draft started; a later read shows that record.
    H.api.memberWritingStyle.mockResolvedValue(style({ profile: 'Newer.', examples: [EXAMPLE], revision: 'r2' }))
    mount()
    fireEvent.change(await editable(), { target: { value: 'Short and warm.' } })
    announceCallerChange()
    await waitFor(() => expect(H.api.memberWritingStyle).toHaveBeenCalledTimes(2))
    expect(await editable()).toHaveValue('Short and warm.')
    fireEvent.click(screen.getByTestId('next-writing-style-save'))
    await waitFor(() => expect(H.api.saveMemberWritingStyle).toHaveBeenCalledWith(
      'oncall-x1', 'oncall', { enabled: false, profile: 'Short and warm.', examples: [EXAMPLE] }, 'r1',
    ))
  })

  it('keeps the draft on stale_revision, says so, and saves next over the revision it names', async () => {
    H.api.memberWritingStyle.mockResolvedValueOnce(style({ profile: 'Short.', examples: [EXAMPLE], revision: 'r1' }))
    // What another tab saved, which the read after the refusal shows under the draft.
    H.api.memberWritingStyle.mockResolvedValue(style({ profile: 'Newer.', examples: [EXAMPLE], revision: 'r2' }))
    H.api.saveMemberWritingStyle.mockRejectedValueOnce(staleRefusal('r2'))
    const dirty = mount()
    fireEvent.change(await editable(), { target: { value: 'Short and warm.' } })
    fireEvent.click(screen.getByTestId('next-writing-style-save'))
    const notice = await screen.findByTestId('next-writing-style-save-error')
    expect(notice).toHaveTextContent(i18nT('crewEditorNext.writing_style_save_stale', {
      action: i18nT('crewEditorNext.writing_style_save'),
    }))
    await waitFor(() => expect(H.api.memberWritingStyle).toHaveBeenCalledTimes(2))
    expect(await editable()).toHaveValue('Short and warm.')
    expect(dirty).toHaveBeenLastCalledWith(true)
    fireEvent.click(screen.getByTestId('next-writing-style-save'))
    await waitFor(() => expect(H.api.saveMemberWritingStyle).toHaveBeenLastCalledWith(
      'oncall-x1', 'oncall', { enabled: false, profile: 'Short and warm.', examples: [EXAMPLE] }, 'r2',
    ))
  })

  it('deletes with the revision shown when Delete was pressed, and says so when it is stale', async () => {
    H.api.memberWritingStyle.mockResolvedValueOnce(style({ profile: 'Short.', examples: [EXAMPLE], revision: 'r1' }))
    H.api.memberWritingStyle.mockResolvedValue(style({ profile: 'Newer.', examples: [EXAMPLE], revision: 'r2' }))
    H.api.deleteMemberWritingStyle.mockRejectedValueOnce(staleRefusal('r2'))
    mount()
    await editable()
    fireEvent.click(screen.getByTestId('next-writing-style-delete'))
    fireEvent.click(await screen.findByRole('button', { name: i18nT('crewEditorNext.writing_style_delete') }))
    await waitFor(() => expect(H.api.deleteMemberWritingStyle).toHaveBeenCalledWith('oncall-x1', 'oncall', 'r1'))
    expect(await screen.findByTestId('next-writing-style-save-error')).toHaveTextContent(
      i18nT('crewEditorNext.writing_style_delete_stale', { action: i18nT('crewEditorNext.writing_style_delete') }),
    )
    // The read starts over, so the section shows what is stored before the next Delete.
    await waitFor(() => expect(screen.getByTestId('next-writing-style-profile')).toHaveValue('Newer.'))
    fireEvent.click(screen.getByTestId('next-writing-style-delete'))
    fireEvent.click(await screen.findByRole('button', { name: i18nT('crewEditorNext.writing_style_delete') }))
    await waitFor(() => expect(H.api.deleteMemberWritingStyle).toHaveBeenLastCalledWith('oncall-x1', 'oncall', 'r2'))
  })

  it('shows only the outcome of the latest Save or Delete', async () => {
    H.api.memberWritingStyle.mockResolvedValue(style({ profile: 'Short.', examples: [EXAMPLE] }))
    H.api.deleteMemberWritingStyle.mockRejectedValueOnce(new Error('synthetic delete refusal'))
    H.api.saveMemberWritingStyle.mockRejectedValueOnce(new Error('synthetic save refusal'))
    mount()
    await editable()
    const notice = () => screen.getByTestId('next-writing-style-save-error')
    fireEvent.click(screen.getByTestId('next-writing-style-delete'))
    fireEvent.click(await screen.findByRole('button', { name: i18nT('crewEditorNext.writing_style_delete') }))
    await waitFor(() => expect(notice()).toHaveTextContent('synthetic delete refusal'))
    expect(notice()).toHaveTextContent(i18nT('crewEditorNext.writing_style_delete_error'))

    fireEvent.change(await editable(), { target: { value: 'Short and warm.' } })
    fireEvent.click(screen.getByTestId('next-writing-style-save'))
    await waitFor(() => expect(notice()).toHaveTextContent('synthetic save refusal'))
    expect(notice()).toHaveTextContent(i18nT('crewEditorNext.writing_style_save_error'))
    expect(notice()).not.toHaveTextContent('synthetic delete refusal')

    fireEvent.click(screen.getByTestId('next-writing-style-save'))
    await waitFor(() => expect(H.api.saveMemberWritingStyle).toHaveBeenCalledTimes(2))
    await waitFor(() => expect(screen.queryByTestId('next-writing-style-save-error')).toBeNull())
  })

  it('shows no saved or draft text after a caller change until a read answers for the new caller', async () => {
    H.api.memberWritingStyle.mockResolvedValueOnce(style({ profile: 'Short.', examples: [EXAMPLE] }))
    const newCaller = heldRead()
    H.api.memberWritingStyle.mockResolvedValueOnce(style({ profile: 'Short.', examples: [EXAMPLE] }))
    const dirty = mount()
    fireEvent.change(await editable(), { target: { value: 'Short and warm.' } })
    announceCallerChange()
    await waitFor(() => expect(H.api.memberWritingStyle).toHaveBeenCalledTimes(2))
    expect(screen.getByTestId('next-writing-style-profile')).toHaveValue('')
    newCaller.refuse(refusal('owner_only'))
    expect(await screen.findByTestId('next-writing-style-owner-only')).toBeInTheDocument()
    expect(screen.queryByTestId('next-writing-style-profile')).toBeNull()
    await waitFor(() => expect(dirty).toHaveBeenLastCalledWith(false))
    // The owner signs in again: the saved record shows, and the dropped draft does not.
    announceCallerChange()
    await waitFor(() => expect(screen.getByTestId('next-writing-style-profile')).toHaveValue('Short.'))
  })

  it('reads again after a sign-in in a pane that has no cross-tab channel', async () => {
    // A document whose platform has no BroadcastChannel, or refuses it, hears of a
    // sign-in only through the client's window event.
    vi.stubGlobal('BroadcastChannel', undefined)
    try {
      H.api.memberWritingStyle.mockResolvedValueOnce(style({ profile: 'Short.', examples: [EXAMPLE] }))
      const newCaller = heldRead()
      mount()
      await editable()
      announceCallerChange()
      await waitFor(() => expect(H.api.memberWritingStyle).toHaveBeenCalledTimes(2))
      expect(screen.getByTestId('next-writing-style-profile')).toHaveValue('')
      newCaller.refuse(refusal('owner_only'))
      expect(await screen.findByTestId('next-writing-style-owner-only')).toBeInTheDocument()
    } finally {
      vi.unstubAllGlobals()
    }
  })

  it('runs a Save while the browser reports itself offline, so the editor is not held busy', async () => {
    // React Query's default network mode pauses a write issued offline before it
    // runs, and the pending write holds the editor busy, which stops Close.
    H.api.memberWritingStyle.mockResolvedValue(style({ profile: 'Short.', examples: [EXAMPLE] }))
    let finish: (value: { ok: true }) => void = () => {}
    H.api.saveMemberWritingStyle.mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
    const busy = vi.fn()
    render(
      <QueryClientProvider client={newClient()}>
        <CrewWritingStyleCard member="oncall" onBusyChange={busy} />
      </QueryClientProvider>,
    )
    fireEvent.change(await editable(), { target: { value: 'Short and warm.' } })
    const onLine = Object.getOwnPropertyDescriptor(navigator, 'onLine')
    Object.defineProperty(navigator, 'onLine', { value: false, configurable: true })
    onlineManager.setOnline(false)
    try {
      fireEvent.click(screen.getByTestId('next-writing-style-save'))
      await waitFor(() => expect(H.api.saveMemberWritingStyle).toHaveBeenCalledTimes(1))
      await waitFor(() => expect(busy).toHaveBeenLastCalledWith(true))
      await act(async () => { finish({ ok: true }) })
      await waitFor(() => expect(busy).toHaveBeenLastCalledWith(false))
    } finally {
      onlineManager.setOnline(true)
      if (onLine) Object.defineProperty(navigator, 'onLine', onLine)
      else delete (navigator as unknown as Record<string, unknown>).onLine
    }
  })

  it('hides Delete while a draft is open, so the row holds Save and Discard changes only', async () => {
    H.api.memberWritingStyle.mockResolvedValue(style({ profile: 'Short.', examples: [EXAMPLE], revision: 'r1' }))
    mount()
    const profile = await editable()
    expect(screen.getByTestId('next-writing-style-delete')).not.toBeDisabled()
    fireEvent.change(profile, { target: { value: 'Short and warm.' } })
    // Delete removes only the saved record on screen, so a draft is saved or discarded first.
    expect(screen.queryByTestId('next-writing-style-delete')).toBeNull()
    expect(screen.getByTestId('next-writing-style-save')).toBeInTheDocument()
    expect(screen.getByTestId('next-writing-style-discard')).toBeInTheDocument()
  })

  it('hides Delete after a refused Save until the draft is saved, then deletes with the saved revision', async () => {
    H.api.memberWritingStyle.mockResolvedValueOnce(style({ profile: 'Short.', examples: [EXAMPLE], revision: 'r1' }))
    // What another tab saved, which the read after the refusal shows under the draft.
    H.api.memberWritingStyle.mockResolvedValueOnce(style({ profile: 'Newer.', examples: [EXAMPLE], revision: 'r2' }))
    // What the second Save stored, which the read after it shows.
    H.api.memberWritingStyle.mockResolvedValue(style({ profile: 'Short and warm.', examples: [EXAMPLE], revision: 'r3' }))
    H.api.saveMemberWritingStyle.mockRejectedValueOnce(staleRefusal('r2'))
    mount()
    fireEvent.change(await editable(), { target: { value: 'Short and warm.' } })
    fireEvent.click(screen.getByTestId('next-writing-style-save'))
    await screen.findByTestId('next-writing-style-save-error')
    await waitFor(() => expect(H.api.memberWritingStyle).toHaveBeenCalledTimes(2))
    expect(await editable()).toHaveValue('Short and warm.')
    // The draft now rests on the record the refusal named, which the section never showed.
    expect(screen.queryByTestId('next-writing-style-delete')).toBeNull()
    fireEvent.click(screen.getByTestId('next-writing-style-save'))
    await waitFor(() => expect(H.api.saveMemberWritingStyle).toHaveBeenLastCalledWith(
      'oncall-x1', 'oncall', { enabled: false, profile: 'Short and warm.', examples: [EXAMPLE] }, 'r2',
    ))
    await waitFor(() => expect(H.api.memberWritingStyle).toHaveBeenCalledTimes(3))
    await waitFor(() => expect(screen.getByTestId('next-writing-style-delete')).not.toBeDisabled())
    fireEvent.click(screen.getByTestId('next-writing-style-delete'))
    fireEvent.click(await screen.findByRole('button', { name: i18nT('crewEditorNext.writing_style_delete') }))
    await waitFor(() => expect(H.api.deleteMemberWritingStyle).toHaveBeenCalledWith('oncall-x1', 'oncall', 'r3'))
  })

  it('discards the draft a refused Save kept and shows the newer record, with no request', async () => {
    H.api.memberWritingStyle.mockResolvedValueOnce(style({ profile: 'Short.', examples: [EXAMPLE], revision: 'r1' }))
    // What another tab saved, which the read after the refusal returns under the draft.
    H.api.memberWritingStyle.mockResolvedValue(style({ profile: 'Newer.', examples: [EXAMPLE], revision: 'r2' }))
    H.api.saveMemberWritingStyle.mockRejectedValueOnce(staleRefusal('r2'))
    const dirty = mount()
    fireEvent.change(await editable(), { target: { value: 'Short and warm.' } })
    fireEvent.click(screen.getByTestId('next-writing-style-save'))
    await screen.findByTestId('next-writing-style-save-error')
    await waitFor(() => expect(H.api.memberWritingStyle).toHaveBeenCalledTimes(2))
    expect(await editable()).toHaveValue('Short and warm.')
    expect(dirty).toHaveBeenLastCalledWith(true)
    fireEvent.click(screen.getByTestId('next-writing-style-discard'))
    expect(screen.getByTestId('next-writing-style-profile')).toHaveValue('Newer.')
    expect(screen.queryByTestId('next-writing-style-save-error')).toBeNull()
    expect(screen.queryByTestId('next-writing-style-discard')).toBeNull()
    expect(screen.getByTestId('next-writing-style-delete')).not.toBeDisabled()
    // The card reports only its own draft gone. The editor's other sections hold their
    // own edits, which a clean section no longer blocks from navigation or a Save.
    expect(dirty).toHaveBeenLastCalledWith(false)
    expect(H.api.saveMemberWritingStyle).toHaveBeenCalledTimes(1)
    expect(H.api.deleteMemberWritingStyle).not.toHaveBeenCalled()
    expect(H.api.memberWritingStyle).toHaveBeenCalledTimes(2)
    // The next draft rests on the record now shown.
    fireEvent.change(screen.getByTestId('next-writing-style-profile'), { target: { value: 'Newer, and warm.' } })
    fireEvent.click(screen.getByTestId('next-writing-style-save'))
    await waitFor(() => expect(H.api.saveMemberWritingStyle).toHaveBeenLastCalledWith(
      'oncall-x1', 'oncall', { enabled: false, profile: 'Newer, and warm.', examples: [EXAMPLE] }, 'r2',
    ))
  })

  it('discards a draft back to the saved record, and offers Discard only while a draft is open', async () => {
    H.api.memberWritingStyle.mockResolvedValue(style({ profile: 'Short.', examples: [EXAMPLE], revision: 'r1' }))
    const dirty = mount()
    const profile = await editable()
    expect(screen.queryByTestId('next-writing-style-discard')).toBeNull()
    fireEvent.change(profile, { target: { value: 'Short and warm.' } })
    expect(dirty).toHaveBeenLastCalledWith(true)
    fireEvent.click(screen.getByTestId('next-writing-style-discard'))
    expect(screen.getByTestId('next-writing-style-profile')).toHaveValue('Short.')
    expect(screen.queryByTestId('next-writing-style-discard')).toBeNull()
    expect(dirty).toHaveBeenLastCalledWith(false)
    expect(H.api.saveMemberWritingStyle).not.toHaveBeenCalled()
    expect(H.api.deleteMemberWritingStyle).not.toHaveBeenCalled()
    expect(H.api.memberWritingStyle).toHaveBeenCalledTimes(1)
  })

  it('keeps Discard off while a Save is in flight, and the Save that lands clears the draft', async () => {
    H.api.memberWritingStyle.mockResolvedValueOnce(style({ profile: 'Short.', examples: [EXAMPLE], revision: 'r1' }))
    H.api.memberWritingStyle.mockResolvedValue(style({ profile: 'Short and warm.', examples: [EXAMPLE], revision: 'r2' }))
    let finish: (value: { ok: true }) => void = () => {}
    H.api.saveMemberWritingStyle.mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
    const dirty = mount()
    fireEvent.change(await editable(), { target: { value: 'Short and warm.' } })
    fireEvent.click(screen.getByTestId('next-writing-style-save'))
    await waitFor(() => expect(H.api.saveMemberWritingStyle).toHaveBeenCalledTimes(1))
    // The write's outcome decides what the draft becomes, so it cannot go while the write is out.
    expect(screen.getByTestId('next-writing-style-discard')).toBeDisabled()
    await act(async () => { finish({ ok: true }) })
    await waitFor(() => expect(screen.queryByTestId('next-writing-style-discard')).toBeNull())
    expect(dirty).toHaveBeenLastCalledWith(false)
  })

  // Every way a Save leaves the draft standing. Discard sends nothing, so it is on in
  // each once no read or write is out, a failed read included, which turns Save off.
  it.each([
    ['a Save that fails', refusal('writing_style_write_failed', 'could not save the writing style'), undefined, 'Short.'],
    ['a Save refused on a Crew that became shared',
      refusal('writing_style_shared', 'writing style works only on a Crew one person uses'), undefined, 'Short.'],
    ['a refused Save whose read shows the Crew shared',
      staleRefusal('r2'), style({ enabled: true, profile: 'Newer.', examples: [EXAMPLE], revision: 'r2', shared: true }), 'Newer.'],
    ['a refused Save whose read shows the record deleted elsewhere', staleRefusal(''), style(), ''],
    ['a refused Save whose read fails', staleRefusal('r2'), new Error('synthetic network failure'), ''],
  ] as const)('offers Discard after %s, and it drops only the draft, with no request', async (_state, refused, reread, shown) => {
    H.api.memberWritingStyle.mockResolvedValueOnce(style({ enabled: true, profile: 'Short.', examples: [EXAMPLE], revision: 'r1' }))
    if (reread instanceof Error) H.api.memberWritingStyle.mockRejectedValueOnce(reread)
    else if (reread) H.api.memberWritingStyle.mockResolvedValueOnce(reread)
    H.api.saveMemberWritingStyle.mockRejectedValueOnce(refused)
    const dirty = mount()
    fireEvent.change(await editable(), { target: { value: 'Short and warm.' } })
    fireEvent.click(screen.getByTestId('next-writing-style-save'))
    if (reread instanceof Error) {
      await waitFor(() => expect(screen.getByTestId('next-writing-style-load-error')).toHaveTextContent(reread.message))
      expect(screen.getByTestId('next-writing-style-save')).toBeDisabled()
    } else {
      await screen.findByTestId('next-writing-style-save-error')
      if (reread) {
        await waitFor(() => expect(H.api.memberWritingStyle).toHaveBeenCalledTimes(2))
        await editable()
      }
    }
    expect(dirty).toHaveBeenLastCalledWith(true)
    expect(screen.getByTestId('next-writing-style-discard')).not.toBeDisabled()
    fireEvent.click(screen.getByTestId('next-writing-style-discard'))
    expect(screen.getByTestId('next-writing-style-profile')).toHaveValue(shown)
    expect(screen.queryByTestId('next-writing-style-discard')).toBeNull()
    expect(screen.queryByTestId('next-writing-style-save-error')).toBeNull()
    expect(dirty).toHaveBeenLastCalledWith(false)
    expect(H.api.saveMemberWritingStyle).toHaveBeenCalledTimes(1)
    expect(H.api.deleteMemberWritingStyle).not.toHaveBeenCalled()
    expect(H.api.memberWritingStyle).toHaveBeenCalledTimes(reread === undefined ? 1 : 2)
  })

  it('keeps Discard off while a read is out, and offers it for a draft a failed read hides', async () => {
    H.api.memberWritingStyle.mockResolvedValueOnce(style({ profile: 'Short.', examples: [EXAMPLE] }))
    const afterChange = heldRead()
    const dirty = mount()
    fireEvent.change(await editable(), { target: { value: 'Short and warm.' } })
    announceCallerChange()
    await waitFor(() => expect(H.api.memberWritingStyle).toHaveBeenCalledTimes(2))
    await waitFor(() => expect(screen.getByTestId('next-writing-style-discard')).toBeDisabled())
    // A failure that names no caller keeps the draft, hidden, so the section stays dirty.
    afterChange.refuse(new Error('synthetic network failure'))
    await waitFor(() =>
      expect(screen.getByTestId('next-writing-style-load-error')).toHaveTextContent('synthetic network failure'))
    expect(dirty).toHaveBeenLastCalledWith(true)
    expect(screen.getByTestId('next-writing-style-discard')).not.toBeDisabled()
    fireEvent.click(screen.getByTestId('next-writing-style-discard'))
    expect(screen.queryByTestId('next-writing-style-discard')).toBeNull()
    expect(dirty).toHaveBeenLastCalledWith(false)
    expect(H.api.memberWritingStyle).toHaveBeenCalledTimes(2)
  })

  it('reads again after a Save while the browser reports itself offline, so Delete sends the new revision', async () => {
    H.api.memberWritingStyle.mockResolvedValueOnce(style({ profile: 'Short.', examples: [EXAMPLE], revision: 'r1' }))
    H.api.memberWritingStyle.mockResolvedValue(style({ profile: 'Short and warm.', examples: [EXAMPLE], revision: 'r2' }))
    mount()
    fireEvent.change(await editable(), { target: { value: 'Short and warm.' } })
    const onLine = Object.getOwnPropertyDescriptor(navigator, 'onLine')
    Object.defineProperty(navigator, 'onLine', { value: false, configurable: true })
    onlineManager.setOnline(false)
    try {
      fireEvent.click(screen.getByTestId('next-writing-style-save'))
      await waitFor(() => expect(H.api.saveMemberWritingStyle).toHaveBeenCalledTimes(1))
      // The read after the Save runs although the browser reports itself offline.
      await waitFor(() => expect(H.api.memberWritingStyle).toHaveBeenCalledTimes(2))
      await editable()
      fireEvent.click(screen.getByTestId('next-writing-style-delete'))
      fireEvent.click(await screen.findByRole('button', { name: i18nT('crewEditorNext.writing_style_delete') }))
      await waitFor(() => expect(H.api.deleteMemberWritingStyle).toHaveBeenCalledWith('oncall-x1', 'oncall', 'r2'))
    } finally {
      onlineManager.setOnline(true)
      if (onLine) Object.defineProperty(navigator, 'onLine', onLine)
      else delete (navigator as unknown as Record<string, unknown>).onLine
    }
  })

  it('keeps the draft when another tab opens for the same caller', async () => {
    H.api.memberWritingStyle.mockResolvedValueOnce(style({ profile: 'Short.', examples: [EXAMPLE] }))
    const sameCaller = heldRead()
    const dirty = mount()
    fireEvent.change(await editable(), { target: { value: 'Short and warm.' } })
    announceCallerChange()
    await waitFor(() => expect(H.api.memberWritingStyle).toHaveBeenCalledTimes(2))
    expect(screen.getByTestId('next-writing-style-profile')).toHaveValue('')
    // Only the machine owner's read answers, so the draft is still theirs.
    sameCaller.answer(style({ profile: 'Short.', examples: [EXAMPLE] }))
    await waitFor(() => expect(screen.getByTestId('next-writing-style-profile')).toHaveValue('Short and warm.'))
    expect(dirty).toHaveBeenLastCalledWith(true)
  })

  it('drops the draft when a read is refused with no announcement before it', async () => {
    H.api.memberWritingStyle.mockResolvedValueOnce(style({ profile: 'Short.', examples: [EXAMPLE] }))
    H.api.memberWritingStyle.mockRejectedValueOnce(refusal('owner_only', 'owner authorization required'))
    H.api.memberWritingStyle.mockResolvedValueOnce(style({ profile: 'Short.', examples: [EXAMPLE] }))
    const qc = newClient()
    const dirty = vi.fn()
    mountOn(qc, dirty)
    fireEvent.change(await editable(), { target: { value: 'Short and warm.' } })
    void qc.invalidateQueries({ queryKey: ['member-writing-style'] })
    await waitFor(() =>
      expect(screen.getByTestId('next-writing-style-owner-only')).toHaveTextContent('owner authorization required'))
    await waitFor(() => expect(dirty).toHaveBeenLastCalledWith(false))
    void qc.invalidateQueries({ queryKey: ['member-writing-style'] })
    await waitFor(() => expect(screen.getByTestId('next-writing-style-profile')).toHaveValue('Short.'))
  })

  it('hides Saved after a caller change until a read answers, and drops it on a refusal', async () => {
    H.api.memberWritingStyle.mockResolvedValueOnce(style({ profile: 'Short.', examples: [EXAMPLE] }))
    H.api.memberWritingStyle.mockResolvedValueOnce(style({ profile: 'Short and warm.', examples: [EXAMPLE] }))
    const newCaller = heldRead()
    H.api.memberWritingStyle.mockResolvedValueOnce(style({ profile: 'Short and warm.', examples: [EXAMPLE] }))
    mount()
    fireEvent.change(await editable(), { target: { value: 'Short and warm.' } })
    fireEvent.click(screen.getByTestId('next-writing-style-save'))
    await waitFor(() => expect(screen.getByTestId('next-writing-style-save')).toHaveTextContent(SAVED))
    await waitFor(() => expect(H.api.memberWritingStyle).toHaveBeenCalledTimes(2))
    announceCallerChange()
    await waitFor(() => expect(H.api.memberWritingStyle).toHaveBeenCalledTimes(3))
    expect(screen.getByTestId('next-writing-style-save')).not.toHaveTextContent(SAVED)
    newCaller.refuse(refusal('owner_only'))
    await screen.findByTestId('next-writing-style-owner-only')
    announceCallerChange()
    await editable()
    expect(screen.getByTestId('next-writing-style-save')).not.toHaveTextContent(SAVED)
  })

  it('hides a failed write after a caller change until a read answers, and drops it on a refusal', async () => {
    H.api.memberWritingStyle.mockResolvedValueOnce(style({ profile: 'Short.', examples: [EXAMPLE] }))
    const sameCaller = heldRead()
    const newCaller = heldRead()
    H.api.memberWritingStyle.mockResolvedValueOnce(style({ profile: 'Short.', examples: [EXAMPLE] }))
    H.api.saveMemberWritingStyle.mockRejectedValueOnce(new Error('synthetic save refusal'))
    mount()
    fireEvent.change(await editable(), { target: { value: 'Short and warm.' } })
    fireEvent.click(screen.getByTestId('next-writing-style-save'))
    const notice = () => screen.queryByTestId('next-writing-style-save-error')
    await waitFor(() => expect(notice()).toHaveTextContent('synthetic save refusal'))
    announceCallerChange()
    await waitFor(() => expect(H.api.memberWritingStyle).toHaveBeenCalledTimes(2))
    expect(notice()).toBeNull()
    sameCaller.answer(style({ profile: 'Short.', examples: [EXAMPLE] }))
    await waitFor(() => expect(notice()).toHaveTextContent('synthetic save refusal'))
    announceCallerChange()
    await waitFor(() => expect(H.api.memberWritingStyle).toHaveBeenCalledTimes(3))
    newCaller.refuse(refusal('owner_only'))
    await screen.findByTestId('next-writing-style-owner-only')
    announceCallerChange()
    await editable()
    expect(notice()).toBeNull()
  })

  it('keeps nothing of the record, the draft or a failed write once the card closes', async () => {
    H.api.memberWritingStyle.mockResolvedValueOnce(style({ profile: 'Short.', examples: [EXAMPLE] }))
    heldRead()
    H.api.saveMemberWritingStyle.mockRejectedValueOnce(new Error('synthetic save refusal'))
    const qc = newClient()
    const unmount = mountOn(qc)
    fireEvent.change(await editable(), { target: { value: 'Short and warm.' } })
    fireEvent.click(screen.getByTestId('next-writing-style-save'))
    await waitFor(() => expect(screen.getByTestId('next-writing-style-save-error')).toHaveTextContent('synthetic save refusal'))
    unmount()
    // The record leaves the cache with the card, whose listener is what hears a caller change.
    await waitFor(() => expect(qc.getQueryCache().findAll({ queryKey: ['member-writing-style'] })).toHaveLength(0))
    mountOn(qc)
    await waitFor(() => expect(H.api.memberWritingStyle).toHaveBeenCalledTimes(2))
    expect(screen.getByTestId('next-writing-style-profile')).toHaveValue('')
    expect(screen.queryByTestId('next-writing-style-example-0')).toBeNull()
    expect(screen.queryByTestId('next-writing-style-save-error')).toBeNull()
  })

  it.each(['succeeds', 'fails'])('keeps no copy of a Save that %s once the card closes', async outcome => {
    if (outcome === 'fails') H.api.saveMemberWritingStyle.mockRejectedValueOnce(new Error('synthetic save refusal'))
    const qc = newClient()
    const unmount = mountOn(qc)
    fireEvent.change(await editable(), { target: { value: 'Short and warm.' } })
    fireEvent.click(screen.getByTestId('next-writing-style-save'))
    await waitFor(() => expect(H.api.saveMemberWritingStyle).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(qc.getMutationCache().getAll().every(m => m.state.status !== 'pending')).toBe(true))
    unmount()
    // The write's cache entry holds the text it sent, so it leaves with the card.
    await waitFor(() => expect(qc.getMutationCache().getAll()).toHaveLength(0))
  })

  it('mounts a new form with no draft when the Bot name resolves to another slug', async () => {
    H.api.memberWritingStyle.mockResolvedValueOnce(style({ profile: 'Short.', examples: [EXAMPLE] }))
    H.api.memberWritingStyle.mockResolvedValueOnce(style({ profile: 'The new Bot.' }))
    const qc = newClient()
    const dirty = vi.fn()
    mountOn(qc, dirty)
    fireEvent.change(await editable(), { target: { value: 'Short and warm.' } })
    expect(dirty).toHaveBeenLastCalledWith(true)
    // The Bot is deleted and made again under the same name, and the roster gives it a new slug.
    H.api.members.mockResolvedValue({ members: [{ name: 'oncall', slug: 'oncall-x2' }] })
    await act(async () => { await qc.invalidateQueries({ queryKey: membersRosterQuery.queryKey }) })
    await waitFor(() => expect(screen.getByTestId('next-writing-style-profile')).toHaveValue('The new Bot.'),
      { timeout: CHAINED_QUERY_TIMEOUT_MS })
    expect(H.api.memberWritingStyle).toHaveBeenLastCalledWith('oncall-x2', 'oncall', expect.any(AbortSignal))
    expect(dirty).toHaveBeenLastCalledWith(false)
    expect(screen.getByTestId('next-writing-style-save')).toBeDisabled()
  })

  it('keeps every control off when the saved record cannot be read', async () => {
    // A blank form here would let a Save write over the record the read could not open.
    H.api.memberWritingStyle.mockRejectedValueOnce(
      refusal('writing_style_unreadable', 'could not read the saved writing style'))
    mount()
    await waitFor(() =>
      expect(screen.getByTestId('next-writing-style-load-error')).toHaveTextContent('could not read the saved writing style'),
    { timeout: CHAINED_QUERY_TIMEOUT_MS })
    expect(screen.getByTestId('next-writing-style-profile')).toBeDisabled()
    expect(toggle()).toHaveAttribute('aria-disabled', 'true')
    expect(screen.getByTestId('next-writing-style-example-add')).toBeDisabled()
    expect(screen.getByTestId('next-writing-style-save')).toBeDisabled()
    expect(screen.queryByTestId('next-writing-style-delete')).toBeNull()
  })

  it('cancels a read still out when the card closes, so the card reads again when it opens', async () => {
    const closed = heldRead()
    const reopened = heldRead()
    const qc = newClient()
    const unmount = mountOn(qc)
    await waitFor(() => expect(H.api.memberWritingStyle).toHaveBeenCalledTimes(1), { timeout: CHAINED_QUERY_TIMEOUT_MS })
    unmount()
    // A caller change while the card is closed reaches no listener.
    announceCallerChange()
    mountOn(qc)
    await waitFor(() => expect(H.api.memberWritingStyle).toHaveBeenCalledTimes(2), { timeout: CHAINED_QUERY_TIMEOUT_MS })
    // The cancelled read's answer, sent for the earlier caller, shows nothing.
    await act(async () => { closed.answer(style({ profile: 'Short.', examples: [EXAMPLE] })) })
    expect(screen.getByTestId('next-writing-style-profile')).toHaveValue('')
    reopened.refuse(refusal('owner_only'))
    expect(await screen.findByTestId('next-writing-style-owner-only')).toBeInTheDocument()
    expect(screen.queryByTestId('next-writing-style-profile')).toBeNull()
  })

  it('ends the Saved timer of an earlier Save when a later Save starts its own', async () => {
    H.api.memberWritingStyle.mockResolvedValue(style({ profile: 'Short.', examples: [EXAMPLE] }))
    const setTimer = vi.spyOn(globalThis, 'setTimeout')
    const clearTimer = vi.spyOn(globalThis, 'clearTimeout')
    try {
      mount()
      fireEvent.change(await editable(), { target: { value: 'Short and warm.' } })
      fireEvent.click(screen.getByTestId('next-writing-style-save'))
      await waitFor(() => expect(screen.getByTestId('next-writing-style-save')).toHaveTextContent(SAVED))
      fireEvent.change(await editable(), { target: { value: 'Short, warm and plain.' } })
      fireEvent.click(screen.getByTestId('next-writing-style-save'))
      await waitFor(() => expect(H.api.saveMemberWritingStyle).toHaveBeenCalledTimes(2))
      await waitFor(() => expect(screen.getByTestId('next-writing-style-save')).toHaveTextContent(SAVED))
      // The Saved label's timers are the only ones this card starts at 2 s.
      const savedTimers = setTimer.mock.calls.flatMap((call, i) =>
        call[1] === 2000 ? [setTimer.mock.results[i].value] : [])
      expect(savedTimers).toHaveLength(2)
      expect(clearTimer).toHaveBeenCalledWith(savedTimers[0])
    } finally {
      setTimer.mockRestore()
      clearTimer.mockRestore()
    }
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
    // The cache still holds the revision the Save replaced, so Delete waits for the read.
    if (action === 'save') expect(screen.getByTestId('next-writing-style-delete')).toBeDisabled()
    if (action === 'delete') expect(screen.queryByTestId('next-writing-style-delete')).toBeNull()
  })

  it('shows a teammate only that the machine owner keeps it, as the refusal', async () => {
    H.api.memberWritingStyle.mockRejectedValue(
      Object.assign(new Error('only the machine owner'), { body: JSON.stringify({ code: 'owner_only' }) }),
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
