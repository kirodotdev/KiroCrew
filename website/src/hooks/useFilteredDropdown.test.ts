/**
 * The shared picker filter matches the text a row shows. An agent picker passes
 * its row label, so the first Bot, which has no display name of its own, is
 * found by its localized name as well as by its key, while a template of the
 * same name, which shows its name, is not. A picker that passes no label (the
 * model and skill pickers) matches as it always has.
 */
import { describe, it, expect } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import { i18nT } from '../i18n/t'
import type { AgentItem } from '../components/AgentDropdownList'
import { agentRowLabel } from '../components/AgentSelector'
import { useFilteredDropdown } from './useFilteredDropdown'

const AGENTS: AgentItem[] = [
  { name: 'mate', source: 'kirocrew', selection_kind: 'member' },
  { name: 'mate', source: 'global', selection_kind: 'template' },
  { name: 'writer', source: 'kirocrew', selection_kind: 'member' },
  { name: 'ops', source: 'kirocrew', selection_kind: 'member', display_name: 'Ops desk' },
]

function filtered<T extends { name: string; display_name?: string; displayName?: string }>(
  items: T[], needle: string, label?: (item: T) => string,
): T[] {
  const { result } = renderHook(() => useFilteredDropdown(items, label))
  act(() => result.current.setOpen(true))
  act(() => result.current.setFilter(needle))
  return result.current.filtered
}

const kinds = (rows: AgentItem[]) => rows.map(r => `${r.selection_kind}:${r.name}`)

describe('useFilteredDropdown', () => {
  it('finds the first Bot by the name its picker row shows, and by its key', () => {
    const shown = i18nT('components.assistantWelcome.default_name')
    expect(kinds(filtered(AGENTS, shown.toLowerCase(), agentRowLabel))).toEqual(['member:mate'])
    expect(kinds(filtered(AGENTS, 'mate', agentRowLabel))).toEqual(['member:mate', 'template:mate'])
  })

  it('finds any other agent row by its display name or its name, as before', () => {
    expect(kinds(filtered(AGENTS, 'desk', agentRowLabel))).toEqual(['member:ops'])
    expect(kinds(filtered(AGENTS, 'writ', agentRowLabel))).toEqual(['member:writer'])
  })

  it('matches a picker that passes no label on its own fields only', () => {
    const models = [{ name: 'mate', displayName: 'Mate model' }, { name: 'opus', displayName: 'Opus' }]
    expect(filtered(models, i18nT('components.assistantWelcome.default_name').toLowerCase())).toEqual([])
    expect(filtered(models, 'model').map(m => m.name)).toEqual(['mate'])
    expect(filtered(models, 'opu').map(m => m.name)).toEqual(['opus'])
  })

  // #62953: a phone keyboard puts a space behind a word it suggests.
  it.each([
    ['scout ', ['scout', 'scout-two']],
    [' scout', ['scout', 'scout-two']],
    ['  scout-two ', ['scout-two']],
    ['scout\t', ['scout', 'scout-two']],
    ['   ', ['scout', 'scout-two', 'writer']],
    ['weekly report ', ['writer']],
    ['weeklyreport', []],
  ])('ignores the spaces around %j and keeps the one inside', (needle, names) => {
    const rows = [{ name: 'scout' }, { name: 'scout-two' }, { name: 'writer', display_name: 'Weekly report' }]
    expect(filtered(rows, needle).map(r => r.name)).toEqual(names)
  })
})
