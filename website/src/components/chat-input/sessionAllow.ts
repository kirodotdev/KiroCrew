import { i18nT } from '../../i18n/t'

/** *allow*, a button's words for the first scope a yes covers, with every other scope the
 *  server says it covers: *value* holds one scope a line (`session_approvals.card_value`). */
export function withEveryScope(allow: string, value: string): string {
  const scopes = value.split('\n').slice(1).join(', ')
  return scopes ? i18nT('components.chatInput.allow_session_also', { allow, scopes }) : allow
}

/** What an approval card's allow button says when a yes covers more than this call, else
 *  ''. *sessionAllow* is the server's word on it (`session_allow`): first the CLI and
 *  service covered for the rest of the session (`aws ec2`), or "1" for a kind with no
 *  short name, then any other scope (`withEveryScope`). */
export function sessionAllowLabel(sessionAllow: unknown): string {
  if (typeof sessionAllow !== 'string' || !sessionAllow) return ''
  const command = sessionAllow.split('\n', 1)[0]
  const allow = command === '1' ? i18nT('components.chatInput.allow_session') : i18nT('components.chatInput.allow_command_session', { command })
  return withEveryScope(allow, sessionAllow)
}

/** The same button's words with its one-call default. */
export function allowLabel(sessionAllow: unknown): string {
  return sessionAllowLabel(sessionAllow) || i18nT('components.chatInput.allow_once')
}
