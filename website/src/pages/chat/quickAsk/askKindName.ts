import { i18nT } from '../../../i18n/t'

/** What an ask asked for, in our own words ("Sign-in"); undefined for a kind this page does not know. */
export function askKindName(kind: string): string | undefined {
  const names: Record<string, string> = {
    credentials: i18nT('pages.chat.quickAsk.replay_kind_credentials'),
    text: i18nT('pages.chat.quickAsk.replay_kind_text'),
    otp: i18nT('pages.chat.quickAsk.replay_kind_otp'),
    human_check: i18nT('pages.chat.quickAsk.replay_kind_human_check'),
    confirm: i18nT('pages.chat.quickAsk.replay_kind_confirm'),
  }
  return names[kind]
}
