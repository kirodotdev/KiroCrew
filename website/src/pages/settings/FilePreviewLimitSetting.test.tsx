/**
 * Settings ▸ Chat ▸ Side Panel ▸ File Preview Size (`dashboard.file_preview_max_kb`, #58346).
 *
 * The row shows the gateway's loaded value (0.5 MB by default), saves a pick as
 * KB, lists a hand-edited value that is not a choice in exact KB, and names a
 * failed save.
 * The touch path renders a native <select>, which jsdom can drive directly.
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'

vi.mock('../../hooks/useIsTouchDevice', () => ({ useIsTouchDevice: () => true }))

const { kirocrewConfigMock, patchConfigMock } = vi.hoisted(() => ({
  kirocrewConfigMock: vi.fn(),
  patchConfigMock: vi.fn(),
}))

vi.mock('../../api/client', () => ({
  api: {
    kirocrewConfig: kirocrewConfigMock,
    patchConfig: patchConfigMock,
  },
}))

import { FilePreviewLimitSetting } from './FilePreviewLimitSetting'

const KEY = 'dashboard.file_preview_max_kb'

function renderRow(qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })) {
  return render(<QueryClientProvider client={qc}><FilePreviewLimitSetting /></QueryClientProvider>)
}

async function select(): Promise<HTMLSelectElement> {
  const el = await screen.findByRole('combobox', { name: 'File Preview Size' }) as HTMLSelectElement
  await waitFor(() => expect(el).not.toBeDisabled())
  return el
}

const labels = (el: HTMLSelectElement) => Array.from(el.options).map(o => o.textContent)

beforeEach(() => {
  kirocrewConfigMock.mockReset()
  kirocrewConfigMock.mockResolvedValue({ dashboard: {} })
  patchConfigMock.mockReset()
  patchConfigMock.mockResolvedValue({})
})

describe('FilePreviewLimitSetting', () => {
  it('shows the 0.5 MB default when the key is absent', async () => {
    renderRow()
    const el = await select()
    expect(el.value).toBe('500')
    expect(labels(el)).toEqual(['0.5 MB (default)', '1 MB', '2 MB', '5 MB', '10 MB'])
  })

  it('saves a pick as KB', async () => {
    renderRow()
    fireEvent.change(await select(), { target: { value: '2048' } })
    await waitFor(() => expect(patchConfigMock).toHaveBeenCalledWith(KEY, 2048))
  })

  it('marks cached file reads stale once a new limit is saved', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity }, mutations: { retry: false } } })
    qc.setQueryData(['file-read', '/doc.md'], { text: 'cut', truncated: true })
    renderRow(qc)
    expect(qc.getQueryState(['file-read', '/doc.md'])?.isInvalidated).toBe(false)
    fireEvent.change(await select(), { target: { value: '1024' } })
    await waitFor(() => expect(qc.getQueryState(['file-read', '/doc.md'])?.isInvalidated).toBe(true))
  })

  it('lists a hand-edited value that is not one of the choices, in exact KB', async () => {
    kirocrewConfigMock.mockResolvedValue({ dashboard: { file_preview_max_kb: 1000 } })
    renderRow()
    const el = await select()
    expect(el.value).toBe('1000')
    expect(labels(el)).toEqual(['0.5 MB (default)', '1,000 KB', '1 MB', '2 MB', '5 MB', '10 MB'])
  })

  it('names a failed save', async () => {
    patchConfigMock.mockRejectedValue(new Error('boom'))
    renderRow()
    fireEvent.change(await select(), { target: { value: '1024' } })
    expect(await screen.findByText(/Could not save the File Preview Size setting/)).toBeInTheDocument()
  })
})
