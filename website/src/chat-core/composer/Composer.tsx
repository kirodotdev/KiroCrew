/**
 * `Composer` — the composable chat composer root (chat-core RFC §3, P3).
 *
 * `ChatInput` grew into a 4,900-line component with 110 props, and every new
 * capability meant one more row of prop plumbing at every host. That is exactly
 * how the split panes and the Crew Members DM ended up without a microphone
 * (#9775): the capability existed, the host simply had not wired 23 props.
 *
 * The replacement shape is a root plus atoms. The root holds ONE small context
 * a host can fill in a few lines — which slot this is, the editor's text, what
 * the surface is allowed to do — and each atom owns its own state and hooks
 * and reads the context instead of a prop chain. Surfaces compose what they
 * need: the main chat mounts everything, a pane will mount everything but the
 * queue split (#8852) once the Send atom exists, a side chat or embed picks its
 * subset. No atom imports the Redux store; everything it needs arrives through
 * this context or a hook (#8651, store-free seam).
 *
 * Strangler order. `ChatInput` keeps its textarea, send button, attachments,
 * pickers and follow-ups for now and becomes, step by step, a preset
 * composition of atoms; each slice moves one capability. This slice (P3-b)
 * moves VOICE: the root mounts the dictation atom, `ChatInput` reads the
 * resulting state from the context, and the 23 `voice*`/`onVoice*` props are
 * gone. P3-c moves PASTE: the host's collapsed paste blocks
 * (`composerPastes.ts`) ride the root as `pastes`, and `ChatInput` reads them
 * from the root's paste context instead of its two paste props. P3-d moves
 * MENTION (`mention.ts`) for a host that hands the root its staged-file list;
 * ChatPage keeps its own. Planned atoms, in order: Slash + Skills (P3-e),
 * Editor + Send + Attach + FollowUps (P3-f, at which point `ChatInput` is a
 * preset and is deleted). The first Editor + Send pair (`atoms.tsx`) is the store-free one
 * ChatEmbed mounts; `ChatInput` keeps its own until it is rebuilt on them.
 */
import { createContext, forwardRef, useCallback, useContext, useImperativeHandle, useLayoutEffect, useMemo, useReducer, useRef, useState, useSyncExternalStore, type Dispatch, type ReactNode, type SetStateAction } from 'react'
import { useNavigate } from 'react-router-dom'
import VoiceDisabledModal from '../../components/VoiceDisabledModal'
import { settingsPath } from '../../components/settingsPath'
import { useComposerVoice, composerVoiceInputProps, type ComposerVoice, type ComposerVoiceHost } from './useComposerVoice'
import { useComposerDraft, type ComposerDraftStore } from './draftStore'
import type { ComposerPasteSlice } from './composerPastes'
import { useMentionSlice, type ComposerMentionSlice } from './mention'
import { newOwnDraft, type OwnDraft } from './ownDraft'

/** Host-supplied dictation behaviour the Voice atom cannot know on its own.
 *  Everything is optional; a per-slot composer (a pane) passes nothing. */
export type ComposerVoiceOptions = Pick<ComposerVoiceHost, 'isComposerFor' | 'deliverOffScreen' | 'onAutoSubmit' | 'pushToTalk' | 'startBlocked' | 'dictationScope'> & {
  /** Where the "voice needs setting up" modal sends the user. Defaults to Settings → Voice. */
  settingsRoute?: string
  /** Host-owned caret refs, when the host also reads them (ChatPage's resources
   *  controller does). Omit and the atom creates its own. */
  caretRef?: React.MutableRefObject<{ start: number; end: number } | null>
  pendingCaretRef?: React.MutableRefObject<number | { start: number; end: number } | null>
}

