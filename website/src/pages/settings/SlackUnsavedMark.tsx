import { Check } from 'lucide-react'
import { i18nT } from '../../i18n/t'

/** "Not saved yet", drawn at a Slack settings control whose change waits for the
 *  page's Save button, and beside that button. Its own module: the page and the
 *  code-channel defaults card (a separate chunk) both draw it. */
export function SlackUnsavedMark() {
  return (
    <p className="m-0 text-[12px] font-medium text-warn" data-testid="slack-unsaved">
      {i18nT('pages.settings.slackPanel.slackCode.status_pending')}
    </p>
  )
}

/** "Saved.", drawn beside the label of the on/off switch whose flip was just
 *  stored. At the switch, not in the save bar: the bar's status is about the
 *  fields that wait for its Save button. */
export function SlackSwitchSaved() {
  return (
    <span className="inline-flex items-center gap-1 text-[12px] text-ok" data-testid="slack-switch-saved" role="status">
      <Check size={12} className="flex-none" /> {i18nT('pages.settings.slackPanel.saved')}
    </span>
  )
}
