/**
 * The desktop agent panel's request field and what sits beside it, on the
 * typing face, the listening faces, a failed voice's face and at the foot of
 * the opened run.
 *
 * - One field: the typing, listening and failed faces are this one row, and
 *   the field stays the same element through a change between them, so the
 *   keys, the caret and a word being composed in it stay too. Where other
 *   words stand in its place (a reply read aloud, a failed voice) it is off the screen, no stop of Tab, and still takes what is typed.
 * - Listening: Stop listening in the slot, then the words heard, as wide as
 *   they are up to the widest face, so typed and heard words are one request
 *   and Enter sends them; past that face's width the newest stay in view.
 *   While it is empty the level bars stand where they
 *   will come.
 * - The typing face is 272 pt wide; the first time its words pass the field's
 *   width, as the field lays them out with what shares its row (Send comes
 *   with the first word), it takes the widest face, 340 pt, and then scrolls.
 *   Words typed, pasted, heard or given back by a refused send are measured
 *   alike. Its left edge stays, so the text never slides. An empty field
 *   gives the narrow face back.
 * - Send comes in once there are words. New leaves the last chat, and stands
 *   there while there are none. In one
 *   slot, the switch to the other input, or the voice's stop while the
 *   microphone is on or a reply is read (the switch stays on Command+D).
 *   Which of them the row holds is `faceRuling`'s.
 * - The button that hides the panel ends the row, in a group of its own, on
 *   every face but the opened run's. A hairline sets it apart from the voice's
 *   stop, which leaves the panel on screen, and from any two other buttons: a
 *   group of buttons holds two.
 */
import { useCallback, useLayoutEffect, useRef, useState, type Ref } from 'react'
import { ArrowUp, Keyboard, Mic, SquarePen } from 'lucide-react'
import { Btn, IconButton, Input, SendBtn } from '../../components/ui'
import { useImeGuard } from '../../hooks/useImeGuard'
import { i18nT } from '../../i18n/t'
import { OUT_OF_VIEW, type DesktopAgentPanel } from './useDesktopAgentPanel'
import { HideButton } from './DesktopAgentHide'
import { VoiceStop } from './DesktopAgentSlot'
import { LevelBars, SendingWord, VoiceFailedWords, VoiceWords } from './DesktopAgentVoiceRow'
import { buttonIn, faceRuling, faceState } from './faceRuling'
import { actAs } from './desktopAgentActs'
import { carryAs } from './useFocusCarry'

/** The typing face's two widths, in pt, and its width while the grants
 *  card shows under it. */
export const FIELD_FACE_NARROW = 272
export const FIELD_FACE_WIDE = 340
export const FIELD_FACE_GRANTS = 300

/** New: leaves the last chat, so the next request starts a new one. Its word
 *  shows beside the icon. */
export function NewButton({ onNew }: { onNew: () => void }) {
  return (
    <Btn
      type="button"
      onClick={onNew}
      onPointerDown={e => e.stopPropagation()}
      className="h-6 shrink-0 gap-1 rounded-full border-transparent px-2 text-[12px] text-muted hover:border-transparent hover:text-text"
      {...actAs('new')}
      data-testid="desktop-agent-new"
    >
      <SquarePen size={12} aria-hidden="true" />
      {i18nT('desktopAgent.panel.new')}
    </Btn>
  )
}

export interface RequestFieldProps {
  panel: DesktopAgentPanel
  className: string
  /** The field's ref; `panel.fieldRef` when not given. */
  fieldRef?: (el: HTMLInputElement | null) => void
  /** The field is off the screen. */
  hidden?: boolean
}

/** The request field: its words are the request, typed or heard. Enter
 *  sends them, but not while other words stand in its place (*hidden*): it
 *  takes what is typed there, and sends nothing the person cannot see, and
 *  the mark tells the shortcut so (`fieldInView`, which also reads a face that
 *  waits out of view for the window's room). While a session listens,
 *  its placeholder says whether a reply is read aloud. */
