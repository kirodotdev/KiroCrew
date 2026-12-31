import type { ReactNode } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useConfirm } from '../components/ConfirmDialog'
import Modal from '../components/Modal'
import { Btn } from '../components/ui'

const longName = 'UnbrokenSkillNameForConfirmDialogOverflowVerification'.repeat(5)
const longBody = `Delete skill "${longName}"?`

function ConfirmOwner({ body }: { body: ReactNode }) {
  const { confirm, confirmDialog } = useConfirm()
  return (
    <>
      <Btn onClick={() => { void confirm({ title: 'Delete skill', body, confirmLabel: 'Delete' }) }}>
        Ask
      </Btn>
      {confirmDialog}
    </>
  )
}

describe('confirmation body wrapping', () => {
  afterEach(() => { vi.unstubAllGlobals() })

  it('wraps the title, over four lines at most', async () => {
    const user = userEvent.setup()
    render(<ConfirmOwner body={null} />)
    await user.click(screen.getByRole('button', { name: 'Ask' }))
    const title = within(await screen.findByRole('dialog')).getByText('Delete skill')
    expect(title).toHaveClass('line-clamp-4', 'break-words')
    expect(title).not.toHaveClass('truncate')
  })

  it('scrolls in a low window and keeps room for the text', async () => {
    const user = userEvent.setup()
    render(<ConfirmOwner body={longBody} />)
    await user.click(screen.getByRole('button', { name: 'Ask' }))
    const dialog = await screen.findByRole('dialog')
    expect(dialog).toHaveClass('[@media(max-height:280px)]:overflow-y-auto')
    expect(dialog.children[1]).toHaveClass('[@media(max-height:280px)]:min-h-12')
  })

  it('fades its lower edge in a low window while the buttons are below it', async () => {
    const user = userEvent.setup()
    render(<ConfirmOwner body={longBody} />)
    await user.click(screen.getByRole('button', { name: 'Ask' }))
    const dialog = await screen.findByRole('dialog')
    const fade = '[@media(max-height:280px)]:[mask-image:'
    expect(dialog.className).not.toContain(fade)
    // jsdom has no layout: 60px of the dialog are below its edge.
    Object.defineProperty(dialog, 'clientHeight', { configurable: true, value: 160 })
    Object.defineProperty(dialog, 'scrollHeight', { configurable: true, value: 220 })
    fireEvent.scroll(dialog)
    expect(dialog.className).toContain(fade)
    dialog.scrollTop = 60
    fireEvent.scroll(dialog)
    expect(dialog.className).not.toContain(fade)
  })

  it('fades its lower edge when a title grows in place', () => {
    const resized = new Map<Element, () => void>()
    vi.stubGlobal('ResizeObserver', class {
      constructor(private deliver: () => void) {}
      observe(part: Element) { resized.set(part, this.deliver) }
      unobserve() {}
      disconnect() {}
    })
    const { rerender } = render(<Modal open onClose={() => {}} title="New Template" footer="Create">Name</Modal>)
    const dialog = screen.getByRole('dialog')
    rerender(<Modal open onClose={() => {}} title={`Duplicate ${longName}`} footer="Create">Name</Modal>)
    // jsdom has no layout: the header alone has grown, and 60px are below the edge.
    Object.defineProperty(dialog, 'clientHeight', { configurable: true, value: 160 })
    Object.defineProperty(dialog, 'scrollHeight', { configurable: true, value: 220 })
    act(() => { resized.get(dialog.children[0])?.() })
    expect(dialog.className).toContain('[@media(max-height:280px)]:[mask-image:')
  })

  it('wraps an unbroken name in the string body paragraph', async () => {
    const user = userEvent.setup()
    render(<ConfirmOwner body={longBody} />)
    await user.click(screen.getByRole('button', { name: 'Ask' }))
    const dialog = await screen.findByRole('dialog')
    const paragraph = within(dialog).getByText(longBody)
    expect(paragraph.tagName).toBe('P')
    expect(paragraph).toHaveClass('break-words')
  })

  it('lets block body content inherit wrapping without changing list markup', async () => {
    const user = userEvent.setup()
    render(<ConfirmOwner body={<><p>Skills to delete:</p><ul><li>{longName}</li></ul></>} />)
    await user.click(screen.getByRole('button', { name: 'Ask' }))
    const dialog = await screen.findByRole('dialog')
    const list = within(dialog).getByRole('list')
    expect(list.parentElement?.tagName).toBe('DIV')
    expect(list.parentElement).toHaveClass('break-words')
    expect(within(list).getByRole('listitem')).toHaveTextContent(longName)
  })
})
