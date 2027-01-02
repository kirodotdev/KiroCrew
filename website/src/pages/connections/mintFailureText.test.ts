import { describe, expect, it } from 'vitest'
import { mintFailureText } from './mintFailureText'

describe('mintFailureText', () => {
  it.each([
    ['crew_oauth_callback_access_denied', 'The sign-in was declined.'],
    ['mint_sign_in_rejected', 'Acme did not accept the sign-in.'],
    ['crew_oauth_callback_invalid_scope', 'Acme refused the permissions this sign-in asked for.'],
    ['crew_oauth_callback_unauthorized_client', 'Acme does not allow this app to sign in.'],
    ['crew_oauth_callback_refused', 'Acme did not complete the sign-in. Try connecting again.'],
    ['crew_oauth_callback_server_error', 'Acme did not complete the sign-in. Try connecting again.'],
    ['mint_timeouterror', 'Authorization setup timed out before an approval address was ready. Try connecting again.'],
    ['mint_process_gone', 'The authorization process stopped before approval finished. Try connecting again.'],
    ['expired', 'Sign-in timed out. Connect again.'],
    ['crew_oauth_consent_expired', 'Sign-in timed out. Connect again.'],
    ['mint_server_absent', 'The MCP server entry disappeared before authorization could start. Try connecting again.'],
    ['mint_grant_unproven', 'The saved sign-in could not be confirmed. Try connecting again.'],
  ])('says why for %s', (reason, text) => {
    expect(mintFailureText('Acme', { reason })).toBe(text)
  })

  it('tells a kiro-cli that is not signed in from one that cannot sign in here', () => {
    expect(mintFailureText('Acme', { reason: 'mint_kiro_cli_signed_out' })).toContain('run kiro-cli login')
    const missing = mintFailureText('Acme', { reason: 'mint_kiro_cli_missing' })
    expect(missing).toContain('cannot sign in to Acme on this machine yet.')
    expect(missing).not.toContain('kiro-cli')
  })

  it('names the busy port and the refused address when it has them', () => {
    expect(mintFailureText('Acme', { reason: 'crew_oauth_callback_port_busy', port: 8765 })).toContain('8765')
    expect(mintFailureText('Acme', { reason: 'mint_url_rejected', endpoint: 'login.acme.test/authorize' }))
      .toContain('The approval address from login.acme.test/authorize')
    expect(mintFailureText('Acme', { reason: 'mint_url_rejected' })).toContain('The provider\'s approval address')
  })

  it('names the config file to repair, and never just says to try again', () => {
    expect(mintFailureText('Acme', { reason: 'crew_oauth_config_unreadable', file: '~/.kiro/settings/mcp.json' }))
      .toBe("~/.kiro/settings/mcp.json can't be read, and it may say which permissions to ask for. Repair it, then connect again.")
  })

  it('says that a server asked for no sign-in', () => {
    expect(mintFailureText('Acme', { reason: 'mint_no_sign_in_request' })).toContain('Acme did not ask for a sign-in')
  })

  it.each([undefined, 'something_new'])('has no sentence for %s', reason => {
    expect(mintFailureText('Acme', { reason })).toBeUndefined()
  })
})