export function RequestField({ panel, className, fieldRef, hidden = false }: RequestFieldProps) {
  const ime = useImeGuard()
  const { listening, speaking } = panel
  const placeholder = i18nT(listening ? (speaking ? 'desktopAgent.panel.status_speaking' : 'desktopAgent.panel.status_listening') : 'desktopAgent.ask')
  return (
    <Input
      ref={fieldRef ?? panel.fieldRef}
      className={className}
      aria-label={i18nT('desktopAgent.ask')}
      placeholder={placeholder}
      value={panel.text}
      onChange={e => {
        panel.setText(e.target.value)
        panel.voice.noteComposerValue(e.target.value)
      }}
      onBeforeInput={() => panel.voice.noteUserInput()}
      {...ime.bindEnter<HTMLInputElement>({
        onEnter: () => { if (panel.fieldInView() && !panel.wordsWait) void panel.submit() },
      })}
      {...(hidden ? OUT_OF_VIEW : undefined)}
      tabIndex={hidden ? -1 : undefined}
      data-testid="desktop-agent-field"
      data-desktop-agent-field=""
    />
  )
}

export interface FieldRowProps {
  panel: DesktopAgentPanel
  /** At the foot of the opened run, under a hairline; else the typing face. */
  foot?: boolean
  /** The voice failed with nothing typed: the face says so. */
  failed?: boolean
  /** The field's ref; `panel.fieldRef` when not given. */
  fieldRef?: (el: HTMLInputElement | null) => void
  /** The ref of the control that stands for the orb on a failed voice's face. */
  orbRef?: Ref<HTMLButtonElement>
  /** The typing face's least width, in pt, for what shows under it. */
  atLeast?: number
}

/** The row's look on each face. A failed voice's two ways out take a line of
 *  their own under its words in a language whose words need the room. */
const ROW = {
  foot: 'h-9 gap-0.5 pr-1 pl-17',
  typing: 'h-9 gap-0.5 pr-1.5 pl-10',
  heard: 'h-9 gap-2 pr-1.5 pl-10',
  speaking: 'h-9 gap-2 pr-1.5 pl-10',
  failed: 'relative min-h-9 flex-wrap gap-x-2 gap-y-1.5 py-1.5 pr-10.5 pl-10',
} as const

