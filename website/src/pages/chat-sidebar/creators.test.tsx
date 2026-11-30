import { describe, it, expect } from 'vitest'
import { renderHook } from '@testing-library/react'
import type { PeopleRow } from '../../api/sharedCrewUi'
import type { Slot } from './types'
import { useSidebarCreators } from './creators'

const human = (id: string, login: string) => ({ id, kind: 'human' as const, display: { name: '', login, captured_at: null } })
const slot = (key: string, creator: ReturnType<typeof human>) =>
  ({ key, title: key, running: false, messages: 1, attribution: { creator, availability: 'recorded', created_at: 1 } }) as unknown as Slot

describe('useSidebarCreators', () => {
  it('tags the owner row when the owner and a teammate carry the same e-mail, so the two read apart', () => {
    const email = 'bo@example.test'
    const people: PeopleRow[] = [
      { principal: human('p_me', 'siren@example.test'), sources: ['observed'], is_viewer: true },
      { principal: human('p_owner', email), sources: ['owner'], is_owner: true },
      { principal: human('p_bo', email), sources: ['observed'] },
    ]
    const { result } = renderHook(() => useSidebarCreators({
      shown: true,
      selectedKeys: new Set(),
      people,
      viewerIds: new Set(['p_me']),
      rows: [slot('a', human('p_owner', email)), slot('b', human('p_bo', email))],
    }))
    const labels = result.current.creatorFilterRows.map(row => row.label)
    expect(labels).toContain(`${email} (Crew owner)`)
    expect(labels).toContain(email)
    expect(new Set(labels).size).toBe(labels.length)
  })

  describe('an owner the host can only name by its machine name', () => {
    const host = 'crew-host-7.internal.example'
    const named = (id: string, name: string) => ({ id, kind: 'human' as const, display: { name, login: '', captured_at: null } })
    const owner = { ids: new Set(['p_owner_app', 'p_owner_startup']), byMachine: true }
    const people: PeopleRow[] = [
      { principal: human('p_me', 'tam@example.test'), sources: ['observed'], is_viewer: true },
      { principal: named('p_owner_app', host), sources: ['observed'], is_owner: true },
    ]
    // A row the owner started under their other local id, stamped before this read existed.
    const rows = [slot('a', named('p_owner_app', host)), slot('b', named('p_owner_startup', 'an-older-hostname')), slot('c', human('p_me', 'tam@example.test'))]

    it('lists them as one Crew owner row that counts every id they write with', () => {
      const { result } = renderHook(() => useSidebarCreators({ shown: true, selectedKeys: new Set(['p_owner_app']), people, viewerIds: new Set(['p_me']), owner, rows }))
      const labels = result.current.creatorFilterRows.map(row => [row.key, row.label, row.count])
      expect(labels).toEqual([['mine', 'You', 1], ['p_owner_app', 'Crew owner', 2], ['unattributed', 'Unattributed', 0]])
      // Ticking that row keeps the sessions under both of the owner's ids.
      expect(rows.map(result.current.creatorFilterPasses)).toEqual([true, true, false])
    })

    it('reads the stamp as before without the owner read', () => {
      const { result } = renderHook(() => useSidebarCreators({ shown: true, selectedKeys: new Set(), people, viewerIds: new Set(['p_me']), rows }))
      const labels = result.current.creatorFilterRows.map(row => row.label)
      expect(labels).toContain(`${host} (Crew owner)`)
      expect(labels).toContain('an-older-hostname')
    })

    it('an owner named by a person keeps the People tag and is still one row over both ids', () => {
      const bo = [{ ...people[0] }, { principal: named('p_owner_app', 'bo@kiro.example'), sources: ['observed' as const], is_owner: true }]
      const boRows = [slot('a', named('p_owner_app', 'bo@kiro.example')), slot('b', named('p_owner_startup', 'bo@kiro.example'))]
      const { result } = renderHook(() => useSidebarCreators({ shown: true, selectedKeys: new Set(), people: bo, viewerIds: new Set(['p_me']), owner: { ...owner, byMachine: false }, rows: boRows }))
      const labels = result.current.creatorFilterRows.map(row => [row.label, row.count])
      expect(labels).toContainEqual(['bo@kiro.example (Crew owner)', 2])
      expect(labels.filter(([label]) => String(label).includes('bo@kiro.example'))).toHaveLength(1)
    })
  })
})
