import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'

const { kirocrewConfigMock, patchConfigMock, titlePromptMock } = vi.hoisted(() => ({
  kirocrewConfigMock: vi.fn(),
  patchConfigMock: vi.fn(),
  titlePromptMock: vi.fn(),
}))

vi.mock('../../api/client', () => ({
  api: {
    kirocrewConfig: kirocrewConfigMock,
    titlePrompt: titlePromptMock,
    patchConfig: patchConfigMock,
  },
}))

import { TITLE_PROMPT_QUERY_KEY } from '../../api/client/chat'
import { TitleInstructionsSetting } from './TitleInstructionsSetting'

const LABEL = 'Title Instructions'
const LOAD_ERROR = 'Could not load the title instructions. Reload the page to try again.'
const SAVE_ERROR = 'Could not save the title instructions. Your text is still in the box; press Save again.'

const TITLE_PROMPT = {
  default_instructions: 'A short title.',
  max_chars: 1000,
  prompts: [
    { before: 'FIRST TITLE\n', after: '\nreply SKIP' },
    { before: 'REFRESH\n', after: '\nreply KEEP' },
  ],
}

const FRENCH_TITLE_PROMPT = {
  ...TITLE_PROMPT,
  prompts: [
    { before: 'PREMIER TITRE\n', after: '\nrépondre SKIP' },
    { before: 'ACTUALISATION\n', after: '\nrépondre KEEP' },
  ],
}

beforeEach(() => {
  kirocrewConfigMock.mockReset()
  kirocrewConfigMock.mockResolvedValue({ dashboard: { title_instructions: '' } })
  patchConfigMock.mockReset()
  patchConfigMock.mockImplementation((_path: string, value: string) =>
    Promise.resolve({ dashboard: { title_instructions: value.trim() } }))
  titlePromptMock.mockReset()
  titlePromptMock.mockResolvedValue(TITLE_PROMPT)
})

function renderSetting() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={qc}>
      <TitleInstructionsSetting />
    </QueryClientProvider>
  )
  return qc
}

async function box() {
  return (await screen.findByLabelText(LABEL)) as HTMLTextAreaElement
}

describe('TitleInstructionsSetting', () => {
  it('previews the edited style inside both the first-title and the refresh prompt', async () => {
    renderSetting()
    const input = await box()
    expect(input.value).toBe('A short title.')
    fireEvent.change(input, { target: { value: 'Lead with the repo.' } })
    const preview = screen.getByText((_, el) => el?.tagName === 'PRE')
    expect(preview.textContent).toBe(
      'FIRST TITLE\nLead with the repo.\nreply SKIP\n\n\nREFRESH\nLead with the repo.\nreply KEEP'
    )
  })

  it('saves the style to dashboard.title_instructions', async () => {
    renderSetting()
    const input = await box()
    await waitFor(() => expect(input).toBeEnabled())
    fireEvent.change(input, { target: { value: 'Lead with the repo.' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() =>
      expect(patchConfigMock).toHaveBeenCalledWith('dashboard.title_instructions', 'Lead with the repo.')
    )
  })

  it('shows the reply limits between the label and the box', async () => {
    renderSetting()
    const input = await box()
    const limits = screen.getByText(/past 12 words.*40 in Slack and Telegram.*cut at 80 characters/)
    expect(limits.compareDocumentPosition(input) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('shows the save error and keeps the typed draft in the box when the save fails', async () => {
    patchConfigMock.mockRejectedValue(new Error('down'))
    renderSetting()
    const input = await box()
    await waitFor(() => expect(input).toBeEnabled())
    fireEvent.change(input, { target: { value: 'Lead with the repo.' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(await screen.findByText(SAVE_ERROR)).toBeInTheDocument()
    expect(input.value).toBe('Lead with the repo.')
    expect(screen.getByRole('button', { name: 'Save' })).toBeEnabled()
  })

  it('takes the stored value from the save reply when the follow-up config read fails', async () => {
    renderSetting()
    const input = await box()
    await waitFor(() => expect(input).toBeEnabled())
    kirocrewConfigMock.mockRejectedValue(new Error('down'))
    fireEvent.change(input, { target: { value: 'Lead with the repo.' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled())
    fireEvent.click(screen.getByRole('button', { name: 'Fill with default text' }))
    const saveButton = screen.getByRole('button', { name: 'Save' })
    await waitFor(() => expect(saveButton).toBeEnabled())
    fireEvent.click(saveButton)
    await waitFor(() => expect(patchConfigMock).toHaveBeenLastCalledWith('dashboard.title_instructions', ''))
  })

  it('shows only the error when the first load fails', async () => {
    titlePromptMock.mockRejectedValue(new Error('down'))
    renderSetting()
    expect(await screen.findByText(LOAD_ERROR)).toBeInTheDocument()
    expect(screen.queryByLabelText(LABEL)).toBeNull()
    expect(screen.queryByText('Ask the agent')).toBeNull()
  })

  it('keeps the typed draft and shows the load error when a later re-read fails', async () => {
    const qc = renderSetting()
    const input = await box()
    fireEvent.change(input, { target: { value: 'Lead with the repo.' } })
    expect(screen.queryByText(LOAD_ERROR)).toBeNull()
    titlePromptMock.mockRejectedValue(new Error('down'))
    await act(() => qc.invalidateQueries({ queryKey: TITLE_PROMPT_QUERY_KEY }))
    expect(await screen.findByText(LOAD_ERROR)).toBeInTheDocument()
    expect(await box()).toBe(input)
    expect(input.value).toBe('Lead with the repo.')
    expect(screen.queryByText('Ask the agent')).toBeNull()
  })

  it('re-reads the prompt on a language change and keeps the typed draft', async () => {
    const qc = renderSetting()
    const input = await box()
    fireEvent.change(input, { target: { value: 'Lead with the repo.' } })
    titlePromptMock.mockResolvedValue(FRENCH_TITLE_PROMPT)
    act(() => { void qc.invalidateQueries({ queryKey: TITLE_PROMPT_QUERY_KEY }) })
    const preview = screen.getByText((_, el) => el?.tagName === 'PRE')
    await waitFor(() => expect(preview.textContent).toBe(
      'PREMIER TITRE\nLead with the repo.\nrépondre SKIP\n\n\nACTUALISATION\nLead with the repo.\nrépondre KEEP'
    ))
    expect(await box()).toBe(input)
    expect(input.value).toBe('Lead with the repo.')
  })

})
