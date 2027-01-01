import { i18nT } from '../i18n/t'

/** The plain sentence for a start-URL rule (login_target.normalize_start_url's
 *  `reason`), in the user's language, or '' for a reason with none. Each known
 *  rule has its own sentence, except `not_a_url` and `hostname`, which read the
 *  same to a user. Shared by the sign-in form and the Remote Crew launch form. */
export function ssoStartUrlRefusalText(reason: string | null): string {
  switch (reason) {
    case 'characters':
      return i18nT('components.kasLogin.sso_start_url_characters')
    case 'not_a_url':
      return i18nT('components.kasLogin.sso_start_url_not_a_url')
    case 'not_https':
      return i18nT('components.kasLogin.sso_start_url_not_https')
    case 'credentials':
      return i18nT('components.kasLogin.sso_start_url_credentials')
    case 'port':
      return i18nT('components.kasLogin.sso_start_url_port')
    case 'hostname':
      return i18nT('components.kasLogin.sso_start_url_hostname')
    case 'aws_rejected':
      return i18nT('components.kasLogin.sso_start_url_aws_rejected')
    case 'region_not_served':
      return i18nT('components.kasLogin.sso_start_url_region_not_served')
    default:
      return ''
  }
}
