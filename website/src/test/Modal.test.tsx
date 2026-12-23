import { fireEvent, screen, waitFor } from '@testing-library/react'
import { useState } from 'react'
import { describe, expect, it, vi } from 'vitest'

import Modal from '../components/Modal'
import { RadioChipGroup, radioChip } from '../components/RadioChipGroup'
import { renderWithProviders } from './helpers'

/**
 * A realistic host: a trigger button OUTSIDE the dialog plus content inside it.
 * Focus restore can only be asserted against a real trigger, and the trap can
 * only be asserted when there is something outside the dialog to escape to.
 */
function Harness({
  title = 'Danger zone',
  ariaLabel,
  children,
}: {
  title?: React.ReactNode
  ariaLabel?: string
  children?: React.ReactNode
}) {
  const [open, setOpen] = useState(false)
  return (
    <>
      <button onClick={() => setOpen(true)}>Open dialog</button>
      <button>Behind the overlay</button>
      <Modal open={open} onClose={() => setOpen(false)} title={title} ariaLabel={ariaLabel}>
        {children ?? (
          <>
            <button>First action</button>
            <button>Last action</button>
          </>
        )}
      </Modal>
    </>
  )
}

/** Open the harness dialog the way a user does — focusing the trigger first. */
async function openDialog(): Promise<HTMLElement> {
  const trigger = screen.getByRole('button', { name: 'Open dialog' })
  trigger.focus()
  fireEvent.click(trigger)
  await screen.findByRole('dialog')
  return trigger
}

describe('Modal — dialog semantics', () => {
  it('skips the body region entirely when the caller renders no body', async () => {
    // A footer-only dialog (the shared confirm with no detail line) must not
    // show an empty padded band between header and footer.
    const empty = renderWithProviders(
      <Modal open onClose={() => {}} title="T" footer={<button>ok</button>}>
        {null}
      </Modal>,
    )
    const dialog = await screen.findByRole('dialog')
    expect(dialog.querySelector('.overflow-y-auto')).toBeNull()
    // Unmount before the next mount: a second modal opened while the first
    // holds the scroll lock would capture and restore 'hidden'.
    empty.unmount()
    // The body region is back the moment there is content to put in it.
    renderWithProviders(
      <Modal open onClose={() => {}} title="T2" footer={<button>ok</button>}>
        <p>detail</p>
      </Modal>,
    )
    const withBody = await screen.findByRole('dialog')
    expect(withBody.querySelector('.overflow-y-auto')).not.toBeNull()
  })

  it('blurs the backdrop by default and drops the blur only for a dialog that opts out', async () => {
    const blurred = renderWithProviders(<Modal open onClose={() => {}} title="Default"><p>body</p></Modal>)
    await screen.findByRole('dialog')
    expect(screen.getByTestId('modal-backdrop')).toHaveClass('backdrop-blur-md')
    blurred.unmount()
    renderWithProviders(<Modal open onClose={() => {}} title="Plain" backdropBlur={false}><p>body</p></Modal>)
    await screen.findByRole('dialog')
    expect(screen.getByTestId('modal-backdrop')).not.toHaveClass('backdrop-blur-md')
  })

  it('keeps a phone\'s page gutter around the dialog and wraps a long title instead of cutting it', async () => {
    renderWithProviders(<Modal open onClose={() => {}} title="Connect to a Kiro Crew Server"><p>body</p></Modal>)
    const dialog = await screen.findByRole('dialog')
    // 16px from a phone's edges (a 288px dialog on a 320px screen), 32px from sm up.
    expect(dialog.parentElement).toHaveClass('p-safe-or-4', 'sm:p-safe-or-8')
    const title = screen.getByText('Connect to a Kiro Crew Server')
    expect(title).toHaveClass('line-clamp-2', 'break-words', 'min-w-0')
    expect(title).not.toHaveClass('truncate')
  })

  it('moves focus in on open by default, and a frame later when the dialog defers it', async () => {
    const plain = renderWithProviders(<Modal open onClose={() => {}} title="Now"><button>Inside now</button></Modal>)
    const now = await screen.findByRole('dialog')
    expect(now.contains(document.activeElement)).toBe(true)
    plain.unmount()
    renderWithProviders(<Modal open deferInitialFocus onClose={() => {}} title="Later"><button>Inside later</button></Modal>)
    const later = await screen.findByRole('dialog')
    // Still lands inside for keyboard and screen-reader users, after the opening frame.
    await waitFor(() => expect(later.contains(document.activeElement)).toBe(true))
  })

  it('names the dialog from its own title, with no per-call-site opt-in', async () => {
    renderWithProviders(<Harness />)
    await openDialog()

    const dialog = screen.getByRole('dialog', { name: 'Danger zone' })
    expect(dialog).toHaveAttribute('aria-modal', 'true')
    // Named by reference to the rendered title, so a title containing an icon
    // (or any element) still yields a usable name.
    expect(dialog).toHaveAttribute('aria-labelledby')
    expect(dialog).not.toHaveAttribute('aria-label')
  })

  it('derives a name from a title that is not a plain string', async () => {
    renderWithProviders(
      <Harness title={<span><span aria-hidden="true">★</span> Composed title</span>} />,
    )
    await openDialog()

    expect(screen.getByRole('dialog', { name: 'Composed title' })).toBeInTheDocument()
  })

  it('lets an explicit ariaLabel override the title-derived name', async () => {
    renderWithProviders(<Harness title="Truncated header" ariaLabel="Explicit dialog name" />)
    await openDialog()

    const dialog = screen.getByRole('dialog', { name: 'Explicit dialog name' })
    // The override wins outright: no labelledby left behind to disagree with it.
    expect(dialog).not.toHaveAttribute('aria-labelledby')
  })
})

