import { Link } from 'react-router-dom'

import { i18nT } from '../i18n/t'
import { settingsPath } from './settingsPath'

/** The link to the MCP sign-in by Kiro Crew switch under Settings → Developer →
 *  Feature previews, highlighted on arrival. */
export function CrewSignInSettingLink({ className = 'underline hover:text-accent transition-colors' }: { className?: string }) {
  return (
    <Link
      to={settingsPath({ tab: 'developer', sub: 'feature-previews', highlight: 'developer.mcp-sign-in-by-kiro-crew' })}
      className={className}
    >
      {i18nT('pages.connectionsPage.open_crew_sign_in_setting')}
    </Link>
  )
}
