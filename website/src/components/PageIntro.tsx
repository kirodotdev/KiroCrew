import { useEffect, useId, useRef } from 'react'
import { X } from 'lucide-react'
import { useIsMutating, useMutation } from '@tanstack/react-query'
import { useAppDispatch, useAppStore } from '../store'
import { setAgentSwitchNotice } from '../store/chatSlice'
import { createChatForView, handOffUnstagedPrefill, reportCreateFailure, showCreatedChat } from '../lib/createdChatView'
import { isElectron } from '../lib/electron'
import { useCloseAction } from '../hooks/useCloseAction'
import { useConnected, useGatewayConnecting } from '../hooks/useConnected'
import type { PageIntroPage } from '../hooks/usePageIntro'
import type { AgentSwitchNotice } from '../utils/agentSwitchFeedback'
import { i18nT } from '../i18n/t'
import { offlineProps } from '../utils/offline'
import { useAskingNavigate, useGuardedLeave } from './NavigationLeaveGuard'
import { Btn, IconButton } from './ui'

/**
 * A page guide: what the page's thing is, and one to try. It stays until
 * the user closes it (`hooks/usePageIntro.ts`). Named apart from the guided tour,
 * whose code already calls one of its kinds a page guide (`guide/GuideLayer.tsx`).
 * `className` gives it the page title's left edge, which a scroller's gutter is not. While `stay` answers true as
 * the new chat is ready, the user is kept on the page. `undefined` is as without it: the chat opens only when the
 * user is still on the page. It is asked once a press, and an answer that takes a while is waited for.
 * `visit` names the page's visit, for a page that takes the guide away while its list loads: the button stays busy.
 */
export default function PageIntro({ page, className, visit, stay, onClose, onTurnOff }: {
  page: PageIntroPage
  className: string
  visit?: string
  stay?: () => boolean | undefined | Promise<boolean | undefined>
  onClose: () => void
  onTurnOff: () => void
}) {
  const titleId = useId()
  const dispatch = useAppDispatch()
  const store = useAppStore()
  const guardedLeave = useGuardedLeave()
  const navigate = useAskingNavigate()
  // A desktop window's close button may quit the app and its schedules, unless its setting was read and says otherwise.
  const { closeAction, closeActionSupported } = useCloseAction()
  const mayQuit = isElectron && !(closeActionSupported && closeAction === 'background')
  const [title, body, chatLabel, prompt] = {
    schedule: [i18nT('components.pageIntro.schedule_title'), mayQuit ? i18nT('components.pageIntro.schedule_body_while_running') : i18nT('components.pageIntro.schedule_body'), i18nT('components.pageIntro.set_up_in_chat'), i18nT('components.pageIntro.schedule_example_prompt')],
    artifacts: [i18nT('components.pageIntro.artifacts_title'), i18nT('components.pageIntro.artifacts_body'), i18nT('components.pageIntro.make_in_chat'), i18nT('components.pageIntro.artifacts_example_prompt')],
    discover: [i18nT('components.pageIntro.discover_title'), i18nT('components.pageIntro.discover_body'), i18nT('components.pageIntro.try_in_chat'), i18nT('components.pageIntro.discover_example_prompt')],
  }[page]
  // A new chat needs the gateway, so its button is off without one, as the sidebar's New chat is: not `disabled`, so Tab reaches it and a press says why.
  const connected = useConnected()
  const connecting = useGatewayConnecting()
  const offline = connected ? undefined : offlineProps(false, i18nT('utils.offline.create_sessions'), chatLabel, connecting)
  const reason = offline?.title
  const refusal = useRef<AgentSwitchNotice | null>(null)
  const refuse = (why: string) => {
    dispatch(setAgentSwitchNotice(why))
    refusal.current = store.getState().chat.agentSwitchNotice
  }
  // The refusal goes once its reason is no longer true, and with the guide. A later notice stays.
  useEffect(() => () => {
    if (refusal.current && store.getState().chat.agentSwitchNotice === refusal.current) dispatch(setAgentSwitchNotice(null))
  }, [reason, dispatch, store])
  const mutationKey = ['page-intro', visit ?? titleId]
  const busy = useIsMutating({ mutationKey }) > 0
  const setUpInChat = useMutation({
    mutationKey,
    networkMode: 'always',
    mutationFn: async () => {
      const view = await createChatForView(dispatch, store.getState, { defaultFolder: true, startModeDefault: true, prefill: prompt })
      // A page that says no to `stay` is still the one on screen, whatever its route is by then (Discover's tabs).
      const stays = await stay?.()
      const shown = view.shown || (view.opened && stays === false)
      if (showCreatedChat({ ...view, shown }, route => !stays && navigate(route))) handOffUnstagedPrefill(dispatch, view.slot.key, prompt, view.prefillStaged)
    },
    onError: e => reportCreateFailure(dispatch, e),
  })
  return (
    <div className={`${className} mb-4`}>
      <section aria-labelledby={titleId} data-testid="page-intro" className="max-w-[600px] rounded-lg border border-border bg-card p-4">
        <div className="flex items-start justify-between gap-3">
          <h2 id={titleId} className="m-0 text-sm font-semibold text-text">{title}</h2>
          <IconButton aria-label={i18nT('components.pageIntro.close')} className="shrink-0 -mt-1 -mr-1" onClick={onClose}><X size={14} aria-hidden="true" /></IconButton>
        </div>
        <p className="m-0 mt-1 text-[13px] leading-relaxed text-muted">
          {body}
        </p>
        <div className="mt-3 flex flex-wrap items-center gap-x-3 gap-y-2">
          {/* Spread only while offline: `aria-disabled="false"` would contradict `busy`. */}
          <Btn type="button" busy={busy} {...offline} className="aria-disabled:opacity-30 aria-disabled:cursor-not-allowed" onClick={() => reason ? refuse(reason) : guardedLeave(() => setUpInChat.mutate(), '/chat')}>{chatLabel}</Btn>
          <Btn type="button" className="border-transparent px-1 text-muted hover:border-transparent hover:bg-transparent hover:text-text" onClick={onTurnOff}>{i18nT('components.pageIntro.turn_off')}</Btn>
        </div>
      </section>
    </div>
  )
}
