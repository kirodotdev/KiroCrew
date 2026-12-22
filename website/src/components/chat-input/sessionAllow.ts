import { i18nT } from '../../i18n/t'
import { fmtList } from '../../i18n/format'
import { isRelayedPane } from '../../lib/basePath'
import type { ApprovalTarget } from '../../types'

// What an approval card's yes covers for the rest of the session, as the server says it
// (`session_approvals.card_value`): one scope a line. A line is a cloud CLI and service
// (`aws ec2`), a Bot limit after `limit:`, `rule` for the one deny rule the card names, or
// `1` for that rule's family or a yes with no cloud service.
const LIMIT = 'limit:'
const lines = (value: string) => value.split('\n').filter(line => line && line !== '1' && line !== 'rule')

/** The scopes a yes given here is kept for, else '': a relayed pane's yes covers one call. */
const kept = (value: unknown): string => (typeof value === 'string' && !isRelayedPane() ? value : '')

/** The request *target* as its allow button decides it: for the session when the button
 *  named what a yes covers (`sessionAllowLabel`). Without `scope` the server keeps nothing
 *  past the call. */
export function asNamed<T extends ApprovalTarget>(target: T, sessionAllow: unknown): T {
  return kept(sessionAllow) ? { ...target, scope: 'session' } : target
}

/** Whether the card holds a cloud command: only ones that cannot be undone are held, so
 *  every button that allows it stands beside `HighRiskLine`, a relayed pane's one-call
 *  button too. */
export function coversIrreversible(value: unknown): boolean {
  return typeof value === 'string' && lines(value).some(line => !line.startsWith(LIMIT))
}

/** A button's words for a yes that covers *first*, when given, and every scope of *value*. */
export function sessionLabel(value: string, first?: string): string {
  const scopes = lines(value).map(line => (line.startsWith(LIMIT) ? line.slice(LIMIT.length) : i18nT('components.chatInput.scope_commands', { command: line })))
  if (first) scopes.unshift(first)
  return scopes.length ? i18nT('components.chatInput.allow_session_for', { scopes: fmtList(scopes) }) : i18nT('components.chatInput.allow_session')
}

/** What a card's allow button says when a yes covers more than this call (`session_allow`), else ''. */
export function sessionAllowLabel(sessionAllow: unknown): string {
  const value = kept(sessionAllow)
  return value ? sessionLabel(value) : ''
}

/** The same button's words with its one-call default. */
export function allowLabel(sessionAllow: unknown): string {
  return sessionAllowLabel(sessionAllow) || i18nT('components.chatInput.allow_once')
}
