/**
 * Settings → Voice → Model for the OpenAI-compatible provider: what a blur saves.
 *
 * A changed id is saved trimmed, an unchanged one saves nothing, and a cleared field
 * saves "" so the stored model is removed rather than silently restored.
 */
import { describe, it, expect, vi, beforeAll, afterEach } from 'vitest'
import { render, screen, fireEvent, cleanup } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { initI18n } from '../i18n'
import SttOpenAiCompatibleSettings from '../pages/settings/SttOpenAiCompatibleSettings'

beforeAll(async () => {
  await initI18n('en')
})

afterEach(cleanup)

function mount(model: string) {
  const onSave = vi.fn()
  render(
    <MemoryRouter>
      <SttOpenAiCompatibleSettings model={model} onSave={onSave} />
    </MemoryRouter>,
  )
  return { onSave, field: screen.getByRole('textbox') as HTMLInputElement }
}

function edit(value: string, model = 'whisper-1') {
  const { onSave, field } = mount(model)
  fireEvent.change(field, { target: { value } })
  fireEvent.blur(field)
  return { onSave, field }
}

describe('SttOpenAiCompatibleSettings', () => {
  it('saves a changed model id trimmed', () => {
    expect(edit('  gpt-4o-transcribe ').onSave).toHaveBeenCalledWith('gpt-4o-transcribe')
  })

  it('saves nothing when the id is unchanged', () => {
    expect(edit('whisper-1 ').onSave).not.toHaveBeenCalled()
  })

  it('clears the stored model when the field is emptied', () => {
    const { onSave, field } = edit('   ')
    expect(onSave).toHaveBeenCalledWith('')
    expect(field.value).toBe('')
  })

  it('saves nothing when an empty field stays empty', () => {
    expect(edit('', '').onSave).not.toHaveBeenCalled()
  })

  it('shows an unset model as a blank field, with no model id as placeholder', () => {
    const { field } = mount('')
    expect(field.value).toBe('')
    expect(field.getAttribute('placeholder') ?? '').toBe('')
  })

  it('links the two vault entries to Settings › Secrets', () => {
    mount('')
    const note = screen.getByTestId('stt-openai-secrets-note')
    expect(note.textContent).toContain('OPENAI_STT_BASE_URL')
    expect(note.textContent).toContain('OPENAI_STT_API_KEY')
    expect(screen.getByRole('link', { name: 'Store both in Settings › Secrets' }).getAttribute('href'))
      .toBe('/settings/secrets')
  })
})
