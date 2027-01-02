/**
 * The voice settings say in one line where the audio goes with the selected provider.
 *
 * The line names what leaves the machine and, for Transcribe, links the control
 * that governs the copy AWS may keep. The detail is in the user guide. `off`
 * gets nothing.
 */
import { describe, it, expect, beforeAll, afterEach } from 'vitest'
import { render, screen, cleanup } from '@testing-library/react'
import { initI18n } from '../i18n'
import { i18nT } from '../i18n/t'
import { AI_OPT_OUT_POLICY_URL, sttRetentionNote } from '../pages/settings/SttRetentionNote'

beforeAll(async () => {
  await initI18n()
})

afterEach(cleanup)

describe('sttRetentionNote', () => {
  it.each(['local', 'apple'])('says that %s audio goes to the Crew’s computer alone, which a phone sends it to', provider => {
    render(<>{sttRetentionNote(provider)}</>)
    expect(screen.getByTestId('stt-retention-note').textContent).toBe('Audio goes only to the Crew’s computer and is not kept there.')
    expect(screen.queryByRole('link')).toBeNull()
  })

  it('says that Transcribe audio goes to AWS, which may keep a copy, and links the opt-out', () => {
    render(<>{sttRetentionNote('transcribe')}</>)
    expect(screen.getByTestId('stt-retention-note').textContent).toContain('Audio goes to AWS, which may keep a copy.')
    const link = screen.getByRole('link', { name: i18nT('pages.settings.sttSettings.retention_transcribe_opt_out') })
    expect(link.getAttribute('href')).toBe(AI_OPT_OUT_POLICY_URL)
    expect(link.getAttribute('rel')).toBe('noopener noreferrer')
  })

  it('says that Codex audio goes to OpenAI, and that the plan there sets usage and limits', () => {
    render(<>{sttRetentionNote('codex')}</>)
    expect(screen.getByTestId('stt-retention-note').textContent).toBe('Audio goes to OpenAI under your account’s rules. Usage and limits depend on your OpenAI plan.')
    expect(screen.queryByRole('link')).toBeNull()
  })

  it.each(['off', 'unknown'])('says nothing for %s', provider => {
    expect(sttRetentionNote(provider)).toBeUndefined()
  })
})
