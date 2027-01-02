import { i18nT } from '../../../i18n/t'

/** The sentence for a chat with *count* workflows parked on a person: it names
 *  the workflow, or the count when there is more than one. The sidebar row's
 *  line (`KasRowNeedsYou`) and a titles-only row's mark both say it. */
export function kasNeedsYouLabel(count: number, name: string): string {
  return count > 1
    ? i18nT('pages.chatSidebar.workflows_need_you', { count })
    : i18nT('pages.chatSidebar.workflow_needs_you', { name })
}
