import { describe, expect, it } from 'vitest'

import { declaredMcpToolTitle, deriveToolCallTitle } from './toolCallTitle'

/**
 * The Runtime Fabric's own tool keeps its declared title in the chat row. Its title
 * lives beside main's table (`data/mcp_tool_titles_fabric.json`); main's table wins
 * for every name it holds. Off the tool is never listed, so no row reaches it.
 */
describe('a fabric tool title', () => {
  it('titles work_grant_mcp from the fabric table', () => {
    const derived = deriveToolCallTitle({
      toolName: 'work_grant_mcp',
      mcpServer: 'kirocrew-dashboard',
      kind: 'other',
      rawInput: { item_id: 'it_1', servers: ['slack'] },
    })
    expect(derived.title).toBe('Grant worker MCP servers')
  })

  it("keeps main's title for a name main's table holds", () => {
    expect(declaredMcpToolTitle('kirocrew-dashboard', 'session_send')).toBe('Send to session')
    expect(declaredMcpToolTitle('other-mcp', 'work_grant_mcp')).toBeUndefined()
    expect(declaredMcpToolTitle('kirocrew-dashboard', 'constructor')).toBeUndefined()
  })
})
