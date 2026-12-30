import { useCallback, useContext, useEffect, useMemo, useRef, useState, type ContextType } from 'react'
import { UNSAFE_NavigationContext, parsePath, useSearchParams, type To } from 'react-router-dom'
import { hasInstructionDraft, hasRowEditDraft, instructionDraftKeyFor } from '../components/CommentOverlay'
import { useConfirm } from '../components/ConfirmDialog'
import ErrorNotice from '../components/ErrorNotice'
import MarkdownPanel, { hasUnaddedCommentDraft } from '../components/MarkdownPanel'
import { scrollMemoryKeyFor } from '../hooks/useScrollMemory'
import { useConnected, useGatewayConnecting } from '../hooks/useConnected'
import { useMemberDocumentComments } from '../hooks/useMemberDocumentComments'
import { writeFile } from '../hooks/usePanelDocumentActions'
import { useAppSelector } from '../store'
import { slotRowByKey } from '../store/slotIndex'
import { onDocumentBodiesEvicted } from '../hooks/usePanelTabs'
import { appSpacePath } from './AppPopoutFrame'
import { HydratingFileTab } from './chat/SidePanel'
import { i18nT } from '../i18n/t'
import { closeSelf, forwardToMain } from '../utils/filePopout'
import { commentsSaveFailed, forgetCommentsSaveFailure } from '../utils/commentDrafts'
import { setUnloadGuard } from '../lib/unloadGuard'
import type { PartialCause } from '../utils/fileReadQuery'

/**
 * The router's navigation context with every push and replace handed to the
 * main dashboard. The panel's own exits (an artifact, Open in Files) would
 * otherwise land on the pop-out route tree's catch-all, which mounts this
 * window afresh: the click does nothing and unsaved edits are lost. Same
 * scoping as the app pop-out's navigator, with no in-window destination.
 */
function useMainWindowNavigation(): ContextType<typeof UNSAFE_NavigationContext> {
  const navigation = useContext(UNSAFE_NavigationContext)
  return useMemo(() => {
    const exit = (to: To) => {
      // The router hands the navigator a path under its basename; the main
      // dashboard's navigate adds its own.
      const { pathname, search } = typeof to === 'string' ? parsePath(to) : to
      forwardToMain({ path: appSpacePath(pathname || '/', navigation.basename), search: search || undefined })
    }
    return { ...navigation, navigator: { ...navigation.navigator, push: exit, replace: exit } }
  }, [navigation])
}

/** The window's file: the buffer, what was last read from or written to disk,
 *  and that read's verdicts (`placeholder`: the buffer is the "file not found"
 *  sentence, until an edit or a disk read). */
interface PopoutDoc { text: string; saved: string; binary?: boolean; partial?: PartialCause | false; placeholder?: boolean }

/**
 * The window shell for a popped-out side-panel file
 * (`/popout/file?path=…&sid=…`, opened by `utils/filePopout`): the side
 * panel's own file viewer (`MarkdownPanel`), at the window's full width.
 *
 * Its own JS context. The first read is the side panel's own placeholder for
 * an unread file tab (`HydratingFileTab`); from then on the panel's file watch
 * keeps it current, and a save writes through the same `/api/file-write` the
 * side panel uses. `sid` is the chat the file was opened for, passed to both,
 * so the gateway answers this window as it answers the side panel, and inline
 * comments are sent to that chat (none without one), from a pending list of
 * the window's own per chat, apart from the side panel's list for the file.
 * Closing the window over unsaved edits or unsent comment text asks first, as
 * the artifact pop-out does, except for what the panel's own close has
 * already asked about.
 */
