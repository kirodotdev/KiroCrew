/**
 * SteeringTab: a save built on an older read is refused (409 `content_conflict`,
 * nothing written). The draft stays beside the conflict copy, the read is
 * refetched, and Edit pressed again seeds from the file as it is now and saves
 * against that base. A save's outcome belongs to the draft that sent it.
 */
import { BASE, FILES, FakeApiError, mockApi, openCreateDialog, phone, renderTab, seedSteeringMocks } from './steeringTabSetup'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, waitFor, fireEvent, within, act } from '@testing-library/react'
import { QueryClient, QueryClientProvider, onlineManager } from '@tanstack/react-query'
import { confirmAction } from './confirmAction'
import { i18nT } from '../i18n/t'
import { namedCeiling } from './namedCeiling'
import SteeringTab from '../pages/overview/SteeringTab'
import { store } from '../store'
import { setActiveSlot } from '../store/chatSlice'

beforeEach(() => {
  vi.resetAllMocks()
  seedSteeringMocks()
})

describe('SteeringTab: a stale save', () => {
  // A held list refetch is queued with mockImplementationOnce; an unused one must not reach a later test.
  afterEach(() => mockApi.steeringFiles.mockReset())
  const NEW = 'c'.repeat(64)
  const editor = () => screen.getByLabelText('Edit personal.md')
  const conflictCopy = () => i18nT('pages.overview.steeringTab.content_conflict_hint')
  // While the latest version loads, Edit is busy and says so.
  const loadingEdit = () => screen.getByText(i18nT('pages.overview.steeringTab.edit_loading')).closest('button')
  const editAndSave = async (value: string) => {
    fireEvent.click(screen.getByText('Edit'))
    fireEvent.change(editor(), { target: { value } })
    fireEvent.click(screen.getByText('Save'))
  }
  const savedWith = (content: string, base: string) => waitFor(() => expect(mockApi.updateSteering)
    .toHaveBeenLastCalledWith('user/personal.md', content, undefined, 'pk-listed', undefined, base))
  // Chain: list query -> auto-select effect -> detail query -> markdown.
  const shown = async () => { renderTab(); await waitFor(() => expect(screen.getByTestId('md')).toBeInTheDocument(), namedCeiling('STEERING_DETAIL_READY', 5000)) }
  const discard = () => { fireEvent.click(screen.getByText('Cancel')); return confirmAction('Discard') }

  it('keeps the draft, refetches read and list row, and only then lets Edit save against the current file', async () => {
    mockApi.updateSteering.mockRejectedValueOnce(new FakeApiError(409, 'changed', JSON.stringify({ code: 'content_conflict' })))
    await shown()
    let settle: (v: unknown) => void = () => {}
    mockApi.steeringFile.mockImplementationOnce(() => new Promise(r => { settle = r }))
    const listReads = mockApi.steeringFiles.mock.calls.length
    await editAndSave('# Personal\nmine')
    expect(await screen.findByText(conflictCopy())).toBeInTheDocument()
    expect(editor()).toHaveValue('# Personal\nmine')
    await waitFor(() => expect(mockApi.steeringFile).toHaveBeenCalledTimes(2))
    await waitFor(() => expect(mockApi.steeringFiles.mock.calls.length).toBeGreaterThan(listReads))
    await discard()
    await waitFor(() => expect(loadingEdit()).toHaveAttribute('aria-busy', 'true'))
    expect(loadingEdit()).toHaveAttribute('aria-disabled', 'true')
    expect(loadingEdit()).not.toBeDisabled()
    fireEvent.click(loadingEdit()!)
    expect(screen.queryByLabelText('Edit personal.md')).toBeNull()
    expect(screen.getByText(conflictCopy())).toBeInTheDocument()
    settle({ hash: NEW, key: 'user/personal.md', content: '# Personal\nagent', path: '~/.kiro/steering/personal.md', source: 'user' })
    await waitFor(() => expect(screen.getByTestId('md')).toHaveTextContent('agent'))
    await waitFor(() => expect(screen.getByText('Edit').closest('button')).toBeEnabled())
    expect(screen.queryByText(conflictCopy())).toBeNull()
    fireEvent.click(screen.getByText('Edit'))
    expect(editor()).toHaveValue('# Personal\nagent')
    fireEvent.change(editor(), { target: { value: '# Personal\nagent\nmine' } })
    fireEvent.click(screen.getByText('Save'))
    await savedWith('# Personal\nagent\nmine', NEW)
  })

  it('says a file grown past the cap cannot be saved here, then shows the read refusal until Refresh loads it again', async () => {
    const tooLarge = () => new FakeApiError(413, 'file too large (300000 bytes; cap 262144)', JSON.stringify({ code: 'file_too_large' }))
    const hint = () => i18nT('pages.overview.steeringTab.file_too_large_hint')
    mockApi.updateSteering.mockRejectedValueOnce(tooLarge())
    await shown()
    mockApi.steeringFile.mockRejectedValueOnce(tooLarge())
    await editAndSave('# Personal\nmine')
    expect(await screen.findByText(hint())).toBeInTheDocument()
    expect(screen.queryByText(conflictCopy())).toBeNull()
    expect(editor()).toHaveValue('# Personal\nmine')
    // Closing the draft clears the notice; the older read is dropped, so Edit cannot reopen it.
    await discard()
    // Chain: refusal drops the read -> its replacement GET fails -> error render.
    expect(await screen.findByText('file too large (300000 bytes; cap 262144)', undefined, namedCeiling('STEERING_DETAIL_READY', 5000))).toBeInTheDocument()
    expect(screen.queryByText(hint())).toBeNull()
    expect(screen.getByText('Edit').closest('button')).toBeDisabled()
    // Made smaller elsewhere: Refresh retries the refused read.
    mockApi.steeringFile.mockResolvedValueOnce({ hash: NEW, key: 'user/personal.md', content: '# Personal\nshort', path: '~/.kiro/steering/personal.md', source: 'user' })
    fireEvent.click(screen.getByLabelText(i18nT('pages.overview.steeringTab.refresh_steering_files')))
    await waitFor(() => expect(screen.getByTestId('md')).toHaveTextContent('short'))
    fireEvent.click(screen.getByText('Edit'))
    expect(editor()).toHaveValue('# Personal\nshort')
  })

  it.each([
    ['409', () => new FakeApiError(409, 'changed', JSON.stringify({ code: 'content_conflict' })), conflictCopy],
    ['413', () => new FakeApiError(413, 'file too large (300000 bytes; cap 262144)', JSON.stringify({ code: 'file_too_large' })), () => i18nT('pages.overview.steeringTab.file_too_large_hint')],
  ])('keeps a late %s for a left draft off the next file\'s editor', async (_status, refusal, copy) => {
    await shown()
    let refuse: (e: unknown) => void = () => {}
    mockApi.updateSteering.mockImplementationOnce(() => new Promise((_r, j) => { refuse = j }))
    mockApi.steeringFile.mockImplementation((key: string) => Promise.resolve(key === 'workspace/api.md'
      ? { hash: NEW, key, content: '# API\nbody', path: '~/proj/.kiro/steering/api.md', source: 'workspace' }
      : { hash: BASE, key, content: '# Personal\nbody', path: '~/.kiro/steering/personal.md', source: 'user' }))
    await editAndSave('# Personal\nmine')
    fireEvent.click(screen.getByRole('button', { name: 'Select api.md' }))
    await confirmAction('Discard')
    await waitFor(() => expect(screen.getByTestId('md')).toHaveTextContent('API'))
    fireEvent.click(screen.getByText('Edit'))
    fireEvent.change(screen.getByLabelText('Edit api.md'), { target: { value: '# API\ntheirs' } })
    expect(screen.getByText('Save').closest('button')).toBeDisabled()
    refuse(refusal())
    // Save re-enables when the left draft's save settles.
    await waitFor(() => expect(screen.getByText('Save').closest('button')).toBeEnabled())
    expect(screen.queryByText(copy())).toBeNull()
    expect(screen.getByLabelText('Edit api.md')).toHaveValue('# API\ntheirs')
  })

  it('sends a save paused offline with its own base, not the one a later draft opened', async () => {
    await shown()
    mockApi.steeringFile.mockImplementation((key: string) => Promise.resolve(key === 'workspace/api.md'
      ? { hash: NEW, key, content: '# API\nbody', path: '~/proj/.kiro/steering/api.md', source: 'workspace' }
      : { hash: BASE, key, content: '# Personal\nbody', path: '~/.kiro/steering/personal.md', source: 'user' }))
    // B's read is cached first: offline, a read waits as the save does.
    fireEvent.click(screen.getByRole('button', { name: 'Select api.md' }))
    await waitFor(() => expect(screen.getByTestId('md')).toHaveTextContent('API'))
    fireEvent.click(screen.getByRole('button', { name: 'Select personal.md' }))
    await waitFor(() => expect(screen.getByTestId('md')).toHaveTextContent('Personal'))
    try {
      act(() => onlineManager.setOnline(false))
      await editAndSave('# Personal\nmine')
      fireEvent.click(screen.getByRole('button', { name: 'Select api.md' }))
      await confirmAction('Discard')
      await waitFor(() => expect(screen.getByTestId('md')).toHaveTextContent('API'))
      fireEvent.click(screen.getByText('Edit'))
      expect(mockApi.updateSteering).not.toHaveBeenCalled()
      act(() => onlineManager.setOnline(true))
      await savedWith('# Personal\nmine', BASE)
    } finally {
      onlineManager.setOnline(true)
    }
  })

  it.each([['another file', 'api.md'], ['a new edit of the same file', 'personal.md']])('keeps %s\'s open draft when a save paused offline lands', async (_case, reopen) => {
    await shown()
    mockApi.steeringFile.mockImplementation((key: string) => Promise.resolve(key === 'workspace/api.md'
      ? { hash: NEW, key, content: '# API\nbody', path: '~/proj/.kiro/steering/api.md', source: 'workspace' }
      : { hash: BASE, key, content: '# Personal\nbody', path: '~/.kiro/steering/personal.md', source: 'user' }))
    mockApi.updateSteering.mockResolvedValueOnce({ ok: true, content: '# Personal\nmine', hash: NEW })
    // The other file's read is cached first: offline, a read waits as the save does.
    fireEvent.click(screen.getByRole('button', { name: 'Select api.md' }))
    await waitFor(() => expect(screen.getByTestId('md')).toHaveTextContent('API'))
    fireEvent.click(screen.getByRole('button', { name: 'Select personal.md' }))
    await waitFor(() => expect(screen.getByTestId('md')).toHaveTextContent('Personal'))
    try {
      act(() => onlineManager.setOnline(false))
      await editAndSave('# Personal\nmine')
      if (reopen === 'api.md') {
        fireEvent.click(screen.getByRole('button', { name: 'Select api.md' }))
      } else {
        fireEvent.click(screen.getByText('Cancel'))
      }
      await confirmAction('Discard')
      fireEvent.click(screen.getByText('Edit'))
      fireEvent.change(screen.getByLabelText(`Edit ${reopen}`), { target: { value: 'typed since' } })
      act(() => onlineManager.setOnline(true))
      await waitFor(() => expect(mockApi.updateSteering).toHaveBeenCalledTimes(1))
      await waitFor(() => expect(screen.getByText('Save').closest('button')).toBeEnabled())
      expect(screen.getByLabelText(`Edit ${reopen}`)).toHaveValue('typed since')
    } finally {
      onlineManager.setOnline(true)
    }
  })

  it('holds the draft read-only while its own save is pending, so nothing typed since is lost', async () => {
    await shown()
    let settle: (v: unknown) => void = () => {}
    let refuse: (e: unknown) => void = () => {}
    mockApi.updateSteering
      .mockImplementationOnce(() => new Promise((_r, j) => { refuse = j }))
      .mockImplementationOnce(() => new Promise(r => { settle = r }))
    fireEvent.click(screen.getByText('Edit'))
    fireEvent.click(screen.getByRole('radio', { name: 'fileMatch' }))
    fireEvent.change(screen.getByRole('textbox', { name: 'File pattern' }), { target: { value: '*.py' } })
    fireEvent.change(editor(), { target: { value: '# Personal\nmine' } })
    expect(editor()).not.toHaveAttribute('readonly')
    fireEvent.click(screen.getByText('Save'))
    const saving = () => screen.getByText(i18nT('pages.overview.steeringTab.saving')).closest('button')
    await waitFor(() => expect(editor()).toHaveAttribute('readonly'))
    expect(saving()).toHaveAttribute('aria-busy', 'true')
    expect(screen.getByRole('textbox', { name: 'File pattern' })).toHaveAttribute('readonly')
    screen.getAllByRole('radio').forEach(mode => expect(mode).toBeDisabled())
    // A refusal hands the draft back to type in.
    refuse(new FakeApiError(500, 'disk full'))
    await waitFor(() => expect(editor()).not.toHaveAttribute('readonly'))
    expect(screen.getByRole('radio', { name: 'always' })).toBeEnabled()
    fireEvent.click(screen.getByText('Save'))
    await waitFor(() => expect(editor()).toHaveAttribute('readonly'))
    settle({ ok: true, content: '# Personal\nmine', hash: NEW })
    await waitFor(() => expect(screen.queryByLabelText('Edit personal.md')).toBeNull())
  })

  it.each([
    ['409', () => new FakeApiError(409, 'changed', JSON.stringify({ code: 'content_conflict' })), conflictCopy],
    ['413', () => new FakeApiError(413, 'file too large (300000 bytes; cap 262144)', JSON.stringify({ code: 'file_too_large' })), () => i18nT('pages.overview.steeringTab.file_too_large_hint')],
  ])('keeps a late %s for a left draft off a new edit of the same file, and still refreshes its read', async (_status, refusal, copy) => {
    await shown()
    let refuse: (e: unknown) => void = () => {}
    mockApi.updateSteering.mockImplementationOnce(() => new Promise((_r, j) => { refuse = j }))
    await editAndSave('# Personal\nmine')
    await waitFor(() => expect(mockApi.updateSteering).toHaveBeenCalledTimes(1))
    await discard()
    fireEvent.click(screen.getByText('Edit'))
    // The open draft never sent a save, so it takes typing while the left one's is pending.
    expect(editor()).not.toHaveAttribute('readonly')
    fireEvent.change(editor(), { target: { value: '# Personal\ntyped since' } })
    const reads = mockApi.steeringFile.mock.calls.length
    refuse(refusal())
    await waitFor(() => expect(screen.getByText('Save').closest('button')).toBeEnabled())
    expect(screen.queryByText(copy())).toBeNull()
    expect(editor()).toHaveValue('# Personal\ntyped since')
    await waitFor(() => expect(mockApi.steeringFile.mock.calls.length).toBeGreaterThan(reads))
  })

  it('keeps an open draft on its own file when another file is created', async () => {
    await shown()
    mockApi.steeringFiles.mockResolvedValue({ ...FILES, files: [...FILES.files, { ...FILES.files[1], key: 'workspace/new.md', name: 'new.md', rel: 'new.md' }] })
    fireEvent.click(screen.getByText('Edit'))
    fireEvent.change(editor(), { target: { value: '# Personal\nmine' } })
    const dialog = await openCreateDialog()
    fireEvent.change(within(dialog).getByPlaceholderText('api-standards.md'), { target: { value: 'new.md' } })
    fireEvent.click(within(dialog).getByText('Create'))
    // Chain: create -> list refetch -> row.
    await screen.findByRole('button', { name: 'Select new.md' }, namedCeiling('STEERING_CREATED_ROW_READY', 5000))
    expect(editor()).toHaveValue('# Personal\nmine')
    fireEvent.click(screen.getByText('Save'))
    await savedWith('# Personal\nmine', BASE)
  })

  it('keeps an open draft on its own file when a create cancelled earlier lands', async () => {
    await shown()
    let created: (v: unknown) => void = () => {}
    mockApi.createSteering.mockImplementationOnce(() => new Promise(r => { created = r }))
    const dialog = await openCreateDialog()
    fireEvent.change(within(dialog).getByPlaceholderText('api-standards.md'), { target: { value: 'new.md' } })
    fireEvent.click(within(dialog).getByText('Create'))
    await waitFor(() => expect(mockApi.createSteering).toHaveBeenCalledTimes(1))
    fireEvent.click(within(dialog).getByText('Cancel'))
    fireEvent.click(screen.getByText('Edit'))
    fireEvent.change(editor(), { target: { value: '# Personal\nmine' } })
    mockApi.steeringFiles.mockResolvedValue({ ...FILES, files: [...FILES.files, { ...FILES.files[1], key: 'workspace/new.md', name: 'new.md', rel: 'new.md' }] })
    created({ ok: true, key: 'workspace/new.md' })
    // Chain: create -> list refetch -> row.
    await screen.findByRole('button', { name: 'Select new.md' }, namedCeiling('STEERING_CREATED_ROW_READY', 5000))
    fireEvent.click(screen.getByText('Save'))
    await savedWith('# Personal\nmine', BASE)
  })

  it.each([
    ['a project change', new FakeApiError(409, 'moved', JSON.stringify({ code: 'steering_project_changed' }))],
    ['a server failure', new FakeApiError(500, 'moved')],
  ])('keeps %s that refuses a left draft\'s save off the draft open now', async (_case, refusal) => {
    await shown()
    let refuse: (e: unknown) => void = () => {}
    mockApi.updateSteering.mockImplementationOnce(() => new Promise((_r, j) => { refuse = j }))
    await editAndSave('# Personal\nmine')
    await waitFor(() => expect(mockApi.updateSteering).toHaveBeenCalledTimes(1))
    await discard()
    fireEvent.click(screen.getByText('Edit'))
    fireEvent.change(editor(), { target: { value: '# Personal\ntyped since' } })
    const lists = mockApi.steeringFiles.mock.calls.length
    refuse(refusal)
    await waitFor(() => expect(screen.getByText('Save').closest('button')).toBeEnabled())
    expect(screen.queryByText(i18nT('pages.overview.steeringTab.conflict_while_editing'))).toBeNull()
    expect(screen.queryByText(/moved/)).toBeNull()
    expect(editor()).toHaveValue('# Personal\ntyped since')
    // The project moved, so the list is refreshed although a draft is open.
    if (refusal.status === 409) await waitFor(() => expect(mockApi.steeringFiles.mock.calls.length).toBeGreaterThan(lists))
  })

  it('keeps keyboard focus on the button when Cancel turns into the busy Edit', async () => {
    mockApi.updateSteering.mockRejectedValueOnce(new FakeApiError(409, 'changed', JSON.stringify({ code: 'content_conflict' })))
    await shown()
    mockApi.steeringFile.mockImplementationOnce(() => new Promise(() => {}))
    await editAndSave('# Personal\nmine')
    expect(await screen.findByText(conflictCopy())).toBeInTheDocument()
    const cancel = screen.getByText('Cancel').closest('button')!
    cancel.focus()
    await discard()
    await waitFor(() => expect(loadingEdit()).toHaveAttribute('aria-busy', 'true'))
    expect(document.activeElement).toBe(loadingEdit())
  })

  it('keeps Edit busy and the notice up while only the list refetch is still pending', async () => {
    mockApi.updateSteering.mockRejectedValueOnce(new FakeApiError(409, 'changed', JSON.stringify({ code: 'content_conflict' })))
    await shown()
    let settleList: (v: unknown) => void = () => {}
    mockApi.steeringFiles.mockImplementationOnce(() => new Promise(r => { settleList = r }))
    mockApi.steeringFile.mockResolvedValueOnce({ hash: NEW, key: 'user/personal.md', content: '# Personal\nagent', path: '~/.kiro/steering/personal.md', source: 'user' })
    await editAndSave('# Personal\nmine')
    expect(await screen.findByText(conflictCopy())).toBeInTheDocument()
    await discard()
    await waitFor(() => expect(screen.getByTestId('md')).toHaveTextContent('agent'))
    expect(loadingEdit()).toHaveAttribute('aria-disabled', 'true')
    expect(screen.getByText(conflictCopy())).toBeInTheDocument()
    settleList(FILES)
    await waitFor(() => expect(screen.getByText('Edit').closest('button')).toBeEnabled())
    expect(screen.queryByText(conflictCopy())).toBeNull()
  })

  it.each([['other files', FILES.files.filter(f => f.key !== 'user/personal.md')], ['nothing', []]])('keeps the draft on screen when the refetched list holds %s', async (_, rest) => {
    mockApi.updateSteering.mockRejectedValueOnce(new FakeApiError(409, 'changed', JSON.stringify({ code: 'content_conflict' })))
    await shown()
    mockApi.steeringFiles.mockResolvedValue({ ...FILES, files: rest })
    const listReads = mockApi.steeringFiles.mock.calls.length
    await editAndSave('# Personal\nmine')
    await waitFor(() => expect(mockApi.steeringFiles.mock.calls.length).toBeGreaterThan(listReads))
    expect(await screen.findByText(conflictCopy())).toBeInTheDocument()
    expect(editor()).toHaveValue('# Personal\nmine')
  })

  const described = (description: string) => ({ ...FILES, files: FILES.files.map(f => (f.key === 'user/personal.md' ? { ...f, description } : f)) })
  it.each([
    ['left the list', '', { ...FILES, files: FILES.files.filter(f => f.key !== 'user/personal.md') }],
    ['no longer matches the filter', 'rules', described('Personal')],
  ])('on a phone, Back from a kept draft whose file %s still lists it, and its row reopens the draft', async (_case, filter, refetched) => {
    phone.on = true
    try {
      mockApi.steeringFiles.mockResolvedValue(described('Personal rules'))
      mockApi.updateSteering.mockRejectedValueOnce(new FakeApiError(409, 'changed', JSON.stringify({ code: 'content_conflict' })))
      renderTab()
      if (filter) fireEvent.change(await screen.findByPlaceholderText('Filter steering files…'), { target: { value: filter } })
      fireEvent.click(await screen.findByRole('button', { name: 'Select personal.md' }))
      await waitFor(() => expect(screen.getByTestId('md')).toBeInTheDocument(), namedCeiling('STEERING_DETAIL_READY', 5000))
      mockApi.steeringFiles.mockResolvedValue(refetched)
      const listReads = mockApi.steeringFiles.mock.calls.length
      await editAndSave('# Personal\nmine')
      await waitFor(() => expect(mockApi.steeringFiles.mock.calls.length).toBeGreaterThan(listReads))
      expect(await screen.findByText(conflictCopy())).toBeInTheDocument()
      fireEvent.click(screen.getByRole('button', { name: i18nT('pages.overview.steeringTab.steering_files') }))
      fireEvent.click(await screen.findByRole('button', { name: 'Select personal.md' }))
      expect(editor()).toHaveValue('# Personal\nmine')
    } finally {
      phone.on = false
    }
  })

  it('sends the read\'s hash as the edit base, then the base a successful save answered', async () => {
    mockApi.updateSteering.mockResolvedValueOnce({ ok: true, content: '# Personal\nmine', hash: NEW })
    await shown()
    // The refetch after the save fails, so the next Edit seeds from the write's own answer.
    mockApi.steeringFile.mockRejectedValue(new Error('offline'))
    await editAndSave('# Personal\nmine')
    await savedWith('# Personal\nmine', BASE)
    await waitFor(() => expect(screen.queryByLabelText('Edit personal.md')).toBeNull())
    await editAndSave('# Personal\nmine again')
    await savedWith('# Personal\nmine again', NEW)
  })
})

