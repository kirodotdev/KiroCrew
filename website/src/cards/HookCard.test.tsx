/**
 * The `hook.create` card: an agent's proposed PreToolUse hook. The command is a code
 * block, the scope offer is tick boxes (the bot and its tasks, the chat's folder, all
 * chats), and each tick re-previews the card with the new scope.
 */
import { describe, it, expect, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient } from '@tanstack/react-query'
import { applyCardUpdate, HOOKS_QUERY_KEY, type Card, type CardChange } from '../api/cards'
import { HookScopeOptions } from './kindBodies'
import { cardChanges, cardTitle, specFor } from './cardRegistry'
import { CardChanges } from './CardChanges'
import { CardAuthorContext } from './cardAuthor'
import { toolMeta } from '../components/crew/toolMeta'
import { i18nT } from '../i18n/t'
import { fmtList } from '../i18n/format'

const scope = (bot: string, folder: string): CardChange => ({
  field: 'hook_scope_offer', label: 'Runs in', bot: 'm-1', bot_name: 'Ray Bot', folder: '/work/repo',
  after: { bot, folder },
} as unknown as CardChange)

const params = {
  name: 'no checkout', matcher: 'execute_bash', command: 'exit 0',
  offer_bot: 'm-1', offer_folder: '/work/repo', scope_bot: 'm-1', scope_folder: '',
}

const hookCard = (rows: CardChange[] = [scope('m-1', '')]): Card => ({
  id: 'h1', slot_key: 'slot-A', kind: 'hook.create', revision: 1, status: 'pending', risk: 'code_exec',
  title: 'Add hook “no checkout” · runs in Ray Bot and its tasks',
  changes: [
    { field: 'hook_matcher', label: 'Runs before', after: 'execute_bash' },
    { field: 'hook_does', label: 'Does', after: 'Stops git checkout in /work/repo' },
    { field: 'hook_command', label: 'Command', after: 'exit 0' },
    ...rows,
  ],
  scope: null, reason: null, editable: ['scope_bot', 'scope_folder'], params,
  plan: { apply: [], undo: null }, created_at: 1_700_000_000, expires_at: 4_000_000_000_000,
} as Card)

const renderOptions = (card: Card, preview = vi.fn()) =>
  render(<MemoryRouter><HookScopeOptions card={card} disabled={false} preview={preview} /></MemoryRouter>)

