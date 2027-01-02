// The picker's Favourites and Recent search boxes find a folder by another spelling of its
// name, as Search Everywhere does: a directory macOS names decomposed is found by the word
// typed as one character.
import { screen, fireEvent } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import ProjectPicker from '../components/ProjectPicker'
import { api } from '../api/client'
import { pressMouse } from './mousePress'

const rect = (top: number, left: number, width = 80, height = 24): DOMRect => ({
  top, left, width, height,
  bottom: top + height,
  right: left + width,
  x: left, y: top,
  toJSON: () => ({}),
} as DOMRect)

const DECOMPOSED = '/home/u/Cafe\u0301 plans'

beforeEach(() => {
  vi.spyOn(api, 'browseDirs').mockResolvedValue({ path: '/home/u', parent: '/home', dirs: [] })
  vi.spyOn(api, 'recentProjects').mockResolvedValue({ dirs: [DECOMPOSED, '/home/u/budget'] })
  vi.spyOn(api, 'favoriteProjects').mockResolvedValue({ dirs: [DECOMPOSED, '/home/u/budget'] })
})

afterEach(() => { vi.restoreAllMocks() })

const open = () => renderWithProviders(
  <ProjectPicker open={true} onOpenChange={vi.fn()} anchorRect={rect(100, 50)} onSelect={vi.fn()} />,
)

describe('ProjectPicker search boxes', () => {
  it('finds a favourite whose folder name is decomposed from the composed word', async () => {
    open()
    const box = await screen.findByLabelText('Search favorite projects')
    fireEvent.change(box, { target: { value: 'caf\u00e9' } })
    expect(await screen.findByRole('option', { name: /plans/ })).toBeInTheDocument()
    expect(screen.queryByRole('option', { name: /budget/ })).not.toBeInTheDocument()
  })

  it('finds a recent the same way', async () => {
    open()
    pressMouse(await screen.findByText('Recent'))
    const box = await screen.findByLabelText('Search recent projects')
    fireEvent.change(box, { target: { value: 'CAF\u00c9' } })
    expect(await screen.findByRole('option', { name: /plans/ })).toBeInTheDocument()
    expect(screen.queryByRole('option', { name: /budget/ })).not.toBeInTheDocument()
  })

  it('matches NFC and NFD folder names on Browse without stripping diacritics or altering paths', async () => {
    const nfdUmlaut = 'U\u0308bersicht'
    const nfcUmlaut = '\u00dcber'
    const nfdHangul = '\u1112\u1161\u11ab\u1100\u1173\u11af'
    const nfdKana = '\u304b\u3099\u3075\u309a'
    vi.spyOn(api, 'recentProjects').mockResolvedValue({ dirs: [] })
    vi.spyOn(api, 'favoriteProjects').mockResolvedValue({ dirs: [] })
    vi.spyOn(api, 'browseDirs').mockResolvedValue({
      path: '/home/u',
      parent: '/home',
      dirs: [
        { name: nfdUmlaut, path: `/home/u/${nfdUmlaut}` },
        { name: nfcUmlaut, path: `/home/u/${nfcUmlaut}` },
        { name: nfdHangul, path: `/home/u/${nfdHangul}` },
        { name: nfdKana, path: `/home/u/${nfdKana}` },
        { name: 'budget', path: '/home/u/budget' },
      ],
    })
    open()
    const input = await screen.findByRole('combobox')
    await screen.findByText(nfdUmlaut)

    // NFC query matches NFD name.
    fireEvent.change(input, { target: { value: '/home/u/\u00fcbersicht' } })
    expect(screen.getByText(nfdUmlaut)).toBeInTheDocument()
    expect(screen.queryByText('budget')).not.toBeInTheDocument()

    // NFD query matches both NFD and NFC names.
    fireEvent.change(input, { target: { value: '/home/u/u\u0308ber' } })
    expect(screen.getByText(nfdUmlaut)).toBeInTheDocument()
    expect(screen.getByText(nfcUmlaut)).toBeInTheDocument()

    // Korean Hangul and Japanese dakuten.
    fireEvent.change(input, { target: { value: '/home/u/\ud55c\uae00' } })
    expect(screen.getByText(nfdHangul)).toBeInTheDocument()
    fireEvent.change(input, { target: { value: '/home/u/\u304c' } })
    expect(screen.getByText(nfdKana)).toBeInTheDocument()

    // Diacritics and voicing marks are NOT stripped.
    fireEvent.change(input, { target: { value: '/home/u/ubersicht' } })
    expect(screen.queryByText(nfdUmlaut)).not.toBeInTheDocument()
    expect(screen.queryByText(nfcUmlaut)).not.toBeInTheDocument()
    fireEvent.change(input, { target: { value: '/home/u/\u304b' } })
    expect(screen.queryByText(nfdKana)).not.toBeInTheDocument()
  })
})
