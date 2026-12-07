/**
 * A switch's state note (`hintNote`) joins its tip (`hint`) the way the language
 * joins sentences: a space in English, nothing after a `。` in Japanese.
 */
import { afterEach, describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'
import { i18next } from '../i18n/all'
import { SettingsToggle } from './settings'

afterEach(async () => {
  await i18next.changeLanguage('en')
})

// The info button is the row's only button; the switch has the role `switch`.
const tipText = () => screen.getByRole('button').getAttribute('title')

describe('SettingsToggle hintNote', () => {
  it('adds the note after the hint with one space in English', () => {
    render(<SettingsToggle label="Tray" hint="Shows the icon." hintNote="Held on." checked={false} onChange={() => {}} />)
    expect(tipText()).toBe('Shows the icon. Held on.')
  })

  it('adds the note after the hint with no space in Japanese', async () => {
    await i18next.changeLanguage('ja')
    render(<SettingsToggle label="トレイ" hint="アイコンを表示します。" hintNote="オンのままです。" checked={false} onChange={() => {}} />)
    expect(tipText()).toBe('アイコンを表示します。オンのままです。')
  })
})