export interface ComposerProps {
  /** Slot whose composer this is. */
  slotKey: string | null
  /** The editor text, controlled by the host. Pass `draft` instead to keep the
   *  text out of the host's render (P3-f); exactly one of the two is used, and
   *  `draft` wins when both are given. */
  value?: string
  /** The editor text as a store. `ChatInput` subscribes to it itself, so a
   *  keystroke re-renders the editor and not the host that mounts this root. */
  draft?: ComposerDraftStore
  onChange: (value: string) => void
  voice?: ComposerVoiceOptions
  /** The collapsed paste blocks behind the text's tokens (`useComposerPastes`).
   *  `ChatInput` reads them from the root instead of its `pasteBlocks` /
   *  `onPasteBlocksChange` props, the same way `draft` wins over `value`. */
  pastes?: ComposerPasteSlice
  /** The host's staged-file list. Given, the Mention atom handles the `@`
   *  picker's file pick and the file chip's remove for a `ChatInput` passed
   *  neither `onFileSelect` nor `onRemoveFile`. */
  setPendingFiles?: Dispatch<SetStateAction<string[]>>
  /** Root-mounted atoms this surface does not offer. Omitted, every atom runs. */
  capabilities?: ComposerCapabilities
  children?: ReactNode
}

/** What a surface turns off on the root (RFC §3 layer 4). Only atoms the ROOT
 *  mounts are listed: an atom the host places itself (`ComposerEditor`,
 *  `ComposerSend`) is offered by mounting it, not by a flag. */
export interface ComposerCapabilities {
  /** `false` keeps the Voice atom unmounted. Its STT config read goes through
   *  the dashboard api client and its setup modal navigates the dashboard
   *  router, so an app embed — whose requests must pass the host app's
   *  `allowedApiPaths` and which may have no router — turns it off. */
  voice?: boolean
}

function shallowEqual(a: Record<string, unknown>, b: Record<string, unknown>): boolean {
  const ka = Object.keys(a); const kb = Object.keys(b)
  if (ka.length !== kb.length) return false
  for (const k of ka) if (!Object.is(a[k], b[k])) return false
  return true
}

/** One-value external store: the Voice atom writes, `ChatInput` and the host
 *  handle read. `useSyncExternalStore` keeps the read tear-free and lets a
 *  parent (`ChatInput`) observe a child's (the atom's) state without lifting the
 *  hook out of the atom. */
interface Slot<T> {
  get: () => T
  /** `silent` swaps the value without notifying — only for a write made DURING
   *  render, where subscribers rendering later in the same pass read `get()`
   *  themselves and a notification would be an update-during-render. */
  set: (next: T, silent?: boolean) => void
  /** Wake every subscriber; one whose snapshot is already current is a no-op. */
  notify: () => void
  subscribe: (fn: () => void) => () => void
}
function createSlot<T>(initial: T): Slot<T> {
  let value = initial
  const subs = new Set<() => void>()
  const notify = () => { for (const fn of subs) fn() }
  return {
    get: () => value,
    set: (next, silent = false) => { if (next === value) return; value = next; if (!silent) notify() },
    notify,
    subscribe: (fn) => { subs.add(fn); return () => { subs.delete(fn) } },
  }
}

/** The `ChatInput` voice prop bundle, as the atom computes it. */
export type ComposerVoiceInputProps = ReturnType<typeof composerVoiceInputProps>

/** What the Voice atom publishes: its controls for the host's send path, and
 *  the values `ChatInput`'s mic button / dictation panel / hold gesture read. */
export interface ComposerVoiceSlice {
  controls: ComposerVoice | null
  inputProps: Partial<ComposerVoiceInputProps>
}

export interface ComposerContextValue {
  slotKey: string | null
  editor: {
    onChange: (value: string) => void
    /** Live mirror of the editor text: the host's `value` (fresh every render)
     *  or the `draft` store (fresh on read). The text itself is deliberately NOT
     *  in the context: it changes on every keystroke, and a context that changes
     *  that often re-renders every atom for nothing. Atoms read through the ref. */
    inputRef: React.MutableRefObject<string>
    /** The host's draft store, when it passed one. `ChatInput` reads the text
     *  through `useComposerDraftText`, which subscribes only its caller. */
    draft: ComposerDraftStore | null
    /** Whether the text is the person's own. */
    own: OwnDraft
  }
  voiceOptions: ComposerVoiceOptions
  voiceSlot: Slot<ComposerVoiceSlice | null>
  capabilities: ComposerCapabilities
  /** Set only by `ComposerVoiceSliceOverride`: no atom must run under it. */
  testOverride?: true
}

const ComposerContext = createContext<ComposerContextValue | null>(null)

