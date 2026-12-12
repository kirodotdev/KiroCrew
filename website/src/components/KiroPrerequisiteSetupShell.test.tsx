import { afterEach, describe, expect, it } from 'vitest'
import { act, screen } from '@testing-library/react'
import { renderWithProviders } from '../test/helpers'
import enManual from '../i18n/locales/en.manual.json'
import { noteNotSignedIn } from '../api/signInState'
import { SessionSignInRequired } from './KiroPrerequisiteSetupShell'

const gate = enManual.components.kiroPrerequisiteGate

describe('SessionSignInRequired', () => {
  afterEach(() => { noteNotSignedIn(false) })

  it('says the sign-in lapsed for a browser that held a session', () => {
    renderWithProviders(<SessionSignInRequired />)
    expect(screen.getByRole('heading', { name: gate.sign_in_again_to_continue })).toBeInTheDocument()
    expect(screen.getByTestId('kiro-gate-session-sign-in'))
      .toHaveTextContent(enManual.api.client.session_expired_sign_in_again)
  })

  it('says this browser is not signed in once the refresh finds no session', () => {
    renderWithProviders(<SessionSignInRequired />)
    // The client records the refresh answer, then raises the banner.
    act(() => {
      noteNotSignedIn(true)
      window.dispatchEvent(new CustomEvent('mc-auth-required'))
    })
    expect(screen.getByRole('heading', { name: gate.sign_in_to_continue })).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: gate.sign_in_again_to_continue })).toBeNull()
    const notice = screen.getByTestId('kiro-gate-session-sign-in')
    expect(notice).toHaveTextContent(enManual.api.client.browser_not_signed_in_sign_in)
    expect(notice.textContent).not.toMatch(/expired|no longer valid/i)
  })
})
