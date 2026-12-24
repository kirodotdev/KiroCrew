import { describe, expect, it } from 'vitest'
import { expandKnowledgeBlock, type KnowledgeResult } from './useKnowledgeFetch'

const hit = (over: Partial<KnowledgeResult>): KnowledgeResult => ({
  id: 'k1',
  title: 'Guide',
  source: 'Docs',
  match_type: 'keyword',
  tokens: 3,
  summary: '',
  content: 'owner text',
  ...over,
})

describe('expandKnowledgeBlock', () => {
  it('sends an agent-written hit as its fenced prompt entry, with no heading outside it', () => {
    const fenced = '<<<UNTRUSTED_AGENT_WRITTEN_DOCUMENT\n## Deploy notes\nbody\n>>>END_UNTRUSTED_AGENT_WRITTEN_DOCUMENT'
    const text = expandKnowledgeBlock({
      items: [hit({ title: 'Deploy notes', source: 'Auto-added', content: 'body', prompt: fenced })],
      totalTokens: 3,
    })
    expect(text).toContain(`${fenced}\n`)
    expect(text).not.toContain('## Deploy notes (Auto-added)')
  })

  it('keeps the heading for an owner hit', () => {
    const text = expandKnowledgeBlock({ items: [hit({})], totalTokens: 3 })
    expect(text).toContain('## Guide (Docs)\nowner text\n')
  })
})