const NULL_SLOT = createSlot<ComposerVoiceSlice | null>(null)

/** The Voice atom's live state, or null when no atom is mounted (no root).
 *  This is how `ChatInput` learns about dictation now — one hook instead of 23
 *  props. */
export function useComposerVoiceSlice(): ComposerVoiceSlice | null {
  const ctx = useContext(ComposerContext)
  const slot = ctx?.voiceSlot ?? NULL_SLOT
  return useSyncExternalStore(slot.subscribe, slot.get, slot.get)
}

const NO_DRAFT: ComposerDraftStore = { get: () => '', set: () => {}, subscribe: () => () => {} }

/** The root's draft text when the host passed a `draft` store, else null (the
 *  host passes `value` to `ChatInput` as a prop). Subscribes the CALLER only. */
export function useComposerDraftText(): string | null {
  const draft = useContext(ComposerContext)?.editor.draft ?? null
  const text = useComposerDraft(draft ?? NO_DRAFT)
  // Re-render on a store write the text on screen does not show yet. The
  // subscription above alone missed the ↑ recall right after a send: the
  // composer kept the cleared text until something else re-rendered it, which
  // a per-render voice callback did until #23423 (dd2799cf6) made it stable.
  const [, rerender] = useReducer((n: number) => n + 1, 0)
  const shownRef = useRef(text); shownRef.current = text
  useLayoutEffect(() => draft?.subscribe(() => { if (draft.get() !== shownRef.current) rerender() }), [draft])
  return draft ? text : null
}

/** The root's record of whose text it holds. With no root nothing is sent from
 *  it, and the editor notes into one of its own. */
export function useComposerOwnDraft(): OwnDraft {
  const [alone] = useState(newOwnDraft)
  return useContext(ComposerContext)?.editor.own ?? alone
}

/** The editor's text and writer, for an atom the host places inside the root
 *  (`ComposerEditor`, `ComposerSend`). With a `draft` store the caller is
 *  subscribed to it; with a controlled `value` the host re-renders the root —
 *  and so the atom — on every change, and the mirror is read during render. */
export function useComposerEditor(): { text: string; onChange: (value: string) => void } {
  const ctx = useContext(ComposerContext)
  const stored = useComposerDraftText()
  if (!ctx) throw new Error('A composer atom must be mounted inside <Composer>.')
  return { text: stored ?? ctx.editor.inputRef.current, onChange: ctx.editor.onChange }
}

/** The host's paste blocks, in their own context rather than the root's, so
 *  a block change reaches the editor that reads them without changing the
 *  value the Voice atom reads. Null with no root, or a root given no
 *  `pastes`. */
const ComposerPasteContext = createContext<ComposerPasteSlice | null>(null)

/** The root's paste slice, or null (`ChatInput` then uses its paste props). */
export function useComposerPasteSlice(): ComposerPasteSlice | null {
  return useContext(ComposerPasteContext)
}

/** The Mention atom's pick and chip remove, in their own context like the
 *  paste blocks. Null with no root, or a root given no `setPendingFiles`. */
const ComposerMentionContext = createContext<ComposerMentionSlice | null>(null)

/** The root's mention slice, or null (`ChatInput` then uses its own props). */
export function useComposerMentionSlice(): ComposerMentionSlice | null {
  return useContext(ComposerMentionContext)
}

/** Imperative surface for the host's own send path. */
export interface ComposerHandle {
  /** The Voice atom's controls, or null when voice is not mounted. */
  voice: () => ComposerVoice | null
  /** `text`, the draft as it is sent, when every part of it is the person's (`ownDraft.ts`). */
  ownText: OwnDraft['of']
  /** `text`, when every part of it was typed (`ownDraft.ts`). */
  typedText: OwnDraft['typedOf']
}

