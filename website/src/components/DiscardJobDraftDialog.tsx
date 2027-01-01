import { useRef } from 'react'
import {
  Dialog, DialogContent, DialogHeader, DialogBody, DialogFooter, DialogTitle, DialogDescription,
} from './ui/dialog'
import { Btn } from './ui'
import { i18nT } from '../i18n/t'

/** Asks before the job dialog drops what was typed in it. */
export default function DiscardJobDraftDialog({ open, isEdit, onKeep, onDiscard }: { open: boolean; isEdit: boolean; onKeep: () => void; onDiscard: () => void }) {
  // Radix hands focus back to a trigger, and this question has none.
  const from = useRef<Element | null>(null)
  return (
    <Dialog open={open} onOpenChange={next => { if (!next) onKeep() }}>
      <DialogContent
        maxWidth={440}
        className="z-[110]"
        overlayClassName="z-[109]"
        aria-describedby="discard-job-draft-body"
        onOpenAutoFocus={() => { from.current = document.activeElement }}
        onCloseAutoFocus={e => { e.preventDefault(); if (from.current instanceof HTMLElement) from.current.focus() }}
      >
        <DialogHeader>
          <DialogTitle className="whitespace-normal">{isEdit ? i18nT('components.markdownPanel.discard_unsaved_changes') : i18nT('pages.kiroCrewAgentsPage.discard_new_schedule')}</DialogTitle>
        </DialogHeader>
        <DialogBody><DialogDescription id="discard-job-draft-body">{isEdit ? i18nT('pages.kiroCrewAgentsPage.discard_schedule_changes_body') : i18nT('pages.kiroCrewAgentsPage.discard_new_schedule_body')}</DialogDescription></DialogBody>
        <DialogFooter className="flex-wrap">
          <Btn onClick={onKeep}>{i18nT('pages.kiroCrewAgentsPage.keep_editing')}</Btn>
          <Btn danger onClick={onDiscard}>{isEdit ? i18nT('components.markdownPanel.discard_changes_button') : i18nT('pages.kiroCrewAgentsPage.discard_schedule_confirm')}</Btn>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
