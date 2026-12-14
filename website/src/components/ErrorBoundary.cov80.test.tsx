import type { ReactNode } from 'react'
import { render, screen, fireEvent } from '@testing-library/react'
import ErrorBoundary from './ErrorBoundary'
import { recordEvent } from '../rum'
import { recordError } from '../utils/errorReport'

vi.mock('../rum', () => ({ recordEvent: vi.fn() }))
vi.mock('../utils/errorReport', async importOriginal => {
  const mod = await importOriginal<typeof import('../utils/errorReport')>()
  return { ...mod, recordError: vi.fn(mod.recordError) }
})
vi.mock('./AskAgentButton', () => ({
  default: ({ message }: { message?: string }) => <button type="button">zzq-ask|{message}</button>,
  askAgentHard: vi.fn(),
  askAgentLabel: () => 'Ask the agent',
}))

const { askAgentHard } = await import('./AskAgentButton')

/**
 * Throw driven by a PROP, never by a mutable counter: React re-invokes a
 * throwing render a second time to rebuild the component stack, so a
 * "throw once" component silently succeeds on the retry and the boundary
 * never engages.
 */
function Boom({ shouldThrow }: { shouldThrow: boolean }) {
  if (shouldThrow) throw new Error('zzq-render-broke')
  return <div>zzq-recovered</div>
}

