/**
 * A Bedrock ARN names its model after the resource type, so `claudeFamily`
 * must read the id inside `foundation-model/` and `inference-profile/` on the
 * aws, aws-us-gov and aws-cn partitions (PR #24463 round 4, item 3). An
 * `application-inference-profile/<opaque id>` names no model and stays unknown.
 */
import { describe, it, expect } from 'vitest'
import rows from '../../../test/fixtures/claude_family_rows.json'
import { claudeFamily } from '../providers/modelRegistry'

describe('the shared family table (test/fixtures/claude_family_rows.json)', () => {
  for (const row of (rows as unknown as { rows: { id: string; family: string }[] }).rows) {
    it(`names ${row.family || 'no family'} for ${row.id}`, () => {
      expect(claudeFamily(row.id)).toBe(row.family || null)
    })
  }
})

describe('claudeFamily reads the model id inside a Bedrock ARN', () => {
  it('names the family a foundation-model ARN serves, on every partition', () => {
    expect(claudeFamily('arn:aws:bedrock:us-east-1::foundation-model/anthropic.claude-sonnet-4-6')).toBe('sonnet')
    expect(claudeFamily('arn:aws-us-gov:bedrock:us-gov-west-1::foundation-model/anthropic.claude-3-5-sonnet-20241022-v2:0')).toBe('sonnet')
    expect(claudeFamily('arn:aws-cn:bedrock:cn-north-1:123456789012:inference-profile/anthropic.claude-haiku-4-5')).toBe('haiku')
  })

  it('names the family an inference-profile ARN serves', () => {
    expect(claudeFamily('arn:aws:bedrock:us-east-1:123456789012:inference-profile/us.anthropic.claude-sonnet-4-6')).toBe('sonnet')
  })

  it('stays unknown for an application-inference-profile ARN', () => {
    expect(claudeFamily('arn:aws:bedrock:eu-central-1:123456789012:application-inference-profile/abc123def456')).toBeNull()
  })
})
