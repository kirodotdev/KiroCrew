import { i18nT } from '../../i18n/t'

/** Why a sign-in ended with nothing signed in, as one sentence: the Connections
 *  cards and the MCP server rows both say it. Undefined for a reason that names
 *  nothing the user can read. */
export function mintFailureText(
  name: string,
  { reason, endpoint, port, file }: { reason?: string; endpoint?: string; port?: number; file?: string },
): string | undefined {
  switch (reason) {
    case 'crew_oauth_callback_access_denied':
      return i18nT('pages.connectionsPage.declined')
    case 'mint_sign_in_rejected':
      return i18nT('pages.connectionsPage.not_accepted', { provider: name })
    case 'crew_oauth_callback_invalid_scope':
      return i18nT('pages.connectionsPage.mint_failure_callback_invalid_scope', { provider: name })
    case 'crew_oauth_callback_unauthorized_client':
      return i18nT('pages.connectionsPage.mint_failure_callback_unauthorized_client', { provider: name })
    // A refusal no organization policy causes reads as the one generic line.
    case 'crew_oauth_callback_invalid_request':
    case 'crew_oauth_callback_unsupported_response_type':
    case 'crew_oauth_callback_server_error':
    case 'crew_oauth_callback_temporarily_unavailable':
    case 'crew_oauth_callback_refused':
      return i18nT('pages.connectionsPage.mint_failure_callback_refused', { provider: name })
    case 'crew_oauth_callback_port_busy':
      return i18nT('pages.connectionsPage.mint_failure_callback_port_busy', { port })
    case 'crew_oauth_config_unreadable':
      return file ? i18nT('pages.connectionsPage.mint_failure_config_unreadable', { file }) : undefined
    case 'mint_timeouterror':
      return i18nT('pages.connectionsPage.mint_failure_timed_out')
    case 'mint_process_gone':
      return i18nT('pages.connectionsPage.mint_failure_process_gone')
    case 'mint_kiro_cli_signed_out':
      return i18nT('pages.connectionsPage.mint_failure_kiro_cli_missing')
    case 'mint_kiro_cli_missing':
      // Kiro Crew ships no kiro-cli, so the line names no install step.
      return i18nT('pages.connectionsPage.mint_failure_sign_in_unsupported', { provider: name })
    case 'expired':
    case 'crew_oauth_consent_expired':
      return i18nT('pages.connectionsPage.mint_failure_sign_in_timed_out')
    case 'mint_server_absent':
      return i18nT('pages.connectionsPage.mint_failure_server_absent')
    case 'mint_grant_unproven':
      return i18nT('pages.connectionsPage.mint_failure_grant_unproven')
    case 'mint_no_sign_in_request':
      return i18nT('pages.connectionsPage.mint_failure_no_sign_in_request', { provider: name })
    case 'mint_url_rejected':
      // Name WHICH endpoint was refused when the backend could reduce it to a
      // copy-ready host/path. Without one the line keeps its unnamed message
      // rather than show a remedy that cannot work.
      return endpoint
        ? i18nT('pages.connectionsPage.mint_failure_url_rejected_endpoint', { endpoint })
        : i18nT('pages.connectionsPage.mint_failure_url_rejected')
    default:
      return undefined
  }
}