describe('Modal — focus management', () => {
  it('moves focus into the dialog on open', async () => {
    renderWithProviders(<Harness />)
    const trigger = await openDialog()

    const dialog = screen.getByRole('dialog')
    expect(dialog).toContainElement(document.activeElement as HTMLElement)
    expect(trigger).not.toHaveFocus()
  })

  it('traps Tab and Shift+Tab within the dialog', async () => {
    renderWithProviders(<Harness />)
    await openDialog()

    const dialog = screen.getByRole('dialog')
    const close = screen.getByRole('button', { name: 'Close' })
    const last = screen.getByRole('button', { name: 'Last action' })

    // Forward from the last control wraps to the first, instead of landing on
    // the page behind the overlay.
    last.focus()
    fireEvent.keyDown(last, { key: 'Tab' })
    expect(close).toHaveFocus()

    // Backward from the first control wraps to the last.
    fireEvent.keyDown(close, { key: 'Tab', shiftKey: true })
    expect(last).toHaveFocus()

    // And focus that somehow sits outside is pulled back in.
    const outside = screen.getByRole('button', { name: 'Behind the overlay' })
    outside.focus()
    fireEvent.keyDown(outside, { key: 'Tab' })
    expect(dialog).toContainElement(document.activeElement as HTMLElement)
  })

  it('wraps Tab when the last control is a radio chip group (roving tab stop)', async () => {
    // A RadioChipGroup leaves its unchecked options as tabIndex=-1 buttons.
    // They are not Tab stops, so the trap's "last" must be the checked chip,
    // or Tab from it leaves the open dialog.
    renderWithProviders(
      <Harness>
        <RadioChipGroup ariaLabel="Kind">
          {['All', 'Docs', 'Images'].map(k => (
            <button key={k} type="button" {...radioChip(k === 'All')}>{k}</button>
          ))}
        </RadioChipGroup>
      </Harness>,
    )
    await openDialog()

    const close = screen.getByRole('button', { name: 'Close' })
    const all = screen.getByRole('radio', { name: 'All' })
    expect(screen.getByRole('radio', { name: 'Images' }).tabIndex).toBe(-1)

    all.focus()
    fireEvent.keyDown(all, { key: 'Tab' })
    expect(close).toHaveFocus()

    fireEvent.keyDown(close, { key: 'Tab', shiftKey: true })
    expect(all).toHaveFocus()
  })

  it('stands its Tab trap down while a dialog of its own is open above it (interactionDisabled)', async () => {
    // A host that opens a Radix dialog portals it to document.body, OUTSIDE
    // this panel. With the trap armed, every Tab in that inner dialog reads
    // as focus having escaped and is pulled back here on each keypress.
    // `interactionDisabled` is the one stacked-dialog switch: the inert panel
    // and the stood-down trap are the same state, never two props to keep in
    // step. The "Behind the overlay" button stands in for the inner dialog's
    // control.
    renderWithProviders(
      <>
        <button>Behind the overlay</button>
        <Modal open onClose={() => {}} title="Outer" interactionDisabled>
          <button>First action</button>
        </Modal>
      </>,
    )
    // `interactionDisabled` marks the panel aria-hidden, so the default
    // accessible-only role query would not find it.
    await screen.findByRole('dialog', { hidden: true })
    const outside = screen.getByRole('button', { name: 'Behind the overlay' })
    outside.focus()
    fireEvent.keyDown(outside, { key: 'Tab' })
    expect(outside).toHaveFocus()
  })

  it('restores focus to the trigger when the dialog closes', async () => {
    renderWithProviders(<Harness />)
    const trigger = await openDialog()

    fireEvent.click(screen.getByRole('button', { name: 'Close' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    await waitFor(() => expect(trigger).toHaveFocus())
  })

  it('dismisses on Escape and still restores focus', async () => {
    renderWithProviders(<Harness />)
    const trigger = await openDialog()

    fireEvent.keyDown(document.activeElement ?? document.body, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    await waitFor(() => expect(trigger).toHaveFocus())
  })

  it('restores focus to the trigger when a field in the dialog has autoFocus', async () => {
    // React applies `autoFocus` in the commit, before any effect runs, so the
    // field already holds focus by the time the dialog's effects see the page.
    renderWithProviders(<Harness><input aria-label="Name" autoFocus /></Harness>)
    const trigger = await openDialog()

    fireEvent.keyDown(document.activeElement ?? document.body, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    await waitFor(() => expect(trigger).toHaveFocus())
  })

  it('handles a dialog whose body has no focusable children', async () => {
    renderWithProviders(<Harness><p>Nothing to interact with.</p></Harness>)
    await openDialog()

    const dialog = screen.getByRole('dialog')
    const close = screen.getByRole('button', { name: 'Close' })
    expect(close).toHaveFocus()

    // A single focusable child cycles to itself rather than throwing or
    // releasing focus to the page.
    expect(() => fireEvent.keyDown(close, { key: 'Tab' })).not.toThrow()
    expect(dialog).toContainElement(document.activeElement as HTMLElement)
  })

  it('releases the page scroll lock on close', async () => {
    renderWithProviders(<Harness />)
    await openDialog()
    expect(document.body.style.overflow).toBe('hidden')

    fireEvent.click(screen.getByRole('button', { name: 'Close' }))
    await waitFor(() => expect(document.body.style.overflow).not.toBe('hidden'))
  })

  it('does not touch focus while closed', () => {
    const onClose = vi.fn()
    renderWithProviders(
      <Modal open={false} onClose={onClose} title="Closed">
        <button>Hidden action</button>
      </Modal>,
    )

    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(document.body).toHaveFocus()
    // No stray window listener from a closed modal.
    fireEvent.keyDown(document.body, { key: 'Escape' })
    expect(onClose).not.toHaveBeenCalled()
  })
})
