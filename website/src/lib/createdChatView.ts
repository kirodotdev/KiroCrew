import type { AppDispatch, RootState } from '../store'
import { createSlot, setAgentSwitchNotice, stageToMainComposer } from '../store/chatSlice'
import type { ChatSlot } from '../types'
import { isChatPath } from '../hooks/notificationBanner'
import { errMessage } from '../utils/thunkError'
import { i18nT } from '../i18n/t'
import { appPopoutRouteOf } from '../utils/appPopoutRoute'
import { keepInComposer } from '../utils/composerRestore'
import { forwardToMain } from '../utils/filePopout'
import { appPathname } from './basePath'
import { isFramedOrEmbeddedPath, isFramedWindowPath } from './framedWindow'

type CreateSlotArg = Parameters<typeof createSlot>[0]

/** A create that resolved, and whether the user is now looking at it. */
export interface CreatedChatView {
  slot: ChatSlot
  /** The create switched the chat to its new session, and the user is still
   *  on the page where they asked for it. Only then may the caller show the
   *  session or put anything in its composer. */
  shown: boolean
  /** The create switched the chat to its new session, whatever page the user
   *  is on. A surface that also tracks its own "where the user is", such as
   *  the embed tab strip's tab, checks that alongside `shown`. */
  opened: boolean
  /** The app route the user was on when the create started. */
  from: string
  /** The create's `prefill` was staged for the new session's composer. False
   *  when none was asked for, or when storage refused the write: only then may
   *  the caller hand the prompt over another way. */
  prefillStaged: boolean
}

/** The chat pages whose `/<prefix>/<slug>` follows `activeSlot`, so a create
 *  rewrites the slug without the user changing page. Used only to group a
 *  route by page; whether a route is a chat surface at all is `isChatPath`.
 *  A popout or embed window mounts the same shell keyboard and palette as the
 *  dashboard, and its router redirects any other route back into its own
 *  frame, so it must never be sent to `/chat`. */
const SELF_ROUTING_CHAT_PAGES = ['/chat', '/popout/chat', '/embed/chat']

/** An embed tab shows either its session at `/embed/chat/<slug>` or, while it
 *  has none, the Sessions list. When a create opens a session from a Sessions
 *  tab, the tab strip fills that tab and routes it to the chat, so both routes
 *  are the one tab page the user stayed on. */
const SAME_PAGE_AS: Record<string, string> = { '/embed/sessions': '/embed/chat' }


function chatPageOf(pathname: string): string | null {
  return SELF_ROUTING_CHAT_PAGES.find(p => pathname === p || pathname.startsWith(`${p}/`)) ?? null
}

/** The page a route shows. Every `<chat page>/<slug>` is that one chat page:
 *  its slug follows the active session, so the create itself rewrites it. */
function pageOf(pathname: string): string {
  return chatPageOf(pathname) ?? SAME_PAGE_AS[pathname] ?? pathname
}

/**
 * Run a foreground `createSlot` and report whether its session took the view.
 *
 * A create can take seconds. If the user opened another session meanwhile,
 * `createSlot.fulfilled` lists the new session but leaves the view alone
 * (`forkMayOpen`), and `lastCreatedActivation` then names some other request
 * or none. If the user went to another page, the store may still switch the
 * chat, but the user is no longer where they asked. In either case `shown` is
 * false, so the caller neither navigates nor stages composer input that would
 * land in the session the user moved to.
 *
 * The route is read from `window.location` rather than the router: the caller
 * is often a palette or command bar that has unmounted by the time the create
 * settles, and the router commits a navigation inside a transition, so its
 * rendered location can lag the address bar.
 */
