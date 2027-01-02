import { useCallback, useState } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { SubmitBar } from '../components/ArtifactSubmitBar'
import { CommentList } from '../components/CommentOverlay'
import { useStopTurnShortcut } from '../components/chat-input/stopTurnShortcut'
import { IS_MAC, useKeyboardShortcuts } from '../hooks/useKeyboardShortcuts'
import { PANEL_TOGGLE_IDS, PANEL_TOGGLE_SHORTCUTS_EVENT, PANEL_TOGGLE_SHORTCUTS_KEY } from '../lib/panelToggleShortcuts'
import { SHORTCUT_OVERRIDES_EVENT, SHORTCUT_OVERRIDES_KEY, SHORTCUT_REGISTRY } from '../lib/shortcutRegistry'
import { QUICK_SEARCH_SHORTCUT_EVENT, QUICK_SEARCH_SHORTCUT_KEY } from '../lib/quickSearchShortcut'
import ShortcutsModal, { groupShortcuts } from '../components/ShortcutsModal'
import { ShortcutsPanel } from '../pages/settings/ShortcutsPanel'
import { renderWithProviders } from './helpers'
import '../i18n'

// happy-dom has no layout, so the submit chord's hit test of its list is
// stubbed: on screen, unless a test draws something over the list.
vi.mock('../hooks/paneVisibility', async importOriginal => ({ ...(await importOriginal<typeof import('../hooks/paneVisibility')>()), elementOnScreen: vi.fn(() => true) }))

const chord = { key: 'Enter', mod: true }
const mod = IS_MAC ? { metaKey: true } : { ctrlKey: true }
const press = () => fireEvent.keyDown(document.body, { key: 'Enter', code: 'Enter', ...mod })

function renderComments(kind: 'file' | 'artifact', onSubmit = vi.fn()) {
  render(kind === 'file'
    ? <CommentList comments={[{ id: 'c1', anchor: 'paragraph', text: 'tighten this' }]} onEdit={vi.fn()} onRemove={vi.fn()} onSubmitAll={onSubmit} shortcut />
    : <SubmitBar count={1} submitting={false} onSubmit={onSubmit} shortcut />)
  return onSubmit
}

const conflictingBindings = [
  { name: 'Stop', key: PANEL_TOGGLE_SHORTCUTS_KEY, event: PANEL_TOGGLE_SHORTCUTS_EVENT, value: { 'stop-turn': chord } },
  { name: 'registry action', key: SHORTCUT_OVERRIDES_KEY, event: SHORTCUT_OVERRIDES_EVENT, value: { 'focus-input': chord } },
  { name: 'custom quick search', key: QUICK_SEARCH_SHORTCUT_KEY, event: QUICK_SEARCH_SHORTCUT_EVENT, value: { mode: 'custom', custom: chord } },
]
const caps = IS_MAC ? '\u2318\u23ce' : 'Ctrl+Enter'
const hintText = `${caps} to send`

beforeEach(() => { localStorage.clear() })

describe.each(['file', 'artifact'] as const)('%s shortcut advertisement', kind => {
  const submitButton = () => screen.getByRole('button', { name: kind === 'file' ? /Submit All/ : /^Submit$/ })
  const expectAdvertised = (advertised: boolean) => {
    if (advertised) {
      expect(screen.getByText(hintText)).toBeInTheDocument()
      expect(submitButton()).toHaveAttribute('aria-keyshortcuts', IS_MAC ? 'Meta+Enter' : 'Control+Enter')
    } else {
      expect(screen.queryByText(hintText)).toBeNull()
      expect(submitButton()).not.toHaveAttribute('aria-describedby')
      expect(submitButton()).not.toHaveAttribute('aria-keyshortcuts')
    }
  }

  it.each(conflictingBindings)('does not advertise an existing $name binding', binding => {
    localStorage.setItem(binding.key, JSON.stringify(binding.value))
    const onSubmit = renderComments(kind)
    expectAdvertised(false)
    expect(press()).toBe(true)
    expect(onSubmit).not.toHaveBeenCalled()
  })

  describe.each(['same tab', 'other tab', 'storage clear'] as const)('%s changes', source => {
    it.each(conflictingBindings)('hides and restores every advertisement for $name without remounting', binding => {
      const onSubmit = renderComments(kind)
      const button = submitButton()
      expectAdvertised(true)
      const notify = (clearing: boolean) => window.dispatchEvent(source === 'same tab'
        ? new Event(binding.event)
        : new StorageEvent('storage', { key: clearing && source === 'storage clear' ? null : binding.key }))
      act(() => {
        localStorage.setItem(binding.key, JSON.stringify(binding.value))
        notify(false)
      })
      expectAdvertised(false)
      expect(press()).toBe(true)
      expect(onSubmit).not.toHaveBeenCalled()
      act(() => {
        if (source === 'storage clear') localStorage.clear()
        else localStorage.removeItem(binding.key)
        notify(true)
      })
      expect(submitButton()).toBe(button)
      expectAdvertised(true)
      expect(press()).toBe(false)
      expect(onSubmit).toHaveBeenCalledTimes(1)
    })
  })
})

