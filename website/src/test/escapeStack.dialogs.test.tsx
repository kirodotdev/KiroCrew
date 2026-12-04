/**
 * Dialogs that answer Escape from their own listener answer it through the
 * Escape stack (issue #25202). The keyboard shortcuts modal and the "update
 * ready" dialog each used to close from a document or window BUBBLE listener,
 * which runs after the stack's document capture listener: with a lower layer
 * open (the sidebar flyout, a hover card, a list menu), one Escape closed that
 * layer and left the dialog open. Now the dialog is the newest layer, so one
 * Escape closes only it, and the next one reaches the layer below.
 * The Explore sheet's case lives in components/milestones/milestones.test.tsx,
 * beside the mocks it needs.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import { i18nT } from '../i18n/t'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../hooks/useEscapeLayer'
import ShortcutsModal from '../components/ShortcutsModal'
import UpdateModal from '../components/UpdateModal'

/** A lower layer, as the sidebar flyout or a list menu registers one. It is
 *  rendered as the dialog's earlier sibling, so it registers first, as a layer
 *  open before the dialog does. */
function Below({ log, priority }: { log: string[]; priority: number }) {
  useEscapeLayer(true, () => { log.push('below'); return 'take' }, priority)
  return null
}

const LOWER = [
  { name: 'flyout', priority: ESCAPE_PRIORITY.flyout },
  { name: 'list menu', priority: ESCAPE_PRIORITY.menu },
]

/** A dialog that is not a stack layer and answers Escape from its own
 *  onKeyDown, as the command bar does, rendered in front with focus inside. */
function ForeignDialog({ log }: { log: string[] }) {
  return (
    // eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions -- test harness listener only
    <div role="dialog" aria-label="foreign" onKeyDown={e => { if (e.key === 'Escape') log.push('foreign') }}>
      <input aria-label="foreign field" />
    </div>
  )
}

/** Upper bound on the cache notification that opens the update dialog. */
const DIALOG_WAIT_MS = 5000

const press = (target: Element = document.activeElement ?? document.body) =>
  act(async () => { fireEvent.keyDown(target, { key: 'Escape' }) })

describe('one Escape closes only the top dialog', () => {
  beforeEach(() => {
    localStorage.clear()
    ;(window as unknown as { updateAPI?: object }).updateAPI = { armsOnQuit: true, install: vi.fn().mockResolvedValue(undefined) }
  })
  afterEach(() => {
    delete (window as unknown as { updateAPI?: unknown }).updateAPI
    vi.restoreAllMocks()
  })

  it.each(LOWER)('the shortcuts modal clears its search, then closes, and the $name below hears neither press', async ({ priority }) => {
    const log: string[] = []
    const onClose = vi.fn()
    renderWithProviders(<><Below log={log} priority={priority} /><ShortcutsModal onClose={onClose} /></>)
    const search = screen.getByRole('textbox', { name: i18nT('components.shortcutsModal.search') })
    fireEvent.change(search, { target: { value: 'zzq' } })

    await press(search)
    expect(search).toHaveValue('')
    expect(onClose).not.toHaveBeenCalled()
    expect(log).toEqual([])

    await press(search)
    expect(onClose).toHaveBeenCalledTimes(1)
    expect(log).toEqual([])
  })

  it('the shortcuts modal leaves an Escape that ends IME composition alone', async () => {
    const log: string[] = []
    const onClose = vi.fn()
    renderWithProviders(<><Below log={log} priority={ESCAPE_PRIORITY.flyout} /><ShortcutsModal onClose={onClose} /></>)
    const search = screen.getByRole('textbox', { name: i18nT('components.shortcutsModal.search') })
    await act(async () => { fireEvent.keyDown(search, { key: 'Escape', isComposing: true }) })
    expect(onClose).not.toHaveBeenCalled()
    expect(log).toEqual([])
  })

  it.each(LOWER)('the update dialog closes first, then the $name below hears Escape', async ({ priority }) => {
    const log: string[] = []
    const rendered = renderWithProviders(<><Below log={log} priority={priority} /><UpdateModal /></>)
    await act(async () => { rendered.queryClient.setQueryData(['update-state'], { state: 'downloaded', version: '9.9.9' }) })
    await screen.findByRole('dialog', undefined, { timeout: DIALOG_WAIT_MS })

    await press()
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(log).toEqual([])

    await press(document.body)
    expect(log).toEqual(['below'])
  })

  it('the shortcuts modal leaves a press from inside another dialog in front to that dialog', async () => {
    const log: string[] = []
    const onClose = vi.fn()
    renderWithProviders(<><ShortcutsModal onClose={onClose} /><ForeignDialog log={log} /></>)
    await press(screen.getByRole('textbox', { name: 'foreign field' }))
    expect(log).toEqual(['foreign'])
    expect(onClose).not.toHaveBeenCalled()
  })

  it('the update dialog leaves a press from inside another dialog in front to that dialog', async () => {
    const log: string[] = []
    const rendered = renderWithProviders(<><UpdateModal /><ForeignDialog log={log} /></>)
    await act(async () => { rendered.queryClient.setQueryData(['update-state'], { state: 'downloaded', version: '9.9.9' }) })
    await screen.findByRole('dialog', { name: i18nT('components.updateModal.update_ready') }, { timeout: DIALOG_WAIT_MS })
    await press(screen.getByRole('textbox', { name: 'foreign field' }))
    expect(log).toEqual(['foreign'])
    expect(screen.getAllByRole('dialog')).toHaveLength(2)
  })
})
