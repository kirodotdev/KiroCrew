/**
 * workerKitErrors — every code the worker-kit routes refuse with reads as a
 * sentence, never as the code; anything else keeps the transport's message.
 */
import { describe, it, expect } from 'vitest'
import { ApiError } from '../../api/apiError'
import { i18nT } from '../../i18n/t'
import { refusedWriteFallback, specFieldErrorText, workerKitErrorText } from './workerKitErrors'

const refusal = (code: string) => new ApiError(409, code, JSON.stringify({ error: code, code }))

describe('workerKitErrorText', () => {
  it.each([
    ['stale_revision', 'crewWorkerKit.error_stale_revision'],
    ['revision_required', 'crewWorkerKit.error_revision_required'],
    ['template_required', 'crewWorkerKit.error_template_required'],
    ['template_unreadable', 'crewWorkerKit.error_template_unreadable'],
    ['template_restrictions_uncarried', 'crewWorkerKit.error_template_restrictions_uncarried'],
    ['invalid_spec', 'crewWorkerKit.error_invalid_spec'],
    ['not_a_mate_file', 'crewWorkerKit.error_not_a_mate_file'],
    ['invalid_json', 'crewWorkerKit.error_invalid_request'],
    ['invalid_request', 'crewWorkerKit.error_invalid_request'],
  ])('reads %s as its sentence', (code, key) => {
    const text = workerKitErrorText(refusal(code))
    expect(text).toBe(i18nT(key))
    expect(text).not.toContain(code)
  })

  const named = (code: string, detail: string) =>
    new ApiError(409, code, JSON.stringify({ error: code, code, detail }))

  it.each([
    ['template_restrictions_uncarried', 'toolsSettings.execute_bash', 'crewWorkerKit.error_template_restrictions_uncarried_named', 'fields'],
    ['template_policy_backend_unsupported', 'hooks, permissions', 'crewWorkerKit.error_template_policy_backend', 'fields'],
    ['template_unreadable', 'mcpServers.jira.env', 'crewWorkerKit.error_template_unreadable_field', 'field'],
    ['invalid_spec', 'mcpServers.tickets.autoApprove', 'crewWorkerKit.error_invalid_spec_field', 'field'],
    ['spec_too_large', 'mcpServers.tickets', 'crewWorkerKit.error_spec_too_large', 'field'],
  ])('names the field a %s refusal is about', (code, detail, key, slot) => {
    const text = workerKitErrorText(named(code, detail))
    expect(text).toBe(i18nT(key, { [slot]: detail }))
    expect(text).toContain(detail)
  })

  it.each([
    ['invalid_spec', 'crewWorkerKit.error_invalid_spec_field_file'],
    ['spec_too_large', 'crewWorkerKit.error_spec_too_large_file'],
  ])('says where the bot file is when a %s refusal names it', (code, key) => {
    const file = '~/.kiro/mates/agents/desk.json'
    const field = 'mcpServers.tickets.autoApprove'
    const text = workerKitErrorText(new ApiError(409, code, JSON.stringify({ error: code, code, detail: field, file })))
    expect(text).toBe(i18nT(key, { field, file }))
    expect(text).toContain(file)
    expect(specFieldErrorText(new ApiError(409, code, JSON.stringify({ error: code, code, detail: field, file })))).toBe(text)
  })

  it.each(['write', 'fsWrite', 'fs_write'])(
    'says a %s fallbackAction lets writes skip approval, and offers to add without it',
    tool => {
      const detail = `toolsSettings.${tool}.fallbackAction`
      const text = workerKitErrorText(named('template_restrictions_uncarried', detail))
      expect(text).toBe(i18nT('crewWorkerKit.error_template_write_fallback_not_deny'))
      expect(text).toBe('This agent lets writes outside its allowed folders skip approval. A bot can\'t keep that.')
      expect(text).not.toContain(detail)
      expect(refusedWriteFallback(named('template_restrictions_uncarried', detail))).toBe(detail)
    },
  )

  it('keeps the general refusal when fallbackAction is on another tool or beside another field', () => {
    for (const detail of [
      'toolsSettings.execute_bash.fallbackAction',
      'toolsSettings.write.fallbackAction, toolsSettings.web_fetch.trusted',
    ]) {
      expect(workerKitErrorText(named('template_restrictions_uncarried', detail)))
        .toBe(i18nT('crewWorkerKit.error_template_restrictions_uncarried_named', { fields: detail }))
      expect(refusedWriteFallback(named('template_restrictions_uncarried', detail))).toBe('')
    }
  })

  it('points at the preview on screen, not at a button', () => {
    expect(workerKitErrorText(refusal('stale_revision'))).toContain('The changes below are up to date')
    expect(workerKitErrorText(refusal('revision_required'))).toBe('Check the changes below first, then add them.')
  })

  it('keeps the message of a failure that names no known code', () => {
    expect(workerKitErrorText(new ApiError(403, 'Only the owner can do this.', '{"error":"Only the owner can do this."}')))
      .toBe('Only the owner can do this.')
    // An inherited property name is not a code.
    expect(workerKitErrorText(refusal('toString'))).toBe('toString')
    expect(workerKitErrorText(new Error('network down'))).toBe('network down')
    expect(workerKitErrorText('plain')).toBe('plain')
  })

  it('has nothing to say without an error', () => {
    expect(workerKitErrorText(null)).toBeNull()
    expect(workerKitErrorText(undefined)).toBeNull()
  })

  it('says a read past either deadline ran out of time, and an unreadable one only failed', () => {
    const timedOut = new ApiError(503, 'capabilities_unavailable', JSON.stringify({
      error: 'capabilities_unavailable', code: 'capabilities_unavailable', detail: '', reason: 'timed_out',
    }))
    const deadline = Object.assign(new Error('deadline exceeded'), { name: 'TimeoutError' })
    expect(workerKitErrorText(timedOut)).toBe(i18nT('crewEditorNext.load_error_timed_out'))
    expect(workerKitErrorText(deadline)).toBe(i18nT('crewEditorNext.load_error_timed_out'))
    expect(workerKitErrorText(new ApiError(503, 'capabilities_unavailable', JSON.stringify({
      error: 'capabilities_unavailable', code: 'capabilities_unavailable', detail: '',
    })))).toBe(i18nT('crewEditorNext.load_error'))
  })
})

describe('specFieldErrorText', () => {
  const withDetail = (code: string, detail: string) =>
    new ApiError(409, code, JSON.stringify({ error: code, code, detail }))

  it('names the field for the two refusals about the file', () => {
    expect(specFieldErrorText(withDetail('invalid_spec', 'mcpServers.tickets.autoApprove')))
      .toBe(i18nT('crewWorkerKit.error_invalid_spec_field', { field: 'mcpServers.tickets.autoApprove' }))
    expect(specFieldErrorText(withDetail('spec_too_large', 'mcpServers.big')))
      .toBe(i18nT('crewWorkerKit.error_spec_too_large', { field: 'mcpServers.big' }))
  })

  it('leaves every other failure to the pane', () => {
    expect(specFieldErrorText(refusal('invalid_spec'))).toBeNull()
    expect(specFieldErrorText(refusal('stale_revision'))).toBeNull()
    expect(specFieldErrorText(new Error('network down'))).toBeNull()
    expect(specFieldErrorText(null)).toBeNull()
  })
})