export default function FilePopoutFrame() {
  const [params] = useSearchParams()
  const path = params.get('path') ?? ''
  const slot = params.get('sid')
  const navigation = useMainWindowNavigation()
  const [doc, setDoc] = useState<PopoutDoc | null>(null)
  const [lastCopy, setLastCopy] = useState(false)
  const lastCopyRef = useRef(lastCopy)
  lastCopyRef.current = lastCopy
  const dirty = !!doc && doc.text !== doc.saved
  const closing = useRef(false)
  const { confirm, confirmDialog } = useConfirm()

  // This window's identity for the file in its chat: the panel keeps the
  // overall instruction typed for these comments under it, across its
  // full-screen view, which shows a comment list of its own.
  const scrollMemoryKey = slot ? scrollMemoryKeyFor(slot, `popout:${path}`) : undefined
  const instructionKey = instructionDraftKeyFor(scrollMemoryKey, path)
  // The panel's comment-list key here, which its composer drafts are kept
  // under too: apart from the side panel's (this window starts with a copy of
  // its opener's sessionStorage). No chat, no comments.
  const commentDraftKey = slot ? `popout:${slot}:${path}` : undefined

  // Inline comments go to the chat the window was opened for (none without
  // one), sent as the crewmate page's side panel sends them. The window has no
  // transcript, so a batch the server did not take stays in the panel with a
  // notice above its list, in the full-screen view too (`commentStatus`); a
  // delivered one leaves the list and says how many comments were sent.
  const connected = useConnected()
  const connecting = useGatewayConnecting()
  const [notice, setNotice] = useState<string | null>(null)
  const clearNotice = useCallback(() => setNotice(null), [])
  const slotRef = useRef(slot)
  slotRef.current = slot
  // No overlay placement here: the notice shows beside the comment list.
  const besideRef = useRef(true)
  // The refused notice names the chat by its title.
  const chatTitle = useAppSelector(s => slotRowByKey(s.dashboard.slots, slot)?.title?.trim())
  // The hook's "N comments sent" line outlives the send it reports by a few
  // seconds; it shows here only for the latest send, once delivered, and not
  // after a refusal of a later one, even once that notice is dismissed.
  const [sentShown, setSentShown] = useState(false)
  const showNotice = useCallback((message: string) => { setSentShown(false); setNotice(message) }, [])
  const dismissNotice = useCallback(() => { setSentShown(false); setNotice(null) }, [])
  const { info: sentLine, submitComments } = useMemberDocumentComments({
    connected, slotRef, besideRef,
    crewmateLabel: chatTitle || i18nT('pages.chat.sessionMessageCard.this_session'),
    showActionError: showNotice, clearActionError: clearNotice,
  })
  // Sends not yet settled. Submit All empties the instruction box at once, and
  // a send that fails hands the instruction back to this window only, so while
  // one is out closing would lose it.
  const sendsInFlight = useRef(0)
  const submitTracked = useCallback(async (message: string, count?: number) => {
    sendsInFlight.current += 1
    setSentShown(false)
    try {
      const delivered = await submitComments(message, count)
      if (delivered) setSentShown(true)
      return delivered
    } finally { sendsInFlight.current -= 1 }
  }, [submitComments])

  // A credential-redaction change drops a clean copy, which reads the file again
  // under the switch now in force; unsaved edits and the only copy of a file
  // deleted on disk stay, as unsaved edits do in a side-panel tab.
  useEffect(() => onDocumentBodiesEvicted(() =>
    setDoc(d => (d && (d.text !== d.saved || lastCopyRef.current) ? d : null))), [])

  // Comment text that closing the window loses and the panel's own close
  // guard does not see: typed and not yet added (kept in this window's
  // sessionStorage, which closes with it, and restored there after a reload
  // with no box open), the overall instruction and an open inline edit (this
  // window's memory only), a send still out, and added comments a full
  // localStorage could not store.
  const hasUnsentCommentText = (panelAskedAboutComments = false) => (!panelAskedAboutComments && !!commentDraftKey && (hasUnaddedCommentDraft(commentDraftKey) || commentsSaveFailed(commentDraftKey)))
    || hasInstructionDraft(instructionKey)
    || hasRowEditDraft(instructionKey) || sendsInFlight.current > 0
  const hasUnsentRef = useRef(hasUnsentCommentText)
  hasUnsentRef.current = hasUnsentCommentText

  // The window's own close skips the panel's guard, so it asks for unsaved
  // edits, for the only copy of a file deleted on disk and for comment text.
  const guardRef = useRef(false)
  const fileUnsaved = dirty || (!!doc && lastCopy)
  guardRef.current = fileUnsaved
  const [handler] = useState(() => (e: BeforeUnloadEvent) => {
    if (closing.current || !(guardRef.current || hasUnsentRef.current())) return
    e.preventDefault()
    e.returnValue = ''
  })
  useEffect(() => {
    setUnloadGuard(handler, true, false)
    return () => setUnloadGuard(handler, false)
  }, [handler])
  // The listener stays added and decides inside it; the desktop app's Quit is
  // told only about the file's own unsaved edit, which is state. Comment text
  // is read from storage at close time and is not told (#59548).
  useEffect(() => { setUnloadGuard(handler, true, fileUnsaved) }, [handler, fileUnsaved])

  // The panel has already asked about its own edits before it calls this, and
  // says whether it also asked about a comment. Its drafts stay stored until
  // this final window guard agrees to close. When the panel did not ask (a
  // stored image-box draft whose box is not on screen), the window's comment
  // check still runs; when it did, only window-owned text needs a prompt.
  const closeWindow = async (panelAskedAboutComments = false) => {
    if (hasUnsentCommentText(panelAskedAboutComments) && !(await confirm({
      title: i18nT('components.markdownPanel.discard_unsaved_comment'),
      confirmLabel: i18nT('components.markdownPanel.discard_comment_button'),
      // The panel can be full screen when it closes.
      layer: 'top',
    }))) return false
    if (commentDraftKey) forgetCommentsSaveFailure(commentDraftKey)
    closing.current = true
    closeSelf()
    return true
  }

  // Name the file in the window/taskbar title so several pop-outs can be told
  // apart, as the other pop-out windows do.
  const fileName = path.split(/[\\/]/).pop()
  useEffect(() => {
    if (fileName) document.title = i18nT('app.tab_title', { label: fileName })
  }, [fileName])

  const fromDisk = (text: string, binary?: boolean, partial?: PartialCause | false, placeholder?: boolean) =>
    setDoc(d => ({ text, saved: text, binary: binary ?? d?.binary, partial: partial ?? d?.partial, placeholder }))
  return (
    <div className="h-screen w-screen overflow-hidden bg-bg flex flex-col">
      {!doc ? (
        <HydratingFileTab path={path} slot={slot} onDiskContent={fromDisk} />
      ) : (
        <UNSAFE_NavigationContext.Provider value={navigation}>
          <MarkdownPanel
            embedded
            filePath={path}
            content={doc.text}
            savedBaseline={doc.saved}
            binary={doc.binary}
            partial={doc.partial}
            placeholder={doc.placeholder}
            onContentChange={text => setDoc(d => d && { ...d, text, placeholder: false })}
            onDiskContent={fromDisk}
            onSave={async (filePath, content, expected) => {
              await writeFile(filePath, content, slot, expected)
              setDoc(d => d && { ...d, saved: content })
            }}
            onClose={commentAsked => closeWindow(commentAsked)}
            onLastCopyChange={setLastCopy}
            commentStatus={<>
              {/* No hand-off: "Ask the agent" would navigate this window to /chat
                  (no in-app navigator is installed in a file pop-out, so it is a full
                  page load here, not the main-window forward above), discarding the
                  file's unsaved edits in the editor and the inline edit or overall
                  instruction typed for these comments. */}
              {notice && <ErrorNotice message={notice} onDismiss={dismissNotice} />}
              {sentLine && sentShown && !notice && (
                <p className="text-[13px] text-muted px-4 py-1.5" data-testid="file-popout-comments-sent" role="status" aria-live="polite">
                  {sentLine}
                </p>
              )}
            </>}
            scrollMemoryKey={scrollMemoryKey}
            // Its own pending-comment list, per chat: never the side panel's
            // list for the file, so no two windows edit one list.
            commentDraftKey={commentDraftKey}
            onSubmitComments={slot ? submitTracked : undefined}
            connected={connected}
            connecting={connecting}
            liveWatch
          />
        </UNSAFE_NavigationContext.Provider>
      )}
      {confirmDialog}
    </div>
  )
}