const ComposerRoot = forwardRef<ComposerHandle, ComposerProps>(function Composer(
  { slotKey, value = '', draft, onChange, voice, pastes, setPendingFiles, capabilities, children }, ref,
) {
  const valueRef = useRef(value); valueRef.current = value
  // With a draft store the ref reads through to it, so an atom never sees text
  // older than the store: this root does not re-render when the text changes.
  const draftStore = draft ?? null
  const inputRef = useMemo<React.MutableRefObject<string>>(() => draftStore
    ? { get current() { return draftStore.get() }, set current(_v: string) { /* read-only mirror */ } }
    : valueRef, [draftStore])
  const voiceSlot = useRef(createSlot<ComposerVoiceSlice | null>(null)).current
  const voiceOptions = voice ?? EMPTY_VOICE_OPTIONS
  // Keyed on the flag, not the object: a host passing a literal each render
  // must not rebuild the context (and re-render every atom) for nothing.
  const voiceOn = capabilities?.voice !== false
  const caps = useMemo<ComposerCapabilities>(() => (voiceOn ? ALL_CAPABILITIES : { voice: false }), [voiceOn])
  const [own] = useState(newOwnDraft)
  useImperativeHandle(ref, () => ({ voice: () => voiceSlot.get()?.controls ?? null, ownText: own.of, typedText: own.typedOf }), [voiceSlot, own])
  const ctx = useMemo<ComposerContextValue>(() => ({
    slotKey,
    editor: { onChange, inputRef, draft: draftStore, own },
    voiceOptions, voiceSlot, capabilities: caps,
  }), [slotKey, onChange, inputRef, draftStore, own, voiceOptions, voiceSlot, caps])
  const mention = useMentionSlice(setPendingFiles, slotKey, inputRef, onChange)
  // The atoms the root mounts live HERE, as siblings of the children, never
  // inside a subscriber. `ChatInput` subscribes to the voice slot; if the
  // atom were its child, every publish would re-render `ChatInput`, which would
  // re-render the atom, which would publish again (React #185 — seen in CI on
  // the first draft, where a test engine returning fresh callbacks each render
  // defeated the shallow-equal guard). As a sibling the atom re-renders only on
  // its own state and on the host's renders, and a publish cannot reach back up.
  return (
    <ComposerContext.Provider value={ctx}>
      <VoiceAtom />
      <ComposerPasteContext.Provider value={pastes ?? null}>
        <ComposerMentionContext.Provider value={mention}>{children}</ComposerMentionContext.Provider>
      </ComposerPasteContext.Provider>
    </ComposerContext.Provider>
  )
})
const EMPTY_VOICE_OPTIONS: ComposerVoiceOptions = {}
const ALL_CAPABILITIES: ComposerCapabilities = {}

// ---------------------------------------------------------------------------
// The dictation atom (root-mounted, module-private).
// ---------------------------------------------------------------------------

/**
 * Owns dictation for the composer it is mounted in: the STT config read, the
 * shared `useVoiceInput` engine, caret-anchored splicing, the disarm flags, the
 * one-mic-across-composers mutex, and the "voice needs setting up" modal. It
 * publishes its state into the root's voice slot; `ChatInput` reads it there
 * for the mic button, the dictation panel and the touch hold gesture (those
 * controls move into this atom together with the Editor in P3-f — they are
 * welded to the textarea today).
 *
 * Mounted by the `Composer` root, as a sibling of the host's children (see the
 * root for why not inside `ChatInput`). With no root there is no atom at all,
 * so a standalone `ChatInput` (tests, embeds without a root) simply has no mic.
 */
function VoiceAtom() {
  const ctx = useContext(ComposerContext)
  // `voiceSlot.subscribe` doubles as the "am I the real root?" test: the test
  // seam below hands `ChatInput` a fixed bundle and must not also run an engine.
  if (!ctx || ctx.voiceSlot === NULL_SLOT || ctx.testOverride) return null
  if (ctx.capabilities.voice === false) return null
  return <VoiceAtomInner ctx={ctx} />
}

