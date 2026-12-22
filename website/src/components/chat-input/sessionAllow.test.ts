import { describe, it, expect } from 'vitest'
import { allowLabel, coversIrreversible, sessionAllowLabel } from './sessionAllow'

describe('sessionAllowLabel', () => {
  it.each([
    ['aws ec2', 'Allow for this session: all aws ec2 commands'],
    ['aws ec2\naws s3', 'Allow for this session: all aws ec2 commands and all aws s3 commands'],
    ['aws ec2\nlimit:its rule to ask', 'Allow for this session: all aws ec2 commands and its rule to ask'],
    ['1\nlimit:its rule to ask', 'Allow for this session: its rule to ask'],
    ['1', 'Allow for this session'],
  ])('names every scope of %j', (sent, label) => {
    expect(sessionAllowLabel(sent)).toBe(label)
    expect(allowLabel(sent)).toBe(label)
  })

  // Any other value covers this one call: no field, or one a stored row holds in another shape.
  it.each([undefined, null, '', 1, true, {}])('is empty for %s, and the button then says Allow once', (sent) => {
    expect(sessionAllowLabel(sent)).toBe('')
    expect(allowLabel(sent)).toBe('Allow once')
  })

  it.each([
    ['aws ec2', true], ['1\naws ec2', true], ['1\nlimit:its rule to ask', false], ['rule', false], ['', false], [undefined, false],
  ])('says whether %j covers commands that cannot be undone', (sent, risky) => {
    expect(coversIrreversible(sent)).toBe(risky)
  })

  it('shows the command as sent, never as a placeholder to fill', () => {
    expect(sessionAllowLabel('gcloud {{productName}}')).toBe('Allow for this session: all gcloud {{productName}} commands')
  })
})
