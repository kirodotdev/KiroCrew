import { useEffect, useLayoutEffect, useRef, useState, type PointerEvent as ReactPointerEvent } from 'react'

import { Btn } from '../../components/ui'
import ErrorNotice from '../../components/ErrorNotice'
import { fmtNumber } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { MAX_COPY_CHARS, MAX_PASTE_CHARS } from '../../hooks/useBrowserLive.input'
import { overlayBottom, overlayScope } from './browserLiveClearance'

/** How far (px) the menu stays from the point it belongs to, and from the edges around it. */
const GAP_PX = 12
const EDGE_PX = 4

/** What a clipboard action could not do: the menu says so, above the same actions. */
export type EditMenuProblem = 'copy_failed' | 'copy_too_long' | 'too_long' | 'not_taken'

/** Whether the selection reached the clipboard; `null` for nothing selected. */
export type CopyResult = boolean | null | 'too_long'

export interface EditMenuState {
  /** Client coordinates of the right click or long press. */
  x: number
  y: number
  /** Whether Paste has a field to go to. A long press that found none offers only the rest:
   *  the text would land in whatever field had focus before. */
  paste: boolean
  /** The name the field under the press was given: Paste is for it alone. */
  field?: string
  problem?: EditMenuProblem
}

/**
 * Paste, Copy and Select all for the page in the frame, opened by a right click
 * or a long press while the person is in control. The browser's own menu cannot
 * serve here: it would act on the canvas. It sits ABOVE the point where there is
 * room, as a phone's does, so a menu the page itself opens (down and right of the
 * click) stays in sight, and never under the chat's title row.
 *
 * Paste reads the clipboard where the browser allows it. Where it does not (a
 * dashboard on plain HTTP, a refused permission, Firefox's own rules) the menu
 * turns into a small box the person can paste into by their device's own means;
 * that always works, and what lands in it goes straight to the page.
 *
 * Presses keep the focus where it is, so a phone's keyboard stays up.
 */
