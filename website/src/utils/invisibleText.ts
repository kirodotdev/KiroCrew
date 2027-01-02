/**
 * Invisible-only transcript rows, and hidden characters on approval views.
 *
 * Unicode format characters (category Cf — the zero-width space/joiners, word
 * joiner, BOM, bidi controls, soft hyphen) render as nothing but are truthy in
 * string guards. Quiet monitor-loop cycles post a bare U+200B as their
 * say-nothing assistant reply, so a long-running session's transcript can hold
 * runs of assistant rows whose content is invisible-only; each would draw as an
 * empty bubble. Both transcript render paths (ChatPage's inline chain and the
 * app-sdk renderer registry) consult these helpers so they cannot disagree
 * about which rows draw. Mirrors the backend's `preview_text` handling, where
 * the same class of message must yield an empty sidebar preview.
 */
import type { ChatMessage } from '../types'
import { extractSteeringAcks } from '../app-sdk/protocol/steering'
import { gatewayStrip } from '../app-sdk/protocol/gatewayText'

const FORMAT_CHARS_RE = /\p{Cf}/gu

/** Control, format, line-separator and paragraph-separator characters: the
 *  set the backend's change cards refuse (`change_card_hook._hidden_character`).
 *  Each can hide or reorder text on screen, so a reader would see something
 *  other than what runs. `showInvisible` keeps newline and tab, and by default
 *  draws every carriage return as its code: a shell runs a CR before a newline
 *  as part of the word (`cd build\r`), so a CRLF command must not read like an
 *  LF one. */
const HIDDEN_CHARS_RE = /[\p{Cc}\p{Cf}\p{Zl}\p{Zp}]/gu

/** `text` for an approval view: each hidden character drawn as its code point,
 *  `[U+202E]`, so the text reads on screen in the order the tool gets it.
 *  Every other character is unchanged. Display only: the approved input and a
 *  trust grant keep the original characters. `keepLineEndCr` keeps a CR before a
 *  newline or at the end, for a patch body whose call the caller knows is an
 *  edit (the diff card), never for text that only looks like a diff. `oneLine` is for a line of text, where a
 *  line break or a tab would show as a space: they get their code too. */
export function showInvisible(text: string, keepLineEndCr = false, oneLine = false): string {
  return text.replace(HIDDEN_CHARS_RE, (ch, at: number) => {
    if (!oneLine && (ch === '\n' || ch === '\t')) return ch
    if (keepLineEndCr && ch === '\r' && (at + 1 === text.length || text[at + 1] === '\n')) return ch
    const code = `U+${(ch.codePointAt(0) ?? 0).toString(16).toUpperCase().padStart(4, '0')}`
    return `[${code}]`
  })
}

/** True for a user row whose steer was taken back before the running turn read it. */
export function isRetractedSteerRow(
  m: Pick<ChatMessage, 'role' | 'meta'>,
): boolean {
  return m.role === 'user' && m.meta?.steer === true && m.meta?.steerState === 'retracted'
}

/** True when `text` renders as nothing: only Cf format chars and whitespace, by the
 *  backend's whitespace rule, so both sides skip the same say-nothing reply. */
export function isInvisibleOnly(text: string): boolean {
  return gatewayStrip(text.replace(FORMAT_CHARS_RE, '')) === ''
}

/**
 * True for an assistant transcript row that must not be drawn: its content is
 * invisible-only, no regeneration variant holds visible content (hiding the
 * row would strand the variant switcher and the visible predecessor), and it
 * carries no file-change chips (chips are real content even when the text is
 * not). Streaming rows are exempt — a live turn's text arrives incrementally
 * and the row hosts the typing indicator. A hidden row's `turn_stats` are
 * deliberately dropped with it: a say-nothing cycle's footer stats are noise,
 * and cost accounting lives in the usage panels, not the transcript.
 *
 * `drawn` says what the surface would draw besides the text, so a row whose
 * only content is something that surface hides is hidden too: a quiet turn
 * that only wrote files leaves a content-less row carrying `file_changes`
 * (`_attach_file_changes`), which is empty where the file chips are not drawn;
 * a reply that is only a `[STEERING …]` note is empty where the Steered chip
 * is not drawn (a policy-block turn, a crewmate's chat).
 */
export function isHiddenInvisibleAssistantRow(
  m: Pick<ChatMessage, 'role' | 'content' | 'meta' | 'variants'>,
  drawn: { fileChips?: boolean; steerChip?: boolean } = {},
): boolean {
  if (m.role !== 'assistant') return false
  const changes = m.meta?.file_changes
  if (drawn.fileChips !== false && Array.isArray(changes) && changes.length > 0) return false
  // A row is data an app may hand in as it read it, so a `content` that is not a string
  // is something drawn, as the gateway's `hidden_invisible_assistant_row` reads it.
  const empty = (text: unknown) =>
    typeof text === 'string' && isInvisibleOnly(drawn.steerChip === false ? extractSteeringAcks(text).cleaned : text)
  const variants: unknown = m.variants
  if (Array.isArray(variants) && variants.some(v => v && typeof v === 'object' && !empty((v as { content?: unknown }).content || ''))) return false
  return empty(m.content || '')
}
