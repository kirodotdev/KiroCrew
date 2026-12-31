const CLOSING_ASCII_PUNCTUATION = /^[,.;:!?)}\]]/u

/** Preserve authored whitespace and keep unspaced scripts continuous, while
 * preventing independently recognized Latin words from being glued together. */
export function dictationSeparator(before: string, after: string): string {
  if (!before || !after || /\s$/u.test(before) || /^\s/u.test(after)) return ''
  // A dictated insertion before an existing comma, sentence ending or closing
  // bracket must keep that punctuation attached to the inserted words.
  if (CLOSING_ASCII_PUNCTUATION.test(after)) return ''
  if (/[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}]$/u.test(before) ||
      /^[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}，。！？、；：]/u.test(after)) return ''
  return ' '
}

export function joinTranscript(parts: string[]): string {
  return parts.map(part => part.trim()).filter(Boolean)
    .reduce((all, part) => all + dictationSeparator(all, part) + part, '')
}

/** A bounded recent caption, preserving unspaced scripts at the cut. Only a
 * partial word in a spaced script is advanced to the next transcript boundary. */
export function transcriptTail(text: string, maxChars: number): string {
  if (maxChars <= 0) return ''
  let start = Math.max(0, text.length - maxChars)
  // The character budget counts UTF-16 units; never leave half a Han character.
  if (start > 0 && /[\uDC00-\uDFFF]/u.test(text[start])) start++
  const tail = text.slice(start)
  if (!start || (!CLOSING_ASCII_PUNCTUATION.test(tail) &&
      !dictationSeparator(text.slice(0, start), tail))) return tail.trimStart()
  const characters = Array.from(tail)
  for (let i = 1; i < characters.length; i++) {
    // A comma belongs to the word being dropped, not the start of the caption.
    if (!CLOSING_ASCII_PUNCTUATION.test(characters[i]) &&
        !dictationSeparator(characters[i - 1], characters[i])) {
      return characters.slice(i).join('').trimStart()
    }
  }
  return tail
}

export interface DictationWriteExtent { caret: number; replacementEnd: number }
export interface DictationSplice extends DictationWriteExtent { value: string }

export function spliceDictationText(
  base: string,
  text: string,
  caret: { start: number; end: number } | null,
): DictationSplice {
  // A silent hypothesis must not delete a selected portion of the draft.
  if (!text) {
    const start = caret ? Math.min(caret.start, base.length) : base.length
    const replacementEnd = caret ? Math.min(caret.end, base.length) : base.length
    return { value: base, caret: start, replacementEnd }
  }
  if (!caret) {
    const value = base + dictationSeparator(base, text) + text
    return { value, caret: value.length, replacementEnd: value.length }
  }
  const before = base.slice(0, Math.min(caret.start, base.length))
  const after = base.slice(Math.min(caret.end, base.length))
  const insert = dictationSeparator(before, text) + text
  const trailing = dictationSeparator(text, after)
  const nextCaret = before.length + insert.length
  return {
    value: before + insert + trailing + after,
    caret: nextCaret,
    replacementEnd: nextCaret + trailing.length,
  }
}

export interface DictationCaret { start: number; end: number }
export interface TranscriptParts { parts: readonly string[]; finals: number }
export interface TakenWords { seg: number; words: string }
function segmentContinuation(segment: string, taken: string): string | null {
  if (!taken) return segment
  if (!segment.startsWith(taken)) return null
  return segment.slice(taken.length).trimStart()
}
export function continuation(transcript: TranscriptParts, taken: TakenWords | null): { text: string; taken: TakenWords | null } {
  if (!taken) return { text: joinTranscript([...transcript.parts]), taken }
  if (taken.seg >= transcript.finals) return { text: '', taken }
  const current = transcript.parts[taken.seg] ?? ''
  const own = segmentContinuation(current, taken.words) ?? current
  return { text: joinTranscript([own, ...transcript.parts.slice(taken.seg + 1)]), taken }
}
export function takeOver(transcript: TranscriptParts): TakenWords | null {
  const seg = transcript.finals
  const words = transcript.parts[seg]
  return words === undefined ? null : { seg, words }
}
/**
 * Where the live selection goes when the dictated replacement is rewritten.
 * A collapsed caret at the old dictated-text end follows the new dictated text;
 * anything else keeps its place around the full replacement, separators included.
 */
export function mapSelectionThroughWrite(
  selection: DictationCaret | null,
  start: number,
  previous: DictationWriteExtent,
  next: DictationWriteExtent,
): DictationCaret {
  if (!selection || (selection.start === previous.caret && selection.end === previous.caret)) {
    return { start: next.caret, end: next.caret }
  }
  const map = (p: number) => {
    if (p <= start) return p
    if (p < previous.replacementEnd) return Math.min(p, next.replacementEnd)
    return p + (next.replacementEnd - previous.replacementEnd)
  }
  return { start: map(selection.start), end: map(selection.end) }
}