describe.each(['file', 'artifact'] as const)('%s custom shortcut precedence', kind => {
  it('yields to every explicit panel binding', () => {
    const onSubmit = renderComments(kind)
    for (const id of PANEL_TOGGLE_IDS) {
      localStorage.setItem(PANEL_TOGGLE_SHORTCUTS_KEY, JSON.stringify({ [id]: chord }))
      expect(press(), id).toBe(true)
      expect(onSubmit, id).not.toHaveBeenCalled()
      localStorage.setItem(PANEL_TOGGLE_SHORTCUTS_KEY, JSON.stringify({ [id]: null }))
      expect(press(), id).toBe(false)
      expect(onSubmit, id).toHaveBeenCalledTimes(1)
      onSubmit.mockClear()
    }
  })

  it('yields to every explicit registry binding', () => {
    const onSubmit = renderComments(kind)
    for (const { id } of SHORTCUT_REGISTRY.filter(entry => entry.dispatch === 'registry')) {
      localStorage.setItem(SHORTCUT_OVERRIDES_KEY, JSON.stringify({ [id]: chord }))
      expect(press(), id).toBe(true)
      expect(onSubmit, id).not.toHaveBeenCalled()
      localStorage.setItem(SHORTCUT_OVERRIDES_KEY, JSON.stringify({ [id]: null }))
      expect(press(), id).toBe(false)
      expect(onSubmit, id).toHaveBeenCalledTimes(1)
      onSubmit.mockClear()
    }
  })

  it('yields to custom quick search only while that mode is selected', () => {
    const onSubmit = renderComments(kind)
    localStorage.setItem(QUICK_SEARCH_SHORTCUT_KEY, JSON.stringify({ mode: 'custom', custom: chord }))
    expect(press()).toBe(true)
    expect(onSubmit).not.toHaveBeenCalled()
    localStorage.setItem(QUICK_SEARCH_SHORTCUT_KEY, JSON.stringify({ mode: 'mod-k', custom: chord }))
    expect(press()).toBe(false)
    expect(onSubmit).toHaveBeenCalledTimes(1)
  })
})

describe('shortcuts reference', () => {
  const listed = () => groupShortcuts('actions', false).some(row => row.id === 'submit-comments')

  it('lists Submit all comments, and leaves the row out while the chord is bound to another action', () => {
    expect(listed()).toBe(true)
    localStorage.setItem(PANEL_TOGGLE_SHORTCUTS_KEY, JSON.stringify({ 'stop-turn': chord }))
    expect(listed()).toBe(false)
    localStorage.setItem(PANEL_TOGGLE_SHORTCUTS_KEY, JSON.stringify({ 'stop-turn': null }))
    expect(listed()).toBe(true)
    localStorage.setItem(QUICK_SEARCH_SHORTCUT_KEY, JSON.stringify({ mode: 'custom', custom: chord }))
    expect(listed()).toBe(false)
    localStorage.setItem(QUICK_SEARCH_SHORTCUT_KEY, JSON.stringify({ mode: 'mod-k', custom: chord }))
    const registryId = SHORTCUT_REGISTRY.find(entry => entry.dispatch === 'registry')!.id
    localStorage.setItem(SHORTCUT_OVERRIDES_KEY, JSON.stringify({ [registryId]: chord }))
    expect(listed()).toBe(false)
  })

  it.each(['the reference dialog', 'Settings'])('%s follows a binding change while it is open, in this tab and from another', host => {
    renderWithProviders(host === 'Settings' ? <ShortcutsPanel /> : <ShortcutsModal onClose={vi.fn()} />)
    const row = () => screen.queryByText('Submit all comments')
    expect(row()).not.toBeNull()
    act(() => {
      localStorage.setItem(PANEL_TOGGLE_SHORTCUTS_KEY, JSON.stringify({ 'stop-turn': chord }))
      window.dispatchEvent(new Event(PANEL_TOGGLE_SHORTCUTS_EVENT))
    })
    expect(row()).toBeNull()
    act(() => {
      localStorage.setItem(PANEL_TOGGLE_SHORTCUTS_KEY, JSON.stringify({ 'stop-turn': null }))
      window.dispatchEvent(new StorageEvent('storage', { key: PANEL_TOGGLE_SHORTCUTS_KEY }))
    })
    expect(row()).not.toBeNull()
  })
})