export async function createChatForView(
  dispatch: AppDispatch,
  getState: () => Pick<RootState, 'chat'>,
  arg: CreateSlotArg,
): Promise<CreatedChatView> {
  const from = appPathname()
  const pending = dispatch(createSlot(arg))
  const slot = await pending.unwrap()
  const { lastCreatedActivation, activeSlot } = getState().chat
  const opened = !!slot?.key && lastCreatedActivation?.requestId === pending.requestId && activeSlot === slot.key
  const shown = opened && pageOf(appPathname()) === pageOf(from)
  // `.unwrap()` drops the meta that says whether the prefill was staged, so read
  // it from the settled action, after everything above has read the state at the
  // same moment it always did. Already settled, so this adds no wait.
  // Only a fulfilled create gets here (`.unwrap()` threw otherwise), and its
  // action carries the flag on `meta`.
  const settled = (await pending) as { meta?: { prefillStaged?: boolean } } | undefined
  const prefillStaged = settled?.meta?.prefillStaged === true
  return { slot, opened, shown, from, prefillStaged }
}

/**
 * Show a failed create on the shell notice, as an error. For a caller with no
 * surface of its own left when the create settles: the palette has closed by
 * then, and a keyboard shortcut never had one.
 */
export function reportCreateFailure(dispatch: AppDispatch, err: unknown): void {
  // Lead with what failed: the detail alone (a network error's "Failed to
  // fetch") does not say it was the new chat. The detail stays the message,
  // unprefixed, because the agent hand-off looks its journal entry up by it.
  const failed = i18nT('components.embedTabStrip.new_chat_failed')
  const detail = errMessage(err)
  dispatch(setAgentSwitchNotice(detail ? { title: failed, message: detail, error: true } : { message: failed, error: true }))
}

/**
 * Put `prompt` in the composer of `slot`, the session a create just showed,
 * when the create could not stage it as `prefill`. A staged prefill is
 * delivered by the slot restore, merged with anything typed while the create
 * ran; handing it over in memory as well would add it twice, so the in-memory
 * channel is only the fallback for a storage write that was refused. That
 * channel is the slot-scoped composer hand-off (`stageToMainComposer`), which
 * the composer showing `slot` appends to its live draft: text the user typed
 * while the new session loaded is kept, never replaced.
 */
export function handOffUnstagedPrefill(dispatch: AppDispatch, slot: string, prompt: string, staged: boolean): void {
  if (!staged) dispatch(stageToMainComposer({ slot, text: prompt }))
}

/**
 * In a window of its own that shows no chat (an artifact, a file, the terminal, a Remote Crew),
 * keep `text` as `slot`'s stored draft and ask the main window, or a new tab when there is none,
 * to open `slot`, whose composer restores it. The message carries no text, because the new tab
 * could put it in its address. Returns `'lost'`, with nothing asked, when the browser stores no
 * draft: the caller still holds the text. Returns `null` in every other window, an app's own
 * included, which hands its exits over itself (`AppPopoutFrame`).
 */
export function handTextToMain(slot: string, text: string): 'handed' | 'lost' | null {
  const here = appPathname()
  if (!isFramedWindowPath(here) || isChatPath(here) || appPopoutRouteOf(here)) return null
  if (keepInComposer(slot, text) === 'lost') return 'lost'
  forwardToMain({ path: '/chat', slotKey: slot, leaveSplit: true })
  return 'handed'
}

/**
 * Bring the user to a create that took the view. A chat page already shows
 * the new session and writes its `?sid=`, so a create started there navigates
 * nowhere: an extra push of `/chat` would add a history entry that Back lands
 * on instead of the session the user came from. A frame (a popout, the desktop
 * agent panel, an embed) never navigates to `/chat` from any of its pages: its
 * router would redirect that out of the chat, and the frame shows the session
 * on its own. Returns `shown`.
 *
 * The page the user stayed on may have started holding a draft while the
 * create ran, so `navigate` must ask the leave guard when it is called
 * (`useAskingNavigate`), not before the create. A `navigate` that returns
 * `false` was refused: the created chat is kept, the user stays put, and this
 * returns `false` so the caller stages nothing for a session not on screen.
 */
export function showCreatedChat(view: CreatedChatView, navigate: (route: string) => boolean | void): boolean {
  const framed = isFramedOrEmbeddedPath(view.from)
  if (!view.shown || framed || isChatPath(view.from)) return view.shown
  return navigate('/chat') !== false
}
