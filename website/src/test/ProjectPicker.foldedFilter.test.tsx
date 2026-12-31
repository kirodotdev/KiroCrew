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
})
