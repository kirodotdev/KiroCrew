/**
 * The shared reader now shows a non-string scalar as the file writes it
 * (`1.0`, `~`, `True`), and the skill form's save path compares managed fields
 * with those display values, while the backend reads the text after the key's
 * colon (`backendReadsValue`). The form
 * stays safe because it never edits a managed field whose two readings differ
 * in the structured editor: the block is sent to the raw editor instead.
 * This pins that coupling, so a change to either side cannot let the form
 * rewrite `1.0` as `1`, or `~` as an empty string.
 */
import { describe, it, expect } from 'vitest'
import { canEditStructured } from '../components/SkillForm'

// The case's own `name:` line replaces the default, so a duplicate key never
// decides the outcome.
const skill = (line: string) => ['---', ...(line.startsWith('name:') ? [] : ['name: demo']), line, '---', 'Body', ''].join('\n')

describe('skill form and display-text scalars', () => {
  it.each([
    'description: 1.0',
    'description: 0x1F',
    'description: ~',
    'description: null',
    'always: True',
    'always: ~',
    'triggers: 1e3',
    'tags: [1.0, beta]',
    'name: 1.0',
    'name: ~',
    'description:\n  null',
    'triggers:\n  ~',
  ])('sends a skill whose managed field reads differently as text to the raw editor (%s)', (line) => {
    expect(canEditStructured(skill(line))).toBe(false)
  })

  it.each(['version: 1.0', 'owner: ~', 'build: 0x1F'])('keeps a skill whose only such value is unmanaged in the structured editor (%s)', (line) => {
    expect(canEditStructured(skill(line))).toBe(true)
  })
})