export function FieldRow({ panel, foot = false, failed = false, fieldRef, orbRef, atLeast = 0 }: FieldRowProps) {
  const { listening, mode, handsFree } = panel
  const text = panel.text
  const { field: row, hide } = faceRuling(faceState(foot ? 'opened' : 'pill', panel, { failed }))
  const line = row?.line ?? 'field'
  const voice = listening && !foot
  const typing = line === 'field'
  const look = foot ? 'foot' : typing ? 'typing' : line === 'failed' ? 'failed' : line === 'speaking' ? 'speaking' : 'heard'
  /** Other words stand in the field's place. */
  const aside = !typing && line !== 'heard'
  const bars = row?.bars === true
  const voiceStop = buttonIn(row, 'voice-stop')
  /** The button that hides the panel stands behind a hairline. */
  const full = voiceStop || look === 'failed' || buttonIn(row, 'send') || buttonIn(row, 'new')
  /** The words passed the narrow field once: the face stays wide while they last. */
  const [wide, setWide] = useState(false)
  if (wide && !text) setWide(false)
  const field = useRef<HTMLInputElement | null>(null)
  const ownRef = fieldRef ?? panel.fieldRef
  const setField = useCallback((el: HTMLInputElement | null) => {
    field.current = el
    ownRef(el)
  }, [ownRef])
  // Read once the row is laid out with what shares it, before a paint: words
  // wider than the narrow field take the wide face.
  useLayoutEffect(() => {
    const el = field.current
    if (!wide && look === 'typing' && el && text && el.scrollWidth > el.clientWidth) setWide(true)
  }, [wide, look, text, atLeast])
  // Words heard past the widest face: the newest stay in view, as they come,
  // and the start fades where earlier ones are hidden.
  useLayoutEffect(() => {
    const el = field.current
    if (!el || line !== 'heard') return
    const over = el.scrollWidth > el.clientWidth
    el.style.maskImage = over ? 'linear-gradient(to right, transparent, black 16px)' : ''
    if (over) el.scrollLeft = el.scrollWidth
    return () => { el.style.maskImage = '' }
  }, [line, text])
  // The switch shows and names what a press does: the input it switches to.
  const SwitchIcon = mode === 'typing' ? Mic : Keyboard
  const switchLabel = i18nT(mode === 'typing' ? 'components.chatInput.switch_to_voice' : 'components.chatInput.type_label')
  // The voice's stop shows its name in the switch's place, so the field needs
  // the widest face then.
  const width = look === 'typing' ? Math.max(wide || voiceStop ? FIELD_FACE_WIDE : FIELD_FACE_NARROW, atLeast) : undefined
  // The field's own look: beside the switch, over the bars, as wide as the
  // words heard, or off the screen. It lies over the bars and takes no width
  // there, so its unseen placeholder holds no room.
  const fieldLook = typing
    ? 'h-7 min-w-0 flex-1 px-1 text-[14px]'
    : aside
      ? 'sr-only'
      : `h-7 max-w-63.5 px-0 text-[13px] text-text-strong placeholder:text-transparent ${bars ? 'absolute inset-0 w-full' : 'min-w-6 field-sizing-content'}`
  return (
    <div
      className={`flex min-w-full shrink-0 items-center ${ROW[look]}`}
      style={width ? { width: `min(${width}px, var(--da-room-w, ${width}px))` } : undefined}
      data-testid={voice ? 'desktop-agent-voice-row' : look === 'failed' ? 'desktop-agent-voice-failed' : 'desktop-agent-field-row'}
      data-wide={wide ? 'true' : 'false'}
      data-width={width}
    >
      {!typing && voiceStop && <VoiceStop panel={panel} />}
      <VoiceWords line={line} />
      {look === 'failed' && <VoiceFailedWords panel={panel} orbRef={orbRef} />}
      <span key="field" className={typing || aside ? 'contents' : 'relative inline-flex h-7 min-w-0 items-center'}>
        {bars && <LevelBars level={handsFree.level} />}
        <RequestField key="field" panel={panel} fieldRef={setField} className={`border-transparent bg-transparent ${fieldLook}`} hidden={aside} />
      </span>
      {buttonIn(row, 'send') && (
        <SendBtn
          onClick={() => void panel.submit()}
          disabled={!text.trim()}
          busy={panel.sending}
          aria-label={i18nT('desktopAgent.panel.send')}
          className="inline-flex size-7 min-h-7 shrink-0 items-center justify-center rounded-full p-0"
          {...carryAs('send')}
          {...actAs('send', text)}
          data-testid="desktop-agent-send"
        >
          <ArrowUp size={15} aria-hidden="true" />
        </SendBtn>
      )}
      {buttonIn(row, 'new') && <NewButton onNew={panel.startNew} />}
      {/* The words are on their way: that stands in the place of Send and the switch, as wide as
          both, so the field and the face keep their width. The status line says it too. */}
      {typing && panel.wordsWait && <SendingWord />}
      {/* The native tooltip, drawn outside the panel's small window, not the
          in-page hint, which the window's edge would cut. */}
      {typing && (voiceStop ? (
        <span className="inline-flex h-7 min-w-7 shrink-0 items-center justify-center"><VoiceStop panel={panel} /></span>
      ) : !panel.wordsWait && (
        <IconButton
          aria-label={switchLabel}
          title={switchLabel}
          onClick={panel.toggleMode}
          className="inline-flex size-7 shrink-0 items-center justify-center rounded-full"
          {...carryAs('switch')}
          {...actAs(mode === 'typing' ? 'use-voice' : 'type')}
          data-testid="desktop-agent-mode"
          data-mode={mode}
        >
          <SwitchIcon size={15} aria-hidden="true" />
        </IconButton>
      ))}
      {/* At the face's right end, however wide what is under the row makes it. Beside a field the
          hairline takes its room from the space, so the field keeps its width. */}
      {hide && <span className={`inline-flex shrink-0 items-center ${look === 'failed' ? 'absolute top-2 right-1.5' : 'ml-auto'} ${full ? `h-5 border-l border-border-strong ${typing && !voiceStop ? 'pl-1.25' : 'pl-2'}` : 'pl-1.5'}`} data-desktop-agent-group="panel"><HideButton panel={panel} /></span>}
    </div>
  )
}
