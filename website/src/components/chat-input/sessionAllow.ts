import { i18nT } from '../../i18n/t'

/** The scopes the server says a yes covers past the first: *value* holds one a line
 *  (`session_approvals.card_value`). */
const otherScopes = (value: string) => value.split('\n').slice(1).join(', ')

/** *allow*, a button's words for the first scope a yes covers, with every other one. */
export function withEveryScope(allow: string, value: string): string {
  const scopes = otherScopes(value)
  return scopes ? i18nT('components.chatInput.allow_session_also', { allow, scopes }) : allow
}

/** What an approval card's allow button says when a yes covers more than this call, else
 *  ''. *sessionAllow* is the server's word on it (`session_allow`): first the CLI and
 *  service covered for the rest of the session (`aws ec2`), or "1" for a kind with none,
 *  then any other scope. */
export function sessionAllowLabel(sessionAllow: unknown): string {
  if (typeof sessionAllow !== 'string' || !sessionAllow) return ''
  const command = sessionAllow.split('\n', 1)[0]
  if (command !== '1') return withEveryScope(i18nT('components.chatInput.allow_command_session', { command }), sessionAllow)
  const scopes = otherScopes(sessionAllow)
  return scopes ? i18nT('components.chatInput.allow_session_for', { scopes }) : i18nT('components.chatInput.allow_session')
}

/** The same button's words with its one-call default. */
export function allowLabel(sessionAllow: unknown): string {
  return sessionAllowLabel(sessionAllow) || i18nT('components.chatInput.allow_once')
}
