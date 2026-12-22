import { i18nT } from '../../i18n/t'

/** What an approval card's allow button says when a yes covers more than this call, else
 *  ''. *sessionAllow* is the server's word on it (`session_allow`): the CLI and service
 *  covered for the rest of the session (`aws ec2`), or "1" for a kind with no short name. */
export function sessionAllowLabel(sessionAllow: unknown): string {
  if (typeof sessionAllow !== 'string' || !sessionAllow) return ''
  if (sessionAllow === '1') return i18nT('components.chatInput.allow_session')
  return i18nT('components.chatInput.allow_command_session', { command: sessionAllow })
}

/** The same button's words with its one-call default. */
export function allowLabel(sessionAllow: unknown): string {
  return sessionAllowLabel(sessionAllow) || i18nT('components.chatInput.allow_once')
}
