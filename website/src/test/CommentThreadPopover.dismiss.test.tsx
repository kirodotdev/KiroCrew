/**
 * The floating thread popover holds an unsent reply, so the inputs that close
 * it must not include ones meant for something layered over it:
 *  - Escape that closes a menu (the artifact toolbar's More menu),
 *  - Escape or a backdrop click that answers a modal (the discard prompt the
 *    page shows before Send to a session drops this very reply),
 *  - a press on the toolbar's More trigger, which opens that menu.
 * A plain Escape or an outside click still closes it.
 */
import { describe, it, expect, vi, afterEach, onTestFinished } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { CommentThreadPopover } from '../components/CommentThreadPopover'
import DetailPanel from '../components/DetailPanel'
import type { ArtifactComment } from '../types'
import { pressMouse } from './mousePress'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../hooks/useEscapeLayer'
import { i18nT } from '../i18n/t'

/** Another surface's layer on the Escape stack (#25202), taking every press. */
function Layer({ priority, onEscape }: { priority: number; onEscape: () => void }) {
  useEscapeLayer(true, () => { onEscape() }, priority)
  return null
}

const root: ArtifactComment = {
  id: 'r', origin: 'local', scope: 'private', author: 'alex', is_agent: false,
  body: 'a thread', thread_id: 'r', status: 'open', sync_state: 'local_only',
  created_at: '2026-06-10T00:00:00Z', updated_at: '2026-06-10T00:00:00Z',
}

function renderPopover() {
  const onClose = vi.fn()
  render(
    <div>
      <button type="button" data-ui-location="artifacts.detail.more">More actions</button>
      <div role="menu" aria-label="More"><div role="menuitem" tabIndex={-1}>Copy</div></div>
      <div data-testid="outside">page</div>
      <CommentThreadPopover
        comments={[root]} rootId="r" rect={{ x: 10, y: 10, w: 10, h: 10 }}
        onClose={onClose} onReply={vi.fn()} onResolve={vi.fn()} onMarkReview={vi.fn()}
        onReopen={vi.fn()} onDelete={vi.fn()}
      />
    </div>,
  )
  return onClose
}

/** A modal the way Modal.tsx renders one: a backdrop beside an aria-modal dialog. */
function openModal() {
  const backdrop = document.createElement('div')
  backdrop.dataset.testid = 'backdrop'
  const dialog = document.createElement('div')
  dialog.setAttribute('role', 'dialog')
  dialog.setAttribute('aria-modal', 'true')
  document.body.append(backdrop, dialog)
  return { backdrop, dialog }
}

