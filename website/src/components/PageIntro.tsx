import { useId } from 'react'
import { X } from 'lucide-react'
import { useMutation } from '@tanstack/react-query'
import { useAppDispatch, useAppStore } from '../store'
import { createChatForView, handOffUnstagedPrefill, reportCreateFailure, showCreatedChat } from '../lib/createdChatView'
import { isElectron } from '../lib/electron'
import { useCloseAction } from '../hooks/useCloseAction'
import { i18nT } from '../i18n/t'
import { useAskingNavigate, useGuardedLeave } from './NavigationLeaveGuard'
import { Btn, IconButton } from './ui'

/**
 * The page guide of Schedule: what a schedule is, and one to try. It stays until
 * the user closes it (`hooks/usePageIntro.ts`). Named apart from the guided tour,
 * whose code already calls one of its kinds a page guide (`guide/GuideLayer.tsx`).
 */
export default function PageIntro({ onClose, onTurnOff }: { onClose: () => void; onTurnOff: () => void }) {
  const titleId = useId()
  const dispatch = useAppDispatch()
  const store = useAppStore()
  const guardedLeave = useGuardedLeave()
  const navigate = useAskingNavigate()
  // A desktop window's close button may quit the app and its schedules, unless its setting was read and says otherwise.
  const { closeAction, closeActionSupported } = useCloseAction()
  const mayQuit = isElectron && !(closeActionSupported && closeAction === 'background')
  const setUpInChat = useMutation({
    networkMode: 'always',
    mutationFn: async () => {
      const prompt = i18nT('components.pageIntro.schedule_example_prompt')
      const view = await createChatForView(dispatch, store.getState, { defaultFolder: true, startModeDefault: true, prefill: prompt })
      if (showCreatedChat(view, navigate)) handOffUnstagedPrefill(dispatch, view.slot.key, prompt, view.prefillStaged)
    },
    onError: e => reportCreateFailure(dispatch, e),
  })
  return (
    // The scroller's gutter is not the page title's: this takes the title's left edge.
    <div className="-ml-3 sm:-ml-6 pl-rail-offset-4 md:pl-rail-offset-6 mb-4">
      <section aria-labelledby={titleId} data-testid="page-intro" className="max-w-[600px] rounded-lg border border-border bg-card p-4">
        <div className="flex items-start justify-between gap-3">
          <h2 id={titleId} className="m-0 text-sm font-semibold text-text">{i18nT('components.pageIntro.schedule_title')}</h2>
          <IconButton aria-label={i18nT('components.pageIntro.close')} className="shrink-0 -mt-1 -mr-1" onClick={onClose}><X size={14} aria-hidden="true" /></IconButton>
        </div>
        <p className="m-0 mt-1 text-[13px] leading-relaxed text-muted">
          {mayQuit ? i18nT('components.pageIntro.schedule_body_while_running') : i18nT('components.pageIntro.schedule_body')}
        </p>
        <div className="mt-3 flex flex-wrap items-center gap-x-3 gap-y-2">
          <Btn type="button" busy={setUpInChat.isPending} onClick={() => guardedLeave(() => setUpInChat.mutate(), '/chat')}>{i18nT('components.pageIntro.set_up_in_chat')}</Btn>
          <Btn type="button" className="border-transparent px-1 text-muted hover:border-transparent hover:bg-transparent hover:text-text" onClick={onTurnOff}>{i18nT('components.pageIntro.turn_off')}</Btn>
        </div>
      </section>
    </div>
  )
}
