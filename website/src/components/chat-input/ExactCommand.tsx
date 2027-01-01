import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { useScrollEdgesY } from '../../hooks/useScrollEdges'
import { i18nT } from '../../i18n/t'
import { Btn } from '../ui'
import { showInvisible } from '../../utils/invisibleText'
import { COMMAND_WRAP, CommandText, TOKEN_BOX_LIMIT, edgeAttrs, edgeMask } from './CuedScrollBox'

/** The surface an exact command is read on: opaque, so the text keeps its contrast
 *  on a glass card too. */
export const COMMAND_SURFACE = 'rounded-md border border-border bg-bg-elevated text-[12px] leading-5 font-mono'

/** The exact text an Allow runs, read in its own bounded box that fades at
 *  the edge that hides text (a clean cut at a newline never reads as the end of
 *  the command). `open` lifts the box's height cap; `onCut` reports, once, that
 *  the box has cut the command, so the card can offer to open it. */
export function CommandBox({ children, label, id, open = false, onCut, cap = 'max-h-[30vh]', testId }: {
  children: ReactNode; label: string; id: string; open?: boolean; onCut?: () => void; cap?: string; testId: string
}) {
  const [attachEdges, edges] = useScrollEdgesY<HTMLPreElement>()
  const cut = edges.top || edges.bottom
  useEffect(() => { if (cut) onCut?.() }, [cut, onCut])
  /* THE WHOLE COMMAND, AS SENT: this is where the string an Allow runs is read
     (the Trust menu's exact-command row prints it too). Hence no shortening and
     no highlighter between the string and the reader; `whitespace-pre-wrap`
     because collapsing a run of spaces shows a different command than the one
     granted (a space at a soft wrap hangs past the line's end rather than
     starting the next line indented), and `COMMAND_WRAP` with `CommandText` so
     it wraps at spaces and splits only a token too long for the line (a sha, a
     base64 argument) rather than widening the card. Bounded and scrollable, as
     the override card's command is: a pathological command must not push the
     buttons out of the pane. */
  return (
    // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- keyboard users scroll the exact command.
    <pre id={id} ref={attachEdges} tabIndex={0} role="region" aria-label={label} data-testid={testId} {...edgeAttrs(edges)} className={`m-0 flex-1 min-w-0 ${open ? '' : cap} overflow-y-auto whitespace-pre-wrap ${COMMAND_WRAP} font-mono text-text ${edgeMask(edges)}`}>{children}</pre>
  )
}

/** Opens a `CommandBox` that has cut its text, and closes it again. `more` names the opening
 *  where the open box can still be shorter than the text. */
export function CommandToggle({ open, boxId, onToggle, testId, className, more }: {
  open: boolean; boxId: string; onToggle: () => void; testId: string; className: string; more?: string
}) {
  return (
    <Btn type="button" data-testid={testId} aria-expanded={open} aria-controls={boxId} onClick={onToggle} className={`${className} shrink-0 p-0 border-0 bg-transparent text-[12px] leading-4 font-body text-accent hover:underline hover:bg-transparent`}>
      {open ? i18nT('components.chatInput.approval_title_less') : more ?? i18nT('components.chatInput.approval_command_more')}
    </Btn>
  )
}

/** This many empty lines in a row and more are drawn as one marked row: an empty box
 *  looks like the end of the script, and the next statement stands below it. */
const GAP_LINES = 5

/** *shown* in its parts, in order and with every character: what is written, and each long
 *  run of empty lines with their number (0 for what is written). */
function scriptParts(shown: string): { text: string; blank: number }[] {
  const lines = shown.split('\n')
  const last = lines.length - 1
  const text = (from: number, to: number) => lines.slice(from, to).join('\n') + (to > from && to <= last ? '\n' : '')
  const parts: { text: string; blank: number }[] = []
  let from = 0
  for (let i = 0; i <= last;) {
    let end = i
    while (end <= last && !lines[end]) end++
    // What follows the last newline is no line of its own when it is empty.
    const blank = end - i - (end > last ? 1 : 0)
    if (blank >= GAP_LINES) {
      parts.push({ text: text(from, i), blank: 0 }, { text: text(i, end), blank })
      from = end
    }
    i = Math.max(end, i + 1)
  }
  return [...parts, { text: text(from, last + 1), blank: 0 }].filter(part => part.text)
}

