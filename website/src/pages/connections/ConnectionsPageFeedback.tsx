/** What the last action on one connection did, on that connection's card. */
import { Link } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { ExternalLink } from 'lucide-react'
import ErrorNotice from '../../components/ErrorNotice'
import { settingsPath } from '../../components/settingsPath'
import { MCP_SERVER_PARAM } from '../overview/useMcpRowHighlight'
import type { Feedback } from './connectionsPageCardState'
import { mcpServersHref } from './connectionsLinks'

/** The Settings entry of the preview that turns on Crew's own sign-in
 *  (its id in `settingsRegistry.gen.ts`). */
const CREW_SIGN_IN_SETTING_ID = 'developer.mcp-sign-in-by-kiro-crew'

const TONE: Record<Feedback['kind'], string> = {
  success: 'text-ok-text',
  warning: 'text-warn-text',
  error: 'text-danger-text',
}

export function ConnectionFeedback({ value, product, crewSignInOffered }: {
  value: Feedback
  /** Names the Google product the line is about, on the card they share. */
  product?: string
  /** Turning MCP sign-in by Kiro Crew on would serve this card. */
  crewSignInOffered: boolean
}) {
  const { t } = useTranslation()
  // The line that names that switch, with its link, instead of the plain one.
  const crewSignInText = crewSignInOffered ? value.crewSignIn?.text : undefined
  const text = crewSignInText ?? value.text
  const link = 'inline-flex items-center gap-1 text-accent hover:underline'
  return (
    <div
      data-slot="connection-feedback"
      // An `error` renders through `ErrorNotice`, which brings its OWN
      // role="alert"; a second one here would announce twice.
      role={value.kind === 'error' ? undefined : value.kind === 'success' ? 'status' : 'alert'}
      className={`text-[12.5px] leading-snug ${TONE[value.kind]}`}
    >
      {product && <span className="font-medium" data-i18n-opaque="">{product} </span>}
      {/* No hand-off: a waiting card can hold a pasted address, and after a failed
          delivery that address is still in its field to retry with. The hand-off
          opens the chat and unmounts this page, which would drop it. */}
      {value.kind === 'error' ? <ErrorNotice variant="inline" message={text} report={value.report} /> : text}
      {value.detail && <span className="mt-1 block">{value.detail}</span>}
      {(value.revoke || value.help || value.server || crewSignInText) && (
        <span className="mt-1 flex flex-wrap gap-x-4 gap-y-1">
          {value.revoke && (
            <a href={value.revoke.href} target="_blank" rel="noopener noreferrer" className={link}>
              {t('pages.connectionsPage.revoke_at_provider', { provider: value.revoke.provider })} <ExternalLink className="lucide-inline" aria-hidden="true" />
            </a>
          )}
          {value.help && (
            <a href={value.help.href} target="_blank" rel="noopener noreferrer" className={link}>
              {t('pages.connectionsPage.documentation')} <ExternalLink className="lucide-inline" aria-hidden="true" />
            </a>
          )}
          {value.server && (
            <Link to={mcpServersHref(new URLSearchParams({ [MCP_SERVER_PARAM]: value.server }))} className={link}>
              {t('pages.connectionsPage.open_in_mcp_servers')}
            </Link>
          )}
          {crewSignInText && (
            <Link to={settingsPath({ tab: 'developer', sub: 'feature-previews', highlight: CREW_SIGN_IN_SETTING_ID })} className={link}>
              {t('pages.connectionsPage.open_crew_sign_in_setting')}
            </Link>
          )}
        </span>
      )}
    </div>
  )
}