function VoiceAtomInner({ ctx }: { ctx: ComposerContextValue }) {
  const { slotKey, editor, voiceOptions, voiceSlot } = ctx
  const navigate = useNavigate()
  const cv = useComposerVoice({
    sessionId: slotKey,
    inputRef: editor.inputRef,
    setInput: editor.onChange,
    own: editor.own,
    isComposerFor: voiceOptions.isComposerFor,
    deliverOffScreen: voiceOptions.deliverOffScreen,
    onAutoSubmit: voiceOptions.onAutoSubmit,
    pushToTalk: voiceOptions.pushToTalk,
    startBlocked: voiceOptions.startBlocked,
    caretRef: voiceOptions.caretRef,
    pendingCaretRef: voiceOptions.pendingCaretRef,
    dictationScope: voiceOptions.dictationScope,
  })
  // Layout effect, not effect: a `useSyncExternalStore` update inside the
  // layout phase re-renders subscribers before paint, so `ChatInput` never
  // shows a frame without its mic.
  //
  // Publish only when a VALUE changed. This atom is rendered by `ChatInput`,
  // which is also its subscriber: an unconditional publish of a fresh object on
  // every render is a render loop (React #185). The bundle's members are
  // primitives, refs and memoized callbacks, so a shallow compare is exact —
  // it changes when dictation state changes and is stable across a re-render
  // that changed nothing. `controls` is refreshed in place: the host handle
  // reads it lazily and nothing renders from it.
  useLayoutEffect(() => {
    const next = composerVoiceInputProps(cv)
    const prev = voiceSlot.get()
    if (prev && shallowEqual(prev.inputProps, next)) { prev.controls = cv; return }
    voiceSlot.set({ controls: cv, inputProps: next })
  })
  useLayoutEffect(() => () => { voiceSlot.set(null) }, [voiceSlot])
  const { setup } = cv
  const close = useCallback(() => setup.setOpen(false), [setup])
  const openSettings = useCallback(() => {
    setup.setOpen(false)
    navigate(voiceOptions.settingsRoute ?? settingsPath({ tab: 'voice' }))
  }, [setup, navigate, voiceOptions.settingsRoute])
  return (
    <VoiceDisabledModal
      open={setup.open}
      reason={setup.reason}
      provider={setup.provider}
      code={setup.code}
      providerNotice={setup.providerNotice}
      installCommand={setup.installCommand}
      onClose={close}
      onOpenSettings={openSettings}
    />
  )
}

/**
 * TEST SEAM. Mounts `ChatInput` under a root whose voice slice is a fixed bundle
 * of the props the mic button, dictation panel and hold gesture read, with the
 * Voice atom itself switched off so it cannot overwrite the bundle. This is how
 * the ChatInput dictation tests drive "recording", "transcribing", an error, a
 * device label — the states used to arrive as 23 props and now arrive here.
 */
export function ComposerVoiceSliceOverride({ inputProps, children }: { inputProps: Partial<ComposerVoiceInputProps>; children?: ReactNode }) {
  const inputRef = useRef('')
  const slotRef = useRef(createSlot<ComposerVoiceSlice | null>({ controls: null, inputProps }))
  // A fresh bundle on rerender replaces the published one, so a test can flip
  // `voiceRecording` and watch the composer react. Written DURING this render,
  // silently: `ChatInput` renders after us in the same pass and reads the slot
  // itself, so its `value` prop and the new voice state land in ONE render — the
  // way the old props did. Publishing from an effect instead gave the composer
  // one render with the new draft but the old voice state, and a hold-to-talk
  // test that flips both at once watched the hold bar unmount in that gap.
  if (slotRef.current.get()?.inputProps !== inputProps) slotRef.current.set({ controls: null, inputProps }, true)
  // And wake subscribers after commit: a memoized `ChatInput` whose own props did
  // not change bails out of the render above and never re-reads the slot. A
  // subscriber that did render is already current and re-renders nothing.
  useLayoutEffect(() => { slotRef.current.notify() }, [inputProps])
  const ctx = useMemo<ComposerContextValue>(() => ({
    slotKey: null,
    editor: { onChange: () => {}, inputRef, draft: null, own: newOwnDraft() },
    voiceOptions: EMPTY_VOICE_OPTIONS, voiceSlot: slotRef.current,
    capabilities: ALL_CAPABILITIES,
    testOverride: true,
  }), [])
  return <ComposerContext.Provider value={ctx}>{children}</ComposerContext.Provider>
}

// One composition mechanism: the root mounts the atoms its `capabilities`
// allow. There is deliberately no `Composer.Voice` export — a host mounting an
// atom by hand next to the root's own would run two engines into one slot.
// Named export only: nothing imports a default, and the module-private context
// is reached through hooks (`useComposerVoiceSlice`, `useComposerEditor`), never
// exported itself.
export const Composer = ComposerRoot
