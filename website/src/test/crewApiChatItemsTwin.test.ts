/**
 * The dashboard's twin of the server's chat items, held against the fixture the
 * gateway's `test_crew_api_chat_items_twin.py` reads too: the server turns the
 * fixture's rows into exactly its items, and this proves the twin
 * (`store/chat/crewApiOverlay`) lines the same rows up with those items with no gap.
 */
import { describe, it, expect } from 'vitest'
import type { ChatMessage } from '../types'
import type { CrewChatItem } from '../api/client/chatCrewApi'
import { expectedItems, lineUp } from '../store/chat/crewApiOverlay'
import contract from './fixtures/crewApiChatItemsTwin.json'

describe('the client twin of the server chat items', () => {
  it('lines the fixture rows up with the fixture items, every field equal', () => {
    const rows = contract.rows as unknown as ChatMessage[]
    const items = contract.items as unknown as CrewChatItem[]
    expect(lineUp(expectedItems(rows), false, { items, hasMore: false }))
      .toEqual({ rows: items.length, text: 0, tool: 0, structure: false })
  })
})
