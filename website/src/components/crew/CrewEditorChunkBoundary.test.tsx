import { lazy, Suspense } from 'react'
import { act, fireEvent, render, screen } from '@testing-library/react'
import CrewEditorChunkBoundary from './CrewEditorChunkBoundary'

const CHUNK_ERROR = 'Failed to fetch dynamically imported module: http://localhost/assets/CrewEditorModal-x.js'

function failingEditor() {
  return lazy(() => Promise.reject(new TypeError(CHUNK_ERROR)))
}

function Host({ Editor, editing, onClose }: { Editor: ReturnType<typeof failingEditor>; editing: boolean; onClose: () => void }) {
  return (
    <div>
      <p>page content</p>
      <CrewEditorChunkBoundary editing={editing} onClose={onClose}>
        <Suspense fallback={null}><Editor /></Suspense>
      </CrewEditorChunkBoundary>
    </div>
  )
}

describe('CrewEditorChunkBoundary', () => {
  beforeEach(() => { vi.spyOn(console, 'error').mockImplementation(() => {}) })
  afterEach(() => { vi.restoreAllMocks() })

  it('keeps the page and draws nothing when the editor chunk fails before an edit is asked for', async () => {
    const Editor = failingEditor()
    await act(async () => { render(<Host Editor={Editor} editing={false} onClose={() => {}} />) })
    expect(screen.getByText('page content')).toBeInTheDocument()
    expect(screen.queryByTestId('crew-editor-chunk-failed')).toBeNull()
  })

  it('shows the failure over the page once an edit is asked for, and Close hands back to the host', async () => {
    const Editor = failingEditor()
    const onClose = vi.fn()
    const view = await act(async () => render(<Host Editor={Editor} editing={false} onClose={onClose} />))
    view.rerender(<Host Editor={Editor} editing onClose={onClose} />)
    const dialog = screen.getByTestId('crew-editor-chunk-failed')
    expect(dialog).toHaveTextContent(CHUNK_ERROR)
    expect(screen.getByText('page content')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Close' }))
    expect(onClose).toHaveBeenCalledTimes(1)
  })
})