/** How many lines of *box*'s text the reader has not come to: the rows, a cut one too, under
 *  the nearer of the box's own end and *end*, which stays over the text where the card around
 *  it scrolls. A marked gap counts for all its lines. Read from layout offsets, which a card
 *  that is still scaling in does not change. */
function linesBelow(box: HTMLElement, end: HTMLElement): number {
  const row = parseFloat(getComputedStyle(box).lineHeight) || 20
  const seen = Math.min(box.clientHeight, end.offsetTop - box.offsetTop) + box.scrollTop
  // A pixel of grace: heights and scroll offsets are rounded.
  let lines = Math.max(0, Math.ceil((box.scrollHeight - seen - 1) / row))
  for (const gap of box.querySelectorAll<HTMLElement>('[data-gap]')) {
    if (gap.offsetTop - box.offsetTop + row - 1 > seen) lines += Number(gap.dataset.gap) - 1
  }
  return lines
}

/** A browser step's own card: the call as it runs, a whole script at times, over the choices.
 *  The box scrolls inside itself, at most `cap` high and `openCap` once opened (`data-open`,
 *  for the card around it). While any of the script is out of sight a line under it says how
 *  much follows, and opens the box. Once shown the line stays, so it never comes and goes with
 *  the room it takes itself. `id` is the script's own text, for what is labelled by it. */
export function StepScript({ text, label, id, cap, openCap }: { text: string; label?: string; id: string; cap: string; openCap: string }) {
  const [open, setOpen] = useState(false)
  const [cut, setCut] = useState(false)
  const [below, setBelow] = useState(0)
  const frame = useRef<HTMLDivElement>(null)
  const sign = useRef<HTMLDivElement>(null)
  useLayoutEffect(() => {
    const box = frame.current?.querySelector('pre')
    if (!box) return
    const measure = () => {
      if (!sign.current) return
      const lines = linesBelow(box, sign.current)
      if (lines) setCut(true)
      setBelow(lines)
    }
    measure()
    const ro = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(measure)
    // From the text itself: a font that comes late wraps it anew in a box of the same size.
    for (let el = box.firstElementChild; el; el = el.parentElement) ro?.observe(el)
    // Captured: the box scrolls, and so does the card around it.
    document.addEventListener('scroll', measure, { capture: true, passive: true })
    return () => {
      ro?.disconnect()
      document.removeEventListener('scroll', measure, { capture: true })
    }
  }, [cut, open, text])
  const shown = showInvisible(text)
  const boxId = `${id}-box`
  return (
    <div ref={frame} className={`relative flex min-h-0 min-w-0 flex-col ${COMMAND_SURFACE}`} data-testid="step-script" data-cut={cut ? '' : undefined} data-open={open ? '' : undefined}>
      <div className="flex min-h-0 px-2.5 py-2">
        <CommandBox label={label || i18nT('components.chatInput.approval_call_key')} id={boxId} cap={open ? openCap : cap} testId="step-script-text">
          <span id={id} className="block">
            {scriptParts(shown).map((part, i) => part.blank
              // The label is drawn by the style sheet, so a copy is the script and no more.
              ? <span key={i} data-gap={part.blank} data-label={i18nT('components.chatInput.approval_blank_lines', { count: part.blank })} className="inline-block h-5 w-full overflow-hidden align-top font-body text-muted before:block before:h-5 before:border-y before:border-dashed before:border-border before:text-center before:leading-[18px] before:content-[attr(data-label)]">{part.text}</span>
              : shown.length > TOKEN_BOX_LIMIT ? part.text : <CommandText key={i} text={part.text} />)}
          </span>
        </CommandBox>
      </div>
      <div ref={sign} className={`sticky bottom-0 shrink-0 [@media(max-height:400px)]:static ${cut ? 'flex flex-wrap items-center gap-x-3 rounded-b-md border-t border-border bg-bg-elevated px-2.5 py-1.5 font-body leading-4 text-text' : ''}`} data-testid="step-script-below">
        {cut && below > 0 && <span>{i18nT('components.pastedChip.preview_more_lines', { count: below })}</span>}
        {cut && <CommandToggle open={open} boxId={boxId} onToggle={() => setOpen(o => !o)} testId="step-script-toggle" className="" more={i18nT('components.chatInput.approval_title_more')} />}
      </div>
    </div>
  )
}
