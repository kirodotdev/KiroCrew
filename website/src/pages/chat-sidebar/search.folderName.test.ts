import { describe, it, expect } from 'vitest'
import { renderHook } from '@testing-library/react'
import { useSearchMatches } from './search'
import type { ChatFolder } from '../../types'

const folder = (id: string, name: string, parent_id: string | null = null) =>
  ({ id, name, parent_id }) as unknown as ChatFolder

function matchIds(text: string, folders: ChatFolder[]) {
  const { result } = renderHook(() =>
    useSearchMatches({ slotFilter: text, slotSearchRanks: null, folders, isFolderHidden: () => false }),
  )
  return result.current.folderNameMatchIds
}

describe('folder names in the sidebar search box', () => {
  const folders = [folder('a', 'Cafe\u0301 plans'), folder('b', 'Budget'), folder('c', 'Notes', 'a')]

  it('finds a folder whose name is written in another form of the same characters', () => {
    expect([...(matchIds('caf\u00e9', folders) ?? [])].sort()).toEqual(['a', 'c'])
  })

  it('finds it from the bare word, whatever the case', () => {
    expect([...(matchIds('CAFE', folders) ?? [])].sort()).toEqual(['a', 'c'])
  })

  it('matches nothing for a word no folder holds', () => {
    expect(matchIds('tea', folders)).toBeNull()
  })
})
