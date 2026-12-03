import { memo } from 'react'
import { useInRouterContext } from 'react-router-dom'

import { SettingsLink } from '../../components/SettingsLink'
import { i18nT } from '../../i18n/t'
import { useLanguageGeneration } from '../../i18n/useLanguageGeneration'
import type { ChatMessage } from '../../types'
import { AGENT_HARNESS_SETTINGS_TAB } from '../developer/kiroSignInLink'
import { backendGuardNoticeCopy } from './backendGuardNoticeMatch'
import NoticeCard from './NoticeCard'

/**
 * The notice, with a link to Settings > Agent Harness, where the harness is
 * chosen. A host with no router (an app's embedded chat) draws the row's own
 * text, which names that place in words.
 */
export default memo(function BackendGuardNotice({ message }: { message: ChatMessage }) {
  useLanguageGeneration()
  const routed = useInRouterContext()
  const copy = backendGuardNoticeCopy(message)
  if (!routed || copy === null) return <NoticeCard content={message.content} />
  return (
    <NoticeCard
      content={copy}
      action={
        <SettingsLink
          tab={AGENT_HARNESS_SETTINGS_TAB}
          data-testid="backend-guard-open-harness"
          className="whitespace-nowrap underline underline-offset-2 hover:text-text focus-visible:text-text"
        >
          {i18nT('pages.developer.kiroSignInCard.open_agent_harness')}
        </SettingsLink>
      }
    />
  )
})
