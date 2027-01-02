import { parseGrill, stripPartialGrillMarker } from './grillMarker'
import { extractInlineThinking } from './inlineThinking'
import { stripPartialOptionMarker } from './optionMarker'
import { parseOptions } from './options'
import { extractSteeringAcks } from './steering'

/** A reply as the bubble reads it: the prose, and what leaves it for a row, card or chip. */
export function readReply(content: string, isStreaming: boolean) {
  // An inline `<thinking>` block (a model with no separate reasoning stream)
  // leaves the prose for the same collapsed row the streamed kind uses. It runs
  // first, so nothing downstream (options, Copy, Quote, Speak) reads the
  // scratchpad as the answer.
  const { cleaned: thinkingCleaned, thinking } = extractInlineThinking(content, { hidePartial: isStreaming })
  // A `[GRILL:]` discussion card leaves the prose before the options do, so
  // nothing downstream (Copy, Quote, Speak) reads its JSON as the answer.
  const { text: grillCleaned, grill } = parseGrill(thinkingCleaned)
  const { text: parsedText } = parseOptions(grillCleaned)
  // While the marker line is still arriving it has no closing `]`, so
  // OPTION_MARKER_RE can't match it yet and the raw `[OPTIONS: …` would type
  // itself out as prose before flipping to pills at turn end. Suppress the
  // growing tail while streaming only, so a finished message still renders an
  // unterminated marker (prose about the syntax, or a truncated turn) as written.
  const text = isStreaming ? stripPartialOptionMarker(stripPartialGrillMarker(parsedText)) : parsedText
  // Pull kiro-cli's [STEERING …] acknowledgments out of the prose; render them as
  // chips instead of raw markers. Feed the cleaned text (marker removed) to the
  // stream so the raw tag never renders, nor the part of one still arriving.
  const { cleaned, acks } = extractSteeringAcks(text, { hidePartial: isStreaming })
  return { thinking, grill, text, cleaned, acks }
}
