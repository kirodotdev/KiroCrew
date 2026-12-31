import { describe, expect, it } from 'vitest'

import { changedModelFields, INHERIT_MODEL } from './useCrewEditor'

/* The editor's save sends a Bot's model and effort only when the person changed
   them: the server clears the Bot chat's own /model pick for each one it gets
   with a new value (#47523). */
describe('changedModelFields', () => {
  const agent = { model: 'claude-opus-5', reasoning_effort: 'medium' }

  it('sends neither when both are untouched', () => {
    expect(changedModelFields('claude-opus-5', 'medium', agent)).toEqual({})
  })

  it('sends only the model when the model changed', () => {
    expect(changedModelFields('claude-sonnet-5', 'medium', agent)).toEqual({ model: 'claude-sonnet-5' })
  })

  it('sends only the effort when the effort changed', () => {
    expect(changedModelFields('claude-opus-5', 'high', agent)).toEqual({ reasoning_effort: 'high' })
  })

  it('reads an unset model as Inherited and an unset effort as empty', () => {
    expect(changedModelFields(INHERIT_MODEL, '', {})).toEqual({})
    expect(changedModelFields(INHERIT_MODEL, '', agent)).toEqual({ model: INHERIT_MODEL, reasoning_effort: '' })
  })
})