describe('ErrorBoundary', () => {
  let consoleError: ReturnType<typeof vi.spyOn>

  beforeEach(() => {
    vi.mocked(recordEvent).mockReset()
    vi.mocked(recordError).mockReset()
    vi.mocked(askAgentHard).mockReset()
    consoleError = vi.spyOn(console, 'error').mockImplementation(() => {})
  })
  afterEach(() => consoleError.mockRestore())

  it('renders children untouched when nothing throws', () => {
    render(<ErrorBoundary><Boom shouldThrow={false} /></ErrorBoundary>)
    expect(screen.getByText('zzq-recovered')).toBeInTheDocument()
    expect(recordEvent).not.toHaveBeenCalled()
  })

  it('journals and RUM-logs a caught throw, attributing it to the scope', () => {
    render(
      <ErrorBoundary scope="zzq-scope">
        <Boom shouldThrow />
      </ErrorBoundary>,
    )
    expect(screen.getByText('zzq-render-broke')).toBeInTheDocument()
    expect(consoleError).toHaveBeenCalled()
    expect(vi.mocked(recordError).mock.calls[0][0]).toMatchObject({
      source: 'render',
      message: 'zzq-render-broke',
      code: 'zzq-scope',
    })
    expect(vi.mocked(recordEvent).mock.calls[0][1]).toMatchObject({ scope: 'zzq-scope' })
  })

  it('attributes an unscoped root boundary to "root" and a route one to "route"', () => {
    const { unmount } = render(<ErrorBoundary root><Boom shouldThrow /></ErrorBoundary>)
    expect(vi.mocked(recordEvent).mock.calls[0][1]).toMatchObject({ scope: 'root' })
    unmount()

    vi.mocked(recordEvent).mockReset()
    render(<ErrorBoundary><Boom shouldThrow /></ErrorBoundary>)
    expect(vi.mocked(recordEvent).mock.calls[0][1]).toMatchObject({ scope: 'route' })
  })

  it('a throwing journal or RUM sink never masks the original error', () => {
    vi.mocked(recordError).mockImplementation(() => { throw new Error('zzq-journal-broke') })
    vi.mocked(recordEvent).mockImplementation(() => { throw new Error('zzq-rum-broke') })
    render(<ErrorBoundary><Boom shouldThrow /></ErrorBoundary>)
    expect(screen.getByText('zzq-render-broke')).toBeInTheDocument()
  })

  it('an explicit fallback={null} renders nothing at all', () => {
    const { container } = render(
      <ErrorBoundary fallback={null}><Boom shouldThrow /></ErrorBoundary>,
    )
    expect(container.textContent).toBe('')
  })

  it('a supplied fallback replaces the default card', () => {
    render(
      <ErrorBoundary fallback={<div>zzq-custom</div>}><Boom shouldThrow /></ErrorBoundary>,
    )
    expect(screen.getByText('zzq-custom')).toBeInTheDocument()
    expect(screen.queryByText('Something went wrong')).not.toBeInTheDocument()
  })

  it('a function fallback receives the caught error', () => {
    // For a custom fallback that mounts AskAgentButton itself: the button keys
    // its journal lookup on the error's message, which a static node cannot see.
    render(
      <ErrorBoundary fallback={error => <div>zzq-custom|{error.message}</div>}><Boom shouldThrow /></ErrorBoundary>,
    )
    expect(screen.getByText('zzq-custom|zzq-render-broke')).toBeInTheDocument()
    expect(screen.queryByText('Something went wrong')).not.toBeInTheDocument()
  })

  it('the route fallback offers Ask-the-agent plus a recovering Try Again', () => {
    const { rerender } = render(<ErrorBoundary><Boom shouldThrow /></ErrorBoundary>)
    expect(screen.getByText('zzq-ask|zzq-render-broke')).toBeInTheDocument()

    // The cause is fixed underneath, then the user retries.
    rerender(<ErrorBoundary><Boom shouldThrow={false} /></ErrorBoundary>)
    fireEvent.click(screen.getByRole('button', { name: 'Try Again' }))
    expect(screen.getByText('zzq-recovered')).toBeInTheDocument()
  })

  it('the root fallback paints theme-independent inline colors and offers three actions', () => {
    const { container, rerender } = render(
      <ErrorBoundary root><Boom shouldThrow /></ErrorBoundary>,
    )

    const shell = container.firstElementChild as HTMLElement
    expect(shell.style.backgroundColor).toBe('#1a1a1a')
    expect(shell.style.minHeight).toBe('100vh')

    fireEvent.click(screen.getByRole('button', { name: 'Ask the agent' }))
    expect(askAgentHard).toHaveBeenCalledWith('zzq-render-broke')

    const reload = vi.fn()
    const original = window.location
    Object.defineProperty(window, 'location', {
      value: { ...original, reload },
      writable: true,
      configurable: true,
    })
    try {
      fireEvent.click(screen.getByRole('button', { name: 'Reload page' }))
      expect(reload).toHaveBeenCalledTimes(1)
    } finally {
      Object.defineProperty(window, 'location', {
        value: original,
        writable: true,
        configurable: true,
      })
    }

    rerender(<ErrorBoundary root><Boom shouldThrow={false} /></ErrorBoundary>)
    fireEvent.click(screen.getByRole('button', { name: 'Try Again' }))
    expect(screen.getByText('zzq-recovered')).toBeInTheDocument()
  })

  it('the route fallback offers Reload page instead of Try Again for a failed lazy chunk', () => {
    // A rejected lazy import stays rejected in this page, so Try Again would show
    // the same error; only a new page fetches the chunk again.
    function ChunkBoom(): ReactNode { throw new Error('Failed to fetch dynamically imported module: http://x/assets/P-1.js') }
    render(<ErrorBoundary><ChunkBoom /></ErrorBoundary>)
    expect(screen.queryByRole('button', { name: 'Try Again' })).not.toBeInTheDocument()
    const reload = vi.fn()
    const original = window.location
    Object.defineProperty(window, 'location', { value: { ...original, reload }, writable: true, configurable: true })
    try {
      fireEvent.click(screen.getByRole('button', { name: 'Reload page' }))
      expect(reload).toHaveBeenCalledTimes(1)
    } finally {
      Object.defineProperty(window, 'location', { value: original, writable: true, configurable: true })
    }
  })

  it('the route fallback keeps Try Again, and no Reload page, for any other error', () => {
    render(<ErrorBoundary><Boom shouldThrow /></ErrorBoundary>)
    expect(screen.getByRole('button', { name: 'Try Again' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Reload page' })).not.toBeInTheDocument()
  })

  it('retryOnly keeps Try Again for a failed lazy chunk: a reload would drop the draft', () => {
    function ChunkBoom(): ReactNode { throw new Error('Importing a module script failed.') }
    render(<ErrorBoundary retryOnly><ChunkBoom /></ErrorBoundary>)
    expect(screen.getByRole('button', { name: 'Try Again' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Reload page' })).not.toBeInTheDocument()
  })

  it('falls back to the error name when the message is empty', () => {
    function Nameless() {
      const e = new Error('')
      e.name = 'ZzqNamedError'
      throw e
    }
    render(<ErrorBoundary><Nameless /></ErrorBoundary>)
    expect(vi.mocked(recordError).mock.calls[0][0]).toMatchObject({ message: 'ZzqNamedError' })
  })

  it('retryOnly suppresses the Ask-the-agent hand-off but keeps Try Again', () => {
    // Inside an editor holding unsaved state (the crew sheet's template pane),
    // the hand-off is a hard navigation that discards the draft — retryOnly is
    // the contract that a contained crash cannot turn into data loss.
    const { rerender } = render(
      <ErrorBoundary retryOnly><Boom shouldThrow /></ErrorBoundary>,
    )
    expect(screen.queryByRole('button', { name: 'Ask the agent' })).not.toBeInTheDocument()
    rerender(<ErrorBoundary retryOnly><Boom shouldThrow={false} /></ErrorBoundary>)
    fireEvent.click(screen.getByRole('button', { name: 'Try Again' }))
    expect(screen.getByText('zzq-recovered')).toBeInTheDocument()
  })
})