describe('SteeringTab: a save across a project change', () => {
  it.each([
    ['409', () => new FakeApiError(409, 'changed', JSON.stringify({ code: 'content_conflict' })), 'pages.overview.steeringTab.content_conflict_hint'],
    ['413', () => new FakeApiError(413, 'file too large (300000 bytes; cap 262144)', JSON.stringify({ code: 'file_too_large' })), 'pages.overview.steeringTab.file_too_large_hint'],
  ])('keeps a late %s for project A off the same-named file of project B', async (_status, refusal, copy) => {
    store.dispatch(setActiveSlot('chat-a'))
    const key = 'workspace/api.md'
    const slotKey = 'dashboard:chat-a'
    const projectA = { ...FILES, files: [FILES.files[1]], project: '~/project-a', project_key: 'pk-A' }
    const projectB = { ...projectA, project: '~/project-b', project_key: 'pk-B' }
    mockApi.steeringFiles.mockResolvedValue(projectA)
    mockApi.steeringFile.mockResolvedValue({ hash: BASE, key, content: 'Project A body', source: 'workspace' })
    let refuse: (e: unknown) => void = () => {}
    mockApi.updateSteering.mockImplementationOnce(() => new Promise((_r, j) => { refuse = j }))
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    render(<QueryClientProvider client={qc}><SteeringTab /></QueryClientProvider>)
    // Chain: list query -> auto-select effect -> detail query -> markdown.
    await screen.findByText('Project A body', undefined, namedCeiling('STEERING_DETAIL_READY', 5000))
    fireEvent.click(screen.getByText('Edit'))
    fireEvent.change(screen.getByLabelText('Edit api.md'), { target: { value: 'A draft' } })
    fireEvent.click(screen.getByText('Save'))
    fireEvent.click(screen.getByText('Cancel'))
    await confirmAction('Discard')

    mockApi.steeringFiles.mockResolvedValue(projectB)
    const detailB = { hash: BASE, key, content: 'Project B body', source: 'workspace' }
    mockApi.steeringFile.mockResolvedValue(detailB)
    act(() => {
      qc.setQueryData(['steering-file', key, slotKey, 'pk-B'], detailB)
      qc.setQueryData(['steering', slotKey], projectB)
    })
    await screen.findByText('Project B body')
    fireEvent.click(screen.getByText('Edit'))
    fireEvent.change(screen.getByLabelText('Edit api.md'), { target: { value: 'B draft' } })
    refuse(refusal())
    // Save re-enables when project A's save settles.
    await waitFor(() => expect(screen.getByText('Save').closest('button')).toBeEnabled())
    expect(screen.queryByText(i18nT(copy))).toBeNull()
    expect(screen.getByLabelText('Edit api.md')).toHaveValue('B draft')
    expect(qc.getQueryData(['steering-file', key, slotKey, 'pk-B'])).toEqual(detailB)
  })

  it('keeps a late success for project A off the same-named row of project B', async () => {
    store.dispatch(setActiveSlot('chat-a'))
    const key = 'workspace/api.md'
    const slotKey = 'dashboard:chat-a'
    const projectA = { ...FILES, files: [FILES.files[1]], project: '~/project-a', project_key: 'pk-A' }
    const projectB = { ...projectA, project: '~/project-b', project_key: 'pk-B' }
    mockApi.steeringFiles.mockResolvedValue(projectA)
    mockApi.steeringFile.mockResolvedValue({ hash: BASE, key, content: 'Project A body', source: 'workspace' })
    let saved: (v: unknown) => void = () => {}
    mockApi.updateSteering.mockImplementationOnce(() => new Promise(r => { saved = r }))
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    render(<QueryClientProvider client={qc}><SteeringTab /></QueryClientProvider>)
    // Chain: list query -> auto-select effect -> detail query -> markdown.
    await screen.findByText('Project A body', undefined, namedCeiling('STEERING_DETAIL_READY', 5000))
    fireEvent.click(screen.getByText('Edit'))
    fireEvent.click(screen.getByRole('radio', { name: 'manual' }))
    fireEvent.click(screen.getByText('Save'))
    await waitFor(() => expect(mockApi.updateSteering).toHaveBeenCalledTimes(1))
    // B's list refetch never lands, so only the save's own seed could change its row.
    mockApi.steeringFiles.mockImplementation(() => new Promise(() => {}))
    act(() => { qc.setQueryData(['steering', slotKey], projectB) })
    await act(async () => { saved({ ok: true, content: 'Project A body', hash: BASE, inclusion: 'manual', inclusion_declared: 'manual' }) })
    await waitFor(() => expect(screen.queryByLabelText('Edit api.md')).toBeNull())
    expect((qc.getQueryData(['steering', slotKey]) as typeof projectB).files[0].inclusion).toBe('always')
  })

  it('seeds every project\'s cached read of a user file a save wrote', async () => {
    store.dispatch(setActiveSlot('chat-a'))
    const key = 'user/personal.md'
    const slotKey = 'dashboard:chat-a'
    const written = 'd'.repeat(64)
    const projectA = { ...FILES, files: [FILES.files[0]], project: '~/project-a', project_key: 'pk-A' }
    const projectB = { ...projectA, project: '~/project-b', project_key: 'pk-B' }
    const old = { hash: BASE, key, content: 'Personal body', source: 'user' }
    mockApi.steeringFiles.mockResolvedValue(projectA)
    mockApi.steeringFile.mockResolvedValue(old)
    let saved: (v: unknown) => void = () => {}
    mockApi.updateSteering.mockImplementationOnce(() => new Promise(r => { saved = r }))
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    render(<QueryClientProvider client={qc}><SteeringTab /></QueryClientProvider>)
    // Chain: list query -> auto-select effect -> detail query -> markdown.
    await screen.findByText('Personal body', undefined, namedCeiling('STEERING_DETAIL_READY', 5000))
    fireEvent.click(screen.getByText('Edit'))
    fireEvent.change(screen.getByLabelText('Edit personal.md'), { target: { value: 'Saved body' } })
    fireEvent.click(screen.getByText('Save'))
    await waitFor(() => expect(mockApi.updateSteering).toHaveBeenCalledTimes(1))
    // The same file, cached under project B, whose refetches never land.
    mockApi.steeringFiles.mockImplementation(() => new Promise(() => {}))
    mockApi.steeringFile.mockImplementation(() => new Promise(() => {}))
    act(() => {
      qc.setQueryData(['steering-file', key, slotKey, 'pk-B'], old)
      qc.setQueryData(['steering', slotKey], projectB)
    })
    await act(async () => { saved({ ok: true, content: 'Saved body', hash: written }) })
    await waitFor(() => expect(screen.queryByLabelText('Edit personal.md')).toBeNull())
    expect(qc.getQueryData(['steering-file', key, slotKey, 'pk-B'])).toMatchObject({ content: 'Saved body', hash: written })
  })

  it('keeps a user file\'s refusal busy across a project change', async () => {
    store.dispatch(setActiveSlot('chat-a'))
    const slotKey = 'dashboard:chat-a'
    const projectA = { ...FILES, files: [FILES.files[0]], project: '~/project-a', project_key: 'pk-A' }
    mockApi.steeringFiles.mockResolvedValue(projectA)
    mockApi.steeringFile.mockResolvedValue({ hash: BASE, key: 'user/personal.md', content: 'Personal body', source: 'user' })
    mockApi.updateSteering.mockRejectedValueOnce(new FakeApiError(409, 'changed', JSON.stringify({ code: 'content_conflict' })))
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    render(<QueryClientProvider client={qc}><SteeringTab /></QueryClientProvider>)
    // Chain: list query -> auto-select effect -> detail query -> markdown.
    await screen.findByText('Personal body', undefined, namedCeiling('STEERING_DETAIL_READY', 5000))
    mockApi.steeringFile.mockImplementation(() => new Promise(() => {}))
    fireEvent.click(screen.getByText('Edit'))
    fireEvent.change(screen.getByLabelText('Edit personal.md'), { target: { value: 'mine' } })
    fireEvent.click(screen.getByText('Save'))
    const notice = i18nT('pages.overview.steeringTab.content_conflict_hint')
    expect(await screen.findByText(notice)).toBeInTheDocument()
    // The same user file, now listed under another project, while its read is still refetching.
    act(() => { qc.setQueryData(['steering', slotKey], { ...projectA, project: '~/project-b', project_key: 'pk-B' }) })
    screen.getByText('Cancel').closest('button')!.focus()
    fireEvent.click(screen.getByText('Cancel'))
    await confirmAction('Discard')
    const loading = await screen.findByRole('button', { name: i18nT('pages.overview.steeringTab.edit_loading') })
    expect(loading).toHaveAttribute('aria-busy', 'true')
    // The new project's read has not landed, and the button still holds the focus Cancel had.
    expect(loading).not.toBeDisabled()
    expect(document.activeElement).toBe(loading)
    expect(screen.getByText(notice)).toBeInTheDocument()
  })
})