const newChat = () => {}
function Shell({ stop }: { stop: () => void }) {
  const [referenceOpen, setReferenceOpen] = useState(false)
  const toggleReference = useCallback(() => setReferenceOpen(open => !open), [])
  useKeyboardShortcuts({ onToggleShortcutsModal: toggleReference, onNewChat: newChat, disabled: referenceOpen })
  useStopTurnShortcut(true, 'stop', stop)
  return <output data-testid="reference-state">{String(referenceOpen)}</output>
}

it.each(['shell first', 'comments first'])('Stop wins with either mounting order and after toggling the reference: %s', order => {
  localStorage.setItem(PANEL_TOGGLE_SHORTCUTS_KEY, JSON.stringify({ 'stop-turn': chord }))
  const stop = vi.fn()
  const onSubmit = vi.fn()
  const registrations = vi.spyOn(document, 'addEventListener')
  const bubbleKeydowns = () => registrations.mock.calls.filter(([type, , options]) => type === 'keydown' && options === undefined)
  try {
    if (order === 'comments first') renderComments('file', onSubmit)
    renderWithProviders(<Shell stop={stop} />)
    const shellListener = bubbleKeydowns().at(-1)![1]
    if (order === 'shell first') renderComments('file', onSubmit)
    const initialListeners = bubbleKeydowns().map(([, listener]) => listener)
    expect(initialListeners).toEqual([shellListener])
    expect(press()).toBe(false)
    expect(stop).toHaveBeenCalledTimes(1)
    expect(onSubmit).not.toHaveBeenCalled()

    const referenceChord = () => fireEvent.keyDown(document.body, { key: '/', code: 'Slash', ...mod })
    referenceChord()
    expect(screen.getByTestId('reference-state')).toHaveTextContent('true')
    referenceChord()
    expect(screen.getByTestId('reference-state')).toHaveTextContent('false')
    expect(bubbleKeydowns()).toHaveLength(initialListeners.length + 2)
    expect(bubbleKeydowns().at(-1)![1]).not.toBe(shellListener)
    expect(press()).toBe(false)
    expect(stop).toHaveBeenCalledTimes(2)
    expect(onSubmit).not.toHaveBeenCalled()
  } finally {
    registrations.mockRestore()
  }
})

describe('two lists on screen', () => {
  function renderBoth() {
    const file = renderComments('file')
    const artifact = renderComments('artifact')
    return { file, artifact }
  }

  it('sends one batch for a key from the page, from the list that came on screen last', () => {
    const { file, artifact } = renderBoth()
    expect(press()).toBe(false)
    expect(artifact).toHaveBeenCalledTimes(1)
    expect(file).not.toHaveBeenCalled()
  })

  it('sends one batch from an empty comment box, though the box claimed the key', () => {
    const { file, artifact } = renderBoth()
    const box = document.createElement('div')
    box.setAttribute('data-comment-box', '')
    const input = document.createElement('textarea')
    input.addEventListener('keydown', e => e.preventDefault())
    box.appendChild(input)
    document.body.appendChild(box)
    try {
      fireEvent.keyDown(input, { key: 'Enter', code: 'Enter', ...mod })
      expect(artifact).toHaveBeenCalledTimes(1)
      expect(file).not.toHaveBeenCalled()
    } finally {
      box.remove()
    }
  })

  it('hands the key back to the list that stays when the newer one leaves', () => {
    const file = renderComments('file')
    const artifact = vi.fn()
    const { unmount } = render(<SubmitBar count={1} submitting={false} onSubmit={artifact} shortcut />)
    unmount()
    expect(press()).toBe(false)
    expect(file).toHaveBeenCalledTimes(1)
    expect(artifact).not.toHaveBeenCalled()
  })

  it('leaves a key on a list\'s own submit button to that list', () => {
    const { file, artifact } = renderBoth()
    fireEvent.keyDown(screen.getByRole('button', { name: /submit all/i }), { key: 'Enter', code: 'Enter', ...mod })
    expect(file).toHaveBeenCalledTimes(1)
    expect(artifact).not.toHaveBeenCalled()
  })
})
