import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, renderHook, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { useRef } from 'react'
import DetailPanel from '../components/DetailPanel'
import { useManualHeight } from '../components/chat-input/sizing'
import { useCommentHint } from '../components/useCommentHint'
import FileBrowserRail from '../pages/chat/FileBrowserRail'

vi.mock('../api/client', () => ({
  api: {
    projectTree: vi.fn().mockResolvedValue({ root: '/repo', paths: [], repo: true }),
    projectGitStatus: vi.fn().mockResolvedValue({ repo: true, files: [] }),
  },
}))

vi.mock('../pierre/tree', () => ({ TreeSkeleton: () => null, PierreWorkspaceTree: () => null }))

/**
 * A browser that blocks site data makes the storage ACCESSORS throw
 * `SecurityError`. Each surface below reads a saved size, or whether a tip was
 * closed, from storage; with nothing readable it uses its default instead.
 */
const STORES = ['localStorage', 'sessionStorage'] as const

/** The composer's resize hook, mounted on a wrapper and a grip as ChatInput mounts it. */
function Composer() {
  const wrapperRef = useRef<HTMLDivElement>(null)
  const { inputResize } = useManualHeight({ wrapperRef, pendingFilesCount: 0, pendingSessionsCount: 0 })
  return (
    <div ref={wrapperRef} data-testid="composer">
      <div data-testid="composer-grip" {...inputResize} />
    </div>
  )
}

describe('resizing and opening file views with site data blocked', () => {
  const saved = new Map<string, PropertyDescriptor | undefined>()

  beforeEach(() => {
    for (const name of STORES) {
      saved.set(name, Object.getOwnPropertyDescriptor(window, name))
      Object.defineProperty(window, name, {
        configurable: true,
        get() {
          throw new DOMException('Access is denied for this document.', 'SecurityError')
        },
      })
    }
  })

  afterEach(() => {
    for (const name of STORES) {
      const original = saved.get(name)
      if (original) Object.defineProperty(window, name, original)
      else Reflect.deleteProperty(window, name)
    }
  })

  it('drags the composer taller', () => {
    render(<Composer />)
    const grip = screen.getByTestId('composer-grip')
    fireEvent.pointerDown(grip, { clientY: 500, pointerId: 1 })
    fireEvent.pointerMove(grip, { clientY: 400, pointerId: 1 })
    expect(screen.getByTestId('composer').style.height).toBe('100px')
    fireEvent.pointerUp(grip, { clientY: 400, pointerId: 1 })
  })

  it('opens the file browser rail at its minimum width', () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={client}>
        <FileBrowserRail projectDir="/repo" onFileOpen={() => {}} />
      </QueryClientProvider>,
    )
    const rail = screen.getByRole('separator').nextElementSibling as HTMLElement
    expect(rail.style.width).toBe('300px')
  })

  it('opens a panel that remembers its width at its initial width', () => {
    const { container } = render(
      <DetailPanel title="t" onClose={() => {}} storageKey="mc-test-w" initialWidth={380} minWidth={300}>x</DetailPanel>,
    )
    expect((container.querySelector('div.border-l') as HTMLElement).style.width).toBe('380px')
  })

  it("shows a file view's comment tip, as to a reader who never closed it", () => {
    expect(renderHook(() => useCommentHint()).result.current.show).toBe(true)
  })
})