describe('CommentThreadPopover dismissal', () => {
  afterEach(() => {
    document.querySelectorAll('[aria-modal="true"], [data-testid="backdrop"]').forEach(el => el.remove())
  })

  it('stays open when Escape closes a menu', () => {
    const onClose = renderPopover()
    fireEvent.keyDown(screen.getByRole('menuitem', { name: 'Copy' }), { key: 'Escape' })
    expect(onClose).not.toHaveBeenCalled()
  })

  it('stays open when Escape answers a modal over the page', () => {
    const onClose = renderPopover()
    const { dialog } = openModal()
    fireEvent.keyDown(dialog, { key: 'Escape' })
    expect(onClose).not.toHaveBeenCalled()
  })

  it('stays open when the backdrop of a modal is clicked', () => {
    const onClose = renderPopover()
    const { backdrop } = openModal()
    pressMouse(backdrop)
    expect(onClose).not.toHaveBeenCalled()
  })

  it('stays open when the More trigger is pressed', () => {
    const onClose = renderPopover()
    pressMouse(screen.getByRole('button', { name: 'More actions' }))
    expect(onClose).not.toHaveBeenCalled()
  })

  it('stays open when a code-block thread chip inside a shadow root is pressed', () => {
    // Pierre portals the chip into its shadow DOM; the event target the
    // document sees is the shadow HOST, so only the composed path names it.
    const onClose = renderPopover()
    const host = document.createElement('div')
    document.body.append(host)
    const shadow = host.attachShadow({ mode: 'open' })
    const chip = document.createElement('button')
    chip.setAttribute('data-mc-code-chip', '')
    const plain = document.createElement('span')
    shadow.append(chip, plain)
    chip.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, composed: true }))
    expect(onClose).not.toHaveBeenCalled()
    // Anything else in that shadow root is still an outside click.
    plain.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, composed: true }))
    expect(onClose).toHaveBeenCalledTimes(1)
    plain.dispatchEvent(new MouseEvent('mouseup', { bubbles: true, composed: true }))
    host.remove()
  })

  it('lets a flyout over it close first, then closes before the docked panel under it', () => {
    const flyoutEscape = vi.fn()
    const panelEscape = vi.fn()
    render(<Layer priority={ESCAPE_PRIORITY.panel} onEscape={panelEscape} />)
    const flyout = render(<Layer priority={ESCAPE_PRIORITY.flyout} onEscape={flyoutEscape} />)
    const onClose = renderPopover()
    fireEvent.keyDown(screen.getByTestId('outside'), { key: 'Escape' })
    expect(flyoutEscape).toHaveBeenCalledTimes(1)
    expect(onClose, 'the press that closed the flyout closes nothing else').not.toHaveBeenCalled()
    flyout.unmount()
    fireEvent.keyDown(screen.getByTestId('outside'), { key: 'Escape' })
    expect(onClose).toHaveBeenCalledTimes(1)
    expect(panelEscape, 'the press that closed the popover closes nothing else').not.toHaveBeenCalled()
  })

  it('leaves a press the chat composer owns (cancelling an optimize) to the composer', () => {
    const composerEscape = vi.fn()
    render(<Layer priority={ESCAPE_PRIORITY.composer} onEscape={composerEscape} />)
    const onClose = renderPopover()
    fireEvent.keyDown(document.body, { key: 'Escape' })
    expect(composerEscape).toHaveBeenCalledTimes(1)
    expect(onClose).not.toHaveBeenCalled()
  })

  it('lets an in-place edit box cancel its edit on Escape and stays open with the reply', () => {
    const onClose = vi.fn()
    const onEditComment = vi.fn()
    render(
      <CommentThreadPopover
        comments={[root]} rootId="r" rect={{ x: 10, y: 10, w: 10, h: 10 }}
        onClose={onClose} onReply={vi.fn()} onResolve={vi.fn()} onMarkReview={vi.fn()}
        onReopen={vi.fn()} onDelete={vi.fn()} onEditComment={onEditComment}
      />,
    )
    const reply = screen.getByRole('textbox', { name: i18nT('components.commentThreadPopover.reply_2') })
    fireEvent.change(reply, { target: { value: 'my reply' } })
    fireEvent.click(screen.getByRole('button', { name: i18nT('components.commentsSidebar.edit') }))
    const edit = screen.getByRole('textbox', { name: i18nT('components.commentsSidebar.edit_comment_2') })
    fireEvent.change(edit, { target: { value: 'an edit to drop' } })
    fireEvent.keyDown(edit, { key: 'Escape' })
    expect(screen.queryByRole('textbox', { name: i18nT('components.commentsSidebar.edit_comment_2') })).toBeNull()
    expect(onEditComment).not.toHaveBeenCalled()
    expect(onClose, 'the edit box answered the press').not.toHaveBeenCalled()
    // The reply typed in the popover is still there.
    expect(reply).toHaveValue('my reply')
  })

  it('inside the full-screen preview, leaves Escape to full screen, which answers it', () => {
    // The artifact panel's full-screen preview: an aria-modal dialog with a
    // dialog layer on the Escape stack (#25202), and the popover inside it.
    function FullScreen({ onEscape, children }: { onEscape: () => void; children: React.ReactNode }) {
      useEscapeLayer(true, () => { onEscape() }, ESCAPE_PRIORITY.dialog)
      return <div role="dialog" aria-modal="true" aria-label="Full screen">{children}</div>
    }
    const fullScreenEscape = vi.fn()
    const onClose = vi.fn()
    const { rerender, unmount } = render(<FullScreen onEscape={fullScreenEscape}><div data-testid="inside">doc</div></FullScreen>)
    const popover = (
      <CommentThreadPopover
        comments={[root]} rootId="r" rect={{ x: 10, y: 10, w: 10, h: 10 }}
        onClose={onClose} onReply={vi.fn()} onResolve={vi.fn()} onMarkReview={vi.fn()}
        onReopen={vi.fn()} onDelete={vi.fn()}
      />
    )
    // Unmounted in `finally`, before afterEach removes every aria-modal node by hand.
    try {
      rerender(<FullScreen onEscape={fullScreenEscape}><div data-testid="inside">doc</div>{popover}</FullScreen>)
      fireEvent.keyDown(screen.getByTestId('inside'), { key: 'Escape' })
      expect(fullScreenEscape).toHaveBeenCalledTimes(1)
      expect(onClose, 'one Escape answers only full screen').not.toHaveBeenCalled()
    } finally {
      unmount()
    }
  })

  it('leaves a press that starts a guarded close to that guard, so it can ask about the reply', () => {
    // The side panel's tab ×, the panel header's ×, and a tab's middle-click
    // or close menu each close through the tab's draft guard, which asks about
    // an unsent reply only while the popover still reports it.
    const onClose = renderPopover()
    const closeX = document.createElement('button')
    closeX.setAttribute('data-guarded-close', '')
    const tab = document.createElement('div')
    tab.setAttribute('role', 'tab')
    document.body.append(closeX, tab)
    try {
      pressMouse(closeX)
      pressMouse(tab, { button: 1 })
      pressMouse(tab, { button: 2 })
      expect(onClose).not.toHaveBeenCalled()
      // A primary press on a tab switches tabs: the popover closes for it.
      pressMouse(tab)
      expect(onClose).toHaveBeenCalledTimes(1)
    } finally {
      closeX.remove()
      tab.remove()
    }
  })

  it('leaves a close-menu press anywhere on a tab\'s menu trigger to the tab guard', () => {
    // On a Mac, Control with the primary button opens the context menu, and a
    // secondary press on the trigger's separator lands outside the tab itself.
    const prev = navigator.platform
    onTestFinished(() => Object.defineProperty(navigator, 'platform', { value: prev, configurable: true }))
    Object.defineProperty(navigator, 'platform', { value: 'MacIntel', configurable: true })
    const onClose = renderPopover()
    const trigger = document.createElement('li')
    trigger.setAttribute('data-tab-menu-trigger', '')
    const separator = document.createElement('span')
    const tab = document.createElement('div')
    tab.setAttribute('role', 'tab')
    trigger.append(separator, tab)
    document.body.append(trigger)
    try {
      pressMouse(tab, { button: 0, ctrlKey: true })
      pressMouse(separator, { button: 2 })
      expect(onClose).not.toHaveBeenCalled()
      // A plain primary press on the tab switches tabs: the popover closes for it.
      pressMouse(tab)
      expect(onClose).toHaveBeenCalledTimes(1)
    } finally {
      trigger.remove()
    }
  })

  it('leaves a press on a side panel\'s header × to the panel\'s close guard', () => {
    const onClose = renderPopover()
    const panel = render(<DetailPanel title="Doc" onClose={vi.fn()}><div>body</div></DetailPanel>)
    try {
      pressMouse(screen.getByRole('button', { name: i18nT('components.detailPanel.close_panel') }))
      expect(onClose).not.toHaveBeenCalled()
    } finally {
      panel.unmount()
    }
  })

  it('still closes on a plain Escape and on an outside click', () => {
    const onClose = renderPopover()
    fireEvent.keyDown(screen.getByTestId('outside'), { key: 'Escape' })
    expect(onClose).toHaveBeenCalledTimes(1)
    pressMouse(screen.getByTestId('outside'))
    expect(onClose).toHaveBeenCalledTimes(2)
  })
})
