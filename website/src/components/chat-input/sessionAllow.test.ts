import { describe, it, expect } from 'vitest'
import { allowLabel, sessionAllowLabel } from './sessionAllow'

describe('sessionAllowLabel', () => {
  it.each([
    ['aws ec2', 'Allow aws ec2 for this session'],
    ['aws ec2, aws s3', 'Allow aws ec2, aws s3 for this session'],
    ['1', 'Allow for this session'],
  ])('names what %s covers', (sent, label) => {
    expect(sessionAllowLabel(sent)).toBe(label)
    expect(allowLabel(sent)).toBe(label)
  })

  // Any other value covers this one call: no field, or one a stored row holds in another shape.
  it.each([undefined, null, '', 1, true, {}])('is empty for %s, and the button then says Allow once', (sent) => {
    expect(sessionAllowLabel(sent)).toBe('')
    expect(allowLabel(sent)).toBe('Allow once')
  })

  it('shows the command as sent, never as a placeholder to fill', () => {
    expect(sessionAllowLabel('gcloud {{productName}}')).toBe('Allow gcloud {{productName}} for this session')
  })
})
