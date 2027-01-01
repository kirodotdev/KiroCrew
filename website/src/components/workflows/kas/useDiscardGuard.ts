import { useEffect } from 'react'

import { useConfirm } from '../../../components/ConfirmDialog'
import { useSidePanelLeaveGuard } from '../../../components/SidePanelLayout'
import { i18nT } from '../../../i18n/t'

/** Whether what holds typed text may go now. `false` means it asks the person,
 *  and it runs `proceed` itself once they agree to lose the text. */
export type AskDiscard = (proceed?: () => void) => boolean

/**
 * Ask before typed text nothing has taken yet is lost: on a leave of the page,
 * the tab or the side it is on, and on a reload. `ask` is the same question for
 * a surface that puts something else in this one's place. Draw `confirmDialog`.
 *
 * A leave with a `proceed` takes the text away itself. Until it does the text
 * stays: another form on the page may ask its own question next, and a Cancel
 * there keeps both.
 */
export function useDiscardGuard(unsaved: boolean, discard: () => void) {
  const { confirm, confirmDialog } = useConfirm()
  const ask: AskDiscard = proceed => {
    if (!unsaved) return true
    void confirm({
      title: i18nT('pages.artifactDetailPage.discard_unsaved_changes'),
      confirmLabel: i18nT('pages.artifactDetailPage.discard_changes_button'),
    }).then(yes => {
      if (!yes) return
      if (proceed) proceed()
      else discard()
    })
    return false
  }
  // One registration for the Customize tabs and, in the Task Runner, the app shell.
  useSidePanelLeaveGuard(ask, unsaved, true)
  // A reload or a tab close never passes the guard above.
  useEffect(() => {
    if (!unsaved) return
    const warn = (e: BeforeUnloadEvent) => { e.preventDefault(); e.returnValue = '' }
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [unsaved])
  return { ask, confirmDialog }
}