export default function BrowserLiveEditMenu({ at, onPaste, onCopy, onSelectAll, onClose }: {
  at: EditMenuState
  /** `false` when the text was not sent; the menu then stays for what it says. */
  onPaste: (text: string) => boolean
  onCopy: () => Promise<CopyResult>
  onSelectAll: () => void
  /** Close, giving the page's keyboard back its focus. */
  onClose: () => void
}) {
  const ref = useRef<HTMLDivElement>(null)
  const [byHand, setByHand] = useState(false)
  const [note, setNote] = useState('')
  const [copyProblem, setCopyProblem] = useState<EditMenuProblem>()
  const problem: EditMenuProblem | undefined = copyProblem ?? at.problem
  // A clipboard read can wait on a permission prompt. Once this menu is gone (closed, or
  // opened anew elsewhere) its answer is for nothing.
  const open = useRef(true)
  useEffect(() => { open.current = true; return () => { open.current = false } }, [])

  // Placed in the frame box's own pixels (a zoomed frame scales them), inside the part of
  // it that shows: the frame can reach under the chat's title row and past the window.
  useLayoutEffect(() => {
    const el = ref.current
    const host = el?.offsetParent
    if (!el || !(host instanceof HTMLElement)) return
    const r = host.getBoundingClientRect()
    const scale = r.width > 0 ? host.offsetWidth / r.width : 1
    const x = (at.x - r.left) * scale
    const y = (at.y - r.top) * scale
    const top = (Math.max(r.top, overlayBottom(overlayScope(el)) ?? 0) - r.top) * scale + EDGE_PX
    const bottom = (Math.min(r.bottom, window.innerHeight) - r.top) * scale - EDGE_PX
    const w = el.offsetWidth
    const h = el.offsetHeight
    const fitsAbove = y - GAP_PX - h >= top
    const fitsBelow = y + GAP_PX + h <= bottom
    // Beside the point with no room above or below: it must not cover the field. A note and
    // the paste box always, on the line they are about, so no other field hides under them.
    const beside = !!note || byHand || !(fitsAbove || fitsBelow)
    const left = beside ? x + GAP_PX : x - w / 2
    const wanted = beside ? y - h / 2 : fitsAbove ? y - GAP_PX - h : y + GAP_PX
    el.style.left = `${Math.max(EDGE_PX, Math.min(left, host.offsetWidth - w - EDGE_PX))}px`
    el.style.top = `${Math.max(top, Math.min(wanted, bottom - h))}px`
  }, [at, byHand, note, problem])

  const take = (text: string) => { if (text && onPaste(text)) onClose() }
  const paste = async () => {
    // Some hosts have no `clipboard`, others no `readText`.
    if (typeof navigator.clipboard?.readText !== 'function') { setByHand(true); return }
    let text: string | null
    try { text = await navigator.clipboard.readText() } catch { text = null }
    if (!open.current) return
    if (text === null) setByHand(true)
    // Also what a clipboard holding only a picture gives.
    else if (!text) setNote(i18nT('pages.chat.browserLiveEdit.nothing_to_paste'))
    else take(text)
  }
  const copy = async () => {
    setCopyProblem(undefined)
    const ok = await onCopy()
    if (!open.current) return
    if (ok === true) onClose()
    else if (ok === null) setNote(i18nT('pages.chat.browserLiveEdit.nothing_selected'))
    else setCopyProblem(ok ? 'copy_too_long' : 'copy_failed')
  }
  const keepFocus = (e: ReactPointerEvent) => { e.preventDefault() }
  const action = 'h-11 w-full justify-start border-transparent sm:h-8'

  return (
    <div
      ref={ref}
      role="toolbar"
      aria-orientation="vertical"
      aria-label={i18nT('pages.chat.browserLiveEdit.label')}
      data-testid="browser-live-edit-menu"
      className="absolute left-0 top-0 z-10 flex max-w-[calc(100%-8px)] flex-col rounded-lg border border-border-strong bg-bg-elevated p-1 text-[13px] text-text shadow-lg"
      onKeyDown={e => { e.stopPropagation(); if (e.key === 'Escape') { e.preventDefault(); onClose() } }}
    >
      {/* No hand-off: leaving for the agent's chat would end the takeover under the person. */}
      <ErrorNotice variant="inline" message={problem === 'copy_failed' ? i18nT('pages.chat.browserLiveEdit.copy_failed') : problem === 'not_taken' ? i18nT('pages.chat.browserLiveEdit.not_taken') : ''} className="max-w-60 px-2 py-1" testId="browser-live-edit-problem" />
      {/* A limit the person can keep to, not a failure. */}
      {(problem === 'too_long' || problem === 'copy_too_long') && <span role="alert" data-testid="browser-live-edit-limit" className="max-w-60 px-2 py-1">{problem === 'too_long' ? i18nT('pages.chat.browserLiveEdit.too_long', { max: fmtNumber(MAX_PASTE_CHARS) }) : i18nT('pages.chat.browserLiveEdit.copy_too_long', { max: fmtNumber(MAX_COPY_CHARS) })}</span>}
      {note ? <span role="status" className="px-2 py-1.5">{note}</span> : byHand ? (
        // Not an input: that one drops the line breaks a keyboard's clipboard strip writes.
        <textarea
          autoFocus
          rows={1}
          aria-label={i18nT('pages.chat.browserLiveEdit.paste_here')}
          placeholder={i18nT('pages.chat.browserLiveEdit.paste_here')}
          autoComplete="off"
          autoCapitalize="off"
          spellCheck={false}
          data-testid="browser-live-edit-paste-box"
          // 16px: iOS zooms the page on a smaller one.
          className="h-11 w-56 min-w-0 resize-none overflow-hidden rounded-md border border-border bg-bg px-2 py-2 text-[16px] text-text placeholder:text-muted focus:outline-none focus:border-accent"
          onPaste={e => { e.preventDefault(); take(e.clipboardData.getData('text/plain')) }}
          // A keyboard's clipboard strip writes the text with no paste event.
          onInput={e => { const el = e.currentTarget; const text = el.value; el.value = ''; take(text) }}
        />
      ) : (
        <>
          {at.paste && <Btn type="button" className={action} onPointerDown={keepFocus} onClick={() => { void paste() }} data-testid="browser-live-edit-paste">{i18nT('pages.chat.browserLiveEdit.paste')}</Btn>}
          <Btn type="button" className={action} onPointerDown={keepFocus} onClick={() => { void copy() }} data-testid="browser-live-edit-copy">{i18nT('pages.chat.browserLiveEdit.copy')}</Btn>
          <Btn type="button" className={action} onPointerDown={keepFocus} onClick={onSelectAll} data-testid="browser-live-edit-select-all">{i18nT('pages.chat.browserLiveEdit.select_all')}</Btn>
        </>
      )}
    </div>
  )
}
