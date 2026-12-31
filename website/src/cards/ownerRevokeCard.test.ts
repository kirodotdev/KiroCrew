/**
 * The card that stops a standing grant says so in its header, and its no keeps the grant
 * in words, so neither button reads as a double negative.
 */
import { describe, expect, it } from 'vitest'
import { specFor } from './cardRegistry'

describe('owner.revoke card', () => {
  it('has its own header and a decline that says it keeps allowing', () => {
    const spec = specFor('owner.revoke')!
    expect(spec.label()).toBe('Stop allowing without asking')
    expect(spec.primary(undefined as never)).toBe('Stop')
    expect(spec.decline?.()).toBe('Keep allowing')
  })

  it('asks in the grant card header, and says no as the owner action card does', () => {
    const grant = specFor('owner.grant')!
    expect(grant.label()).toBe('Allow without asking?')
    expect(grant.decline?.()).toBe(specFor('owner.action')!.decline?.())
  })
})