describe('hook.create card', () => {
  it('titles the card by the hook name and draws the scope as boxes, not a change line', () => {
    expect(cardTitle(hookCard())).toBe('Add hook: no checkout')
    expect(cardChanges(hookCard()).map(c => c.field)).toEqual(['hook_matcher', 'hook_does', 'hook_command'])
  })

  it('names each place in plain words, with the real bot name and the full folder', () => {
    renderOptions(hookCard())
    expect(screen.getByLabelText('Ray Bot and its tasks')).toBeTruthy()
    expect(screen.getByLabelText('Chats working in /work/repo')).toBeTruthy()
    expect((screen.getByTestId('change-card-hook-scope-bot') as HTMLInputElement).checked).toBe(true)
    expect((screen.getByTestId('change-card-hook-scope-all') as HTMLInputElement).checked).toBe(false)
  })

  it('re-previews with the folder ticked, keeping the bot', () => {
    const preview = vi.fn()
    renderOptions(hookCard(), preview)
    fireEvent.click(screen.getByTestId('change-card-hook-scope-folder'))
    expect(preview).toHaveBeenCalledWith(expect.objectContaining({ scope_bot: 'm-1', scope_folder: '/work/repo' }))
  })

  it('ticking all chats clears both places', () => {
    const preview = vi.fn()
    renderOptions(hookCard([scope('m-1', '/work/repo')]), preview)
    fireEvent.click(screen.getByTestId('change-card-hook-scope-all'))
    expect(preview).toHaveBeenCalledWith(expect.objectContaining({ scope_bot: '', scope_folder: '' }))
  })

  it('locks both places while all chats is ticked, and unticking brings back the earlier ticks', () => {
    const preview = vi.fn()
    const { rerender } = renderOptions(hookCard([scope('m-1', '/work/repo')]), preview)
    rerender(<MemoryRouter><HookScopeOptions card={hookCard([scope('', '')])} disabled={false} preview={preview} /></MemoryRouter>)
    const botBox = screen.getByTestId('change-card-hook-scope-bot') as HTMLInputElement
    const folderBox = screen.getByTestId('change-card-hook-scope-folder') as HTMLInputElement
    expect([botBox.disabled, botBox.checked, folderBox.disabled, folderBox.checked]).toEqual([true, false, true, false])
    fireEvent.click(screen.getByTestId('change-card-hook-scope-all'))
    expect(preview).toHaveBeenLastCalledWith(expect.objectContaining({ scope_bot: 'm-1', scope_folder: '/work/repo' }))
  })

  it('shows the Does line above the whole command, which stays in view', () => {
    render(<MemoryRouter><CardChanges changes={cardChanges(hookCard())} /></MemoryRouter>)
    const does = screen.getByText(i18nT('components.changeCards.field_hook_does'))
    const command = screen.getByText('Command')
    expect(does.compareDocumentPosition(command) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(screen.getByText('Stops git checkout in /work/repo')).toBeTruthy()
    expect(screen.getByTestId('change-card-line-text').textContent).toBe('exit 0')
  })

  it('shows the line the agent reads under its own label, right after what the hook does', () => {
    const line = 'No git checkout here: read files with git show instead.'
    render(<MemoryRouter><CardChanges changes={[{ field: 'hook_block_message', label: 'The agent reads', after: line }]} /></MemoryRouter>)
    expect(screen.getByText(i18nT('components.changeCards.field_hook_block_message'))).toBeTruthy()
    expect(screen.getByText(line)).toBeTruthy()
    const leadFields = specFor('hook.create')?.leadFields ?? []
    expect(leadFields).toContain('hook_effect')
    expect(leadFields[leadFields.indexOf('hook_effect') + 1]).toBe('hook_block_message')
    // The effect line no longer says what the new row shows.
    expect(i18nT('components.changeCards.hook_effect_can_stop', { runs_before: 'x' })).not.toMatch(/told why/)
  })

  it('labels the Does row as the bot\'s own words, by name when the card knows it', () => {
    const { rerender } = render(<MemoryRouter><CardAuthorContext.Provider value="Release Helper"><CardChanges changes={cardChanges(hookCard())} /></CardAuthorContext.Provider></MemoryRouter>)
    expect(screen.getByText(i18nT('components.changeCards.field_hook_does_named', { name: 'Release Helper' }))).toBeTruthy()
    rerender(<MemoryRouter><CardChanges changes={cardChanges(hookCard())} /></MemoryRouter>)
    expect(screen.getByText(i18nT('components.changeCards.field_hook_does'))).toBeTruthy()
  })

  it('wraps the command so no line needs sideways scrolling, one number per source line', () => {
    const long = 'x'.repeat(400)
    render(<MemoryRouter><CardChanges changes={[{ field: 'hook_command', label: 'Command', after: `${long}\nexit 0` }]} /></MemoryRouter>)
    const block = screen.getByTestId('change-card-code')
    expect(block.hasAttribute('data-wrapped')).toBe(true)
    expect(screen.getAllByTestId('change-card-line-number').map(n => n.textContent)).toEqual(['1', '2'])
    expect(screen.queryByTestId('change-card-code-overflow')).toBeNull()
  })

  it('names tools in the Tools list\'s words, alternatives as "a or b", and leaves a pattern as written', () => {
    const run = toolMeta('execute_bash').label
    const write = toolMeta('fs_write').label
    // `shell` is KAS's name for the same tool, so it is said once.
    const { rerender } = render(<MemoryRouter><CardChanges changes={[{ field: 'hook_matcher', label: 'Runs before', after: 'execute_bash|shell' }]} /></MemoryRouter>)
    expect(screen.getByText(run)).toBeTruthy()
    rerender(<MemoryRouter><CardChanges changes={[{ field: 'hook_matcher', label: 'Runs before', after: 'fs_write' }]} /></MemoryRouter>)
    expect(screen.getByText(write)).toBeTruthy()
    // A tool with no such words (an MCP tool) keeps its id.
    rerender(<MemoryRouter><CardChanges changes={[{ field: 'hook_matcher', label: 'Runs before', after: 'fs_write|@git/push' }]} /></MemoryRouter>)
    expect(screen.getByText(fmtList([write, '@git/push'], { type: 'disjunction' }))).toBeTruthy()
    // A tool named like an Object property is an unknown tool, kept as written.
    rerender(<MemoryRouter><CardChanges changes={[{ field: 'hook_matcher', label: 'Runs before', after: 'toString|__proto__|constructor' }]} /></MemoryRouter>)
    expect(screen.getByText(fmtList(['toString', '__proto__', 'constructor'], { type: 'disjunction' }))).toBeTruthy()
    rerender(<MemoryRouter><CardChanges changes={[{ field: 'hook_matcher', label: 'Runs before', after: 'fs_.*|shell' }]} /></MemoryRouter>)
    expect(screen.getByText('fs_.*|shell')).toBeTruthy()
  })

  it('offers a break after shell punctuation and keeps the command text exact', () => {
    const command = 'grep -q x /a/b.log|tail;echo a=1,b:2&&f(x)'
    render(<MemoryRouter><CardChanges changes={[{ field: 'hook_command', label: 'Command', after: command }]} /></MemoryRouter>)
    const text = screen.getByTestId('change-card-line-text')
    expect(text.textContent).toBe(command)
    expect(text.querySelectorAll('wbr')).toHaveLength(command.replace(/[^/|;&,=:(]/g, '').length)
  })
})

describe('hook list refresh', () => {
  it('re-reads the Hooks list when a hook card was created, in any tab', () => {
    const qc = new QueryClient()
    const spy = vi.spyOn(qc, 'invalidateQueries')
    for (const status of ['pending', 'applying', 'failed', 'cancelled', 'undone'] as const) applyCardUpdate(qc, { ...hookCard(), status })
    expect(spy).not.toHaveBeenCalledWith({ queryKey: HOOKS_QUERY_KEY })
    for (const status of ['applied', 'partial'] as const) {
      spy.mockClear()
      applyCardUpdate(qc, { ...hookCard(), status })
      expect(spy).toHaveBeenCalledWith({ queryKey: HOOKS_QUERY_KEY })
    }
    qc.clear()
  })
})
