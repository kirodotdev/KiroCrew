import { act, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import ExternalOpenFailedNotice from './ExternalOpenFailedNotice'

type Listener = (url: string) => void

function installBridge() {
  const listeners = new Set<Listener>()
  const bridge = {
    onExternalOpenFailed: (cb: Listener) => {
      listeners.add(cb)
      return () => { listeners.delete(cb) }
    },
  }
  ;(window as unknown as { electronAPI?: unknown }).electronAPI = bridge
  return { fail: (url: string) => act(() => { for (const cb of listeners) cb(url) }), listeners }
}

afterEach(() => {
  delete (window as unknown as { electronAPI?: unknown }).electronAPI
  delete (navigator as unknown as Record<string, unknown>).clipboard
})

describe('ExternalOpenFailedNotice', () => {
  it('renders nothing in a plain browser, with no desktop bridge', () => {
    render(<ExternalOpenFailedNotice />)
    expect(screen.queryByTestId('external-open-failed')).toBeNull()
  })

  it('shows the refused link itself, and closes on its close control', () => {
    const { fail } = installBridge()
    render(<ExternalOpenFailedNotice />)
    expect(screen.queryByTestId('external-open-failed')).toBeNull()
    fail('https://portal.example.com/start/#/device?user_code=ABCD-EFGH')
    expect(screen.getByRole('alert')).toHaveTextContent("Couldn't open your browser")
    // The address as text, not a link: a link would go back through the
    // hand-off that just failed.
    expect(screen.getByTestId('external-open-failed-url')).toHaveTextContent('https://portal.example.com/start/#/device?user_code=ABCD-EFGH')
    expect(screen.queryByRole('link')).toBeNull()
    // In the desktop app the link goes through the hand-off that just failed,
    // so the notice also offers Copy link.
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })
    fireEvent.click(screen.getByRole('button', { name: 'Copy link' }))
    expect(writeText).toHaveBeenCalledWith('https://portal.example.com/start/#/device?user_code=ABCD-EFGH')
    fireEvent.click(screen.getByRole('button', { name: 'Dismiss' }))
    expect(screen.queryByTestId('external-open-failed')).toBeNull()
  })

  it('names an editor, not a browser, when an editor link was refused', () => {
    const { fail } = installBridge()
    render(<ExternalOpenFailedNotice />)
    fail('kiro://file/Users/me/a.py:1')
    expect(screen.getByRole('alert')).toHaveTextContent("Couldn't open your editor")
    expect(screen.getByTestId('external-open-failed-url')).toHaveTextContent('kiro://file/Users/me/a.py:1')
  })

  it('says Copied after a copy that worked', async () => {
    const { fail } = installBridge()
    Object.defineProperty(navigator, 'clipboard', { value: { writeText: vi.fn().mockResolvedValue(undefined) }, configurable: true })
    render(<ExternalOpenFailedNotice />)
    fail('https://a.example.com/')
    fireEvent.click(screen.getByRole('button', { name: 'Copy link' }))
    expect(await screen.findByRole('button', { name: 'Copied' })).toBeInTheDocument()
  })

  it('selects the address when the copy failed, so it can be copied by hand', async () => {
    const { fail } = installBridge()
    Object.defineProperty(navigator, 'clipboard', { value: { writeText: vi.fn().mockRejectedValue(new Error('denied')) }, configurable: true })
    const execCommand = vi.fn(() => false)
    Object.defineProperty(document, 'execCommand', { value: execCommand, configurable: true })
    render(<ExternalOpenFailedNotice />)
    fail('https://a.example.com/')
    window.getSelection()?.removeAllRanges()
    fireEvent.click(screen.getByRole('button', { name: 'Copy link' }))
    await vi.waitFor(() => expect(window.getSelection()?.toString()).toContain('https://a.example.com/'))
    expect(screen.queryByRole('button', { name: 'Copied' })).toBeNull()
  })

  it('keeps one notice: a newer failure replaces the link', () => {
    const { fail } = installBridge()
    render(<ExternalOpenFailedNotice />)
    fail('https://a.example.com/')
    fail('https://b.example.com/')
    expect(screen.getAllByTestId('external-open-failed')).toHaveLength(1)
    expect(screen.getByTestId('external-open-failed-url')).toHaveTextContent('https://b.example.com/')
  })

  it('waits while a modal dialog is open and shows once it closes', async () => {
    const { fail } = installBridge()
    const dialog = document.createElement('div')
    dialog.setAttribute('role', 'dialog')
    dialog.setAttribute('data-state', 'open')
    document.body.appendChild(dialog)
    render(<ExternalOpenFailedNotice />)
    fail('https://a.example.com/')
    expect(screen.queryByTestId('external-open-failed')).toBeNull()
    await act(async () => { dialog.setAttribute('data-state', 'closed') })
    expect(await screen.findByTestId('external-open-failed')).toBeInTheDocument()
    dialog.remove()
  })

  it('stops listening when it unmounts', () => {
    const { listeners } = installBridge()
    const view = render(<ExternalOpenFailedNotice />)
    expect(listeners.size).toBe(1)
    view.unmount()
    expect(listeners.size).toBe(0)
  })
})
